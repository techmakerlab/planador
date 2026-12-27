"""Cases found by review: the terminal, progress, held keys, late waits, stops."""

import sys
import threading
import time
from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw

from planador import ui
from planador import voice as v
from planador.backends import windows as w
from planador.backends.base import TypingBlocked
from planador.executor import Executor
from planador.frames import fine_thumbnail, make_frame, same_screen
from planador.loop import Agent, _Progress, _Turn
from planador.planner.scripted import ScriptedPlanner
from test_conversation import Planner, User, Windows, agent
from test_live_session import KEY, Now, from_thread, make_voice, session, settle
from test_session_voice import FakeTranscriber

SCREEN = (1280, 720)
TERMINAL = (800, 100, 1200, 600)


def scripted(*lines, moving=None, window=None):
    """An agent that repeats `lines`; `moving` paints a different shade there on every grab."""
    a, backend, _, _ = agent(Planner(), window=window)
    a.planner = ScriptedPlanner(list(lines) * 20)
    grabs = [0]

    def grab():
        grabs[0] += 1
        image = Image.new("RGB", SCREEN, (40, 40, 40))
        if moving:
            ImageDraw.Draw(image).rectangle(moving, fill=(grabs[0] * 61 % 256,) * 3)
        return image, (0, 0)

    backend.screen.grab = grab
    return a, backend


TASKBAR = 40


def desktop(backend, terminal=None, on_top=None, size=SCREEN, origin=(0, 0)):
    """A desktop with a taskbar; the terminal at `terminal`, `on_top` covering part of it."""
    left, top = origin
    asked = []

    def window_at(x, y):
        asked.append((x, y))
        for name, rect in (("app", on_top), ("terminal", terminal)):
            if rect and rect[0] <= x < rect[2] and rect[1] <= y < rect[3]:
                return name
        return "app"

    backend.window_at = window_at
    backend.window_rect = {"terminal": terminal}.get
    backend.work_area = lambda rect: (left, top, left + size[0], top + size[1] - TASKBAR)
    return asked


def painting(backend, *areas, size=SCREEN, origin=(0, 0)):
    """Every grab paints a new shade over `areas` (screen coordinates)."""
    grabs = [0]

    def grab():
        grabs[0] += 1
        image = Image.new("RGB", size, (40, 40, 40))
        for x0, y0, x1, y1 in areas:
            box = (x0 - origin[0], y0 - origin[1], x1 - origin[0] - 1, y1 - origin[1] - 1)
            ImageDraw.Draw(image).rectangle(box, fill=(grabs[0] * 61 % 256,) * 3)
        return image, origin

    backend.screen.grab = grab


# ------------------------------------------------------------------------ progress
CLOCK = (1150, 690, 1270, 715)
PRINTING = (850, 150, 1150, 550)


@pytest.mark.parametrize(
    "painted, on_top, expected",
    [
        ([PRINTING, CLOCK], None, "stuck"),  # the visible terminal printing and the clock: nothing is happening
        ([(300, 300, 400, 340)], None, "max_turns"),  # a small dialog's effect on the document behind it
        ([(10, 650, 700, 670)], None, "max_turns"),  # another window scrolled, without the focus
        ([(850, 150, 1150, 550)], (0, 0, 1280, 680), "max_turns"),  # the app covers the terminal and changes there
        ([(850, 150, 950, 550)], (700, 0, 1000, 680), "max_turns"),  # the app covers part of it
        ([(1100, 150, 1150, 550)], (700, 0, 1000, 680), "stuck"),  # the part of the terminal still showing
    ],
)
def test_the_whole_screen_counts_but_the_visible_terminal_and_the_taskbar(painted, on_top, expected):
    windows = Windows("app")
    a, backend = scripted("click 5 5\n", window=windows.own)
    a.s.max_turns = 12
    painting(backend, *painted)
    desktop(backend, TERMINAL, on_top)
    res = a.run("x")
    assert res.status == expected and (expected != "stuck" or res.turns == 8)
    # the planner's "nothing changed" notice still looks at the whole screen
    assert "looks the same" not in a.planner.calls[1][1]


def test_without_window_information_the_whole_screen_counts():
    a, backend = scripted("click 5 5\n")
    a.s.max_turns = 12
    painting(backend, CLOCK)
    assert a.run("x").status == "max_turns"


def test_an_app_on_a_monitor_not_seen_does_not_look_like_progress():
    windows = Windows("app")
    a, backend = scripted("click 5 5\n", window=windows.own)
    painting(backend, PRINTING, CLOCK)
    desktop(backend, TERMINAL)
    backend.window_note = lambda: "the window in front is on another monitor"
    res = a.run("x")
    assert res.status == "stuck" and res.turns == 8


def test_a_terminal_covering_everything_is_neither_progress_nor_the_lack_of_it():
    windows = Windows("app")
    a, backend = scripted("click 5 5\n", window=windows.own)
    a.s.max_turns = 12
    painting(backend, PRINTING)
    desktop(backend, (-8, -8, 1288, 728))
    assert a.run("x").status == "max_turns"
    progress = _Progress(stalled=3)
    progress.after(_Turn(acted=True), None)
    progress.after(_Turn(waited=True), None)
    assert progress.stalled == 3


def test_what_the_terminal_showed_on_either_turn_is_left_out():
    windows = Windows("app")
    a, backend = scripted("click 5 5\n", window=windows.own)
    a.s.max_turns = 12
    painting(backend, (850, 150, 950, 550))
    desktop(backend)
    places = [(800, 100, 1000, 600), (100, 100, 300, 600)]
    calls = [0]

    def rect(hwnd):
        calls[0] += 1
        return places[calls[0] % 2]

    backend.window_rect = rect
    backend.window_at = lambda x, y: "terminal"
    assert a.run("x").status == "stuck"


@pytest.mark.parametrize("monitor", [(0, 0, 1920, 1080), (-5360, -366, -1920, 1074), (-3851, -1446, -1931, -366), (-1920, 21, 0, 1101)])
def test_the_mask_maps_on_every_monitor(monitor):
    left, top, right, bottom = monitor
    width, height = right - left, bottom - top
    windows = Windows("app")
    a, backend, _, _ = agent(Planner(), window=windows.own)
    # half of the terminal hangs off the monitor to the right
    terminal = (right - 400, top + 100, right + 400, top + 500)
    asked = desktop(backend, terminal, size=(width, height), origin=(left, top))
    frame = make_frame(Image.new("RGB", (width, height)), (left, top), 1280)
    skip = a._uncounted(frame)
    assert asked and all(left <= x < right and top <= y < bottom for x, y in asked)

    def changed(rect):
        before = Image.new("L", (width, height), 0)
        after = before.copy()
        ImageDraw.Draw(after).rectangle((rect[0] - left, rect[1] - top, rect[2] - left, rect[3] - top), fill=255)
        return not same_screen(fine_thumbnail(before), fine_thumbnail(after), skip=skip)

    assert not changed((right - 380, top + 120, right - 10, top + 480))  # the terminal
    assert not changed((left + 100, bottom - 30, right - 100, bottom - 5))  # the taskbar
    assert changed((right - 700, top + 120, right - 450, top + 480))  # beside the terminal
    assert changed((left + 100, bottom - 90, left + 300, bottom - 60))  # just above the taskbar


def test_the_work_area_of_the_seen_monitor():
    class Fake:
        def MonitorFromRect(self, rect, flags):
            return 7

        def GetMonitorInfoW(self, monitor, info):
            r = info._obj.rcWork
            r.left, r.top, r.right, r.bottom = -5360, -366, -1920, 1026
            return monitor == 7

    assert w.work_area((-5360, -366, -1920, 1074), Fake()) == (-5360, -366, -1920, 1026)


@pytest.mark.parametrize("line", ['note "a"\n', 'confirm "x"\n'])
def test_a_turn_that_does_nothing_is_no_progress(line):
    a, _, _, _ = agent(Planner(*[line] * 20))
    res = a.run("x")
    assert res.status == "stuck" and res.turns == 8


# ----------------------------------------------------------------------- held keys
def key_events(backend):
    return [e for e in backend.input.events if e[0] == "key"]


def test_held_keys_are_let_go_while_the_user_talks():
    user = User()
    seen = []

    def turn(p):
        yield "hold ctrl\nclick 1 1\n"
        user.starts_talking(None, seconds=0.3)
        time.sleep(0.15)  # the main thread is waiting for the model
        seen.append((list(a.executor.held_keys), key_events(backend)))
        yield "click 2 2\nrelease ctrl\n"

    planner = Planner(turn, 'done "ok"\n')
    a, backend, _, _ = agent(planner, user)
    res = a.run("x")
    assert seen == [([], [("key", "ctrl", True), ("key", "ctrl", False)])]
    # the rest of the reply counted on the key: not run
    assert [e for e in backend.input.events if e == ("button", "left", True)] == [("button", "left", True)]
    assert "what you held (ctrl) was let go" in planner.contexts[1] and res.status == "done"


def test_a_message_while_thinking_lets_go_before_the_next_turn():
    user = User()
    seen = []

    def turn(p):
        yield "hold shift\n"
        user.says("oi")
        p.wait_cancel()
        time.sleep(0.1)
        seen.append(list(a.executor.held_keys))

    planner = Planner(turn, 'done "ok"\n')
    a, _, _, _ = agent(planner, user)
    a.run("x")
    assert seen == [[]] and "what you held (shift) was let go" in planner.contexts[1]


def test_keys_are_not_let_go_in_the_middle_of_a_command():
    user = User()

    def turn(p):
        yield "hold ctrl\n"
        threading.Timer(0.1, user.says, ["oi"]).start()
        yield "wait 400\n"

    a, backend, _, _ = agent(Planner(turn, 'done "ok"\n'), user)
    held = []
    real = a.executor.pause
    a.executor.pause = lambda s: (real(s), held.append(list(a.executor.held_keys)) if s == 0.4 else None)
    a.run("x")
    assert held == [["ctrl"]] and key_events(backend)[-1] == ("key", "ctrl", False)


# ---------------------------------------------------------------- voice hold limits
class NeverLoads(FakeTranscriber):
    def __init__(self):
        super().__init__(ready=False)
        self.gate = threading.Event()

    def load(self):
        self.gate.wait(10)
        self.ready.set()


def test_no_hold_for_a_model_still_loading_and_the_message_still_arrives():
    now = Now()
    transcriber = NeverLoads()
    vc, texts, _ = make_voice(now, transcriber=transcriber)
    vc.start()
    vc.observe(KEY, True)
    assert vc.talking  # the key itself still holds
    now.t += 1.5
    vc.observe(KEY, False)
    assert vc.talking is False
    transcriber.gate.set()
    settle(vc)
    assert [t for t, _ in texts] == ["abre o bloco de notas"]
    vc.stop()


def test_the_hold_after_the_key_comes_up_is_limited():
    now = Now()
    vc, _, _ = make_voice(now)
    vc.observe(KEY, True)
    now.t += 1.5
    vc.observe(KEY, False)
    now.t += v.MAX_TRANSCRIBE_WAIT_S - 1
    assert vc.talking
    now.t += 2
    assert vc.talking is False


# ------------------------------------------------------------ Planador's terminal
def test_text_stops_between_pieces_when_the_terminal_comes_to_the_front():
    windows = Windows("app")
    planner = Planner('type "' + "a" * 64 + '"\n', 'done "ok"\n')
    a, backend, _, _ = agent(planner, window=windows.own)
    real = backend.input.type_text

    def type_text(text):
        real(text)
        windows.front = "terminal"

    backend.input.type_text = type_text
    res = a.run("x")
    assert backend.input.typed() == "a" * 16 and a.gate.typed_line == "a" * 16
    assert "stopped after 16 of 64 characters" in planner.contexts[1] and res.status == "done"


def test_nothing_is_pasted_once_the_terminal_is_in_front():
    pasted = []

    class Paster:
        may_type = None

        def paste_text(self, text):
            pasted.append(text)
            return True

    inp = Paster()
    executor = Executor(inp, may_type=lambda: False)
    with pytest.raises(TypingBlocked):
        executor._type("oi")
    assert pasted == [] and inp.may_type() is False


class User32:
    def __init__(self):
        self.sent = []

    def SendInput(self, n, records, size):
        self.sent.append(n)
        return n

    def MapVirtualKeyW(self, vk, kind):
        return 0


class Clipboard:
    text = "do usuário"

    def holds_other_than_text(self):
        return False

    def get_text(self):
        return self.text

    def set_text(self, text):
        self.text = text
        return True


@pytest.mark.parametrize("mode", ["paste", "unicode"])
def test_the_windows_input_asks_right_before_ctrl_v_and_each_character(mode):
    user32, clipboard = User32(), Clipboard()
    inp = w.WindowsInput(user32=user32, clipboard=clipboard, sleep=lambda s: None)
    inp.type_mode = mode
    answers = iter([True, True, False])
    inp.may_type = (lambda: False) if mode == "paste" else (lambda: next(answers))
    with pytest.raises(TypingBlocked) as blocked:
        inp.type_text("abc")
    if mode == "paste":
        assert user32.sent == [] and clipboard.text == "do usuário" and blocked.value.typed == 0
    else:
        assert len(user32.sent) == 2 and blocked.value.typed == 2


def test_press_win_then_type_waits_for_the_focus_to_leave():
    windows = Windows("terminal")
    a, backend, _, shown = agent(Planner('press win\ntype "notepad"\n', 'done "ok"\n'), window=windows.own)
    real = backend.input.key

    def key(name, down):
        real(name, down)
        if name == "win" and not down:
            threading.Timer(0.2, setattr, [windows, "front", "start menu"]).start()

    backend.input.key = key
    a.run("x")
    assert backend.input.typed() == "notepad" and not [1 for k, _ in shown if k == "denied"]


def test_a_focus_that_moves_to_the_terminal_a_moment_later_is_seen():
    windows = Windows("app")
    a, backend, _, shown = agent(Planner('press alt+tab\ntype "resposta"\n', 'done "ok"\n'), window=windows.own)
    real = backend.input.key

    def key(name, down):
        real(name, down)
        if name == "alt" and not down:
            threading.Timer(0.03, setattr, [windows, "front", "terminal"]).start()

    backend.input.key = key
    a.run("x")
    assert backend.input.typed() == "" and [1 for k, _ in shown if k == "denied"]


@pytest.mark.parametrize(
    "lines", ["click 500 5 right", "click 500 5 middle", "drag 1 1 500 5", "hold mouse right", "move 500 5\nrelease mouse"]
)
def test_no_right_click_or_drop_on_the_terminal_window(lines):
    windows = Windows("app")
    planner = Planner(("hold mouse\n" if "release" in lines else "") + lines + "\n", 'done "ok"\n')
    a, backend, _, _ = agent(planner, window=windows.own)
    backend.window_at = lambda x, y: "terminal" if x >= 400 or lines.startswith("hold") else "app"
    a.run("x")
    assert "lands on Planador's own terminal window" in planner.contexts[1]
    assert ("button", "right", True) not in backend.input.events
    assert ("button", "middle", True) not in backend.input.events
    if lines.startswith("drag"):
        assert backend.input.events == []


def test_a_left_click_or_a_right_click_elsewhere_is_not_refused():
    windows = Windows("app")
    a, backend, _, shown = agent(Planner("click 5 5 right\nclick 500 5\n", 'done "ok"\n'), window=windows.own)
    backend.window_at = lambda x, y: "terminal" if x >= 400 else "app"
    a.run("x")
    assert not [1 for k, _ in shown if k == "denied"] and ("button", "right", True) in backend.input.events


def test_the_window_is_noted_right_after_each_command():
    windows = Windows("app")
    a, backend, _, _ = agent(Planner("press enter\n", 'done "ok"\n'), window=windows.own)
    a._watch = lambda: None  # only the loop's own look
    backend.input.key = lambda name, down: setattr(windows, "front", "editor")
    a.run("x")
    assert windows.own.other == "editor"


# ------------------------------------------------------------- talking and takeover
def test_events_that_arrive_just_after_talking_are_not_a_takeover():
    user = User()

    def turn(p):
        yield "click 1 1\n"
        user.speaking = True
        time.sleep(0.1)
        user.speaking = False
        time.sleep(0.05)
        backend.monitor.user("activity")
        time.sleep(0.1)
        yield "click 2 2\n"

    a, backend, _, _ = agent(Planner(turn, 'done "ok"\n'), user, takeover_keys=True)
    assert a.run("x").status == "done"


def test_the_screenshot_is_taken_again_when_talking_began_during_it():
    user = User()
    planner = Planner('done "ok"\n')
    a, backend, _, _ = agent(planner, user)
    real = backend.screen.grab
    grabs = []

    def grab():
        grabs.append(user.speaking)
        if len(grabs) == 1:
            user.starts_talking("agora sim", seconds=0.3)
        return real()

    backend.screen.grab = grab
    a.run("x")
    assert "NEW] agora sim" in planner.contexts[0] and grabs[-1] is False and len(grabs) == 2


def test_an_observer_that_fails_does_not_cost_the_esc():
    monitor = w.WindowsMonitor.__new__(w.WindowsMonitor)
    monitor._events, monitor._lock, monitor.chord = [], threading.Lock(), None

    def broken(vk, down):
        raise OSError

    monitor.key_observer = broken
    monitor._on_key(w.WM_KEYDOWN, 0x1B, 0, 0)
    assert [e.kind for e in monitor._events] == ["esc"]


# ---------------------------------------------------------------- slow cancel
def test_a_slow_cancel_does_not_stop_the_watcher_from_reading_esc():
    user = User()

    def turn(p):
        user.says("oi")
        time.sleep(0.2)  # the cancel is now stuck
        backend.monitor.user("esc")
        backend.monitor.user("esc")
        deadline = time.monotonic() + 1
        while not a.kill.stopped and time.monotonic() < deadline:
            time.sleep(0.01)
        seen.append(a.kill.stopped)
        yield "click 1 1\n"

    seen = []
    planner = Planner(turn)
    a, backend, _, _ = agent(planner, user)
    calls = []

    def cancel():
        calls.append(time.monotonic())
        if len(calls) == 1:
            time.sleep(2)

    planner.cancel = cancel
    assert a.run("x").status == "stopped" and seen == [True]


def test_a_late_cancel_never_reaches_the_next_call():
    user = User()
    log = []

    def first(p):
        user.says("oi")
        time.sleep(0.1)
        yield "click 1 1\n"

    def second(p):
        log.append("plan")
        time.sleep(0.4)
        assert not p.cancelled.is_set(), "a cancel from the turn before reached this call"
        yield 'done "ok"\n'

    planner = Planner(first, second)
    a, _, _, _ = agent(planner, user)
    slow = [True]

    def cancel():
        if slow:
            slow.clear()
            time.sleep(0.4)  # taskkill taking its time
            log.append("cancelled")
        planner.cancelled.set()

    planner.cancel = cancel
    res = a.run("x")
    assert res.status == "done" and log == ["cancelled", "plan"]


# ----------------------------------------------------------------- stop and messages
def test_a_stop_is_triggered_before_anything_is_printed():
    s, planner, _, out = session(None)
    release = threading.Event()
    seen = []
    real = s.out

    def stuck_console(text):
        if "parando" in text:
            release.wait(2)
        real(text)

    s.out = stuck_console

    def turn(p):
        thread = threading.Thread(target=s.post, args=("voice", "para"))
        thread.start()
        time.sleep(0.2)
        seen.append(s._job.kill.stopped)
        release.set()
        thread.join(3)
        yield "click 1 1\n"

    planner.turns[0] = turn
    s.handle("line", "x")
    assert seen == [True]

    # a command takes the same road
    s, planner, _, _ = session(None)
    order = []
    planner.turns[0] = lambda p: (from_thread(s.post, "line", "/sair"), iter(()))[1]
    s.out = lambda text: order.append(s._job.kill.stopped) if "parando" in text else None
    s.handle("line", "x")
    assert order == [True]


def test_a_stop_closes_the_open_question_as_a_no():
    closed = threading.Event()
    answers = []

    def confirm(what, why):
        threading.Timer(0.1, a.kill.trigger, ["você pediu para parar"]).start()
        assert closed.wait(3), "the box was left open"
        answers.append("closed")
        return True  # even a yes must not count now

    a, backend, _, _ = agent(Planner("hold shift\npress alt+f4\n"), confirm=confirm)
    backend.close_confirm = closed.set
    res = a.run("x")
    assert res.status == "stopped" and answers == ["closed"]
    assert key_events(backend) == [("key", "shift", True), ("key", "shift", False)]
    assert not any("said no" in line for line in res.log)


def test_only_our_own_yes_no_box_is_answered(monkeypatch):
    windows = {1: ("#32770", "Planador"), 2: ("#32770", "Outro"), 3: ("Notepad", "Planador")}
    posted, threads = [], []

    class Fake:
        def EnumThreadWindows(self, thread, callback, lparam):
            threads.append(thread)
            for hwnd in windows:
                callback(hwnd, lparam)

        def GetClassNameW(self, hwnd, buffer, n):
            buffer.value = windows[hwnd][0]

        def GetWindowTextW(self, hwnd, buffer, n):
            buffer.value = windows[hwnd][1]

        def PostMessageW(self, hwnd, message, wparam, lparam):
            posted.append((hwnd, message, wparam))

    monkeypatch.setattr(w, "_box_thread", None)
    w.close_confirm_box(Fake())
    assert threads == [] and posted == []
    monkeypatch.setattr(w, "_box_thread", 42)
    w.close_confirm_box(Fake())
    assert threads == [42] and posted == [(1, w.WM_COMMAND, w.IDNO)]


def test_a_message_answered_in_a_cut_off_turn_counts_as_seen():
    user = User()

    def answered(p):
        yield 'say "São 3."\n'
        a.kill.trigger("parar")
        yield "click 1 1\n"

    a, _, _, _ = agent(Planner(answered), user)
    user.says("quantos são?")
    res = a.run("x")
    assert res.status == "stopped" and res.seen == 1


def test_a_message_of_a_turn_cut_off_before_doing_anything_stays_new():
    user = User()

    def cut(p):
        user.says("segunda")
        p.wait_cancel()
        yield from ()

    planner = Planner(cut, 'done "ok"\n')
    a, _, _, _ = agent(planner, user)
    user.says("primeira")
    a.run("x")
    assert "NEW] primeira" in planner.contexts[1] and "NEW] segunda" in planner.contexts[1]


# ------------------------------------------------------------------------- hotkey
def test_esc_is_never_kept_back_and_a_lost_key_up_expires():
    now = Now()
    chord = w.ChordFilter(("ctrl", "alt"), 0x1B, clock=now)
    chord.filter(0xA2, True, "activity")
    chord.filter(0xA4, True, "activity")
    assert chord.filter(0x1B, True, "esc") == "esc"
    chord = w.ChordFilter(("ctrl", "alt"), ord("P"), clock=now)
    chord.filter(0xA2, True, "activity")
    chord.filter(0xA4, True, "activity")  # Ctrl+Alt+Del: the key-ups never come
    now.t += chord.HELD_S + 1
    assert chord.filter(ord("P"), True, "activity") == "activity"
    assert chord.filter(0xA2, True, "activity") is None and chord.filter(0xA2, False, None) == "activity"


def test_the_box_on_the_hotkey_thread_never_falls_back_to_the_terminal(monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, "tkinter", None)
    monkeypatch.setattr("builtins.input", lambda *a: pytest.fail("input() would fight the reader thread"))
    got = []
    from_thread(lambda: got.append(ui.ask_task()))
    assert got == [None] and "escreva a mensagem aqui no terminal" in capsys.readouterr().out


def test_a_stop_does_not_wait_for_another_thread_stuck_printing():
    s, planner, _, _ = session(None)
    release = threading.Event()
    seen = []
    real = s.out

    def stuck_console(text):
        if "gravando" in text:
            release.wait(2)
        real(text)

    s.out = stuck_console

    def turn(p):
        info = threading.Thread(target=s.post, args=("info", "gravando..."))
        stop = threading.Thread(target=s.post, args=("voice", "para"))
        info.start()
        time.sleep(0.1)
        stop.start()
        time.sleep(0.2)
        seen.append(s._job.kill.stopped)
        release.set()
        info.join(3)
        stop.join(3)
        yield "click 1 1\n"

    planner.turns[0] = turn
    s.handle("line", "x")
    assert seen == [True]


def test_the_focus_is_waited_for_once_after_a_click_not_before_every_key():
    windows = Windows("app")
    a, _, _, _ = agent(Planner("click 5 5\n" + "press tab\n" * 4 + 'click 5 5\ntype "a"\n', 'done "ok"\n'), window=windows.own)
    waits = []
    a._settle_focus = lambda: waits.append(1)
    a.run("x")
    assert len(waits) == 2


@pytest.mark.parametrize("pressed_over_terminal", [False, True])
def test_a_refused_release_does_not_leave_the_button_down(pressed_over_terminal):
    windows = Windows("app")
    planner = Planner("hold mouse\nmove 500 5\nrelease mouse\n", 'done "ok"\n')
    a, backend, _, _ = agent(planner, window=windows.own)
    pointer = [(0, 0)]
    real = backend.input.move

    def move(x, y):
        real(x, y)
        pointer[0] = (x, y)

    backend.input.move = move
    backend.input.pointer = lambda: pointer[0]
    move(500 if pressed_over_terminal else 20, 30)
    released = []
    real_button = backend.input.button

    def button(name, down):
        real_button(name, down)
        if not down:
            released.append(pointer[0])

    backend.input.button = button
    backend.window_at = lambda x, y: "terminal" if 400 <= x < 900 else "app"
    a.run("x")
    assert len(released) == 1 and not 400 <= released[0][0] < 900 and not a.executor.held_buttons
    if not pressed_over_terminal:
        assert released == [(20, 30)]
    assert "was let go away from the terminal" in planner.contexts[1]


def test_a_stop_lets_go_of_the_keys_even_while_the_planner_is_slow_to_close():
    seen = []

    def turn(p):
        try:
            yield "hold ctrl\n"
            a.kill.trigger("parar")
            yield "\n"
        finally:
            time.sleep(0.3)  # the main thread is stuck in here
            seen.append(list(a.executor.held_keys))

    a, backend, _, _ = agent(Planner(turn), User())
    res = a.run("x")
    assert seen == [[]] and res.status == "stopped" and "released: ctrl" in res.log
    assert key_events(backend) == [("key", "ctrl", True), ("key", "ctrl", False)]


# ----------------------------------------------- Esc works when nothing is being executed
def test_esc_twice_stops_with_a_question_open():
    closed = threading.Event()

    def confirm(what, why):
        backend.monitor.user("mouse")  # their click on the box is an answer, not a takeover
        backend.monitor.user("esc")
        assert not closed.wait(0.2), "one Esc is not a stop"
        backend.monitor.user("esc")
        assert closed.wait(3), "the box was left open"
        return True

    a, backend, _, _ = agent(Planner("press alt+f4\n"), confirm=confirm)
    backend.close_confirm = closed.set
    res = a.run("x")
    assert res.status == "stopped" and a.kill.reason == "Esc duas vezes" and key_events(backend) == []


@pytest.mark.parametrize("early", [True, False])
def test_esc_calls_off_a_typed_task_during_the_countdown(early):
    """An Esc from before the countdown is not about this task."""
    s, planner, backend, out = session('done "ok"\n', delay_s=3.0)
    naps = []

    def nap(seconds):
        naps.append(seconds)
        if len(naps) == 2 and not early:
            backend.monitor.user("esc")

    s.sleep = nap
    if early:
        backend.monitor.user("esc")
    s.handle("line", "x")
    assert backend.monitor.running or early
    if early:
        assert s.tasks_run == 1 and sum(naps) > 1
    else:
        assert planner.contexts == [] and s.tasks_run == 0 and len(naps) == 2 and "cancelado" in out[-1]


def test_esc_calls_off_planador_run_during_its_delay(monkeypatch, capsys):
    from planador import cli
    from planador.backends.fake import fake_backend

    backend = fake_backend()
    real_start = backend.monitor.start
    ran = []

    def start():
        real_start()
        threading.Timer(0.2, backend.monitor.user, ["esc"]).start()

    backend.monitor.start = start
    monkeypatch.setattr(cli, "make_backend", lambda **kw: (backend, "windows"))
    monkeypatch.setattr(cli, "planner_from", lambda args: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(cli, "run_task", lambda *a: ran.append(a))
    args = cli.build_parser().parse_args(["run", "--live", "--delay", "3", "x"])
    assert cli.cmd_run(args) == 130 and ran == [] and "cancelado" in capsys.readouterr().out
