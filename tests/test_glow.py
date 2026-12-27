"""The light around the cursor: when it is on, and that no screenshot shows it."""

import ctypes
import sys
import threading
import time
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from PIL import Image, ImageGrab

from planador import cli
from planador.backends import windows as w
from planador.backends.fake import fake_backend
from planador.backends.win_glow import EXCLUDE_BUILD, FLUSH_S, CursorGlow, GlowWindow, glow_pixels
from planador.executor import Stopped
from planador.loop import Agent, Settings
from planador.planner import PlannerError
from planador.planner.scripted import ScriptedPlanner
from planador.ui import PREFIX

FAST = dict(settle_min_s=0.0, settle_max_s=0.0)


def wait_until(check, timeout=3.0):
    end = time.monotonic() + timeout
    while not check():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.005)


# --------------------------------------------------------------- when it is shown
class FakeGlow:
    def __init__(self, events):
        self.events = events  # shared with the input, for the order of things
        self.error = None
        self.depth = 0
        self.blocks = 0

    def show(self):
        self.events.append("show")

    def hide(self):
        self.events.append("hide")

    def close(self):
        self.events.append("close")

    @contextmanager
    def unseen(self):
        self.depth += 1
        self.blocks += 1
        try:
            yield
        finally:
            self.depth -= 1


def lit_backend():
    b = fake_backend()
    b.glow = FakeGlow(b.input.events)
    return b


def marks(b):
    return [e for e in b.input.events if e in ("show", "hide")]


class Planner:
    """Runs `act` in the middle of a reply."""

    def __init__(self, act):
        self.act = act

    def plan(self, system, context, images):
        yield "hold shift\n"
        self.act()
        yield "wait 0.01\n"

    def cancel(self):
        pass


def fail(exc):
    raise exc


@pytest.mark.parametrize("ending", ["done", "stuck", "failed", "stopped", "max_turns"])
def test_shown_during_a_live_task_and_hidden_however_it_ends(ending):
    b = lit_backend()
    settings = Settings(mode="drive", max_turns=3 if ending == "max_turns" else 50, **FAST)
    agent = Agent(b, None, "windows", settings=settings)
    agent.planner = {
        "done": ScriptedPlanner(['hold shift\ndone "ok"\n']),
        "stuck": ScriptedPlanner(["hold shift\n", *["click 5 5\n"] * 20]),
        "failed": Planner(lambda: fail(PlannerError("caiu"))),
        "stopped": Planner(lambda: agent.kill.trigger("para")),
        "max_turns": ScriptedPlanner(["hold shift\n", *["click 5 5\n"] * 20]),
    }[ending]
    assert agent.run("x").status == ending
    if ending == "stopped":  # by the watcher at once, and again at the end
        assert marks(b)[0] == "show" and set(marks(b)[1:]) == {"hide"}
    else:
        assert marks(b) == ["show", "hide"]
    assert b.input.events[0] == "show"  # before anything is done
    # letting go of the keys comes first
    assert b.input.events.index(("key", "shift", False)) < b.input.events.index("hide")


def test_hidden_after_an_error_nobody_expected():
    b = lit_backend()
    agent = Agent(b, Planner(lambda: fail(KeyboardInterrupt())), "windows", settings=Settings(mode="drive", **FAST))
    with pytest.raises(KeyboardInterrupt):
        agent.run("x")
    assert marks(b) == ["show", "hide"]


def test_a_stop_hides_it_at_once_even_when_the_planner_is_slow_to_close():
    b = lit_backend()
    times = {}
    b.glow.hide = lambda: times.setdefault("hide", time.monotonic())

    class Slow(Planner):
        def plan(self, system, context, images):
            try:
                yield from super().plan(system, context, images)
            finally:
                time.sleep(1.0)
                times["closed"] = time.monotonic()

    def stop():
        times["stop"] = time.monotonic()
        agent.kill.trigger("para")

    agent = Agent(b, Slow(stop), "windows", settings=Settings(mode="drive", **FAST))
    assert agent.run("x").status == "stopped"
    assert times["hide"] - times["stop"] < 0.5 < times["closed"] - times["hide"]


def test_a_second_ctrl_c_while_ending_still_lets_go_of_the_keys_and_hides_it():
    b = lit_backend()

    def act():
        agent._watcher.join = lambda timeout=None: fail(KeyboardInterrupt("de novo"))
        raise KeyboardInterrupt

    agent = Agent(b, Planner(act), "windows", settings=Settings(mode="drive", **FAST))
    with pytest.raises(KeyboardInterrupt, match="de novo"):
        agent.run("x")
    agent._watch_stop.set()
    assert b.input.events[-2:] == [("key", "shift", False), "hide"]


@pytest.mark.parametrize("settings", [Settings(**FAST), Settings(mode="drive", glow=False, **FAST)])
def test_never_shown_in_a_dry_run_or_when_turned_off(settings):
    b = lit_backend()
    assert Agent(b, ScriptedPlanner(['done "ok"\n']), "windows", settings=settings).run("x").ok
    assert marks(b) == []


def test_a_task_runs_without_a_glow_or_with_a_broken_one():
    settings = Settings(mode="drive", **FAST)
    none, missing, broken = fake_backend(), fake_backend(), lit_backend()
    assert none.glow is None
    del missing.glow
    broken.glow.show = broken.glow.hide = lambda: fail(OSError("sem janela"))
    for b in (none, missing, broken):
        assert Agent(b, ScriptedPlanner(['done "ok"\n']), "windows", settings=settings).run("x").status == "done"


def test_the_user_is_told_once_that_it_gave_up_and_the_task_goes_on():
    b, told = lit_backend(), []
    b.glow.error = "motivo"
    for _task in range(2):
        agent = Agent(
            b, ScriptedPlanner(['done "ok"\n']), "windows", settings=Settings(mode="drive", **FAST),
            sink=lambda kind, text: told.append((kind, text)),
        )  # fmt: skip
        res = agent.run("x")
        assert (res.status, res.summary) == ("done", "ok") and not any("motivo" in line for line in res.log)
    assert [t for t in told if t[0] == "glow"] == [("glow", "motivo")]
    assert "brilho" in PREFIX["glow"].format("motivo") and "motivo" in PREFIX["glow"].format("motivo")


def test_the_backend_closes_it():
    b = lit_backend()
    b.close()
    assert b.input.events == ["close"]
    fake_backend().close()


# -------------------------------------------------------------- the settled screenshot
def settling_agent(b, on_grab=lambda n: None):
    """An agent on a screen that changes for the first three grabs."""
    depths = []

    def grab():
        depths.append(b.glow.depth)
        on_grab(len(depths))
        return Image.new("RGB", (640, 360), (min(len(depths), 3) * 60,) * 3), (0, 0)

    b.screen.grab = grab
    return Agent(b, None, "windows", settings=Settings(mode="drive", settle_min_s=0.0, settle_max_s=5.0)), depths


def test_one_unseen_block_covers_all_the_grabs_of_a_turn():
    b = lit_backend()
    agent, depths = settling_agent(b)
    agent._settled_frame()
    assert depths == [1, 1, 1, 1]
    assert b.glow.blocks == 1 and b.glow.depth == 0


@pytest.mark.parametrize("how", ["error", "stop"])
def test_the_unseen_block_ends_when_a_grab_fails_or_the_task_is_stopped(how):
    b = lit_backend()
    act = (lambda n: fail(OSError("tela"))) if how == "error" else (lambda n: agent.kill.trigger("para"))
    agent, _ = settling_agent(b, act)
    with pytest.raises(OSError if how == "error" else Stopped):
        agent._settled_frame()
    assert b.glow.blocks == 1 and b.glow.depth == 0


@pytest.mark.parametrize("monitor", [1, 2])
def test_every_windows_grab_is_unseen_by_itself(monkeypatch, monitor):
    screen = object.__new__(w.WindowsScreen)  # the constructor needs Windows
    glow = FakeGlow([])
    screen.monitor, screen.glow = monitor, glow
    depths = []

    def grab(**area):
        depths.append(glow.depth)
        if len(depths) == 2:
            raise OSError("tela")
        return Image.new("RGB", (20, 10))

    monkeypatch.setattr(ImageGrab, "grab", grab)
    monkeypatch.setattr(w, "list_monitors", lambda: [(0, 0, 20, 10), (-20, 0, 0, 10)])
    assert screen.grab()[1] == ((0, 0) if monitor == 1 else (-20, 0))
    with pytest.raises(OSError):
        screen.grab()
    screen.glow = None
    screen.grab()
    assert depths == [1, 1, 0] and glow.depth == 0


# ----------------------------------------------------------------- the glow's thread
class FakeWindow:
    """What is on the screen, and what a capture of it would show."""

    def __init__(self, can_exclude=True, can_blank=True):
        self.can_exclude, self.can_blank = can_exclude, can_blank
        self.opened = self.puts = 0
        self.release = threading.Event()  # what a call that hangs waits for
        self.hangs = ""
        self.is_open = self.lit = self.excluded = False
        self.log = []

    @property
    def captured(self):
        return self.is_open and self.lit and not self.excluded

    def open(self):
        self.opened += 1
        self.is_open, self.lit, self.excluded = True, False, False

    def close(self):
        self.is_open = False

    def cursor(self):
        return -300, 40

    def put(self, x, y, strength):
        assert (x, y) == (-300, 40) and 0 <= strength <= 1
        self.puts += 1
        self.lit = True
        return True

    def blank(self):
        self.log.append("blank")
        self.lit = self.lit and not self.can_blank
        return self.can_blank

    def exclude(self, on):
        self.log.append(("exclude", on))
        if self.can_exclude is None:
            raise AttributeError("SetWindowDisplayAffinity")
        self.excluded = on and self.can_exclude
        return self.can_exclude

    def flush(self):
        self.log.append("flush")
        self.hang("flush")

    def pump(self):
        self.hang("pump")

    def hang(self, name):
        if self.hangs == name:
            self.release.wait(20)


@pytest.fixture
def lit():
    """A glow that is on, over a fake window made with these arguments."""
    made = []

    def make(**kw):
        window = FakeWindow(**kw)
        glow = CursorGlow(window)
        made.append(glow)
        glow.show()
        wait_until(lambda: glow._lit)
        return glow, window

    yield make
    for glow in made:
        glow._window.release.set()
        glow.close()


def test_it_has_a_window_only_while_it_is_on(lit):
    glow, window = lit()
    glow.hide()
    wait_until(lambda: not window.is_open)
    puts = window.puts
    time.sleep(0.05)
    assert window.puts == puts  # asleep
    glow.show()
    wait_until(lambda: window.captured)
    assert window.opened == 2
    glow.close()
    assert not window.is_open and not glow._thread.is_alive()
    glow.show()  # closed for good
    assert window.opened == 2


def test_unseen_excludes_it_from_captures_once_even_nested_or_on_an_error(lit):
    glow, window = lit()
    with pytest.raises(OSError):
        with glow.unseen():
            with glow.unseen():
                assert not window.captured
            puts = window.puts
            wait_until(lambda: window.puts > puts)  # it goes on following the cursor
            assert not window.captured and window.lit
            raise OSError("tela")
    assert window.log == [("exclude", True), "flush", ("exclude", False)]
    assert window.captured


@pytest.mark.parametrize("can_exclude", [False, None])
def test_it_is_hidden_for_the_capture_where_it_cannot_be_excluded(lit, can_exclude):
    glow, window = lit(can_exclude=can_exclude)
    with glow.unseen():
        puts = window.puts
        assert not window.captured and window.log[-2:] == ["blank", "flush"]
        time.sleep(0.06)
        assert not window.captured and window.puts == puts
    wait_until(lambda: window.captured)  # back
    assert glow.error is None


def test_it_is_given_up_where_it_cannot_be_kept_out_of_a_capture(lit):
    glow, window = lit(can_exclude=False, can_blank=False)
    with glow.unseen():
        assert not window.is_open
    assert glow.error
    glow.show()
    time.sleep(0.05)
    assert window.opened == 1


def flush_threads():
    return [t for t in threading.enumerate() if t.name == "planador-glow-flush"]


def test_a_flush_that_never_returns_costs_one_short_wait_and_the_glow(lit):
    before = len(flush_threads())
    glow, window = lit()
    window.hangs = "flush"
    b, told = fake_backend(), []
    b.glow = glow
    t0 = time.monotonic()
    with glow.unseen():
        assert time.monotonic() - t0 < FLUSH_S + 0.3 <= 1.3  # one wait, and a short one
        assert not window.is_open
    assert window.log == [("exclude", True), "flush"]  # and it is not put back into captures
    settings = Settings(mode="drive", settle_min_s=0.0, settle_max_s=0.0)
    agent = Agent(b, ScriptedPlanner(['done "ok"\n']), "windows", settings=settings, sink=lambda *a: told.append(a))
    assert agent.run("x").status == "done"
    assert time.monotonic() - t0 < FLUSH_S + 0.9  # the task did not pay for it again
    assert window.opened == 1 and len(flush_threads()) - before == 1
    assert [kind for kind, _ in told].count("glow") == 1


def test_a_flush_that_never_returns_as_it_goes_out_is_the_end_of_it(lit):
    glow, window = lit()
    window.hangs = "flush"
    glow.hide()
    wait_until(lambda: glow.error)
    assert not window.is_open
    t0 = time.monotonic()
    with glow.unseen():
        pass
    glow.close()
    assert time.monotonic() - t0 < 0.3


def test_one_flush_thread_serves_every_capture_and_ends_with_the_glow(lit):
    before = set(flush_threads())
    glow, window = lit()
    for _ in range(5):
        with glow.unseen():
            pass
    (mine,) = set(flush_threads()) - before
    glow.close()
    mine.join(2)
    assert not mine.is_alive() and window.log.count("flush") == 6  # five captures and the closing


def test_a_flush_that_fails_reaches_nobody(lit):
    glow, window = lit()
    window.hang = lambda name: name == "flush" and fail(OSError("dwm"))
    with glow.unseen():
        assert not window.is_open
    assert glow.error


def test_a_window_whose_thread_is_stuck_is_made_transparent_on_close(lit):
    glow, window = lit()
    window.hangs = "pump"
    time.sleep(0.1)
    t0 = time.monotonic()
    glow.close()
    assert time.monotonic() - t0 < 1
    assert window.is_open and window.log == ["blank"] and not window.lit
    window.release.set()
    wait_until(lambda: not window.is_open)
    assert not window.lit  # not drawn again on its way out


def test_it_does_not_light_up_in_the_middle_of_a_capture():
    window = FakeWindow()
    glow = CursorGlow(window)
    try:
        with glow.unseen():
            glow.show()
            wait_until(lambda: window.is_open)
            time.sleep(0.06)
            assert not window.lit
        wait_until(lambda: window.captured)
    finally:
        glow.close()


def test_a_window_that_cannot_be_made_is_no_ones_problem():
    window = FakeWindow()
    window.open = lambda: fail(OSError("sem janela"))
    glow = CursorGlow(window)
    glow.show()
    wait_until(lambda: glow.error)
    with glow.unseen():
        pass
    glow.show()
    glow.hide()
    glow.close()
    assert glow.error == "OSError: sem janela"


def test_show_and_hide_do_not_wait_for_a_window_that_hangs(lit):
    glow, window = lit()
    with glow._lock:  # its thread, or a capture, is busy
        t0 = time.monotonic()
        glow.hide()
        glow.show()
        glow.hide()
        assert time.monotonic() - t0 < 0.1


def test_the_picture_is_soft_see_through_and_premultiplied():
    size = 210  # 150%
    pixels = glow_pixels(size)
    assert len(pixels) == size * size * 4
    blue, green, red, alpha = Image.frombytes("RGBA", (size, size), pixels).split()
    middle = size // 2
    row = [alpha.getpixel((x, middle)) for x in range(size)]
    assert row[0] == row[-1] == alpha.getpixel((0, 0)) == 0  # no visible edge
    assert 0.5 <= max(row) / 255 <= 0.6 and 0 < row[middle] < max(row)  # a ring brighter than the middle
    for plane in (blue, green, red):
        assert all(c <= a for c, a in zip(plane.tobytes(), alpha.tobytes()))


# --------------------------------------------------- the window's calls, on fake libraries
@pytest.fixture
def fake_windows(monkeypatch):
    """Windows libraries that record what they are asked."""
    libs = SimpleNamespace(**{name: MagicMock() for name in ("user32", "gdi32", "dwmapi", "shcore")}, build=EXCLUDE_BUILD)
    libs.dpi = {1: 96, 2: 144}  # monitor -> its scale; 1 is where x >= 0
    bits = ctypes.create_string_buffer(400 * 400 * 4)

    def new_bitmap(_dc, _header, _usage, out, *_rest):
        out._obj.value = ctypes.addressof(bits)
        return 77

    def dpi_of(monitor, _kind, across, _down):
        across._obj.value = libs.dpi[monitor.value]
        return 0

    libs.gdi32.CreateCompatibleDC.return_value = 55
    libs.gdi32.CreateDIBSection.side_effect = new_bitmap
    libs.shcore.GetDpiForMonitor.side_effect = dpi_of
    libs.user32.CreateWindowExW.return_value = 99
    libs.user32.MonitorFromPoint.side_effect = lambda point, _flags: 1 if point.x >= 0 else 2
    monkeypatch.setattr(ctypes, "WinDLL", lambda name, **kw: getattr(libs, name), raising=False)
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 5, raising=False)
    monkeypatch.setattr(sys, "getwindowsversion", lambda: SimpleNamespace(build=libs.build), raising=False)
    return libs


def test_its_size_follows_the_scale_of_the_monitor_under_the_cursor(fake_windows):
    window = GlowWindow()
    window.open()
    for x, size in ((10, 140), (-10, 210), (20, 140)):
        assert window.put(x, 300, 1.0)
        assert window._size == size
        _hwnd, _dc, corner, across = fake_windows.user32.UpdateLayeredWindow.call_args.args[:4]
        assert (corner._obj.x, corner._obj.y) == (x - size // 2, 300 - size // 2)
        assert (across._obj.x, across._obj.y) == (size, size)


def test_exclusion_is_not_trusted_before_windows_10_2004(fake_windows):
    window = GlowWindow()
    window.open()
    ask = fake_windows.user32.SetWindowDisplayAffinity
    fake_windows.build = 19040  # there it says yes and captures a black box
    assert window.exclude(True) is False and not ask.called
    fake_windows.build = 19041
    assert window.exclude(True) is True
    ask.assert_called_once_with(99, 0x11)
    ask.return_value = 0
    assert window.exclude(True) is False


def test_putting_it_back_on_top_moves_and_activates_nothing(fake_windows):
    window = GlowWindow()
    window.open()
    window.put(10, 10, 1.0)
    window.put(10, 10, 1.0)
    (hwnd, after, *_box, flags) = fake_windows.user32.SetWindowPos.call_args.args
    assert (hwnd, after.value) == (99, w.HANDLE(-1).value) and flags == 0x1 | 0x2 | 0x10  # NOSIZE, NOMOVE, NOACTIVATE


def test_a_window_that_cannot_be_made_leaves_nothing_behind(fake_windows):
    fake_windows.user32.CreateWindowExW.return_value = None
    glow = CursorGlow()
    glow.show()
    wait_until(lambda: glow._over)
    glow.close()
    fake_windows.gdi32.DeleteDC.assert_called_once_with(55)
    assert "CreateWindowExW" in glow.error


# ------------------------------------------------------------------- command line
@pytest.mark.parametrize("command", [["chat"], ["run", "x"], ["hotkey"]])
def test_no_glow_option(command):
    parse = cli.build_parser().parse_args
    assert cli.settings_from(parse([*command, "--live"])).glow is True
    assert cli.settings_from(parse([*command, "--live", "--no-glow"])).glow is False


# -------------------------------------------------------------------- real Windows
@pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")
def test_the_windows_backend_has_one_glow_for_the_loop_and_the_screen():
    backend = w.windows_backend()
    assert isinstance(backend.glow, CursorGlow) and backend.screen.glow is backend.glow
    assert backend.glow._thread is None  # nothing runs before the first live task
    backend.close()


def white_window(x, y, size):
    """A plain white window of our own, on top, centred on this point."""
    u = ctypes.WinDLL("user32")
    u.CreateWindowExW.argtypes = [w.DWORD, ctypes.c_wchar_p, ctypes.c_wchar_p, w.DWORD, *[ctypes.c_int] * 4, *[w.HANDLE] * 4]
    u.CreateWindowExW.restype = w.HANDLE
    u.DestroyWindow.argtypes = [w.HANDLE]
    # no activation, no taskbar, topmost; popup, SS_WHITERECT
    args = (0x8000088, "Static", None, 0x80000006, x - size // 2, y - size // 2, size, size)
    hwnd = u.CreateWindowExW(*args, None, None, None, None)
    u.ShowWindow.argtypes = [w.HANDLE, ctypes.c_int]
    u.ShowWindow(hwnd, 8)  # created already visible, it would become the active window
    return u, hwnd


@pytest.mark.skipif(sys.platform != "win32", reason="needs Windows")
def test_the_real_window_stays_out_of_captures_and_out_of_the_way():
    """About a second on the main monitor. The pictures stay in memory."""
    w.ensure_dpi_aware()
    left, top, right, bottom = w.list_monitors()[0]
    x, y = (left + right) // 2, (top + bottom) // 2
    window = GlowWindow()
    u, paper = white_window(x, y, 500)
    u.GetWindowDisplayAffinity.argtypes = [w.HANDLE, ctypes.POINTER(w.DWORD)]
    u.GetActiveWindow.restype = w.HANDLE

    def picture():
        window.pump()
        window.flush()
        window.flush()
        return ImageGrab.grab(bbox=(x - 60, y - 60, x + 60, y + 60)).convert("RGB")

    def affinity():
        value = w.DWORD()
        assert u.GetWindowDisplayAffinity(window._hwnd, ctypes.byref(value))
        return value.value

    white = ((255, 255),) * 3
    window.open()
    try:
        began = time.monotonic()
        assert window.put(x, y, 1.0)
        assert picture().getextrema() != white  # other captures do see it
        half = window._size // 2
        assert w.window_rect(window._hwnd) == (x - half, y - half, x - half + window._size, y - half + window._size)
        assert w.window_at(x, y) != window._hwnd
        assert window._hwnd not in [hwnd for hwnd, _ in w.visible_windows()]

        if sys.getwindowsversion().build >= EXCLUDE_BUILD:
            assert window.exclude(True) and affinity() == 0x11
            assert picture().getextrema() == white
            assert window.exclude(False) and affinity() == 0
            assert picture().getextrema() != white
        assert window.blank()
        assert picture().getextrema() == white

        time.sleep(max(0.0, began + 0.6 - time.monotonic()))
        assert window.put(x, y, 1.0) and window._raised > began  # back on top of what opened since
        window.pump()
        assert picture().getextrema() != white
        assert not u.GetActiveWindow()  # neither window took the focus, not even within this thread
        assert w.foreground_window() not in (window._hwnd, paper)
    finally:
        window.close()
        u.DestroyWindow(paper)
