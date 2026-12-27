"""Linux backend for X11 sessions (Xorg, Xvfb), with ctypes on libX11 and libXtst.

It exists mainly so that the whole loop can be tested end to end on a virtual
screen. It does not work on a native Wayland session.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import os
import threading
import time

from PIL import ImageGrab

from .base import Backend, UserEvent

KeySym = ctypes.c_ulong
Window = ctypes.c_ulong

NAMED_KEYSYMS = {
    "enter": 0xFF0D,
    "tab": 0xFF09,
    "esc": 0xFF1B,
    "space": 0x0020,
    "backspace": 0xFF08,
    "delete": 0xFFFF,
    "insert": 0xFF63,
    "up": 0xFF52,
    "down": 0xFF54,
    "left": 0xFF51,
    "right": 0xFF53,
    "home": 0xFF50,
    "end": 0xFF57,
    "pageup": 0xFF55,
    "pagedown": 0xFF56,
    "capslock": 0xFFE5,
    "printscreen": 0xFF61,
    "menu": 0xFF67,
    "ctrl": 0xFFE3,
    "alt": 0xFFE9,
    "shift": 0xFFE1,
    "win": 0xFFEB,
}
NAMED_KEYSYMS.update({f"f{i}": 0xFFBE + i - 1 for i in range(1, 25)})
BUTTON_NUMBERS = {"left": 1, "middle": 2, "right": 3}
OURS_WINDOW_S = 0.35  # how long after the agent's own event the same event is taken as its own


def char_keysym(ch: str) -> int:
    cp = ord(ch)
    if ch == "\n" or ch == "\r":
        return NAMED_KEYSYMS["enter"]
    if ch == "\t":
        return NAMED_KEYSYMS["tab"]
    if 0x20 <= cp <= 0x7E or 0xA0 <= cp <= 0xFF:
        return cp
    return 0x01000000 | cp


class _X:
    """One connection to the X server."""

    def __init__(self, display: str | None = None):
        name = display or os.environ.get("DISPLAY")
        if not name:
            raise RuntimeError("no DISPLAY: the X11 backend needs an X server")
        x11 = ctypes.util.find_library("X11")
        xtst = ctypes.util.find_library("Xtst")
        if not x11 or not xtst:
            raise RuntimeError("libX11 and libXtst are needed for the X11 backend")
        self.name = name
        self.lib = x = ctypes.CDLL(x11)
        self.tst = t = ctypes.CDLL(xtst)
        D = ctypes.c_void_p
        x.XOpenDisplay.restype = D
        x.XOpenDisplay.argtypes = [ctypes.c_char_p]
        x.XCloseDisplay.argtypes = [D]
        x.XDefaultScreen.argtypes = [D]
        x.XDefaultRootWindow.restype = Window
        x.XDefaultRootWindow.argtypes = [D]
        x.XDisplayWidth.argtypes = [D, ctypes.c_int]
        x.XDisplayHeight.argtypes = [D, ctypes.c_int]
        x.XFlush.argtypes = [D]
        x.XSync.argtypes = [D, ctypes.c_int]
        x.XKeysymToKeycode.restype = ctypes.c_ubyte
        x.XKeysymToKeycode.argtypes = [D, KeySym]
        x.XDisplayKeycodes.argtypes = [D, ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int)]
        x.XGetKeyboardMapping.restype = ctypes.POINTER(KeySym)
        x.XGetKeyboardMapping.argtypes = [D, ctypes.c_ubyte, ctypes.c_int, ctypes.POINTER(ctypes.c_int)]
        x.XChangeKeyboardMapping.argtypes = [D, ctypes.c_int, ctypes.c_int, ctypes.POINTER(KeySym), ctypes.c_int]
        x.XFree.argtypes = [ctypes.c_void_p]
        x.XQueryPointer.argtypes = [
            D,
            Window,
            ctypes.POINTER(Window),
            ctypes.POINTER(Window),
            ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_uint),
        ]
        x.XQueryKeymap.argtypes = [D, ctypes.c_char * 32]
        t.XTestFakeMotionEvent.argtypes = [D, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_ulong]
        t.XTestFakeButtonEvent.argtypes = [D, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong]
        t.XTestFakeKeyEvent.argtypes = [D, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong]
        self.dpy = x.XOpenDisplay(name.encode())
        if not self.dpy:
            raise RuntimeError(f"cannot open X display {name}")
        self.screen = x.XDefaultScreen(self.dpy)
        self.root = x.XDefaultRootWindow(self.dpy)

    def size(self) -> tuple[int, int]:
        return self.lib.XDisplayWidth(self.dpy, self.screen), self.lib.XDisplayHeight(self.dpy, self.screen)

    def pointer(self) -> tuple[int, int, int]:
        """x, y and the button/modifier mask."""
        r, c = Window(), Window()
        rx, ry, wx, wy = ctypes.c_int(), ctypes.c_int(), ctypes.c_int(), ctypes.c_int()
        mask = ctypes.c_uint()
        self.lib.XQueryPointer(
            self.dpy, self.root, ctypes.byref(r), ctypes.byref(c), ctypes.byref(rx), ctypes.byref(ry),
            ctypes.byref(wx), ctypes.byref(wy), ctypes.byref(mask),
        )  # fmt: skip
        return rx.value, ry.value, mask.value

    def keys_down(self) -> set[int]:
        buf = (ctypes.c_char * 32)()
        self.lib.XQueryKeymap(self.dpy, buf)
        down = set()
        for i, byte in enumerate(buf.raw):
            if byte:
                for bit in range(8):
                    if byte & (1 << bit):
                        down.add(i * 8 + bit)
        return down

    def sync(self) -> None:
        self.lib.XSync(self.dpy, 0)

    def close(self) -> None:
        if self.dpy:
            self.lib.XCloseDisplay(self.dpy)
            self.dpy = None


class _Ours:
    """What the agent itself posted lately, so the monitor can tell it from the user."""

    def __init__(self):
        self.lock = threading.Lock()
        self.keys: dict[int, float] = {}  # keycode -> time of the agent's last press or release
        self.buttons_t = 0.0
        self.pointer_t = 0.0
        self.pointer_at: tuple[int, int] | None = None

    def key(self, keycode: int) -> None:
        with self.lock:
            self.keys[keycode] = time.monotonic()

    def is_key(self, keycode: int) -> bool:
        with self.lock:
            t = self.keys.get(keycode)
        return t is not None and time.monotonic() - t < OURS_WINDOW_S


class X11Screen:
    def __init__(self, display: str | None = None):
        self.display = display or os.environ.get("DISPLAY")

    def grab(self):
        return ImageGrab.grab(xdisplay=self.display).convert("RGB"), (0, 0)


class X11Input:
    def __init__(self, display: str | None = None, ours: _Ours | None = None, char_pause_s: float = 0.004):
        self.x = _X(display)
        self.ours = ours or _Ours()
        self.char_pause_s = char_pause_s
        self._lock = threading.RLock()
        self._scratch: int | None = None
        self._load_keymap()

    # ------------------------------------------------------------------ keymap
    def _load_keymap(self) -> None:
        lo, hi = ctypes.c_int(), ctypes.c_int()
        self.x.lib.XDisplayKeycodes(self.x.dpy, ctypes.byref(lo), ctypes.byref(hi))
        per = ctypes.c_int()
        count = hi.value - lo.value + 1
        syms = self.x.lib.XGetKeyboardMapping(self.x.dpy, lo.value, count, ctypes.byref(per))
        self._map: dict[int, tuple[int, int]] = {}  # keysym -> (keycode, level 0 or 1)
        empty: list[int] = []
        for i in range(count):
            row = [syms[i * per.value + j] for j in range(per.value)]
            code = lo.value + i
            if not any(row):
                empty.append(code)
            for level in (0, 1):
                if level < len(row) and row[level] and row[level] not in self._map:
                    self._map[row[level]] = (code, level)
        self.x.lib.XFree(syms)
        if self._scratch is None and empty:
            self._scratch = empty[-1]
        self._scratch_sym = 0

    def _keycode_for(self, keysym: int) -> tuple[int, int]:
        """(keycode, level) that produces `keysym`; maps a spare keycode to it when the layout has none."""
        hit = self._map.get(keysym)
        if hit:
            return hit
        if self._scratch is None:
            raise ValueError("no spare keycode to type this character")
        if self._scratch_sym != keysym:
            arr = (KeySym * 1)(keysym)
            self.x.lib.XChangeKeyboardMapping(self.x.dpy, self._scratch, 1, arr, 1)
            self.x.sync()
            self._scratch_sym = keysym
            time.sleep(0.03)  # let clients read the new mapping
        return self._scratch, 0

    # ------------------------------------------------------------------- input
    def _open(self) -> None:
        if not self.x.dpy:
            raise RuntimeError("the X11 input was closed")

    def _key_event(self, keycode: int, down: bool) -> None:
        self._open()
        self.ours.key(keycode)
        self.x.tst.XTestFakeKeyEvent(self.x.dpy, keycode, 1 if down else 0, 0)
        self.x.sync()

    def move(self, x: int, y: int) -> None:
        with self._lock:
            self._open()
            with self.ours.lock:
                self.ours.pointer_at = (x, y)
                self.ours.pointer_t = time.monotonic()
            self.x.tst.XTestFakeMotionEvent(self.x.dpy, -1, x, y, 0)
            self.x.sync()

    def button(self, name: str, down: bool) -> None:
        with self._lock:
            self._open()
            with self.ours.lock:
                self.ours.buttons_t = time.monotonic()
            self.x.tst.XTestFakeButtonEvent(self.x.dpy, BUTTON_NUMBERS[name], 1 if down else 0, 0)
            self.x.sync()

    def scroll(self, notches_x: int, notches_y: int) -> None:
        with self._lock:
            self._open()
            for n, pos, neg in ((notches_y, 5, 4), (notches_x, 7, 6)):
                number = pos if n > 0 else neg
                for _ in range(abs(n)):
                    with self.ours.lock:
                        self.ours.buttons_t = time.monotonic()
                    self.x.tst.XTestFakeButtonEvent(self.x.dpy, number, 1, 0)
                    self.x.tst.XTestFakeButtonEvent(self.x.dpy, number, 0, 0)
                    self.x.sync()
                    time.sleep(0.01)

    def key(self, name: str, down: bool) -> None:
        with self._lock:
            keysym = NAMED_KEYSYMS.get(name)
            if keysym is None:
                if len(name) != 1:
                    raise ValueError(f"unknown key {name!r}")
                keysym = char_keysym(name)
            code, level = self._keycode_for(keysym)
            shift = self._map[NAMED_KEYSYMS["shift"]][0] if level == 1 else None
            if down and shift is not None:
                self._key_event(shift, True)
            self._key_event(code, down)
            if not down and shift is not None:
                self._key_event(shift, False)

    def type_text(self, text: str) -> None:
        with self._lock:
            shift_code = self._map[NAMED_KEYSYMS["shift"]][0]
            for ch in text:
                code, level = self._keycode_for(char_keysym(ch))
                if level == 1:
                    self._key_event(shift_code, True)
                self._key_event(code, True)
                self._key_event(code, False)
                if level == 1:
                    self._key_event(shift_code, False)
                time.sleep(self.char_pause_s)

    def pointer(self) -> tuple[int, int]:
        with self._lock:
            self._open()
            x, y, _ = self.x.pointer()
            return x, y

    def close(self) -> None:
        with self._lock:
            if not self.x.dpy:
                return
            if self._scratch is not None and self._scratch_sym:
                arr = (KeySym * 1)(0)
                self.x.lib.XChangeKeyboardMapping(self.x.dpy, self._scratch, 1, arr, 1)
                self.x.sync()
            self.x.close()


class X11Monitor:
    """Polls the keyboard and pointer state; what the agent itself posted lately is not the user's."""

    def __init__(self, display: str | None = None, ours: _Ours | None = None):
        self.display = display
        self.ours = ours or _Ours()
        self.x: _X | None = None
        self._keys: set[int] = set()
        self._pos: tuple[int, int] | None = None
        self._buttons = 0
        self._esc = 0

    def start(self) -> None:
        if self.x is None:
            self.x = _X(self.display)
            self._esc = self.x.lib.XKeysymToKeycode(self.x.dpy, NAMED_KEYSYMS["esc"])
            self._keys = self.x.keys_down()
            x, y, mask = self.x.pointer()
            self._pos, self._buttons = (x, y), mask & 0x1F00

    def stop(self) -> None:
        if self.x is not None:
            self.x.close()
            self.x = None

    def poll(self) -> list[UserEvent]:
        if self.x is None:
            return []
        now = time.monotonic()
        events: list[UserEvent] = []
        keys = self.x.keys_down()
        for code in keys - self._keys:
            if self.ours.is_key(code):
                continue
            events.append(UserEvent("esc" if code == self._esc else "activity", now))
        self._keys = keys
        x, y, mask = self.x.pointer()
        buttons = mask & 0x1F00
        with self.ours.lock:
            ours_at, ours_t, buttons_t = self.ours.pointer_at, self.ours.pointer_t, self.ours.buttons_t
        if (x, y) != self._pos:
            if not (ours_at == (x, y) or now - ours_t < OURS_WINDOW_S):
                events.append(UserEvent("move", now))
            self._pos = (x, y)
        if buttons & ~self._buttons and now - buttons_t >= OURS_WINDOW_S:
            events.append(UserEvent("mouse", now))
        self._buttons = buttons
        return events


def x11_backend(display: str | None = None) -> Backend:
    ours = _Ours()
    return Backend("x11", X11Screen(display), X11Input(display, ours), X11Monitor(display, ours))
