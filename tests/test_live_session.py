"""Talking with the agent while it works: the session and push-to-talk. Inputs
arrive from other threads while the main thread is inside the task."""

import sys
import threading
import time

import pytest

from planador import cli
from planador import voice as v
from planador.backends import windows as w
from planador.backends.fake import fake_backend
from planador.loop import Settings
from planador.planner.scripted import ScriptedPlanner
from planador.session import NOTHING_TO_STOP, Session, start_threads
from test_conversation import Planner
from test_session_voice import FakeRecorder, FakeTranscriber, tone

FAST = dict(settle_min_s=0.0, settle_max_s=0.0)
KEY = w.HOLD_KEYS["rctrl"]


def from_thread(fn, *args):
    t = threading.Thread(target=fn, args=args)
    t.start()
    t.join(5)
    assert not t.is_alive(), "the input thread was blocked"


def session(*turns, mode="drive", **kw):
    out, slept = [], []
    planner = Planner(*turns)
    planner.model = None
    kw.setdefault("delay_s", 0)
    kw.setdefault("voice_cancel_s", 0)
    kw.setdefault("sleep", slept.append)
    backend = fake_backend()
    s = Session(backend, "windows", planner, Settings(mode=mode, **FAST), out=out.append,
                sink=lambda k, t: out.append(f"[{k}] {t}"), **kw)  # fmt: skip
    s.slept = slept
    return s, planner, backend, out


def posting(s, *posts, then='click 1 1\n', wait=True):
    """A turn during which the user posts; with `wait`, until the call is cancelled."""

    def turn(p):
        for kind, text in posts:
            from_thread(s.post, kind, text)
        if wait:
            p.wait_cancel()
        yield then

    return turn


def joined(out):
    return "\n".join(out)


def drain(s):
    items = []
    while not s.q.empty():
        items.append(s.q.get_nowait())
    return items


@pytest.mark.parametrize("kind, shown", [("line", "Você: abre no Edge"), ("voice", 'Você disse: "abre no Edge"')])
def test_what_is_said_during_a_task_reaches_it_at_once(kind, shown):
    s, planner, _, out = session(None, 'done "ok"\n')
    planner.turns[0] = posting(s, (kind, "abre no Edge"))
    s.handle("line", "abre o site")
    assert "NEW] abre no Edge" in planner.contexts[1]
    assert shown in out and out.index(shown) < out.index("[turn] turno 2")
    assert s.tasks_run == 1 and s.q.empty()
    assert 'While you worked the user also said: "abre no Edge".' in s.memory[0]


@pytest.mark.parametrize("kind, text", [("line", "para"), ("voice", "Pare tudo!"), ("line", "/parar"), ("box", "cancela")])
def test_stop_during_a_task_stops_it_without_asking_the_model(kind, text):
    s, planner, backend, _ = session(None, 'done "never"\n')
    planner.turns[0] = posting(s, (kind, text))
    s.handle("line", "x")
    assert s.last.status == "stopped" and s.last.summary == "você pediu para parar"
    assert len(planner.contexts) == 1 and backend.input.events == [] and s.q.empty()


def test_a_sentence_with_the_word_is_a_message_not_a_stop():
    s, planner, _, _ = session(None, 'done "ok"\n')
    planner.turns[0] = posting(s, ("voice", "para o vídeo"))
    s.handle("line", "x")
    assert s.last.status == "done" and "NEW] para o vídeo" in planner.contexts[1]


def test_stop_with_nothing_running_is_not_a_task():
    s, planner, _, out = session()
    for kind, text in (("line", "para"), ("voice", "Cancela."), ("box", "pare"), ("line", "/parar")):
        del out[:]
        assert s.handle(kind, text) is True
        assert out[-1] == NOTHING_TO_STOP
    assert s.tasks_run == 0 and planner.contexts == []


def test_info_status_and_help_show_at_once_and_other_commands_wait():
    s, planner, _, out = session(None, 'done "ok"\n')
    order = []

    def turn(p):
        for kind, text in (("info", "(o) gravando..."), ("line", "/status"), ("line", "/help"), ("line", "/dry")):
            from_thread(s.post, kind, text)
        order.append(joined(out))
        yield 'done "ok"\n'

    planner.turns[0] = turn
    s.handle("line", "x")
    during = order[0]
    assert "(o) gravando..." in during and "LIVE | modelo" in during and "Enquanto trabalho" in during
    assert "/dry fica para quando esta tarefa terminar" in during and s.live
    assert drain(s) == [("line", "/dry")]


def test_sair_during_a_task_stops_it_and_ends_the_session():
    s, planner, _, _ = session(None, 'done "never"\n')
    planner.turns[0] = posting(s, ("line", "/sair"), wait=False)
    s.post("line", "x")
    s.post("line", "esta não roda")
    assert s.loop() == 0
    assert s.last.status == "stopped" and s.tasks_run == 1 and len(planner.contexts) == 1


def test_the_end_of_input_during_a_task_does_not_stop_it():
    s, planner, _, _ = session(None, 'done "ok"\n')
    planner.turns[0] = posting(s, ("eof", ""), then="click 1 1\n", wait=False)
    s.post("line", "x")
    assert s.loop() == 0 and s.last.status == "done" and s.last.turns == 2


def test_in_dry_run_messages_wait_as_tasks_but_stop_works():
    s, planner, _, _ = session(None, mode="dry-run")
    planner.turns[0] = posting(s, ("line", "outra"), then="click 1 1\n", wait=False)
    s.handle("line", "x")
    assert s.last.status == "planned" and drain(s) == [("line", "outra")]

    s, planner, _, _ = session(None, mode="dry-run")
    planner.turns[0] = posting(s, ("line", "para"))
    s.handle("line", "x")
    assert s.last.status == "stopped"


# ------------------------------------------------------------------ after the end
def late_message(s, out, when):
    """Post a message as the task ends, after the agent's last look for one."""

    def sink(kind, text):
        out.append(f"[{kind}] {text}")
        if kind == "end" and when:
            when.pop()
            from_thread(s.post, "line", "e salva o arquivo")

    s.sink = sink


def test_a_message_that_comes_as_the_task_ends_becomes_a_new_task():
    s, planner, _, out = session('done "um"\n', 'done "dois"\n')
    late_message(s, out, [1])
    s.post("line", "tarefa")
    s.handle(*s.q.get_nowait())
    assert drain(s) == [("followup", "e salva o arquivo")]
    s.handle("followup", "e salva o arquivo")
    assert s.tasks_run == 2 and "Task from the user: e salva o arquivo" in planner.contexts[1]
    assert "vira uma tarefa nova" in joined(out)


def test_a_message_after_the_task_is_queued_as_usual():
    s, _, _, _ = session('done "um"\n')
    s.handle("line", "tarefa")
    s.post("line", "outra")
    assert drain(s) == [("line", "outra")]


def test_what_was_unread_is_dropped_when_the_user_stopped_the_task():
    s, planner, _, out = session(None)
    planner.turns[0] = posting(s, ("line", "e salva"), ("line", "para"))
    s.handle("line", "x")
    # the first message may or may not have been read before the stop; it never becomes a task
    assert s.last.status == "stopped" and s.q.empty()

    s, planner, _, out = session('done "um"\n')
    s.sink = lambda kind, text: kind == "end" and (from_thread(s.post, "line", "e salva"), s._job.kill.trigger("Esc duas vezes"))
    s.handle("line", "x")
    assert s.q.empty() and "descartei" in joined(out)


def test_ctrl_c_drops_what_was_unread():
    s, planner, _, out = session(None)

    def turn(p):
        from_thread(s.post, "line", "e salva")
        raise KeyboardInterrupt
        yield

    planner.turns[0] = turn
    s.handle("line", "x")
    assert s.q.empty() and s._job is None


# -------------------------------------------------------------------- countdowns
def test_stop_during_the_countdown_cancels_the_typed_task():
    s, planner, _, out = session('done "never"\n', delay_s=3.0)
    s.sleep = lambda seconds: from_thread(s.post, "voice", "para")
    s.handle("line", "x")
    assert planner.contexts == [] and s.tasks_run == 0 and "cancelado" in out[-1] and s._job is None


def test_a_message_during_the_countdown_is_in_the_first_turn():
    s, planner, _, _ = session('done "ok"\n', delay_s=3.0)
    s.sleep = lambda seconds: from_thread(s.post, "voice", "com letra grande")
    s.handle("line", "escreve")
    assert "[turn 1, NEW] com letra grande" in planner.contexts[0]


def test_stop_during_the_voice_countdown():
    s, planner, _, out = session('done "never"\n', voice_cancel_s=2.0, sleep=time.sleep)
    threading.Timer(0.1, s.post, ["line", "para"]).start()
    t0 = time.monotonic()
    s.handle("voice", "apaga tudo")
    assert planner.contexts == [] and time.monotonic() - t0 < 1.5 and "cancelado" in out[-1]


# ----------------------------------------------------------------- the hotkey box
def test_the_hotkey_during_a_task_opens_the_box_at_once_on_its_own_thread():
    log = []
    s, planner, _, out = session(None, 'done "ok"\n')

    def ask():
        log.append(("ask", threading.current_thread() is threading.main_thread(), s.talking()))
        s.hotkey_pressed()  # a second press while the box is open: no second box
        return "maior"

    s.ask_task = ask
    s.get_front = lambda: 77
    s.set_front = lambda hwnd: log.append(("front", hwnd, s.talking()))
    real_post = s.post
    s.post = lambda kind, text="": (log.append(("post", kind, s.talking())), real_post(kind, text))

    def turn(p):
        from_thread(s.hotkey_pressed)
        p.wait_cancel()
        yield "click 1 1\n"

    planner.turns[0] = turn
    s.handle("line", "x")
    assert log == [("ask", False, True), ("front", 77, True), ("post", "box", True)]
    assert s.talking() is False and "NEW] maior" in planner.contexts[1] and s.q.empty()


def test_the_hotkey_with_nothing_running_is_left_to_the_main_thread():
    asked = []
    s, _, _, _ = session('done "ok"\n', ask_task=lambda: asked.append(s.talking()) or "oi")
    s.hotkey_pressed()
    assert asked == [] and drain(s) == [("hotkey", "")]
    s.handle("hotkey", "")
    assert asked == [True] and s.tasks_run == 1 and s.talking() is False


def test_the_hotkey_thread_hands_the_press_to_the_session(monkeypatch):
    s, _, _, _ = session()
    pressed = threading.Event()
    s.hotkey_pressed = pressed.set
    monkeypatch.setattr(s, "read_stdin", lambda: None)
    presses = [True]

    def waiter():
        if presses:
            return presses.pop()
        threading.Event().wait()

    start_threads(s, waiter)
    assert pressed.wait(3)


# -------------------------------------------------------------- Planador's terminal
def typing(monkeypatch, *lines):
    """A stdin that gives these lines and then waits for more."""
    queue = list(lines)

    def fake_input():
        if queue:
            return queue.pop(0)
        threading.Event().wait()

    monkeypatch.setattr("builtins.input", fake_input)


def test_two_pasted_lines_do_not_make_the_work_window_the_terminal(monkeypatch):
    front = ["terminal"]
    went = []
    s, planner, _, _ = session(
        None, 'done "ok"\n', terminal="terminal",
        get_front=lambda: front[0], set_front=lambda h: (went.append(h), front.__setitem__(0, h)),
    )  # fmt: skip
    typing(monkeypatch, "mais devagar", "e em negrito")

    def turn(p):
        front[0] = "app"
        time.sleep(0.1)  # the watcher notes the window the agent works in
        front[0] = "terminal"  # the user clicks on the terminal and pastes two lines
        threading.Thread(target=s.read_stdin, daemon=True).start()
        p.wait_cancel()
        time.sleep(0.2)
        yield "click 1 1\n"

    planner.turns[0] = turn
    s.handle("line", "x")
    assert s.window.terminal == "terminal" and went == ["app"]
    assert "NEW] mais devagar" in planner.contexts[1] and "NEW] e em negrito" in planner.contexts[1]


def test_a_line_typed_with_nothing_running_marks_the_terminal(monkeypatch):
    s, _, _, _ = session(get_front=lambda: "another tab", set_front=lambda h: None, terminal="terminal")
    typing(monkeypatch, "oi")
    threading.Thread(target=s.read_stdin, daemon=True).start()
    assert s.q.get(timeout=3) == ("line", "oi")
    assert s.window.terminal == "another tab"

    s, _, _, _ = session(get_front=lambda: "app", set_front=lambda h: None, interactive=False)
    typing(monkeypatch, "piped")
    threading.Thread(target=s.read_stdin, daemon=True).start()
    assert s.q.get(timeout=3) == ("line", "piped") and s.window.terminal is None


def test_the_end_of_input_turns_the_terminal_protection_off(monkeypatch):
    s, _, _, _ = session(get_front=lambda: "terminal", set_front=lambda h: None, terminal="terminal")

    def eof():
        raise EOFError

    monkeypatch.setattr("builtins.input", eof)
    s.read_stdin()
    assert s.window.terminal is None and s.q.get_nowait() == ("eof", "")


@pytest.mark.parametrize("tty", [True, False])
def test_the_terminal_is_taken_before_anything_loads(monkeypatch, tty):
    order, seen = [], {}

    class Stop(Exception):
        pass

    def fake_session(*args, **kw):
        seen.update(kw)
        raise Stop

    class Stdin:
        def isatty(self):
            return tty

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "stdin", Stdin())
    monkeypatch.setattr(w, "foreground_window", lambda: order.append("front") or 55)
    monkeypatch.setattr(cli, "make_backend", lambda **kw: order.append("backend") or (fake_backend(), "windows"))
    monkeypatch.setattr(cli, "planner_from", lambda args: ScriptedPlanner([]))
    monkeypatch.setattr(cli, "confirm_fn", lambda: None)
    monkeypatch.setattr(cli, "front_app_fn", lambda: None)
    monkeypatch.setattr("planador.session.Session", fake_session)
    with pytest.raises(Stop):
        cli.cmd_chat(cli.build_parser().parse_args(["chat", "--no-hotkey", "--no-voice"]))
    assert order == (["front", "backend"] if tty else ["backend"])
    assert seen["terminal"] == (55 if tty else None) and seen["interactive"] is tty


def test_a_spoken_message_does_not_move_the_focus():
    front = ["app"]
    went = []
    s, planner, _, _ = session(None, 'done "ok"\n', get_front=lambda: front[0], set_front=went.append)
    s.window.terminal, s.window.other = "terminal", "app"
    front[0] = "terminal"
    planner.turns[0] = posting(s, ("voice", "mais devagar"))
    s.handle("line", "x")
    assert went == []


def test_the_chat_watches_the_windows_without_a_hotkey_too(monkeypatch):
    seen = {}

    class Stop(Exception):
        pass

    def fake_session(*args, **kw):
        seen.update(kw)
        raise Stop

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(cli, "make_backend", lambda **kw: (fake_backend(), "windows"))
    monkeypatch.setattr(cli, "planner_from", lambda args: ScriptedPlanner([]))
    monkeypatch.setattr(cli, "confirm_fn", lambda: None)
    monkeypatch.setattr(cli, "front_app_fn", lambda: None)
    monkeypatch.setattr("planador.session.Session", fake_session)
    with pytest.raises(Stop):
        cli.cmd_chat(cli.build_parser().parse_args(["chat", "--no-hotkey", "--no-voice"]))
    assert seen["get_front"] is w.foreground_window and seen["set_front"] is w.set_foreground


# -------------------------------------------------------------------------- talking
class Now:
    t = 100.0

    def __call__(self):
        return self.t


def make_voice(clock=None, recorder=None, **kw):
    texts, status = [], []
    holder = {}

    def on_text(text):
        texts.append((text, holder["v"].talking))

    vc = v.Voice(key=KEY, recorder=recorder or FakeRecorder(tone(1.5)), transcriber=kw.pop("transcriber", None) or FakeTranscriber(**kw),
                 on_text=on_text, on_status=lambda k, t: status.append((k, holder["v"].talking)),
                 clock=clock or time.monotonic)  # fmt: skip
    holder["v"] = vc
    return vc, texts, status


def settle(vc):
    """Let the worker get through everything observed so far."""
    vc._events.put((0, False, vc.clock()))
    end = time.monotonic() + 3
    while not vc._events.empty() and time.monotonic() < end:
        time.sleep(0.005)
    time.sleep(0.03)


def test_talking_from_the_key_going_down_until_the_text_is_handed_over():
    now = Now()
    vc, texts, _ = make_voice(now)
    assert vc.talking is False
    vc.observe(KEY, True)
    assert vc.talking  # before the worker has done anything
    now.t += 1.5
    vc.observe(KEY, False)
    assert vc.talking  # released, not processed yet
    vc.start()
    settle(vc)
    assert texts == [("abre o bloco de notas", True)] and vc.talking is False
    vc.stop()


def test_talking_ends_after_a_tap_and_an_empty_transcription():
    now = Now()
    for kw, hold in (({}, 0.1), ({"text": "Obrigado."}, 1.5)):
        vc, texts, _ = make_voice(now, **kw)
        vc.start()
        vc.observe(KEY, True)
        now.t += hold
        vc.observe(KEY, False)
        settle(vc)
        assert texts == [] and vc.talking is False
        vc.stop()


def test_a_cancelled_recording_still_counts_while_the_key_is_held():
    now = Now()
    vc, texts, _ = make_voice(now)
    vc.start()
    vc.observe(KEY, True)
    vc.observe(ord("C"), True)  # a shortcut: no recording...
    settle(vc)
    vc.observe(KEY, True)  # ...but the key is still down, and repeating
    settle(vc)
    assert vc.talking
    vc.observe(KEY, False)
    settle(vc)
    assert vc.talking is False and texts == []
    vc.stop()


def test_a_microphone_error_and_voice_turned_off():
    now = Now()
    recorder = FakeRecorder(tone(1.5))
    recorder.fail = OSError("no microphone")
    vc, _, status = make_voice(now, recorder=recorder)
    vc.start()
    vc.observe(KEY, True)
    settle(vc)
    assert vc.talking  # physically down
    vc.observe(KEY, False)
    settle(vc)
    assert vc.talking is False
    vc.stop()

    vc, texts, _ = make_voice(now)
    vc.start()
    vc.observe(KEY, True)
    settle(vc)
    vc.set_enabled(False)
    assert vc.talking is False
    vc.observe(KEY, False)
    settle(vc)
    vc.set_enabled(True)
    assert vc.talking is False and texts == [] and vc._releases == 0
    vc.stop()


def test_a_lost_key_up_does_not_hold_the_agent_forever():
    now = Now()
    vc, _, _ = make_voice(now)
    vc.observe(KEY, True)
    now.t += v.LOST_KEY_UP_S - 1
    assert vc.talking
    vc.observe(KEY, True)  # the key repeating: really held
    now.t += v.LOST_KEY_UP_S - 1
    assert vc.talking
    now.t += 2
    assert vc.talking is False


def test_push_to_talk_during_a_task_reaches_it_without_a_gap():
    s, planner, _, _ = session(None, 'done "never if the message got lost"\n', 'done "ok"\n')
    now = Now()
    vc = v.Voice(key=KEY, recorder=FakeRecorder(tone(1.5)), transcriber=FakeTranscriber(),
                 on_text=lambda text: s.post("voice", text), clock=now)  # fmt: skip
    s.voice = vc
    vc.start()

    def turn(p):
        vc.observe(KEY, True)
        now.t += 1.5
        threading.Timer(0.15, vc.observe, [KEY, False]).start()
        yield 'done "cedo demais"\n'

    planner.turns[0] = turn
    s.handle("line", "x")
    vc.stop()
    assert "NEW] abre o bloco de notas" in planner.contexts[1]


def test_the_time_spent_on_a_delta_does_not_count_for_the_claude_timeout(monkeypatch):
    """A long hold (the user talking) must not turn a finished reply into a timeout."""
    import io
    import json

    from planador.planner import claude_code

    def event(**fields):
        return (json.dumps(fields) + "\n").encode()

    def delta(text):
        return event(type="stream_event", event={"type": "content_block_delta", "delta": {"type": "text_delta", "text": text}})

    class Proc:
        stdin = io.BytesIO()
        stdout = io.BytesIO(event(type="system", subtype="init") + delta("a") + delta("b") + event(type="result"))
        stderr = io.BytesIO()
        pid = 0

        def poll(self):
            return 0

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(claude_code.subprocess, "Popen", lambda *a, **kw: Proc())
    planner = claude_code.ClaudeCodePlanner(claude_bin=sys.executable, timeout_s=0.2)
    monkeypatch.setattr(planner, "argv", lambda: ["claude"])
    got = []
    for text in planner.plan("s", "c", []):
        got.append(text)
        time.sleep(0.3)
    planner.close()
    assert got == ["a", "b"]
