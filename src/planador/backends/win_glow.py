"""The glow around the mouse cursor while Planador works on a task.

A small click-through window follows the real cursor from its own thread. It
is decoration: nothing here raises into a task or makes it wait for long, and
`unseen()` keeps it out of the screenshots Claude gets.
"""

from __future__ import annotations

import ctypes
import math
import sys
import threading
import time
from contextlib import contextmanager

from .windows import DWORD, HANDLE, LONG, MSG, POINT, UINT, WORD

SIZE_PX = 140  # across, at 100% scale
FRAME_S = 1 / 60
FADE_S = 0.25
BREATH_S = 2.8  # one breath, between BREATH_LOW and full strength
BREATH_LOW = 0.78
# The longest a capture waits for the screen to be redrawn; normally 1 to 3 ms. Paid once at
# most (the glow then goes off for good), so it leaves room for a PC busy recording video.
FLUSH_S = 1.0

WS_POPUP = 0x80000000
# layered, click-through, never activated, not in the taskbar, on top
EX_STYLE = 0x80000 | 0x20 | 0x8000000 | 0x80 | 0x8
SW_SHOWNA = 8
WDA_EXCLUDEFROMCAPTURE = 0x11
EXCLUDE_BUILD = 19041  # before Windows 10 2004 the same call answers "ok" and captures a black box


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", DWORD), ("biWidth", LONG), ("biHeight", LONG), ("biPlanes", WORD), ("biBitCount", WORD),
        ("biCompression", DWORD), ("biSizeImage", DWORD), ("biXPelsPerMeter", LONG), ("biYPelsPerMeter", LONG),
        ("biClrUsed", DWORD), ("biClrImportant", DWORD),
    ]  # fmt: skip


class BLENDFUNCTION(ctypes.Structure):
    _fields_ = [(name, ctypes.c_ubyte) for name in ("BlendOp", "BlendFlags", "SourceConstantAlpha", "AlphaFormat")]


def _look(r: float) -> tuple[float, float, float, float]:
    """(red, green, blue, opacity), each 0 to 1, at `r` of the way from the centre to the edge."""
    ring = math.exp(-(((r - 0.45) / 0.07) ** 2))
    fall = (1 - r) ** 2 * (1 + 2 * r)
    return 1.0, 0.44 + 0.16 * ring, 0.05 + 0.10 * ring, 0.40 * fall + 0.34 * ring


def glow_pixels(size: int) -> bytes:
    """The glow, `size` pixels across: rows of BGRA, the colours already multiplied by the opacity."""
    from PIL import Image

    distance = Image.radial_gradient("L").resize((size, size), Image.Resampling.BICUBIC)
    looks = [_look(min(1.0, i / 181)) for i in range(256)]  # it is 181 at the edge, 255 only in the corners
    planes = [distance.point([round(255 * look[c] * look[3]) for look in looks]) for c in (2, 1, 0)]
    planes.append(distance.point([round(255 * look[3]) for look in looks]))
    return Image.merge("RGBA", planes).tobytes()


class GlowWindow:
    """The window itself: the thin layer of real API calls. The thread that
    opens it must pump and close it; the other calls work from any thread."""

    def __init__(self):
        self._hwnd = self._dc = self._bitmap = self._monitor = None
        self._size = 0

    def open(self) -> None:
        # libraries of its own, so these prototypes do not touch those of windows.libs()
        u = self._u = ctypes.WinDLL("user32", use_last_error=True)
        g = self._g = ctypes.WinDLL("gdi32")
        self._dwm = ctypes.WinDLL("dwmapi")
        u.CreateWindowExW.argtypes = [DWORD, ctypes.c_wchar_p, ctypes.c_wchar_p, DWORD, *[ctypes.c_int] * 4, *[HANDLE] * 4]
        u.CreateWindowExW.restype = HANDLE
        u.UpdateLayeredWindow.argtypes = [
            HANDLE, HANDLE, ctypes.POINTER(POINT), ctypes.POINTER(POINT), HANDLE, ctypes.POINTER(POINT), DWORD,
            ctypes.POINTER(BLENDFUNCTION), DWORD,
        ]  # fmt: skip  (a SIZE is laid out like a POINT)
        u.ShowWindow.argtypes = [HANDLE, ctypes.c_int]
        u.DestroyWindow.argtypes = [HANDLE]
        u.SetWindowPos.argtypes = [HANDLE, HANDLE, *[ctypes.c_int] * 4, UINT]
        u.SetWindowDisplayAffinity.argtypes = [HANDLE, DWORD]
        u.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
        u.MonitorFromPoint.argtypes = [POINT, DWORD]
        u.MonitorFromPoint.restype = HANDLE
        u.PeekMessageW.argtypes = [ctypes.POINTER(MSG), HANDLE, UINT, UINT, UINT]
        u.DispatchMessageW.argtypes = [ctypes.POINTER(MSG)]
        g.CreateCompatibleDC.argtypes = [HANDLE]
        g.CreateCompatibleDC.restype = HANDLE
        g.CreateDIBSection.argtypes = [
            HANDLE, ctypes.POINTER(BITMAPINFOHEADER), UINT, ctypes.POINTER(ctypes.c_void_p), HANDLE, DWORD,
        ]  # fmt: skip
        g.CreateDIBSection.restype = HANDLE
        g.SelectObject.argtypes = [HANDLE, HANDLE]
        g.SelectObject.restype = HANDLE
        g.DeleteObject.argtypes = g.DeleteDC.argtypes = [HANDLE]
        self._size, self._monitor, self._shown, self._raised = 0, None, False, 0.0
        self._dc = g.CreateCompatibleDC(None)
        self._first = None  # what the DC held before our bitmap
        # no title, and a system class that lets the mouse through by itself
        self._hwnd = u.CreateWindowExW(EX_STYLE, "Static", None, WS_POPUP, 0, 0, 1, 1, None, None, None, None)
        if not self._hwnd or not self._dc:
            raise OSError(f"CreateWindowExW: {ctypes.get_last_error()}")

    def close(self) -> None:
        if self._hwnd:
            self._u.DestroyWindow(self._hwnd)
            self._hwnd = None
        if self._bitmap:
            self._g.SelectObject(self._dc, self._first)
            self._g.DeleteObject(self._bitmap)
            self._bitmap = None
        if self._dc:
            self._g.DeleteDC(self._dc)
            self._dc = None

    def cursor(self) -> tuple[int, int] | None:
        p = POINT()
        return (p.x, p.y) if self._u.GetCursorPos(ctypes.byref(p)) else None

    def _fit(self, x: int, y: int) -> None:
        """Draw the glow in the size for the monitor at this point, when it is another one."""
        monitor = self._u.MonitorFromPoint(POINT(x, y), 2)  # the nearest one
        if monitor == self._monitor:
            return
        self._monitor = monitor
        dpi, same = UINT(96), UINT(96)
        try:
            ctypes.WinDLL("shcore").GetDpiForMonitor(HANDLE(monitor), 0, ctypes.byref(dpi), ctypes.byref(same))
        except (AttributeError, OSError):
            pass
        size = round(SIZE_PX * dpi.value / 96)
        if size == self._size:
            return
        header = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), size, -size, 1, 32)  # top row first
        bits = ctypes.c_void_p()
        bitmap = self._g.CreateDIBSection(None, ctypes.byref(header), 0, ctypes.byref(bits), None, 0)
        if not bitmap:
            raise OSError("CreateDIBSection")
        pixels = glow_pixels(size)
        ctypes.memmove(bits, pixels, len(pixels))
        before = self._g.SelectObject(self._dc, bitmap)
        if self._bitmap:
            self._g.DeleteObject(self._bitmap)
        else:
            self._first = before
        self._bitmap, self._size = bitmap, size

    def put(self, x: int, y: int, strength: float) -> bool:
        """Show it centred on this point of the desktop."""
        self._fit(x, y)
        self._corner = POINT(x - self._size // 2, y - self._size // 2)
        ok = self._update(round(255 * strength))
        now = time.monotonic()
        if not self._shown:
            self._u.ShowWindow(self._hwnd, SW_SHOWNA)
            self._shown = True
        elif now - self._raised > 0.5:  # above menus that opened since; no move, no size, no activation
            self._u.SetWindowPos(self._hwnd, HANDLE(-1), 0, 0, 0, 0, 0x1 | 0x2 | 0x10)
            self._raised = now
        return ok

    def blank(self) -> bool:
        """Fully transparent, until the next put()."""
        return self._update(0)

    def _update(self, alpha: int) -> bool:
        blend = BLENDFUNCTION(0, 0, alpha, 1)  # AC_SRC_OVER, AC_SRC_ALPHA
        return bool(
            self._u.UpdateLayeredWindow(
                self._hwnd, None, ctypes.byref(self._corner), ctypes.byref(POINT(self._size, self._size)),
                self._dc, ctypes.byref(POINT(0, 0)), 0, ctypes.byref(blend), 2,
            )
        )  # fmt: skip

    def exclude(self, on: bool) -> bool:
        """Leave it out of every capture of the screen; the user still sees it."""
        if sys.getwindowsversion().build < EXCLUDE_BUILD:
            return False
        return bool(self._u.SetWindowDisplayAffinity(self._hwnd, WDA_EXCLUDEFROMCAPTURE if on else 0))

    def flush(self) -> None:
        """Wait until the screen shows what was asked for. Has no time limit of its own."""
        if self._dwm.DwmFlush() != 0:
            time.sleep(0.05)

    def pump(self) -> None:
        msg = MSG()
        while self._u.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
            self._u.DispatchMessageW(ctypes.byref(msg))


class TimedCall:
    """Makes the same call again and again on one thread of its own, and waits at
    most FLUSH_S for it. After one that was late there are no more calls."""

    def __init__(self, call):
        self._call = call
        self._ask, self._done = threading.Event(), threading.Event()
        self._thread: threading.Thread | None = None
        self._ok = True
        self._over = False

    def __call__(self) -> bool:
        if self._over:
            return False
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="planador-glow-flush", daemon=True)
            self._thread.start()
        self._done.clear()
        self._ask.set()
        if not self._done.wait(FLUSH_S):
            self.close()
            return False
        return self._ok

    def close(self) -> None:
        self._over = True
        self._ask.set()

    def _run(self) -> None:
        while True:
            self._ask.wait()
            self._ask.clear()
            if self._over:
                return
            try:
                self._call()
            except Exception:  # noqa: BLE001 - then nobody knows what the screen shows
                self._ok = False
            self._done.set()


class CursorGlow:
    """show() and hide() only leave a note for the glow's thread and return at
    once. That thread has a window only while the glow is on; otherwise it sleeps."""

    def __init__(self, window=None):
        self.error: str | None = None  # why it gave up; whoever tells the user clears it
        self._window = window if window is not None else GlowWindow()
        self._flush = TimedCall(self._window.flush)
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self._wanted = False
        self._over = False  # closed, or failed: it does not come back
        self._lock = threading.Lock()  # for the window's calls and what follows
        self._depth = 0  # unseen() blocks open
        self._excluded = False  # the window is left out of captures
        self._lit = False  # the window may be on the screen

    def show(self) -> None:
        if self._over:
            return
        self._wanted = True
        self._wake.set()
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="planador-glow", daemon=True)
            self._thread.start()

    def hide(self) -> None:
        self._wanted = False

    def close(self) -> None:
        self._over = True
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout=0.5)
            # its thread is stuck: the window stays, so at least nothing of it shows
            if self._thread.is_alive() and self._lock.acquire(timeout=0.05):
                try:
                    if self._lit and self._worked(self._window.blank):
                        self._lit = False
                finally:
                    self._lock.release()
        self._flush.close()

    @contextmanager
    def unseen(self):
        """No capture of the screen taken inside shows the glow. Can be nested."""
        try:
            if not self._cover():
                self.error = "não consegui tirá-lo da captura de tela"
                self.close()  # better no glow than one in Claude's screenshot
            yield
        finally:
            self._uncover()

    def _cover(self) -> bool:
        with self._lock:
            self._depth += 1  # from here on the thread does not light a window that captures see
            if not self._lit or self._excluded:
                return True
            self._excluded = self._worked(self._window.exclude, True)
            if not self._excluded:
                if not self._worked(self._window.blank):
                    return False
                self._lit = False
            return self._worked(self._flush)

    def _uncover(self) -> None:
        with self._lock:
            self._depth = max(0, self._depth - 1)
            if self._depth == 0 and self._excluded and not self._over:
                self._worked(self._window.exclude, False)
                self._excluded = False

    @staticmethod
    def _worked(call, *args) -> bool:
        try:
            return bool(call(*args))
        except Exception:  # noqa: BLE001 - an API this Windows does not have
            return False

    # ------------------------------------------------------------ its own thread
    def _run(self) -> None:
        while not self._over:
            self._wake.wait()
            self._wake.clear()
            if self._wanted and not self._over:
                try:
                    self._shine()
                except Exception as exc:  # noqa: BLE001 - decoration: the task goes on without it
                    self.error = f"{type(exc).__name__}: {exc}"
                    self._over = True

    def _shine(self) -> None:
        """One window, from the fade in to the end of the fade out."""
        try:
            self._window.open()
            began = last = time.monotonic()
            level = 0.0
            while not self._over:
                now = time.monotonic()
                step, last = (now - last) / FADE_S, now
                level = min(1.0, level + step) if self._wanted else level - step
                if level < 0:
                    return
                breath = (1 + math.cos(2 * math.pi * (now - began) / BREATH_S)) / 2
                self._draw(level * (BREATH_LOW + (1 - BREATH_LOW) * breath))
                self._window.pump()
                time.sleep(FRAME_S)
        finally:
            with self._lock:
                self._lit = self._excluded = False
                self._window.close()
                if not self._flush() and not self._over:  # a capture might still show it
                    self.error = "o Windows não confirmou que ele saiu da tela"
                    self._over = True

    def _draw(self, strength: float) -> None:
        with self._lock:
            if self._over or (self._depth and not self._excluded):
                return
            at = self._window.cursor()
            if at is not None and self._window.put(*at, strength):
                self._lit = True
