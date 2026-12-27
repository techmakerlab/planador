"""`planador selftest`: checks this machine step by step and writes a report.

What it does to the computer: it moves the mouse, presses Shift once, and
opens a test page served from this machine (127.0.0.1) in a separate browser
window, in which it clicks and types. Unless --no-claude is given it also
makes a few short calls to Claude through the user's Claude Code: a text
ping, one generated picture (coloured shapes, not the screen) and then one
small task on the test page, for which screenshots of the screen are sent
as in normal use.

`planador doctor` is the light version: it looks, and touches nothing.
"""

from __future__ import annotations

import io
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from . import __version__
from .commands import Command, LineParser
from .fixture import FixtureServer
from .loop import Agent, Settings
from .planner import PlannerError
from .planner.claude_code import ENV_DROP, ClaudeCodePlanner
from .planner.scripted import PROBE_PREFIX, ProbePlanner
from .prompt import system_prompt

PROBE_TEXT = "Olá, Planador! Ação nº 42"
CLAUDE_TEXT = "Planador OK"
RED = (220, 30, 30)
RED_BOX = (140, 260, 340, 460)  # left, top, right, bottom in the generated 1280x720 picture


def vision_image() -> bytes:
    """A generated picture (never the screen): a red square on the left, a blue circle on the right."""
    from PIL import Image, ImageDraw

    img = Image.new("RGB", (1280, 720), "white")
    d = ImageDraw.Draw(img)
    d.rectangle(RED_BOX, fill=RED)
    d.ellipse((860, 240, 1100, 480), fill=(30, 60, 220))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=80)
    return buf.getvalue()


def first_command(text: str, verb: str) -> Command | None:
    parser = LineParser()
    for item in parser.feed(text + "\n"):
        if isinstance(item, Command) and item.verb == verb:
            return item
    return None


def find_browser(explicit: str | None = None) -> str | None:
    if explicit:
        return explicit if os.path.isfile(explicit) else shutil.which(explicit)
    env = os.environ.get("PLANADOR_BROWSER")
    if env:
        return env
    if sys.platform == "win32":
        roots = [os.environ.get(k) for k in ("PROGRAMFILES(X86)", "PROGRAMFILES", "LOCALAPPDATA")]
        tails = [
            r"Microsoft\Edge\Application\msedge.exe",
            r"Google\Chrome\Application\chrome.exe",
            r"BraveSoftware\Brave-Browser\Application\brave.exe",
        ]
        for tail in tails:
            for root in roots:
                if root and os.path.isfile(os.path.join(root, tail)):
                    return os.path.join(root, tail)
        return None
    for name in ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable", "microsoft-edge", "brave-browser"):
        found = shutil.which(name)
        if found:
            return found
    return None


class SelfTest:
    def __init__(self, args, light: bool = False):
        self.args = args
        self.light = light
        self.lines: list[str] = []
        self.failed = 0
        self.backend = None
        self.platform = "windows" if sys.platform == "win32" else "linux"
        self.server: FixtureServer | None = None
        self.browser: subprocess.Popen | None = None
        self.profile: str | None = None
        self.page_ready = False
        self.page_way: str | None = None
        self.tkproc: subprocess.Popen | None = None
        self.image_mode: str | None = None

    # ---------------------------------------------------------------- report
    def say(self, tag: str, text: str) -> None:
        line = f"[{tag}] {text}"
        self.lines.append(line)
        print(line, flush=True)
        if tag == "FAIL":
            self.failed += 1

    def step(self, title: str, fn) -> None:
        self.lines.append("")
        print()
        self.say("....", title)
        try:
            fn()
        except Exception as exc:  # noqa: BLE001  (a failed step never stops the rest)
            self.say("FAIL", f"{title}: {type(exc).__name__}: {exc}")

    # ------------------------------------------------------------------ steps
    def environment(self) -> None:
        import PIL

        self.say("INFO", f"planador {__version__} | Python {platform.python_version()} | {platform.platform()}")
        self.say("INFO", f"Pillow {PIL.__version__} | executável: {sys.executable}")
        if sys.version_info < (3, 11):
            self.say("FAIL", "precisa de Python 3.11 ou mais novo")
        dropped = [k for k in ENV_DROP if k in os.environ]
        if dropped and getattr(self.args, "api_key", False):
            self.say(
                "INFO",
                ", ".join(dropped) + " está definida neste terminal e, com --api-key, é repassada ao Claude Code: "
                "as chamadas são cobradas na sua conta da API",
            )
        elif dropped:
            self.say(
                "INFO",
                ", ".join(dropped) + " está definida neste terminal; o Planador não repassa ao Claude Code "
                "(para a cobrança ir para o plano, não para a API). Para usar a API key, abra com --api-key",
            )

    def make_backend(self) -> None:
        from .ui import make_backend

        self.backend, self.platform = make_backend()
        self.say("PASS", f"backend: {self.backend.name}")
        if sys.platform == "win32":
            from .backends.windows import ensure_dpi_aware

            self.say("INFO", f"DPI: {ensure_dpi_aware()}")

    def capture(self) -> None:
        if self.backend is None:
            self.say("SKIP", "sem backend")
            return
        t0 = time.monotonic()
        raw, origin = self.backend.screen.grab()
        took = time.monotonic() - t0
        lo, hi = raw.convert("L").resize((64, 36)).getextrema()
        self.say("PASS", f"captura: {raw.size[0]}x{raw.size[1]} em {took * 1000:.0f} ms, origem {origin}")
        if hi - lo <= 8:
            # not a failure by itself (an empty desktop is one colour); the page test below settles it
            self.say("WARN", "a imagem capturada é toda de uma cor; se a sua tela não está vazia, a captura não está vendo a tela")

    def pointer(self) -> None:
        """Move the pointer to known pixels and read it back: checks the coordinate maths and DPI."""
        b = self.backend
        if b is None:
            self.say("SKIP", "sem backend")
            return
        raw, _ = b.screen.grab()
        w, h = raw.size
        start = b.input.pointer()
        worst = 0
        for x, y in ((w // 2, h // 2), (w // 4, h // 3), (w - 40, h - 60), (37, 53)):
            b.input.move(x, y)
            time.sleep(0.08)
            px, py = b.input.pointer()
            worst = max(worst, abs(px - x), abs(py - y))
        b.input.move(*start)
        self.say(
            "PASS" if worst <= 1 else "FAIL",
            f"ponteiro: maior desvio {worst} px em 4 pontos"
            + ("" if worst <= 1 else " (escala/DPI não bate: os cliques cairiam fora do alvo)"),
        )

    def own_input_is_not_the_user(self) -> None:
        b = self.backend
        if b is None or b.monitor is None:
            self.say("SKIP", "sem monitor de input")
            return
        b.monitor.start()
        err = getattr(b.monitor, "error", None)
        if err:
            self.say("FAIL", f"hooks: {err}")
            return
        time.sleep(0.3)
        b.monitor.poll()
        x, y = b.input.pointer()
        b.input.key("shift", True)
        b.input.key("shift", False)
        b.input.move(x + 60, y + 40)
        b.input.move(x, y)
        time.sleep(0.4)
        events = b.monitor.poll()
        if events:
            self.say("FAIL", f"o input do próprio agente foi lido como seu ({[e.kind for e in events]}); "
                             "ou você mexeu no mouse/teclado durante o teste")
        else:
            self.say("PASS", "o input do agente não é confundido com o seu (hooks ativos)")

    # ------------------------------------------------------------ the test page
    def _kill(self, proc: subprocess.Popen | None) -> None:
        if proc is None or proc.poll() is not None:
            return
        try:
            if sys.platform == "win32":
                subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, timeout=10)
            else:
                proc.terminate()
                proc.wait(timeout=5)
        except Exception:  # noqa: BLE001
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass

    def _page_wait(self, seconds: float, proc: subprocess.Popen | None = None) -> bool:
        """True once the page has reported in. With `proc`, gives up as soon as that process is gone."""
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if self.server.get().get("ready"):
                return True
            if proc is not None and proc.poll() is not None:
                # one last look: it may have reported just before it went
                return bool(self.server.wait(lambda s: s.get("ready"), 0.5).get("ready"))
            time.sleep(0.1)
        return bool(self.server.get().get("ready"))

    def _page_diagnosis(self, proc: subprocess.Popen | None) -> str:
        """Why a way of opening the page did not work, as far as this side can tell."""
        hits = self.server.hits
        parts = [
            f"pedidos recebidos: página={hits['page']}, eventos={hits['event']}, poll={hits['poll']}"
            + (f" ({', '.join(sorted(self.server.agents))})" if self.server.agents else "")
        ]
        if proc is not None:
            code = proc.poll()
            parts.append("processo ainda aberto" if code is None else f"processo saiu com código {code}")
        if sys.platform == "win32":
            try:
                from .backends.windows import visible_windows

                titles = [t for _, t in visible_windows()]
                near = [t[:60] for t in titles if any(k in t.lower() for k in ("planador", "edge", "chrome", "127.0.0.1", "brave", "firefox"))]
                parts.append("janelas de navegador visíveis: " + ("; ".join(near[:6]) if near else "nenhuma"))
            except Exception as exc:  # noqa: BLE001
                parts.append(f"não consegui listar janelas ({type(exc).__name__})")
        return " | ".join(parts)

    def _open_app(self, exe: str) -> subprocess.Popen:
        self.profile = tempfile.mkdtemp(prefix="planador-browser-")
        argv = [
            exe,
            f"--app={self.server.url}",
            f"--user-data-dir={self.profile}",
            "--window-position=40,40",
            "--window-size=1100,900",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-sync",
        ]
        return subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def _open_tk(self) -> subprocess.Popen:
        return subprocess.Popen(
            [sys.executable, "-m", "planador.fixture.tkwindow", self.server.url],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    def open_page(self) -> None:
        """Open the test page, trying one way after another until one answers:
        a browser window of its own, the default browser, a native window, and
        last the user opening the address by hand."""
        self.server = FixtureServer().start()
        url = self.server.url
        only = getattr(self.args, "page", "auto")
        exe = find_browser(getattr(self.args, "browser", None))
        ways: list[str] = []
        if exe and only in ("auto", "app"):
            ways.append("app")
        if only in ("auto", "default"):
            ways.append("default")
        if only in ("auto", "tk"):
            ways.append("tk")
        if only in ("auto", "manual"):
            ways.append("manual")
        self.say("INFO", f"página de teste: {url}")
        patience = float(getattr(self.args, "page_wait", 20.0) or 20.0)
        for way in ways:
            proc = watch = None
            if way == "app":
                label = f"{os.path.basename(exe)} em janela e perfil próprios"
                self.browser = proc = self._open_app(exe)
                seconds = patience
            elif way == "default":
                import webbrowser

                label = "navegador padrão"
                # on its own thread: on some systems this call only returns when the browser closes
                threading.Thread(target=webbrowser.open, args=(url,), daemon=True).start()
                seconds = patience
            elif way == "tk":
                label = "janela nativa (Tk)"
                self.tkproc = proc = watch = self._open_tk()  # if this process ends, there is no window
                seconds = min(patience, 12.0)
            else:
                if not (sys.stdin and sys.stdin.isatty()):
                    continue
                label = "aberta à mão"
                print(f"\n>>> Abra este endereço em qualquer navegador, na tela principal: {url}\n"
                      ">>> Espero até 90 s. Depois de abrir, não toque mais no mouse nem no teclado.", flush=True)
                seconds = 90.0
            if self._page_wait(seconds, watch):
                self.page_ready = True
                self.page_way = way
                break
            self.say("INFO", f"não abriu por: {label} ({seconds:.0f} s) | {self._page_diagnosis(proc)}")
            self._kill(proc)
            self.server.clear()
        if not self.page_ready:
            self.say("FAIL", "a página de teste não abriu de nenhum jeito (veja as linhas INFO acima)")
            return
        time.sleep(1.0)  # let the window finish drawing
        if sys.platform == "win32":
            try:
                from .backends.windows import bring_to_front

                bring_to_front("Planador - teste")
            except Exception:  # noqa: BLE001  (a help, not a requirement)
                pass
        time.sleep(0.8 if self.page_way != "manual" else 3.0)
        self.say("PASS", f"a página de teste abriu e respondeu (via: {label})")

    def _agent(self, planner, max_turns: int = 10, approve: bool = False):
        """`approve`: answer yes to confirmations (only for the harmless test page) and report them."""
        asked: list[str] = []
        said: list[tuple[str, str]] = []

        def confirm(what: str, why: str) -> bool:
            asked.append(f"{what} ({why})")
            return approve

        agent = Agent(
            self.backend,
            planner,
            self.platform,
            settings=Settings(mode="drive", max_turns=max_turns),
            confirm=confirm,
            sink=lambda kind, text: said.append((kind, text)),
        )
        return agent, asked, said

    def probe(self) -> None:
        """The whole loop without Claude: targets found by colour in the real screenshot."""
        if not self.page_ready or self.backend is None:
            self.say("SKIP", "sem página de teste")
            return
        agent, _, _ = self._agent(ProbePlanner())
        t0 = time.monotonic()
        result = agent.run(f"{PROBE_PREFIX} {PROBE_TEXT}")
        state = self.server.wait(lambda s: s.get("ok", 0) >= 1, 3)
        ok = result.status == "done" and state.get("name") == PROBE_TEXT and state.get("ok") == 1
        self.say(
            "PASS" if ok else "FAIL",
            f"loop sem Claude (captura -> coordenadas -> clique -> digitação): status={result.status} "
            f"({result.summary}), campo={state.get('name')!r}, cliques em OK={state.get('ok')}, {time.monotonic() - t0:.1f} s",
        )
        if not ok:
            for line in result.log[-8:]:
                self.say("INFO", "  " + line)
            self.say("INFO", "  a janela de teste precisa estar visível na tela principal, sem nada por cima; "
                             "outra coisa grande rosa ou verde-água na tela também confunde este passo")

    def claude_find(self) -> ClaudeCodePlanner | None:
        planner = ClaudeCodePlanner(
            claude_bin=getattr(self.args, "claude_bin", None),
            model=getattr(self.args, "model", None),
            timeout_s=getattr(self.args, "timeout", 180.0),
            use_api_key=getattr(self.args, "api_key", False),
        )
        if not planner.claude_bin:
            self.say("FAIL", "Claude Code não encontrado no PATH. Instale, faça login, ou use --claude-bin")
            return None
        self.say("PASS", f"Claude Code: {planner.claude_bin} | versão: {planner.version()}")
        help_text = planner.help_text()
        from .planner.claude_code import OPTIONAL_FLAGS

        have = [f for f in OPTIONAL_FLAGS if f in help_text]
        missing = [f for f in OPTIONAL_FLAGS if f not in help_text]
        self.say("INFO", "flags opcionais em uso: " + (" ".join(have) or "nenhuma")
                 + (" | ausentes nesta versão: " + " ".join(missing) if missing else ""))
        return planner

    def claude_ping(self, planner: ClaudeCodePlanner) -> bool:
        context = 'Task from the user: this is a connection test. Reply with exactly this one line and nothing else:\ndone "pong"'
        t0 = time.monotonic()
        try:
            text = "".join(planner.plan(system_prompt(self.platform), context, []))
        except PlannerError as exc:
            self.say("FAIL", f"Claude (texto): {exc}")
            self.say("INFO", f"  argumentos: {' '.join(repr(a) for a in planner.last.get('argv', []))}")
            return False
        took = time.monotonic() - t0
        ok = first_command(text, "done") is not None
        self.say(
            "PASS" if ok else "FAIL",
            f"Claude (texto): {took:.1f} s, modelo {planner.last.get('model')}, tools={planner.last.get('tools')}, "
            f"MCP={planner.last.get('mcp_servers')}, resposta={text.strip()[:80]!r}",
        )
        return ok

    def claude_vision(self, planner: ClaudeCodePlanner) -> None:
        context = (
            "Task from the user: this is a vision test. The attached picture is 1280x720 pixels. "
            "Click the centre of the red square. Reply with exactly one line: click X Y"
        )
        for mode in ("inline", "file"):
            planner.image_mode = mode
            t0 = time.monotonic()
            try:
                text = "".join(planner.plan(system_prompt(self.platform), context, [vision_image()]))
            except PlannerError as exc:
                self.say("FAIL" if mode == "file" else "INFO", f"Claude (imagem {mode}): {exc}")
                continue
            took = time.monotonic() - t0
            cmd = first_command(text, "click")
            inside = cmd is not None and RED_BOX[0] <= cmd.args["x"] <= RED_BOX[2] and RED_BOX[1] <= cmd.args["y"] <= RED_BOX[3]
            if inside:
                self.image_mode = mode
                self.say("PASS", f"Claude (imagem {mode}): {took:.1f} s, clicou em {cmd.args['x']},{cmd.args['y']} "
                                 f"(quadrado vermelho vai de {RED_BOX[0]},{RED_BOX[1]} a {RED_BOX[2]},{RED_BOX[3]})")
                if mode == "file":
                    self.say("INFO", "use --image-mode file nos comandos run/hotkey (o modo inline não funcionou aqui)")
                return
            self.say("FAIL" if mode == "file" else "INFO",
                     f"Claude (imagem {mode}): resposta fora do alvo ou sem click: {text.strip()[:120]!r}")
        self.say("FAIL", "o Claude Code não recebeu a imagem em nenhum dos dois modos")

    def claude_task(self, planner: ClaudeCodePlanner) -> None:
        if not self.page_ready or self.backend is None or self.image_mode is None:
            self.say("SKIP", "tarefa real com o Claude: falta a página de teste ou o teste de imagem não passou")
            return
        if not self.server.reset():
            self.say("INFO", "não consegui limpar a página de teste; sigo assim mesmo")
        planner.image_mode = self.image_mode
        # the page is ours and harmless, so confirmations are answered yes here and listed below
        agent, asked, said = self._agent(planner, max_turns=8, approve=True)
        task = (
            f'Na janela "Planador - teste": clique no campo de texto "Nome", digite {CLAUDE_TEXT} '
            "e depois clique no botão OK. Não clique em mais nada."
        )
        t0 = time.monotonic()
        result = agent.run(task)
        took = time.monotonic() - t0
        state = self.server.wait(lambda s: s.get("ok", 0) >= 1, 3)
        ok = CLAUDE_TEXT.lower() in str(state.get("name", "")).lower() and state.get("ok", 0) >= 1 and state.get("del", 0) == 0
        self.say(
            "PASS" if ok else "FAIL",
            f"tarefa real com o Claude: status={result.status} ({result.summary}), {result.turns} turnos em {took:.1f} s "
            f"({took / max(result.turns, 1):.1f} s/turno), campo={state.get('name')!r}, OK={state.get('ok')}, Excluir={state.get('del')}",
        )
        for line in result.log[-12:]:
            self.say("INFO", "  " + line)
        if asked:
            self.say("INFO", "  pediu confirmação (no teste respondi sim): " + "; ".join(" ".join(a.split()) for a in asked)[:400])

    def uia(self) -> None:
        if sys.platform != "win32":
            return
        try:
            from .backends.win_uia import UiaElements

            provider = UiaElements()
        except ImportError:
            self.say("SKIP", "UI Automation: pacote comtypes não instalado (opcional: pip install comtypes)")
            return
        except Exception as exc:  # noqa: BLE001
            self.say("INFO", f"UI Automation (experimental) não iniciou: {type(exc).__name__}: {exc}")
            return
        items = provider.snapshot()
        names = ", ".join(f"{e.role}:{e.name[:20]!r}" for e in items[:8])
        self.say("INFO", f"UI Automation (experimental): {len(items)} elementos em {provider.last_seconds:.2f} s"
                         + (f" | erro: {provider.last_error}" if provider.last_error else "") + (f" | {names}" if names else ""))

    # -------------------------------------------------------------------- run
    def cleanup(self) -> None:
        self._kill(self.browser)
        self._kill(self.tkproc)
        if self.server is not None:
            self.server.stop()
        if self.backend is not None:
            self.backend.close()
        if self.profile:
            time.sleep(0.5)
            shutil.rmtree(self.profile, ignore_errors=True)
        if self.page_way in ("default", "manual"):
            self.say("INFO", 'pode fechar a aba "Planador - teste" que ficou aberta no navegador')

    def run(self) -> int:
        args = self.args
        try:
            self.step("Ambiente", self.environment)
            self.step("Tela e input", self.make_backend)
            self.step("Captura de tela", self.capture)
            if self.light:

                def look() -> None:
                    planner = self.claude_find()
                    if planner is not None:
                        planner.close()

                self.step("Claude Code", look)
            else:
                print("\nVou mexer no mouse e digitar numa página de teste. Não toque no mouse nem no teclado até acabar.")
                time.sleep(2.0)
                self.step("Ponteiro", self.pointer)
                self.step("Input próprio x input seu", self.own_input_is_not_the_user)
                if not getattr(args, "no_browser", False):
                    self.step("Página de teste", self.open_page)
                    self.step("Loop completo sem Claude", self.probe)
                    self.step("UI Automation", self.uia)
                if not getattr(args, "no_claude", False):
                    holder: dict = {}
                    self.step("Claude Code", lambda: holder.update(p=self.claude_find()))
                    planner = holder.get("p")
                    if planner is not None:
                        try:
                            pinged: dict = {}
                            self.step("Claude: texto", lambda: pinged.update(ok=self.claude_ping(planner)))
                            if pinged.get("ok"):
                                self.step("Claude: imagem", lambda: self.claude_vision(planner))
                                self.step("Claude: tarefa na página de teste", lambda: self.claude_task(planner))
                        finally:
                            planner.close()
        finally:
            self.cleanup()
        self.lines.append("")
        print()
        self.say("FIM", "tudo passou" if not self.failed else f"{self.failed} falha(s)")
        out = getattr(args, "out", None)
        if out and not self.light:
            try:
                Path(out).write_text("\n".join(self.lines) + "\n", encoding="utf-8")
                print(f"\nRelatório salvo em {os.path.abspath(out)} (só texto, sem screenshots). "
                      "Se for publicar numa issue, leia antes: ele mostra caminhos do seu PC "
                      "e pode mostrar títulos de janelas do navegador e nomes de itens da tela.")
            except OSError as exc:
                print(f"Não consegui salvar o relatório: {exc}")
        return 0 if not self.failed else 1
