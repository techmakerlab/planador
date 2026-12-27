"""The Claude Code planner against a fake CLI that speaks the real protocol."""

import subprocess
import sys
import threading
import time

import pytest

from planador.planner import PlannerError, claude_code
from planador.planner.claude_code import ClaudeCodePlanner, find_claude
from planador.prompt import SYSTEM_STUB

JPEG = bytes.fromhex("ffd8ffe000104a46494600010100000100010000ffd9")  # tiny placeholder; the fake only decodes in probe mode


def tiny_jpeg():
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (64, 36), "white").save(buf, "JPEG")
    return buf.getvalue()


def planner(fake, **kw):
    return ClaudeCodePlanner(claude_bin=fake.bin, **kw)


def text_of(p, system="SYSTEM", context="CONTEXT", images=None):
    return "".join(p.plan(system, context, [tiny_jpeg()] if images is None else images))


def test_reply_is_streamed_and_not_duplicated(fake_claude):
    fake_claude.mode("script", ['click 10 20\ndone "ok"\n'])
    p = planner(fake_claude)
    assert text_of(p).strip() == 'click 10 20\ndone "ok"'
    assert p.last["tools"] == [] and p.last["mcp_servers"] == 0 and "duration_s" in p.last


def test_call_is_locked_down(fake_claude, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-should-not-reach-the-cli")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "token-should-not-reach-the-cli")
    fake_claude.mode("script", ['done "ok"\n'])
    p = planner(fake_claude, model="sonnet", effort="low")
    text_of(p, system="THE SYSTEM", context="THE CONTEXT")
    call = fake_claude.calls()[0]
    argv = call["argv"]
    assert argv[argv.index("--tools") + 1] == ""
    for flag in ("-p", "--verbose", "--strict-mcp-config", "--no-session-persistence", "--safe-mode",
                 "--include-partial-messages", "--disable-slash-commands"):
        assert flag in argv
    assert argv[argv.index("--input-format") + 1] == "stream-json"
    assert argv[argv.index("--output-format") + 1] == "stream-json"
    assert argv[argv.index("--system-prompt") + 1] == SYSTEM_STUB
    assert argv[argv.index("--model") + 1] == "sonnet" and argv[argv.index("--effort") + 1] == "low"
    assert call["has_api_key"] is False and call["has_auth_token"] is False
    assert "planador-" in call["cwd"]
    assert call["images"] == 1 and call["image_size"] == [64, 36]
    assert "THE SYSTEM" in call["text"] and "THE CONTEXT" in call["text"]


def test_the_api_key_reaches_the_cli_only_when_asked(fake_claude, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-chosen-by-the-user")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "token-chosen-by-the-user")
    fake_claude.mode("script", ['done "ok"\n'])
    p = planner(fake_claude, use_api_key=True)
    text_of(p)
    call = fake_claude.calls()[0]
    assert call["has_api_key"] is True and call["has_auth_token"] is True
    env = p.env()
    assert env["ANTHROPIC_API_KEY"] == "sk-chosen-by-the-user" and env["ANTHROPIC_AUTH_TOKEN"] == "token-chosen-by-the-user"
    assert "chosen-by-the-user" not in repr(p.last) + repr(call["argv"]) + call["text"]


def test_optional_flags_only_when_the_cli_has_them(fake_claude, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_HELP", "minimal")
    fake_claude.mode("script", ['done "ok"\n'])
    p = planner(fake_claude, effort="low")
    assert text_of(p).strip() == 'done "ok"'
    argv = fake_claude.calls()[0]["argv"]
    for flag in ("--strict-mcp-config", "--safe-mode", "--include-partial-messages", "--effort"):
        assert flag not in argv
    assert "--tools" in argv


@pytest.mark.parametrize(
    "effort, careful, flag, used",
    [
        (None, False, "low", "low"),
        (None, True, None, "default"),
        ("high", False, "high", "high"),
        ("high", True, "high", "high"),
    ],
)
def test_effort_is_low_unless_careful_or_chosen(fake_claude, effort, careful, flag, used):
    fake_claude.mode("script", ['done "ok"\n'])
    p = planner(fake_claude, effort=effort)
    assert p.careful is False
    p.careful = careful
    text_of(p)
    argv = fake_claude.calls()[0]["argv"]
    assert (argv[argv.index("--effort") + 1] if "--effort" in argv else None) == flag
    assert p.last["effort"] == used


@pytest.mark.parametrize("effort, careful, variable", [(None, False, None), ("high", True, None), (None, True, "max")])
def test_the_effort_variable_does_not_beat_the_effort_we_pass(fake_claude, monkeypatch, effort, careful, variable):
    monkeypatch.setenv("CLAUDE_CODE_EFFORT_LEVEL", "max")
    fake_claude.mode("script", ['done "ok"\n'])
    p = planner(fake_claude, effort=effort)
    p.careful = careful
    text_of(p)
    assert fake_claude.calls()[0]["effort_variable"] == variable  # without a flag it is the user's own default


@pytest.mark.parametrize("effort", [None, "high"])
def test_effort_is_not_passed_to_a_cli_without_it(fake_claude, monkeypatch, effort):
    monkeypatch.setenv("FAKE_CLAUDE_HELP", "minimal")
    fake_claude.mode("script", ['done "ok"\n'])
    p = planner(fake_claude, effort=effort)
    text_of(p)
    assert "--effort" not in fake_claude.calls()[0]["argv"] and p.last["effort"] == "default"


@pytest.mark.parametrize("image_mode, value", [("inline", "1"), ("file", None)])
def test_the_prompt_cache_is_off_only_where_nothing_reads_it(fake_claude, monkeypatch, image_mode, value):
    monkeypatch.delenv("DISABLE_PROMPT_CACHING", raising=False)
    fake_claude.mode("script", ['done "ok"\n'])
    text_of(planner(fake_claude, image_mode=image_mode))
    assert fake_claude.calls()[0]["caching_disabled"] == value


def test_without_partial_messages_the_whole_message_is_used(fake_claude):
    fake_claude.mode("nopartial")
    fake_claude.mode("nopartial", ['click 1 2\n'])
    assert text_of(planner(fake_claude)).strip() == "click 1 2"


def test_non_json_output_is_skipped(fake_claude):
    fake_claude.mode("garbage", ['click 1 2\n'])
    assert text_of(planner(fake_claude)).strip() == "click 1 2"


def test_not_signed_in_is_an_error_and_its_text_is_never_a_command(fake_claude):
    fake_claude.mode("auth")
    p = planner(fake_claude)
    got = []
    with pytest.raises(PlannerError) as err:
        for delta in p.plan("s", "c", [tiny_jpeg()]):
            got.append(delta)
    assert got == []
    assert "logado" in str(err.value) and "/login" in str(err.value)


@pytest.mark.parametrize("mode", ["auth", "badkey"])
def test_a_refused_api_key_points_at_the_variable_not_at_login(fake_claude, mode):
    fake_claude.mode(mode)
    with pytest.raises(PlannerError) as err:
        text_of(planner(fake_claude, use_api_key=True))
    said = str(err.value)
    assert "ANTHROPIC_API_KEY" in said and "sem --api-key" in said and claude_code.SIGN_IN_HINT not in said


def test_tools_on_fails_closed(fake_claude):
    fake_claude.mode("tools", ['click 1 2\n'])
    with pytest.raises(PlannerError, match="ferramentas ligadas"):
        text_of(planner(fake_claude))


def test_mcp_servers_on_fails_closed(fake_claude):
    fake_claude.mode("mcp", ['click 1 2\n'])
    with pytest.raises(PlannerError, match="MCP"):
        text_of(planner(fake_claude))


def test_crash_reports_the_cli_error(fake_claude):
    fake_claude.mode("crash")
    with pytest.raises(PlannerError, match="something broke"):
        text_of(planner(fake_claude))


def test_timeout(fake_claude):
    fake_claude.mode("hang")
    p = planner(fake_claude, timeout_s=1.0)
    t0 = time.monotonic()
    with pytest.raises(PlannerError, match="não respondeu"):
        text_of(p)
    assert time.monotonic() - t0 < 8
    assert_killed(fake_claude)


def assert_killed(fake):
    """The whole process tree is gone (on Windows the .cmd has Python as a child)."""
    time.sleep(0.5)
    before = fake.heartbeats()
    time.sleep(0.5)
    assert fake.heartbeats() == before


def test_cancel_from_another_thread(fake_claude):
    fake_claude.mode("hang")
    p = planner(fake_claude, timeout_s=60)
    threading.Timer(1.5, p.cancel).start()
    t0 = time.monotonic()
    assert text_of(p) == ""
    assert time.monotonic() - t0 < 8
    assert fake_claude.heartbeats() > 0  # it was running
    assert_killed(fake_claude)


def test_file_mode_reads_only_the_screenshot(fake_claude):
    fake_claude.mode("script", ['click 3 4\n'])
    p = planner(fake_claude, image_mode="file")
    out = text_of(p)
    assert "click 3 4" in out
    call = fake_claude.calls()[0]
    assert call["tools"] == ["Read"] and call["images"] == 0 and call["image_size"] == [64, 36]
    assert "screen.jpg" in call["text"]
    assert p.last["tools"] == ["Read"]


def test_file_mode_refuses_another_file(fake_claude):
    fake_claude.mode("badread", ['click 3 4\n'])
    with pytest.raises(PlannerError, match="outro arquivo"):
        text_of(planner(fake_claude, image_mode="file"))


def test_missing_cli_says_how_to_install(monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))  # what Path.home() reads on Windows
    monkeypatch.setenv("APPDATA", str(tmp_path))  # find_claude looks in its npm folder
    monkeypatch.delenv("PLANADOR_CLAUDE_BIN", raising=False)
    assert find_claude() is None
    p = ClaudeCodePlanner()
    with pytest.raises(PlannerError, match="Não achei o Claude Code"):
        text_of(p)


def test_version(fake_claude):
    assert "Fake Claude Code" in planner(fake_claude).version()


def test_a_child_that_outlives_the_cli_does_not_hold_the_turn():
    # it inherits the pipe, so reading (and closing) it lasts as long as the child does
    child = "import time; time.sleep(4)"
    code = f"import subprocess, sys; subprocess.Popen([sys.executable, '-c', {child!r}])"
    proc = subprocess.Popen(
        [sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE
    )
    threading.Thread(target=proc.stdout.read, daemon=True).start()
    proc.wait(timeout=10)
    t0 = time.monotonic()
    ClaudeCodePlanner(claude_bin=sys.executable)._finish(proc)
    assert time.monotonic() - t0 < 1.5


@pytest.mark.parametrize("how", ["timeout", "cancel"])
def test_a_child_that_never_reads_its_input_does_not_hold_the_turn(monkeypatch, how):
    # the message is far larger than the pipe: the thread writing it stays stuck inside write()
    p = ClaudeCodePlanner(claude_bin=sys.executable, timeout_s=1.0 if how == "timeout" else 60.0)
    monkeypatch.setattr(p, "argv", lambda: [sys.executable, "-c", "import time; time.sleep(60)"])
    ended = []

    def call():
        try:
            ended.append(text_of(p, context="x" * 8_000_000, images=[]))
        except PlannerError as exc:
            ended.append(str(exc))

    caller = threading.Thread(target=call, daemon=True)
    caller.start()
    end = time.monotonic() + 10
    while p._proc is None and time.monotonic() < end:
        time.sleep(0.01)
    proc = p._proc
    assert proc is not None and proc.poll() is None
    try:
        if how == "cancel":
            p.cancel()
        caller.join(timeout=12)
        assert not caller.is_alive(), "plan() is stuck"
        assert ended == ["" if how == "cancel" else "o Claude Code não respondeu em 1 s"]
        assert proc.poll() is not None and p._proc is None
        end = time.monotonic() + 3
        while not proc.stdin.closed and time.monotonic() < end:
            time.sleep(0.02)
        assert proc.stdin.closed
    finally:
        proc.kill()


def test_a_cancel_before_the_child_exists_does_not_hold_the_turn(monkeypatch):
    p = ClaudeCodePlanner(claude_bin=sys.executable, timeout_s=60.0)

    def argv():
        p.cancel()  # plan() has begun, and there is no process to kill yet
        return [sys.executable, "-c", "import time; time.sleep(30)"]

    monkeypatch.setattr(p, "argv", argv)
    ended = []
    caller = threading.Thread(target=lambda: ended.append(text_of(p, context="x" * 8_000_000, images=[])), daemon=True)
    caller.start()
    caller.join(timeout=12)
    assert ended == [""] and p._proc is None


@pytest.mark.skipif(sys.platform != "win32", reason="taskkill is Windows only")
def test_a_failed_taskkill_still_ends_the_process_we_started(monkeypatch):
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    monkeypatch.setattr(claude_code.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1))
    try:
        claude_code._kill_tree(proc)
        assert proc.wait(timeout=5) is not None
    finally:
        proc.kill()


def test_the_child_is_killed_even_when_no_thread_can_start(monkeypatch):
    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )

    def refuse(self):
        raise RuntimeError("can't create new thread at interpreter shutdown")

    # taskkill's output is read on threads too: here only _close_streams may fail
    monkeypatch.setattr(claude_code, "_kill_tree", lambda child: child.kill())
    monkeypatch.setattr(threading.Thread, "start", refuse)
    try:
        ClaudeCodePlanner(claude_bin=sys.executable)._finish(proc)
        assert proc.poll() is not None
    finally:
        proc.kill()


def test_the_child_sees_the_end_of_its_input_at_once():
    code = "import sys; print('ready', flush=True); sys.stdin.read(); sys.exit(7)"
    proc = subprocess.Popen(
        [sys.executable, "-c", code], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE
    )
    assert proc.stdout.readline().strip() == b"ready"
    t0 = time.monotonic()
    ClaudeCodePlanner(claude_bin=sys.executable)._finish(proc)
    assert time.monotonic() - t0 < 1.5
    assert proc.returncode == 7  # it left by itself; it was not killed
