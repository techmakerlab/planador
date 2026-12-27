"""The command line and `planador selftest`, run for real on the virtual screen:
the self-test opens its page in a browser it starts itself, as it will on Windows."""

import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from planador import cli
from planador.selftest import RED_BOX, SelfTest, first_command, vision_image

SRC = str(Path(__file__).parent.parent / "src")


def planador(args, env=None, timeout=240):
    full = {**os.environ, "PYTHONPATH": SRC, **(env or {})}
    return subprocess.run(
        [sys.executable, "-m", "planador", *args], capture_output=True, text=True, timeout=timeout, env=full
    )


def test_demo_and_help():
    r = planador(["demo"])
    assert r.returncode == 0 and "== done:" in r.stdout and "confirmação" in r.stdout
    help_text = planador(["--help"]).stdout
    assert "selftest" in help_text and "chat" in help_text and "voicetest" in help_text


def test_run_needs_a_screen(monkeypatch, capsys):
    monkeypatch.delenv("DISPLAY", raising=False)
    if sys.platform != "linux":
        pytest.skip("checks the Linux message")
    assert cli.main(["run", "abre o bloco de notas"]) == 1
    assert "Não consegui preparar" in capsys.readouterr().out


def test_vision_picture_and_reply_check():
    from planador.planner.scripted import find_color

    x, y, _ = find_color(vision_image(), (220, 30, 30))
    assert RED_BOX[0] < x < RED_BOX[2] and RED_BOX[1] < y < RED_BOX[3]
    assert first_command("Sure:\nclick 240 360\n", "click").args["x"] == 240
    assert first_command("nothing here", "click") is None


# --------------------------------------------------------------- 0.4.2: --api-key
KEY = "sk-ant-secret-value"


@pytest.fixture
def key_env(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    ran = []
    for name in ("cmd_chat", "cmd_run", "cmd_hotkey", "cmd_selftest"):
        monkeypatch.setattr(cli, name, lambda args: ran.append(args) or 0)
    return ran


@pytest.mark.parametrize("argv", [["chat"], ["run", "x"], ["hotkey"]])
def test_api_key_is_off_by_default_and_reaches_the_planner(argv):
    parse = cli.build_parser().parse_args
    for args, wanted in ((parse(argv), False), (parse([*argv, "--api-key"]), True)):
        planner = cli.planner_from(args)
        planner.close()
        assert planner.use_api_key is wanted


@pytest.mark.parametrize("argv", [["--api-key"], ["run", "x", "--api-key"], ["hotkey", "--api-key"], ["selftest", "--api-key"]])
def test_api_key_without_the_variable_stops_before_anything(key_env, monkeypatch, capsys, argv):
    assert cli.main(argv) == 2
    monkeypatch.setenv("ANTHROPIC_API_KEY", "  ")
    assert cli.main(argv) == 2 and key_env == []
    assert "$env:ANTHROPIC_API_KEY" in capsys.readouterr().out
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "token")
    assert cli.main(argv) == 0 and key_env[0].api_key is True


@pytest.mark.parametrize(
    "argv",
    [
        ["--api-key", KEY],
        ["--api-key", f"abre o app {KEY}"],
        ["--api-key", f"'{KEY}'"],
        [f"--api-key={KEY}"],
        ["--api-key=secret-value"],
        ["--api", KEY],
        ["run", KEY, "--api-key"],
        ["selftest", "--api-key", KEY],
    ],
)
def test_a_key_on_the_command_line_is_refused_and_not_repeated(key_env, monkeypatch, capsys, argv):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "set")
    assert cli.main(argv) == 2 and key_env == []
    said = capsys.readouterr()
    assert "não recebe valor" in said.out and "secret-value" not in said.out + said.err


def test_ordinary_tasks_are_not_taken_for_a_key(key_env, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "set")
    assert cli.main(["--api-key", "abre", "task-antiga.txt"]) == 0
    assert cli.main(["run", "explica o prefixo sk-ant"]) == 0
    assert cli.main(["--api-key", "abre sk-antigo.txt"]) == 0
    assert cli.main(["--api-key", "o que é sk-ant?"]) == 0
    assert len(key_env) == 4


@pytest.mark.parametrize(
    "argv",
    [
        [f"--apikey={KEY}"],
        [f"--api_key={KEY}"],
        [f"--api-key:{KEY}"],
        [f"-api-key={KEY}"],
        ["--live", KEY],
        ["—api-key", KEY],
        [f"--api-key {KEY}"],
        ["--key", KEY],
        ["run", f"usa a chave {KEY}"],
    ],
)
def test_a_key_is_refused_even_when_the_flag_is_misspelt_or_missing(key_env, capsys, argv):
    assert cli.main(argv) == 2
    seen = capsys.readouterr()
    assert not key_env and KEY not in seen.out + seen.err and "ANTHROPIC_API_KEY" in seen.out


@pytest.mark.parametrize("argv", [["--a"], ["--api"], ["run", "x", "--api-k"], ["selftest", "--ap"]])
def test_the_flag_that_costs_money_must_be_written_out(key_env, monkeypatch, capsys, argv):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "set")
    assert cli.main(argv) == 2
    assert not key_env and "--api-key" in capsys.readouterr().out


@pytest.mark.parametrize("monitor, where", [("1", "da sua tela principal"), ("2", "do seu monitor 2")])
def test_the_notice_says_who_pays(monitor, where):
    parse = cli.build_parser().parse_args
    plan = cli.share_notice(parse(["chat", "--monitor", monitor]))
    api = cli.share_notice(parse(["chat", "--monitor", monitor, "--api-key"]))
    assert where in plan and "Claude Code está logado" in plan and "API" not in plan
    assert where in api and "cobrado na sua conta da API" in api and "logado" not in api


def test_selftest_says_whether_the_key_is_passed_on(fake_claude, monkeypatch, capsys):
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    parse = cli.build_parser().parse_args
    for argv, wanted, passed in (
        (["doctor"], "não repassa", False),
        (["selftest"], "não repassa", False),
        (["selftest", "--api-key"], "cobradas na sua conta da API", True),
    ):
        test = SelfTest(parse([*argv, "--claude-bin", fake_claude.bin]), light=argv == ["doctor"])
        test.environment()
        said = capsys.readouterr().out
        assert "ANTHROPIC_API_KEY está definida" in said and wanted in said and "--api-key" in said and KEY not in said
        planner = test.claude_find()
        planner.close()
        assert planner.use_api_key is passed


@pytest.fixture
def browser_wrapper(tmp_path, xdisplay, chromium_exe):
    """A browser the self-test can start by itself (Chromium as root needs --no-sandbox)."""
    exe = chromium_exe
    script = tmp_path / "browser.sh"
    script.write_text(
        f'#!/bin/sh\nexec "{exe}" --no-sandbox --force-device-scale-factor=1 '
        '--disable-background-networking --disable-component-update "$@"\n'
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return str(script)


@pytest.mark.e2e
def test_selftest_passes_end_to_end(browser_wrapper, fake_claude, tmp_path, xdisplay):
    fake_claude.mode("smart")
    out = tmp_path / "report.txt"
    r = planador(
        ["selftest", "--browser", browser_wrapper, "--claude-bin", fake_claude.bin, "--out", str(out)],
        env={"DISPLAY": xdisplay, "ANTHROPIC_API_KEY": "sk-visible-in-the-shell"},
    )
    report = out.read_text(encoding="utf-8")
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-2000:]
    assert "[FAIL]" not in report and "[FIM] tudo passou" in report
    for needle in (
        "captura: 2560x1440",
        "ponteiro: maior desvio 0 px",
        "o input do agente não é confundido com o seu",
        "a página de teste abriu e respondeu",
        "loop sem Claude",
        "Claude (texto)",
        "Claude (imagem inline)",
        "tarefa real com o Claude: status=done",
        "campo='Planador OK'",
        "ANTHROPIC_API_KEY está definida",
    ):
        assert needle in report, needle
    assert "sk-visible-in-the-shell" not in report
    assert not any(c["has_api_key"] for c in fake_claude.calls())


@pytest.mark.e2e
def test_selftest_reports_a_cli_that_is_not_signed_in(browser_wrapper, fake_claude, tmp_path, xdisplay):
    fake_claude.mode("auth")
    out = tmp_path / "report.txt"
    r = planador(
        ["selftest", "--no-browser", "--claude-bin", fake_claude.bin, "--out", str(out)], env={"DISPLAY": xdisplay}
    )
    report = out.read_text(encoding="utf-8")
    assert r.returncode == 1
    assert "[FAIL] Claude (texto): o Claude Code não está logado" in report and "/login" in report
    assert "Claude (imagem" not in report  # no point going on


@pytest.mark.e2e
def test_doctor_touches_nothing(fake_claude, xdisplay):
    r = planador(["doctor", "--claude-bin", fake_claude.bin], env={"DISPLAY": xdisplay})
    assert r.returncode == 0, r.stdout + r.stderr
    assert "captura: 2560x1440" in r.stdout and "Fake Claude Code" in r.stdout
    assert fake_claude.calls() == []  # no model call


@pytest.mark.e2e
def test_run_command_dry_run_and_live(stage, fake_claude, xdisplay):
    fake_claude.mode("probe")
    dry = planador(["run", "probe: via CLI", "--claude-bin", fake_claude.bin], env={"DISPLAY": xdisplay})
    assert dry.returncode == 0 and "planejado: click" in dry.stdout and "dry-run" in dry.stdout
    assert stage.state()["name"] == ""
    live = planador(
        ["run", "probe: via CLI", "--live", "--delay", "0", "--claude-bin", fake_claude.bin], env={"DISPLAY": xdisplay}
    )
    assert live.returncode == 0, live.stdout + live.stderr
    assert "== done: probe ok ==" in live.stdout
    assert stage.wait(lambda s: s["ok"] == 1)["name"] == "via CLI"


@pytest.fixture
def default_browser(tmp_path, xdisplay, chromium_exe):
    """What `webbrowser.open` starts on this machine: Chromium with a profile of its own, stopped afterwards."""
    exe = chromium_exe
    profile = tmp_path / "default-browser-profile"
    script = tmp_path / "default-browser.sh"
    script.write_text(
        f'#!/bin/sh\nexec "{exe}" --no-sandbox --force-device-scale-factor=1 --no-first-run '
        f'--disable-background-networking --disable-component-update --user-data-dir="{profile}" '
        '--window-position=0,0 --window-size=1400,1000 "$@" >/dev/null 2>&1\n'
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    yield str(script)
    subprocess.run(["pkill", "-f", str(profile)], capture_output=True)


@pytest.fixture
def dead_browser(tmp_path):
    """A browser that starts and shows nothing, like the Edge window that never loaded the page."""
    script = tmp_path / "dead-browser.sh"
    script.write_text("#!/bin/sh\nexit 0\n")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return str(script)


@pytest.mark.e2e
def test_selftest_falls_back_to_the_default_browser(dead_browser, default_browser, fake_claude, tmp_path, xdisplay):
    fake_claude.mode("smart")
    out = tmp_path / "report.txt"
    r = planador(
        ["selftest", "--browser", dead_browser, "--page-wait", "5", "--claude-bin", fake_claude.bin, "--out", str(out)],
        env={"DISPLAY": xdisplay, "BROWSER": default_browser},
    )
    report = out.read_text(encoding="utf-8")
    assert r.returncode == 0, report[-3000:] + r.stderr[-1500:]
    assert "não abriu por: dead-browser.sh em janela e perfil próprios" in report
    assert "pedidos recebidos: página=0, eventos=0" in report and "processo saiu com código 0" in report
    assert "a página de teste abriu e respondeu (via: navegador padrão)" in report
    assert "loop sem Claude" in report and "tarefa real com o Claude: status=done" in report
    assert "[FAIL]" not in report
    assert "pode fechar a aba" in r.stdout


@pytest.mark.e2e
def test_selftest_says_why_when_no_way_opens_the_page(dead_browser, tmp_path, xdisplay):
    out = tmp_path / "report.txt"
    r = planador(
        ["selftest", "--browser", dead_browser, "--page-wait", "2", "--no-claude", "--out", str(out)],
        env={"DISPLAY": xdisplay, "BROWSER": dead_browser},
    )
    report = out.read_text(encoding="utf-8")
    assert r.returncode == 1
    for way in ("dead-browser.sh em janela e perfil próprios", "navegador padrão", "janela nativa (Tk)"):
        assert f"não abriu por: {way}" in report, way
    assert "[FAIL] a página de teste não abriu de nenhum jeito" in report
    assert "[SKIP] sem página de teste" in report


def test_selftest_page_option_is_checked():
    assert planador(["selftest", "--page", "nonsense"]).returncode == 2


@pytest.mark.e2e
def test_typetest_types_every_variant_exactly(stage, xdisplay):
    from planador.typetest import expected

    nx, ny = stage.screen_rect("#notes")[:2]
    stage.backend.input.move(nx + 40, ny + 20)
    stage.backend.input.button("left", True)
    stage.backend.input.button("left", False)
    stage.wait(lambda s: s["focus"] == "notes")
    r = planador(["typetest", "--countdown", "0", "--reps", "2"], env={"DISPLAY": xdisplay})
    assert r.returncode == 0, r.stdout + r.stderr
    assert "A = 4 ms" in r.stdout and "Linha esperada" in r.stdout
    want = expected(["A", "B", "C"], 2)
    state = stage.wait(lambda s: s["notes"] == want, 5)
    assert state["notes"] == want
    only = planador(["typetest", "--countdown", "0", "--reps", "1", "--only", "b"], env={"DISPLAY": xdisplay})
    assert only.returncode == 0
    assert stage.wait(lambda s: s["notes"] == want + expected(["B"], 1), 5)["notes"] == want + expected(["B"], 1)


def test_hotkey_in_use_is_a_clean_message(monkeypatch, capsys):
    """What `planador hotkey` says when Windows refuses the shortcut (seen for real with ctrl+alt+space)."""
    from planador.backends import windows as w
    from planador.backends.fake import fake_backend

    class DummyPlanner:
        def close(self):
            pass

    def refuse(mods, key):
        assert (mods, key) == (("ctrl", "alt"), "p")  # the default
        raise w.HotkeyError("esse atalho já está em uso por outro programa")

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(w, "wait_hotkey", refuse)
    monkeypatch.setattr(w, "foreground_window", lambda: 1)
    monkeypatch.setattr(w, "set_foreground", lambda hwnd: True)
    monkeypatch.setattr(cli, "make_backend", lambda **kw: (fake_backend(), "windows"))
    monkeypatch.setattr(cli, "planner_from", lambda args: DummyPlanner())
    assert cli.main(["hotkey"]) == 1
    out = capsys.readouterr().out
    assert "Não consegui usar o atalho ctrl+alt+p" in out and "--key" in out and "Traceback" not in out


@pytest.mark.e2e
def test_planador_alone_is_an_interactive_session(stage, fake_claude, xdisplay):
    """`planador` with no command: banner with the commands, tasks typed at the prompt, /sair."""
    fake_claude.mode("probe")
    full = {**os.environ, "PYTHONPATH": SRC, "DISPLAY": xdisplay}
    typed = "/status\nprobe: via sessão\n/dry\nprobe: de novo\n/sair\n"
    r = subprocess.run(
        [sys.executable, "-m", "planador", "--live", "--delay", "0", "--claude-bin", fake_claude.bin],
        input=typed,
        capture_output=True,
        text=True,
        timeout=120,
        env=full,
    )
    out = r.stdout
    assert r.returncode == 0, out + r.stderr
    assert "Planador 0.4" in out and "Comandos:" in out and "/confirm risky|always|never" in out
    assert "Modo: LIVE" in out
    assert "voz" in out and "indisponível: só no Windows" in out
    assert "LIVE | modelo: padrão do Claude Code" in out  # /status
    assert "== done: probe ok ==" in out
    state = stage.wait(lambda s: s["ok"] == 1)
    assert state["name"] == "via sessão" and state["ok"] == 1
    assert "DRY-RUN" in out and "planejado: click" in out  # the second task only planned


def test_a_task_on_the_command_line_starts_the_session_with_it(monkeypatch, capsys):
    from planador.backends.fake import fake_backend
    from planador.planner.scripted import ScriptedPlanner

    planner = ScriptedPlanner(['click 5 5\n'])
    planner.model = None
    planner.close = lambda: None
    monkeypatch.setattr(cli, "make_backend", lambda **kw: (fake_backend(), "linux"))
    monkeypatch.setattr(cli, "planner_from", lambda args: planner)
    monkeypatch.setattr("builtins.input", lambda *a: (_ for _ in ()).throw(EOFError()))
    assert cli.main(["abre", "o", "bloco", "de", "notas"]) == 0
    out = capsys.readouterr().out
    assert "Planador 0.4" in out and "planejado: click 5 5" in out
    assert "abre o bloco de notas" in planner.calls[0][1]


@pytest.mark.e2e
def test_typetest_over_a_selection_replaces_the_old_text(stage, xdisplay):
    from planador.typetest import expected

    nx, ny = stage.screen_rect("#notes")[:2]
    stage.backend.input.move(nx + 40, ny + 20)
    stage.backend.input.button("left", True)
    stage.backend.input.button("left", False)
    stage.wait(lambda s: s["focus"] == "notes")
    r = planador(["typetest", "--countdown", "0", "--reps", "2", "--over-selection"], env={"DISPLAY": xdisplay})
    assert r.returncode == 0, r.stdout + r.stderr
    assert "por cima da seleção" in r.stdout
    want = expected(["A", "B", "C"], 2)
    state = stage.wait(lambda s: s["notes"] == want, 5)
    assert state["notes"] == want  # none of the filler text is left: every line was typed over a selection
