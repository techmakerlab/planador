"""Plans through the Claude Code CLI the user installed and signed in with.

Planador never reads, copies or forwards the user's Claude credentials: it
only runs `claude`, which signs in by itself. The idea and the lock-down
follow Freefall's ChatGPT-plan provider (see NOTICE).

Each `plan()` call is one fresh `claude -p` process with one message:

- no tools (`--tools ""`), no MCP servers (`--strict-mcp-config`), no saved
  session, customisations off where this Claude Code version can turn them
  off, and an empty folder as working folder;
- the reply must come from a process whose first event reports no tools and
  no MCP servers, or the turn fails closed before any line is used;
- ANTHROPIC_API_KEY and ANTHROPIC_AUTH_TOKEN are removed from the child's
  environment, so the call is billed to the plan the CLI is signed in with,
  not to an API key that happens to be set. Only with `use_api_key`
  (--api-key, off by default) do they stay, and the call is billed to the API.

Image input: "inline" sends the screenshot as an image block of the message
(stream-json input). "file" writes it to the working folder and lets Claude
Code read it with its Read tool, the only tool allowed in that mode; it costs
one more model round trip and is the fallback when inline is not accepted.
"""

from __future__ import annotations

import base64
import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Iterator, Sequence

from ..prompt import SYSTEM_STUB
from . import PlannerError

IMAGE_MODES = ("inline", "file")
OPTIONAL_FLAGS = (
    "--include-partial-messages",
    "--strict-mcp-config",
    "--no-session-persistence",
    "--disable-slash-commands",
    "--safe-mode",
)
# Variables that make Claude Code bill an API key instead of the plan, without
# asking. Dropped unless the user opts in with --api-key.
ENV_DROP = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")
EFFORT_VAR = "CLAUDE_CODE_EFFORT_LEVEL"  # Claude Code puts it above --effort
SIGN_IN_HINT = "Abra um terminal, rode `claude` e faça login com a sua conta (/login)."
API_KEY_HINT = (
    "Confira a chave na variável ANTHROPIC_API_KEY deste terminal, "
    "ou rode sem --api-key para usar o login do Claude Code."
)
INSTALL_HINT = (
    "Não achei o Claude Code. Instale (https://code.claude.com/docs) e faça login, "
    "ou passe o caminho com --claude-bin / PLANADOR_CLAUDE_BIN."
)
SCREEN_FILE = "screen.jpg"


def find_claude(explicit: str | None = None) -> str | None:
    """Path of the user's Claude Code CLI, or None. Looks only; never installs."""
    explicit = explicit or os.environ.get("PLANADOR_CLAUDE_BIN")
    if explicit:
        p = os.path.expanduser(explicit)
        return p if os.path.isfile(p) else shutil.which(explicit)
    found = shutil.which("claude")
    if found:
        return found
    home = Path.home()
    names = ("claude.exe", "claude.cmd", "claude") if sys.platform == "win32" else ("claude",)
    folders = [home / ".local" / "bin", home / ".claude" / "local", home / ".npm-global" / "bin"]
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        if appdata:
            folders.append(Path(appdata) / "npm")
    else:
        folders += [Path("/usr/local/bin"), Path("/opt/homebrew/bin")]
    for folder in folders:
        for name in names:
            cand = folder / name
            if cand.is_file():
                return str(cand)
    return None


def _creation_flags() -> int:
    # no console window flashing up on every turn
    return 0x08000000 if sys.platform == "win32" else 0  # CREATE_NO_WINDOW


def _kill_tree(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    try:
        if sys.platform == "win32":
            # a .cmd wrapper starts node as a child: stop the whole tree
            done = subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                capture_output=True,
                timeout=10,
                creationflags=_creation_flags(),
            )
            if done.returncode and proc.poll() is None:
                proc.kill()  # at least the process we started
        else:
            proc.kill()
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def _close_streams(*streams) -> None:
    """Close them on a thread: closing waits for whoever is reading or writing the pipe."""

    def close() -> None:
        for stream in streams:
            try:
                if stream:
                    stream.close()
            except OSError:
                pass

    try:
        threading.Thread(target=close, daemon=True).start()
    except RuntimeError:
        pass  # Python is exiting and starts no more threads; the caller must still go on


class ClaudeCodePlanner:
    name = "claude-code"

    def __init__(
        self,
        *,
        claude_bin: str | None = None,
        model: str | None = None,
        effort: str | None = None,
        image_mode: str = "inline",
        timeout_s: float = 180.0,
        extra_args: Sequence[str] = (),
        use_api_key: bool = False,
    ):
        if image_mode not in IMAGE_MODES:
            raise ValueError(f"image_mode must be one of {IMAGE_MODES}")
        self.claude_bin = find_claude(claude_bin)
        self.model = model
        self.effort = effort  # None: low, or Claude Code's own default when `careful`
        self.careful = False  # the caller sets it for the turns that need more thought
        self.image_mode = image_mode
        self.timeout_s = timeout_s
        self.extra_args = list(extra_args)
        self.use_api_key = use_api_key
        self._help: str | None = None
        self._proc: subprocess.Popen | None = None
        self._cancel = threading.Event()
        self._lock = threading.Lock()
        self._workdir = tempfile.mkdtemp(prefix="planador-")
        self.last: dict = {}  # facts about the last call: duration, usage, tools, model

    # ------------------------------------------------------------------ set-up
    def _bin(self) -> str:
        if not self.claude_bin:
            raise PlannerError(INSTALL_HINT)
        return self.claude_bin

    def env(self) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if self.use_api_key or k not in ENV_DROP}
        if self.image_mode == "inline":
            # one request per process: the cache it would write is never read, and
            # writing costs more. In file mode a second request may read it.
            env["DISABLE_PROMPT_CACHING"] = "1"
        return env

    def version(self) -> str:
        try:
            r = subprocess.run(
                [self._bin(), "--version"],
                capture_output=True,
                text=True,
                timeout=30,
                stdin=subprocess.DEVNULL,
                cwd=self._workdir,
                env=self.env(),
                creationflags=_creation_flags(),
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise PlannerError(f"não consegui rodar o Claude Code ({exc})") from exc
        return (r.stdout or r.stderr or "").strip().splitlines()[0] if (r.stdout or r.stderr) else ""

    def help_text(self) -> str:
        if self._help is None:
            try:
                r = subprocess.run(
                    [self._bin(), "--help"],
                    capture_output=True,
                    text=True,
                    timeout=30,
                    stdin=subprocess.DEVNULL,
                    cwd=self._workdir,
                    env=self.env(),
                    creationflags=_creation_flags(),
                )
                self._help = (r.stdout or "") + (r.stderr or "")
            except (OSError, subprocess.SubprocessError):
                self._help = ""
        return self._help

    def argv(self) -> list[str]:
        """The locked-down command line. Optional flags are used only when this
        Claude Code version lists them in --help."""
        help_text = self.help_text()
        tools = "Read" if self.image_mode == "file" else ""
        argv = [
            self._bin(),
            "-p",
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
            "--verbose",
            "--system-prompt",
            SYSTEM_STUB,
            "--tools",
            tools,
        ]
        for flag in OPTIONAL_FLAGS:
            if flag in help_text:
                argv.append(flag)
        if self.image_mode == "file":
            argv += ["--allowedTools", "Read"]
        if self.model:
            argv += ["--model", self.model]
        effort = self.effort or (None if self.careful else "low")
        if effort and "--effort" in help_text:
            argv += ["--effort", effort]
        return argv + self.extra_args

    def message(self, system: str, context: str, images: Sequence[bytes]) -> dict:
        """The one user message of a turn (stream-json input)."""
        text = system.rstrip() + "\n\n-----\n\n" + context
        content: list[dict] = []
        if self.image_mode == "inline":
            for jpeg in images:
                content.append(
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": "image/jpeg",
                            "data": base64.b64encode(jpeg).decode("ascii"),
                        },
                    }
                )
        elif images:
            Path(self._workdir, SCREEN_FILE).write_bytes(images[-1])
            text += (
                f"\n\nThe screenshot is the file {SCREEN_FILE} in the current folder. "
                "Read it with the Read tool first (it is the only tool you have), "
                "then reply with command lines only."
            )
        content.append({"type": "text", "text": text})
        return {"type": "user", "message": {"role": "user", "content": content}, "parent_tool_use_id": None}

    # --------------------------------------------------------------------- run
    def cancel(self) -> None:
        self._cancel.set()
        with self._lock:
            proc = self._proc
        if proc is not None:
            _kill_tree(proc)

    def plan(self, system: str, context: str, images: Sequence[bytes]) -> Iterator[str]:
        self._cancel.clear()
        argv = self.argv()
        allowed_tools = {"Read"} if self.image_mode == "file" else set()
        line_in = (json.dumps(self.message(system, context, images), separators=(",", ":")) + "\n").encode("utf-8")
        t0 = time.monotonic()
        env = self.env()
        effort = "default"
        if "--effort" in argv:
            effort = argv[argv.index("--effort") + 1]
            env.pop(EFFORT_VAR, None)
        self.last = {"argv": argv[1:], "image_mode": self.image_mode, "effort": effort}
        try:
            proc = subprocess.Popen(
                argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=self._workdir,
                env=env,
                creationflags=_creation_flags(),
            )
        except OSError as exc:
            raise PlannerError(f"não consegui iniciar o Claude Code ({exc.strerror or exc})") from exc
        with self._lock:
            self._proc = proc
        out: queue.Queue = queue.Queue()
        err_tail: list[str] = []

        def read_out() -> None:
            assert proc.stdout is not None
            for raw in proc.stdout:
                out.put(raw)
            out.put(None)

        def read_err() -> None:
            assert proc.stderr is not None
            for raw in proc.stderr:
                err_tail.append(raw.decode("utf-8", "replace").rstrip())
                del err_tail[:-8]

        def write_in() -> None:
            try:
                assert proc.stdin is not None
                proc.stdin.write(line_in)
                proc.stdin.flush()
            except (OSError, ValueError):
                pass

        for fn in (read_out, read_err, write_in):
            threading.Thread(target=fn, daemon=True).start()

        streamed: set[str] = set()  # ids of messages whose text already came as deltas
        current_id: str | None = None
        synthetic = ""
        saw_init = False
        finished = False
        paused = 0.0  # time the caller spent on the deltas: not time Claude Code took to answer
        try:
            while True:
                if self._cancel.is_set():
                    return
                if time.monotonic() - t0 - paused > self.timeout_s:
                    raise PlannerError(f"o Claude Code não respondeu em {self.timeout_s:.0f} s")
                try:
                    raw = out.get(timeout=0.05)
                except queue.Empty:
                    continue
                if raw is None:
                    break
                try:
                    ev = json.loads(raw.decode("utf-8", "replace"))
                except ValueError:
                    continue
                if not isinstance(ev, dict):
                    continue
                kind = ev.get("type")
                if kind == "system" and ev.get("subtype") == "init":
                    saw_init = True
                    tools = ev.get("tools") or []
                    servers = ev.get("mcp_servers") or []
                    self.last.update(tools=tools, mcp_servers=len(servers), model=ev.get("model"))
                    extra = [t for t in tools if t not in allowed_tools]
                    if extra:
                        raise PlannerError(
                            "o Claude Code iniciou com ferramentas ligadas (" + ", ".join(map(str, extra[:6])) + "); "
                            "não vou usar essa resposta"
                        )
                    if servers:
                        raise PlannerError("o Claude Code iniciou com servidores MCP ligados; não vou usar essa resposta")
                elif kind == "stream_event":
                    inner = ev.get("event") or {}
                    itype = inner.get("type")
                    if itype == "message_start":
                        current_id = (inner.get("message") or {}).get("id")
                    elif itype == "content_block_delta":
                        delta = inner.get("delta") or {}
                        if delta.get("type") == "text_delta" and isinstance(delta.get("text"), str):
                            if not saw_init:
                                raise PlannerError("resposta do Claude Code fora de ordem (texto antes do início)")
                            if current_id:
                                streamed.add(current_id)
                            if "first_token_s" not in self.last:
                                self.last["first_token_s"] = round(time.monotonic() - t0, 2)
                            since = time.monotonic()
                            yield delta["text"]
                            paused += time.monotonic() - since
                    elif itype == "message_stop":
                        since = time.monotonic()
                        yield "\n"
                        paused += time.monotonic() - since
                elif kind == "assistant":
                    msg = ev.get("message") or {}
                    blocks = msg.get("content") or []
                    text = "".join(b.get("text", "") for b in blocks if isinstance(b, dict) and b.get("type") == "text")
                    for b in blocks:
                        if isinstance(b, dict) and b.get("type") == "tool_use":
                            self._check_tool_use(b, allowed_tools)
                    if msg.get("model") == "<synthetic>":
                        synthetic = text  # the CLI's own error text, never commands
                    elif msg.get("id") in streamed:
                        pass
                    elif text:
                        if not saw_init:
                            raise PlannerError("resposta do Claude Code fora de ordem (texto antes do início)")
                        if "first_token_s" not in self.last:
                            self.last["first_token_s"] = round(time.monotonic() - t0, 2)
                        since = time.monotonic()
                        yield text + "\n"
                        paused += time.monotonic() - since
                elif kind == "result":
                    finished = True
                    self.last.update(
                        duration_s=round(time.monotonic() - t0, 2),
                        usage=ev.get("usage"),
                        cost_usd=ev.get("total_cost_usd"),
                        turns=ev.get("num_turns"),
                    )
                    subtype = str(ev.get("subtype") or "")
                    if ev.get("is_error") or subtype.startswith("error"):
                        raise PlannerError(_error_text(str(ev.get("result") or synthetic or subtype or "erro"), self.use_api_key))
                    break
            if not finished and not self._cancel.is_set():
                code = proc.poll()
                tail = " | ".join(err_tail[-3:])[-400:]
                raise PlannerError(
                    "o Claude Code terminou sem resultado"
                    + (f" (código {code})" if code is not None else "")
                    + (f": {tail}" if tail else "")
                    + (f": {_error_text(synthetic, self.use_api_key)}" if synthetic and not tail else "")
                )
        finally:
            self._finish(proc)

    def _check_tool_use(self, block: dict, allowed_tools: set[str]) -> None:
        """Fail closed on any tool call but the one Read of our own screenshot."""
        name = block.get("name")
        if name not in allowed_tools:
            raise PlannerError(f"o Claude Code tentou usar a ferramenta {name!r}; parei o turno")
        path = str((block.get("input") or {}).get("file_path") or "")
        try:
            target = Path(path) if os.path.isabs(path) else Path(self._workdir, path)
            ours = target.resolve() == Path(self._workdir, SCREEN_FILE).resolve()
        except OSError:
            ours = False
        if not ours:
            raise PlannerError("o Claude Code tentou ler outro arquivo que não o screenshot; parei o turno")

    def _finish(self, proc: subprocess.Popen) -> None:
        # the end of its input tells the child to leave. A child that stopped reading
        # keeps this close waiting until it is killed below
        _close_streams(proc.stdin)
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            _kill_tree(proc)
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                pass
        # a child that outlived the CLI keeps these open for as long as it runs
        _close_streams(proc.stdout, proc.stderr)
        with self._lock:
            if self._proc is proc:
                self._proc = None

    def close(self) -> None:
        self.cancel()
        shutil.rmtree(self._workdir, ignore_errors=True)


def _error_text(text: str, use_api_key: bool = False) -> str:
    """The CLI's error, with what to do when it is about signing in."""
    low = text.lower()
    short = " ".join(text.split())[:300]
    signing_in = "authentication" in low or "not signed in" in low or "isn't signed in" in low or "/login" in low or "not logged in" in low
    if use_api_key and (signing_in or "invalid api key" in low):
        return f"a API key não foi aceita. {API_KEY_HINT} ({short})"
    if signing_in:
        return f"o Claude Code não está logado. {SIGN_IN_HINT} ({short})"
    return short
