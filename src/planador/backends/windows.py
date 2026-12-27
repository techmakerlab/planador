"""Windows backend: screenshots with Pillow, input with SendInput, the user's own
keys and mouse through low-level hooks. ctypes only, no extra packages.

The module imports on any OS: Windows libraries are loaded when a class is
created, and everything that only builds records (which INPUT structures a
command becomes, how a hook event is classified) is plain code, so it is
tested on Linux too. What cannot be tested off Windows is the thin layer of
real API calls; `planador selftest` exercises that on the user's machine.

Every event the agent posts carries OUR_TAG in dwExtraInfo, as in Freefall,
so the hooks can tell it from the user's input.
"""

from __future__ import annotations

import ctypes
import sys
import threading
import time
from contextlib import nullcontext

from .base import Backend, UserEvent, TypingBlocked

# Fixed-width types, so the structures have the Windows layout on any OS.
LONG = ctypes.c_int32
DWORD = ctypes.c_uint32
WORD = ctypes.c_uint16
UINT = ctypes.c_uint32
ULONG_PTR = ctypes.c_size_t
LRESULT = ctypes.c_ssize_t
WPARAM = ctypes.c_size_t
LPARAM = ctypes.c_ssize_t
HANDLE = ctypes.c_void_p

OUR_TAG = 0x504C4E44  # "PLND"

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_HWHEEL = 0x1000
MOUSEEVENTF_ABSOLUTE = 0x8000

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

WHEEL_DELTA = 120

WH_KEYBOARD_LL = 13
WH_MOUSE_LL = 14
WM_QUIT = 0x0012
WM_HOTKEY = 0x0312
WM_KEYDOWN = 0x0100
WM_SYSKEYDOWN = 0x0104
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_RBUTTONDOWN = 0x0204
WM_MBUTTONDOWN = 0x0207
WM_MOUSEWHEEL = 0x020A
WM_XBUTTONDOWN = 0x020B
WM_MOUSEHWHEEL = 0x020E
LLKHF_INJECTED = 0x10
LLMHF_INJECTED = 0x01
MOVE_THRESHOLD_PX = 8  # the user's pointer must travel this far to count as taking over

VK = {
    "enter": 0x0D,
    "tab": 0x09,
    "esc": 0x1B,
    "space": 0x20,
    "backspace": 0x08,
    "delete": 0x2E,
    "insert": 0x2D,
    "up": 0x26,
    "down": 0x28,
    "left": 0x25,
    "right": 0x27,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pagedown": 0x22,
    "capslock": 0x14,
    "printscreen": 0x2C,
    "menu": 0x5D,
    "ctrl": 0x11,
    "alt": 0x12,
    "shift": 0x10,
    "win": 0x5B,
}
VK.update({f"f{i}": 0x70 + i - 1 for i in range(1, 25)})
# Keys of the "extended" block: without the flag some apps read them as numpad keys.
EXTENDED = {"delete", "insert", "up", "down", "left", "right", "home", "end", "pageup", "pagedown", "win", "menu", "printscreen"}
# Punctuation on the US layout, used only when VkKeyScanW is not available.
OEM_VK = {";": 0xBA, "=": 0xBB, ",": 0xBC, "-": 0xBD, ".": 0xBE, "/": 0xBF, "`": 0xC0, "[": 0xDB, "\\": 0xDC, "]": 0xDD, "'": 0xDE}

BUTTON_FLAGS = {
    ("left", True): MOUSEEVENTF_LEFTDOWN,
    ("left", False): MOUSEEVENTF_LEFTUP,
    ("right", True): MOUSEEVENTF_RIGHTDOWN,
    ("right", False): MOUSEEVENTF_RIGHTUP,
    ("middle", True): MOUSEEVENTF_MIDDLEDOWN,
    ("middle", False): MOUSEEVENTF_MIDDLEUP,
}


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", LONG),
        ("dy", LONG),
        ("mouseData", DWORD),
        ("dwFlags", DWORD),
        ("time", DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", WORD),
        ("wScan", WORD),
        ("dwFlags", DWORD),
        ("time", DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", DWORD), ("wParamL", WORD), ("wParamH", WORD)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", DWORD), ("u", _INPUTUNION)]


class POINT(ctypes.Structure):
    _fields_ = [("x", LONG), ("y", LONG)]


class RECT(ctypes.Structure):
    _fields_ = [("left", LONG), ("top", LONG), ("right", LONG), ("bottom", LONG)]


class MONITORINFO(ctypes.Structure):
    _fields_ = [("cbSize", DWORD), ("rcMonitor", RECT), ("rcWork", RECT), ("dwFlags", DWORD)]


MONITORINFOF_PRIMARY = 0x1
MOUSEEVENTF_VIRTUALDESK = 0x4000
# GetSystemMetrics: the box around all monitors together
SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN, SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN = 76, 77, 78, 79
# windows that are the desktop or the taskbar, never "the app in front"
SHELL_CLASSES = ("Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd")

Rect = tuple  # (left, top, right, bottom), in desktop pixels


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("vkCode", DWORD), ("scanCode", DWORD), ("flags", DWORD), ("time", DWORD), ("dwExtraInfo", ULONG_PTR)]


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("pt", POINT), ("mouseData", DWORD), ("flags", DWORD), ("time", DWORD), ("dwExtraInfo", ULONG_PTR)]


class MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", HANDLE),
        ("message", UINT),
        ("wParam", WPARAM),
        ("lParam", LPARAM),
        ("time", DWORD),
        ("pt", POINT),
        ("lPrivate", DWORD),
    ]


# ------------------------------------------------------------------ pure builders
def absolute(x: int, y: int, width: int, height: int) -> tuple[int, int]:
    """Pixel (x, y) of the primary monitor as the 0..65535 values SendInput takes.
    Rounded up, so that Windows' own conversion back lands on the same pixel."""
    x = min(max(x, 0), width - 1)
    y = min(max(y, 0), height - 1)
    return (x * 65536 + width - 1) // width, (y * 65536 + height - 1) // height


def _mouse(flags: int, dx: int = 0, dy: int = 0, data: int = 0) -> INPUT:
    inp = INPUT()
    inp.type = INPUT_MOUSE
    inp.mi = MOUSEINPUT(dx, dy, data & 0xFFFFFFFF, flags, 0, OUR_TAG)
    return inp


def _key(vk: int, scan: int, flags: int) -> INPUT:
    inp = INPUT()
    inp.type = INPUT_KEYBOARD
    inp.ki = KEYBDINPUT(vk, scan, flags, 0, OUR_TAG)
    return inp


def move_input(x: int, y: int, width: int, height: int) -> INPUT:
    dx, dy = absolute(x, y, width, height)
    return _mouse(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE, dx, dy)


def move_input_virtual(x: int, y: int, virtual: Rect) -> INPUT:
    """Move to a desktop pixel that may be on any monitor. `virtual` is the box
    around all monitors; its corner can be negative (a monitor to the left of,
    or above, the main one)."""
    left, top, right, bottom = virtual
    dx, dy = absolute(x - left, y - top, right - left, bottom - top)
    return _mouse(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, dx, dy)


# ------------------------------------------------------------------ monitors
def order_monitors(found: list[tuple[Rect, bool]]) -> list[Rect]:
    """Monitor 1 is the main one; the others follow from left to right, top to bottom."""
    main = [r for r, primary in found if primary]
    rest = sorted((r for r, primary in found if not primary), key=lambda r: (r[0], r[1]))
    return main[:1] + rest + main[1:]


def pick_monitor(monitors: list[Rect], number: int) -> Rect:
    if not 1 <= number <= len(monitors):
        n = len(monitors)
        raise ValueError(
            f"--monitor {number}: este PC tem {n} monitor{'es' if n != 1 else ''} (use um número de 1 a {max(n, 1)})"
        )
    return monitors[number - 1]


def where_is_window(window: Rect, seen: Rect) -> str | None:
    """None when the middle of `window` is inside the monitor the agent sees;
    otherwise where the window is from there: "left", "right" or "other"."""
    cx, cy = (window[0] + window[2]) // 2, (window[1] + window[3]) // 2
    if seen[0] <= cx < seen[2] and seen[1] <= cy < seen[3]:
        return None
    if cx < seen[0]:
        return "left"
    if cx >= seen[2]:
        return "right"
    return "other"


def off_monitor_text(title: str, where: str) -> str:
    """What the planner is told when the window in front is on a monitor it cannot see."""
    title = " ".join(title.split())
    if len(title) > 60:
        title = title[:59] + "\u2026"
    key = "win+shift+right" if where == "left" else "win+shift+left"
    return (
        f'The window in front, "{title}", is on another monitor. You see one monitor only, so you cannot see it. '
        f"If the task needs that window, bring it to this monitor: press {key} while it is in front "
        "(if it does not arrive, press the same shortcut with the other arrow). "
        "Do not click its taskbar icon first: clicking the icon of the window in front minimizes it."
    )


def monitors_text(monitors: list[Rect], seen: int) -> str | None:
    """A line for the user when there is more than one monitor."""
    if len(monitors) < 2:
        return None
    parts = []
    for i, (left, top, right, bottom) in enumerate(monitors, 1):
        parts.append(f"{i}: {right - left}x{bottom - top}" + (" (principal)" if i == 1 else ""))
    return (
        f"Este PC tem {len(monitors)} monitores ({', '.join(parts)}). Eu só enxergo o {seen}; "
        "janelas nos outros ficam invisíveis para mim. --monitor N escolhe outro."
    )


def list_monitors() -> list[Rect]:
    """The monitors, in `order_monitors` order."""
    u, _ = libs()
    found: list[tuple[Rect, bool]] = []
    proc_type = ctypes.WINFUNCTYPE(ctypes.c_int, HANDLE, HANDLE, ctypes.POINTER(RECT), LPARAM)

    def each(hmon, _hdc, _rect, _data):
        info = MONITORINFO()
        info.cbSize = ctypes.sizeof(MONITORINFO)
        if u.GetMonitorInfoW(hmon, ctypes.byref(info)):
            r = info.rcMonitor
            found.append(((r.left, r.top, r.right, r.bottom), bool(info.dwFlags & MONITORINFOF_PRIMARY)))
        return 1

    callback = proc_type(each)
    u.EnumDisplayMonitors(None, None, callback, 0)
    return order_monitors(found)


def front_window_note(seen: Rect | None) -> str | None:
    """`off_monitor_text` for the window in front when it is not on the monitor
    the agent sees. Our own console, minimized windows, the desktop and the
    taskbar never count."""
    if not seen:
        return None
    u, k = libs()
    hwnd = u.GetForegroundWindow()
    if not hwnd or hwnd == k.GetConsoleWindow() or u.IsIconic(hwnd):
        return None
    name = ctypes.create_unicode_buffer(64)
    u.GetClassNameW(hwnd, name, 64)
    if name.value in SHELL_CLASSES:
        return None
    rect = RECT()
    if not u.GetWindowRect(hwnd, ctypes.byref(rect)):
        return None
    where = where_is_window((rect.left, rect.top, rect.right, rect.bottom), seen)
    if where is None:
        return None
    title = ctypes.create_unicode_buffer(256)
    u.GetWindowTextW(hwnd, title, 256)
    return off_monitor_text(title.value or name.value or "?", where)


def button_input(name: str, down: bool) -> INPUT:
    return _mouse(BUTTON_FLAGS[(name, down)])


def wheel_inputs(notches_x: int, notches_y: int) -> list[INPUT]:
    """Positive y scrolls down (the wheel turned towards the user), positive x right."""
    out = []
    if notches_y:
        out.append(_mouse(MOUSEEVENTF_WHEEL, data=-notches_y * WHEEL_DELTA))
    if notches_x:
        out.append(_mouse(MOUSEEVENTF_HWHEEL, data=notches_x * WHEEL_DELTA))
    return out


def key_vk(name: str, vk_scan=None) -> tuple[int, bool]:
    """(virtual key, needs shift) for a canonical key name. `vk_scan` is
    VkKeyScanW when on Windows: it knows where a character sits on the user's layout."""
    if name in VK:
        return VK[name], False
    if len(name) != 1:
        raise ValueError(f"unknown key {name!r}")
    if "a" <= name <= "z":
        return ord(name.upper()), False
    if "0" <= name <= "9":
        return ord(name), False
    if vk_scan is not None:
        res = vk_scan(name)
        if res not in (-1, 0xFFFF):
            return res & 0xFF, bool((res >> 8) & 1)
    if name in OEM_VK:
        return OEM_VK[name], False
    raise ValueError(f"no key for {name!r} on this keyboard")


def key_input(name: str, down: bool, vk_scan=None, map_scan=None) -> INPUT:
    vk, _ = key_vk(name, vk_scan)
    flags = (0 if down else KEYEVENTF_KEYUP) | (KEYEVENTF_EXTENDEDKEY if name in EXTENDED else 0)
    scan = map_scan(vk) if map_scan is not None else 0
    return _key(vk, scan & 0xFFFF, flags)


def text_inputs(text: str) -> list[list[INPUT]]:
    """One list of records per character: Unicode key events, so the text does
    not depend on the keyboard layout. Enter and Tab are real keys."""
    out: list[list[INPUT]] = []
    for ch in text:
        if ch == "\r":
            continue
        if ch == "\n":
            out.append([_key(VK["enter"], 0, 0), _key(VK["enter"], 0, KEYEVENTF_KEYUP)])
            continue
        if ch == "\t":
            out.append([_key(VK["tab"], 0, 0), _key(VK["tab"], 0, KEYEVENTF_KEYUP)])
            continue
        units = ch.encode("utf-16-le")
        records = []
        for i in range(0, len(units), 2):
            unit = int.from_bytes(units[i : i + 2], "little")
            records.append(_key(0, unit, KEYEVENTF_UNICODE))
            records.append(_key(0, unit, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP))
        out.append(records)
    return out


TYPE_MODES = ("unicode", "vk", "paste")
_VK_TYPED = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 ")


def vk_text_inputs(text: str, vk_scan, map_scan=None, caps_lock: bool = False) -> list[list[INPUT]]:
    """Like text_inputs, but unaccented letters, digits and the space go out as
    real key presses (with Shift where needed) instead of Unicode events.

    Some apps mishandle a fast run of Unicode events (Windows 11 Notepad
    repeats characters); real key presses take the ordinary keyboard path.
    Everything else stays a Unicode event, punctuation included: on layouts
    with dead keys (ABNT2, US-International) a pressed ' or ~ would wait to
    combine with the next letter. `vk_scan` is VkKeyScanW for the layout of the
    window in front; `caps_lock` flips Shift for letters."""
    out: list[list[INPUT]] = []
    shift_scan = map_scan(VK["shift"]) & 0xFFFF if map_scan is not None else 0
    for ch in text:
        res = vk_scan(ch) if ch in _VK_TYPED else -1
        state = (res >> 8) & 0xFF if res not in (-1, 0xFFFF) else 0xFF
        if state & ~1:  # not one keystroke on this layout, or it needs Ctrl/Alt
            out.extend(text_inputs(ch))
            continue
        vk = res & 0xFF
        shift = bool(state & 1)
        if caps_lock and ch.isalpha():
            shift = not shift
        scan = map_scan(vk) & 0xFFFF if map_scan is not None else 0
        records = [_key(vk, scan, 0), _key(vk, scan, KEYEVENTF_KEYUP)]
        if shift:
            records = [_key(VK["shift"], shift_scan, 0), *records, _key(VK["shift"], shift_scan, KEYEVENTF_KEYUP)]
        out.append(records)
    return out


def classify_key(wparam: int, vk: int, flags: int, extra: int) -> str | None:
    """What a keyboard hook event is: "esc", "activity", or None for the agent's
    own events, other injected input and key-ups."""
    if extra == OUR_TAG or flags & LLKHF_INJECTED:
        return None
    if wparam not in (WM_KEYDOWN, WM_SYSKEYDOWN):
        return None
    return "esc" if vk == VK["esc"] else "activity"


WM_KEYUP = 0x0101
WM_SYSKEYUP = 0x0105

# Keys that can be held to talk (push-to-talk), by the names the command line takes.
# The hook sees left and right modifiers as different keys.
HOLD_KEYS = {
    "rctrl": 0xA3,
    "lctrl": 0xA2,
    "rshift": 0xA1,
    "lshift": 0xA0,
    "ralt": 0xA5,
    "lalt": 0xA4,
    "rwin": 0x5C,
    "capslock": 0x14,
    "scrolllock": 0x91,
    "pause": 0x13,
    "menu": 0x5D,
    "insert": 0x2D,
}
HOLD_KEYS.update({f"f{i}": 0x70 + i - 1 for i in range(1, 25)})


def key_transition(wparam: int, vk: int, flags: int, extra: int) -> tuple[int, bool] | None:
    """(virtual key, is_down) for a key the user pressed or released; None for
    the agent's own events and other injected input."""
    if extra == OUR_TAG or flags & LLKHF_INJECTED:
        return None
    if wparam in (WM_KEYDOWN, WM_SYSKEYDOWN):
        return vk, True
    if wparam in (WM_KEYUP, WM_SYSKEYUP):
        return vk, False
    return None


MODIFIER_VKS = {
    "ctrl": (0x11, 0xA2, 0xA3),
    "alt": (0x12, 0xA4, 0xA5),
    "shift": (0x10, 0xA0, 0xA1),
    "win": (0x5B, 0x5C),
}


class ChordFilter:
    """Keeps the presses of the global hotkey from counting as the user's
    activity: opening the task box must not look like a takeover. A modifier of
    the hotkey is reported only if it turns out to be used for something else.
    Esc is never kept back."""

    HELD_S = 5.0  # a modifier not seen for this long had its key-up lost (Ctrl+Alt+Del)

    def __init__(self, mods: tuple[str, ...], main_vk: int, clock=time.monotonic):
        self.mods = [MODIFIER_VKS[m] for m in mods]
        self.main_vk = main_vk
        self.clock = clock
        self._held: dict[int, float] = {}
        self._reported = False  # this press of the modifiers has been dealt with

    def filter(self, vk: int, down: bool, kind: str | None) -> str | None:
        if kind == "esc":
            return kind
        now = self.clock()
        modifier = any(vk in group for group in self.mods)
        for held, seen in list(self._held.items()):
            if held != vk and now - seen > self.HELD_S:
                del self._held[held]
        if not self._held:
            self._reported = False
        if modifier:
            if down:
                self._held[vk] = now
                return None
            self._held.pop(vk, None)
            alone = not self._reported
            self._reported = bool(self._held)
            return "activity" if alone else None
        if not down or not self._held:
            return kind
        self._reported = True
        if vk == self.main_vk and all(any(v in self._held for v in group) for group in self.mods):
            return None  # the hotkey itself
        return kind


class MouseClassifier:
    """Mouse hook events: a button or the wheel is the user ("mouse"), and so is
    the pointer travelling more than a few pixels ("move"); the agent's own and
    injected events are neither."""

    def __init__(self, threshold: int = MOVE_THRESHOLD_PX):
        self.threshold = threshold
        self.anchor: tuple[int, int] | None = None

    def classify(self, wparam: int, flags: int, extra: int, x: int, y: int) -> str | None:
        if extra == OUR_TAG or flags & LLMHF_INJECTED:
            self.anchor = (x, y)  # the agent moved the pointer: measure the user from here
            return None
        if wparam in (WM_LBUTTONDOWN, WM_RBUTTONDOWN, WM_MBUTTONDOWN, WM_XBUTTONDOWN, WM_MOUSEWHEEL, WM_MOUSEHWHEEL):
            return "mouse"
        if wparam == WM_MOUSEMOVE:
            if self.anchor is None:
                self.anchor = (x, y)
                return None
            if abs(x - self.anchor[0]) + abs(y - self.anchor[1]) >= self.threshold:
                self.anchor = (x, y)
                return "move"
        return None


# ------------------------------------------------------------------- Windows API
def _need_windows() -> None:
    if sys.platform != "win32":
        raise RuntimeError("the Windows backend only runs on Windows")


_user32 = None
_kernel32 = None


def libs():
    """user32 and kernel32 with the prototypes this module uses."""
    global _user32, _kernel32
    _need_windows()
    if _user32 is None:
        u = ctypes.WinDLL("user32", use_last_error=True)
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        u.SendInput.argtypes = [UINT, ctypes.POINTER(INPUT), ctypes.c_int]
        u.SendInput.restype = UINT
        u.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
        u.GetSystemMetrics.argtypes = [ctypes.c_int]
        u.EnumDisplayMonitors.argtypes = [HANDLE, ctypes.c_void_p, ctypes.c_void_p, LPARAM]
        u.GetMonitorInfoW.argtypes = [HANDLE, ctypes.POINTER(MONITORINFO)]
        u.GetForegroundWindow.restype = HANDLE
        u.IsIconic.argtypes = [HANDLE]
        u.GetWindowRect.argtypes = [HANDLE, ctypes.POINTER(RECT)]
        u.GetClassNameW.argtypes = [HANDLE, ctypes.c_wchar_p, ctypes.c_int]
        u.GetWindowTextW.argtypes = [HANDLE, ctypes.c_wchar_p, ctypes.c_int]
        k.GetConsoleWindow.restype = HANDLE
        u.VkKeyScanW.argtypes = [ctypes.c_wchar]
        u.VkKeyScanW.restype = ctypes.c_short
        u.MapVirtualKeyW.argtypes = [UINT, UINT]
        u.MapVirtualKeyW.restype = UINT
        u.VkKeyScanExW.argtypes = [ctypes.c_wchar, HANDLE]
        u.VkKeyScanExW.restype = ctypes.c_short
        u.MapVirtualKeyExW.argtypes = [UINT, UINT, HANDLE]
        u.MapVirtualKeyExW.restype = UINT
        u.GetKeyboardLayout.argtypes = [DWORD]
        u.GetKeyboardLayout.restype = HANDLE
        u.GetKeyState.argtypes = [ctypes.c_int]
        u.GetKeyState.restype = ctypes.c_short
        u.OpenClipboard.argtypes = [HANDLE]
        u.GetClipboardData.argtypes = [UINT]
        u.GetClipboardData.restype = HANDLE
        u.SetClipboardData.argtypes = [UINT, HANDLE]
        u.SetClipboardData.restype = HANDLE
        u.IsClipboardFormatAvailable.argtypes = [UINT]
        u.RegisterClipboardFormatW.argtypes = [ctypes.c_wchar_p]
        u.RegisterClipboardFormatW.restype = UINT
        k.GlobalAlloc.argtypes = [UINT, ctypes.c_size_t]
        k.GlobalAlloc.restype = HANDLE
        k.GlobalLock.argtypes = [HANDLE]
        k.GlobalLock.restype = ctypes.c_void_p
        k.GlobalUnlock.argtypes = [HANDLE]
        k.GlobalFree.argtypes = [HANDLE]
        k.GlobalFree.restype = HANDLE
        u.SetWindowsHookExW.argtypes = [ctypes.c_int, ctypes.c_void_p, HANDLE, DWORD]
        u.SetWindowsHookExW.restype = HANDLE
        u.UnhookWindowsHookEx.argtypes = [HANDLE]
        u.CallNextHookEx.argtypes = [HANDLE, ctypes.c_int, WPARAM, LPARAM]
        u.CallNextHookEx.restype = LRESULT
        u.GetMessageW.argtypes = [ctypes.POINTER(MSG), HANDLE, UINT, UINT]
        u.GetMessageW.restype = ctypes.c_int
        u.PeekMessageW.argtypes = [ctypes.POINTER(MSG), HANDLE, UINT, UINT, UINT]
        u.PeekMessageW.restype = ctypes.c_int
        u.PostThreadMessageW.argtypes = [DWORD, UINT, WPARAM, LPARAM]
        u.RegisterHotKey.argtypes = [HANDLE, ctypes.c_int, UINT, UINT]
        u.UnregisterHotKey.argtypes = [HANDLE, ctypes.c_int]
        u.GetForegroundWindow.restype = HANDLE
        u.SetForegroundWindow.argtypes = [HANDLE]
        u.GetWindowThreadProcessId.argtypes = [HANDLE, ctypes.POINTER(DWORD)]
        u.GetWindowThreadProcessId.restype = DWORD
        u.MessageBoxW.argtypes = [HANDLE, ctypes.c_wchar_p, ctypes.c_wchar_p, UINT]
        u.MessageBoxW.restype = ctypes.c_int
        u.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
        u.FindWindowW.restype = HANDLE
        u.ShowWindow.argtypes = [HANDLE, ctypes.c_int]
        u.EnumWindows.argtypes = [ctypes.c_void_p, LPARAM]
        u.IsWindowVisible.argtypes = [HANDLE]
        u.IsIconic.argtypes = [HANDLE]
        u.GetWindowTextLengthW.argtypes = [HANDLE]
        u.GetWindowTextW.argtypes = [HANDLE, ctypes.c_wchar_p, ctypes.c_int]
        k.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]
        k.GetModuleHandleW.restype = HANDLE
        k.GetCurrentThreadId.restype = DWORD
        k.OpenProcess.argtypes = [DWORD, ctypes.c_int, DWORD]
        k.OpenProcess.restype = HANDLE
        k.CloseHandle.argtypes = [HANDLE]
        k.QueryFullProcessImageNameW.argtypes = [HANDLE, DWORD, ctypes.c_wchar_p, ctypes.POINTER(DWORD)]
        _user32, _kernel32 = u, k
    return _user32, _kernel32


_dpi_mode: str | None = None


def ensure_dpi_aware() -> str:
    """Make this process per-monitor DPI aware, so pixels are physical pixels.
    Returns which call worked (for the self-test report)."""
    global _dpi_mode
    _need_windows()
    if _dpi_mode is None:
        _dpi_mode = _set_dpi_aware()
    return _dpi_mode


def _set_dpi_aware() -> str:
    u, _ = libs()
    try:
        u.SetProcessDpiAwarenessContext.argtypes = [HANDLE]
        u.SetProcessDpiAwarenessContext.restype = ctypes.c_int
        if u.SetProcessDpiAwarenessContext(HANDLE(-4)):  # PER_MONITOR_AWARE_V2
            return "per-monitor v2"
    except (AttributeError, OSError):
        pass
    try:
        if ctypes.WinDLL("shcore").SetProcessDpiAwareness(2) == 0:
            return "per-monitor"
    except (AttributeError, OSError):
        pass
    try:
        if u.SetProcessDPIAware():
            return "system"
    except (AttributeError, OSError):
        pass
    return "not changed (already set by the host process)"


class WindowsScreen:
    """One monitor, in physical pixels: the main one unless `monitor` says another."""

    def __init__(self, monitor: int = 1):
        _need_windows()
        ensure_dpi_aware()
        self.monitor = monitor
        self.size: tuple[int, int] | None = None
        self.rect: Rect | None = None  # where the captured monitor is on the desktop
        self.glow = None  # the light around the cursor, which must not be in the picture
        if monitor != 1:
            self.rect = pick_monitor(list_monitors(), monitor)  # fails here, with a clear message

    def _shot(self, **area):
        from PIL import ImageGrab

        with self.glow.unseen() if self.glow is not None else nullcontext():
            return ImageGrab.grab(**area)

    def grab(self):
        if self.monitor == 1:
            img = self._shot()
            self.size = img.size
            self.rect = (0, 0, img.size[0], img.size[1])
            return img.convert("RGB"), (0, 0)
        rect = pick_monitor(list_monitors(), self.monitor)
        img = self._shot(bbox=rect, all_screens=True)
        self.size, self.rect = img.size, rect
        return img.convert("RGB"), (rect[0], rect[1])


CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002


class WinClipboard:
    """The text clipboard, for typing by paste. `planador typetest` (way P) exercises it."""

    def _open(self) -> bool:
        u, _ = libs()
        for _attempt in range(10):  # another program may hold it for a moment
            if u.OpenClipboard(None):
                return True
            time.sleep(0.02)
        return False

    def holds_other_than_text(self) -> bool:
        u, _ = libs()
        return u.CountClipboardFormats() > 0 and not u.IsClipboardFormatAvailable(CF_UNICODETEXT)

    def get_text(self) -> str | None:
        u, k = libs()
        if not u.IsClipboardFormatAvailable(CF_UNICODETEXT) or not self._open():
            return None
        try:
            handle = u.GetClipboardData(CF_UNICODETEXT)
            if not handle:
                return None
            ptr = k.GlobalLock(handle)
            if not ptr:
                return None
            try:
                return ctypes.wstring_at(ptr)
            finally:
                k.GlobalUnlock(handle)
        finally:
            u.CloseClipboard()

    def _global(self, data: bytes):
        _, k = libs()
        handle = k.GlobalAlloc(GMEM_MOVEABLE, len(data))
        if not handle:
            return None
        ptr = k.GlobalLock(handle)
        if not ptr:
            k.GlobalFree(handle)
            return None
        ctypes.memmove(ptr, data, len(data))
        k.GlobalUnlock(handle)
        return handle

    def set_text(self, text: str) -> bool:
        u, k = libs()
        handle = self._global(text.encode("utf-16-le") + b"\x00\x00")
        if handle is None:
            return False
        if not self._open():
            k.GlobalFree(handle)
            return False
        try:
            u.EmptyClipboard()
            if not u.SetClipboardData(CF_UNICODETEXT, handle):
                k.GlobalFree(handle)  # still ours: the clipboard did not take it
                return False
            # keep what the agent types out of the clipboard history and its cloud sync
            try:
                mark = u.RegisterClipboardFormatW("ExcludeClipboardContentFromMonitorProcessing")
                extra = self._global(b"\x00\x00\x00\x00") if mark else None
                if extra is not None and not u.SetClipboardData(mark, extra):
                    k.GlobalFree(extra)
            except OSError:
                pass
            return True
        finally:
            u.CloseClipboard()

    def clear(self) -> None:
        u, _ = libs()
        if self._open():
            try:
                u.EmptyClipboard()
            finally:
                u.CloseClipboard()


class WindowsInput:
    def __init__(
        self,
        screen: WindowsScreen | None = None,
        user32=None,
        sleep=time.sleep,
        char_pause_s: float = 0.03,
        clipboard=None,
    ):
        """`user32` can be a stand-in (tests); the real one is loaded on Windows."""
        self._u = user32 if user32 is not None else libs()[0]
        self._screen = screen
        self._sleep = sleep
        # One character per SendInput call with a pause after it: a burst loses
        # and repeats characters in Windows 11 Notepad (Freefall, public #939).
        # Freefall measured 15 ms as enough; on this project's first Windows
        # machine 15 ms still repeated characters, hence the longer default
        # (`planador typetest` shows what a given machine needs).
        self.char_pause_s = char_pause_s
        # "paste" by default: measured on Windows 11 Notepad (2026-12-17), every
        # way of typing character by character lost or repeated characters now
        # and then, at any pace tried (15 to 250 ms), and pasting did not. When
        # the clipboard cannot be used, type_with falls back to "unicode".
        self.type_mode = "paste" if clipboard is not None or user32 is None else "unicode"
        # A longer pause after a character that ends a word. Measured on
        # Windows 11 Notepad (2026-12-17): with 15 to 30 ms everywhere, the
        # character right after a space was lost now and then ("rei de" came
        # out "rei e", " 1234" came out " 234"), which fits the app checking
        # the finished word just then.
        self.word_pause_s = 0.12
        self.paste_settle_s = 0.08  # between the Ctrl+V and whatever comes next
        self.paste_restore_s = 2.0  # how long the pasted text stays in the clipboard before the old one returns
        self._timer = threading.Timer
        self._clip_timer = None
        self._clip_gen = 0
        self._clip_ours: str | None = None
        self._clip_original: str | None = None
        if clipboard is not None:
            self.clipboard = clipboard
        elif user32 is None:
            self.clipboard = WinClipboard()
        else:
            self.clipboard = None
        self._lock = threading.RLock()
        self.may_type = None  # set by the executor: asked right before text goes out

    def _check_may_type(self, typed: int) -> None:
        if self.may_type is not None and not self.may_type():
            raise TypingBlocked(typed)

    def _size(self) -> tuple[int, int]:
        if self._screen is not None and self._screen.size:
            return self._screen.size
        return self._u.GetSystemMetrics(0), self._u.GetSystemMetrics(1)

    def _send(self, records: list[INPUT]) -> None:
        n = len(records)
        if not n:
            return
        arr = (INPUT * n)(*records)
        sent = self._u.SendInput(n, arr, ctypes.sizeof(INPUT))
        if sent != n:
            raise OSError(
                "o Windows recusou o input (SendInput). Isso acontece quando a janela em foco "
                "roda como administrador e o Planador não."
            )

    def _vk_scan(self, ch: str) -> int:
        return self._u.VkKeyScanW(ch)

    def _map_scan(self, vk: int) -> int:
        return self._u.MapVirtualKeyW(vk, 0)

    def _virtual(self) -> Rect:
        m = self._u.GetSystemMetrics
        left, top = m(SM_XVIRTUALSCREEN), m(SM_YVIRTUALSCREEN)
        return (left, top, left + m(SM_CXVIRTUALSCREEN), top + m(SM_CYVIRTUALSCREEN))

    def move(self, x: int, y: int) -> None:
        with self._lock:
            if getattr(self._screen, "monitor", 1) != 1:
                # a monitor that is not the main one: positions count over the whole desktop
                self._send([move_input_virtual(x, y, self._virtual())])
            else:
                self._send([move_input(x, y, *self._size())])

    def button(self, name: str, down: bool) -> None:
        with self._lock:
            self._send([button_input(name, down)])

    def scroll(self, notches_x: int, notches_y: int) -> None:
        with self._lock:
            self._send(wheel_inputs(notches_x, notches_y))

    def key(self, name: str, down: bool) -> None:
        with self._lock:
            _, shift = key_vk(name, self._vk_scan)
            records = []
            if shift and down:
                records.append(key_input("shift", True, None, self._map_scan))
            records.append(key_input(name, down, self._vk_scan, self._map_scan))
            if shift and not down:
                records.append(key_input("shift", False, None, self._map_scan))
            self._send(records)

    def _layout(self):
        """Keyboard layout of the window in front (None: use this process's own)."""
        try:
            hwnd = self._u.GetForegroundWindow()
            thread = self._u.GetWindowThreadProcessId(hwnd, None) if hwnd else 0
            return self._u.GetKeyboardLayout(thread) or None
        except (AttributeError, OSError):
            return None

    def _caps_lock(self) -> bool:
        try:
            return bool(self._u.GetKeyState(0x14) & 1)
        except (AttributeError, OSError):
            return False

    def type_with(
        self,
        text: str,
        *,
        mode: str | None = None,
        pause_s: float | None = None,
        word_pause_s: float | None = None,
        split: bool = False,
    ) -> None:
        """Type `text`.

        mode "unicode": layout-free events, one character per call;
        mode "vk": real key presses for plain letters, digits and space;
        mode "paste": the whole text through the clipboard and Ctrl+V.
        `pause_s` follows every character and `word_pause_s` every character
        that ends a word (space, punctuation, line break); `split` sends each
        key-down and key-up as its own call."""
        mode = mode or self.type_mode
        pause = self.char_pause_s if pause_s is None else pause_s
        word_pause = self.word_pause_s if word_pause_s is None else word_pause_s
        with self._lock:
            if mode == "paste" and self._paste(text):
                return
            if mode == "vk":
                layout = self._layout()
                if layout:
                    vk_scan = lambda ch: self._u.VkKeyScanExW(ch, layout)  # noqa: E731
                    map_scan = lambda vk: self._u.MapVirtualKeyExW(vk, 0, layout)  # noqa: E731
                else:
                    vk_scan, map_scan = self._vk_scan, self._map_scan
                groups = vk_text_inputs(text, vk_scan, map_scan, self._caps_lock())
            else:
                groups = text_inputs(text)
            chars = [ch for ch in text if ch != "\r"]  # one group per character, in step
            for i, (ch, records) in enumerate(zip(chars, groups)):
                self._check_may_type(i)
                if split:
                    for record in records:
                        self._send([record])
                        self._sleep(0.008)
                else:
                    self._send(records)
                self._sleep(max(pause, word_pause) if not ch.isalnum() else pause)

    def _paste(self, text: str) -> bool:
        """Put `text` in the clipboard and press Ctrl+V. False (nothing done)
        when the clipboard holds something that is not text, such as a copied
        image or file: that could not be put back.

        The text that was in the clipboard is put back later, not at once
        (see _restore_clipboard): an app that is busy reads the clipboard only
        when it gets to the Ctrl+V, and must still find the agent's text there,
        never what the user had copied."""
        clip = self.clipboard
        if clip is None:
            return False
        try:
            if self._clip_timer is not None:
                self._clip_timer.cancel()  # a paste right after another: keep the first original
                self._clip_timer = None
            elif clip.holds_other_than_text():
                return False
            else:
                self._clip_original = clip.get_text()
            if not clip.set_text(text):
                self._restore_clipboard(force=True)
                return False
            self._clip_ours = text
        except OSError:
            return False
        try:
            self._check_may_type(0)
        except TypingBlocked:
            self._restore_clipboard(force=True)
            raise
        try:
            ctrl_scan, v_scan = self._map_scan(VK["ctrl"]), self._map_scan(ord("V"))
            self._send([_key(VK["ctrl"], ctrl_scan, 0), _key(ord("V"), v_scan, 0)])
            self._sleep(0.03)
            self._send([_key(ord("V"), v_scan, KEYEVENTF_KEYUP), _key(VK["ctrl"], ctrl_scan, KEYEVENTF_KEYUP)])
            self._sleep(self.paste_settle_s)
        finally:
            self._clip_gen += 1
            gen = self._clip_gen
            self._clip_timer = self._timer(self.paste_restore_s, lambda: self._restore_clipboard(gen=gen))
            self._clip_timer.daemon = True
            self._clip_timer.start()
        return True

    def _restore_clipboard(self, force: bool = False, gen: int | None = None) -> None:
        """Give the clipboard back the text it had before the agent pasted. If
        it no longer holds the agent's text, the user (or an app) has copied
        something since: that is left alone. `gen` is which paste asked for
        this; a later paste makes an earlier request void."""
        with self._lock:
            if gen is not None and gen != self._clip_gen:
                return
            clip, ours, original = self.clipboard, self._clip_ours, self._clip_original
            self._clip_timer = None
            self._clip_ours = self._clip_original = None
            if clip is None or (ours is None and not force):
                return
            try:
                if force or clip.get_text() == ours:
                    clip.set_text(original) if original is not None else clip.clear()
            except OSError:
                pass

    def close(self) -> None:
        """Put the clipboard back now if a restore is still pending."""
        timer = self._clip_timer
        if timer is not None:
            timer.cancel()
            self._restore_clipboard()

    def type_text(self, text: str) -> None:
        self.type_with(text)

    def paste_text(self, text: str) -> bool:
        """Paste the whole `text` with one Ctrl+V. False, with nothing done,
        when pasting is not the way text goes in right now (another typing
        mode was chosen, or the clipboard holds something that is not text):
        the caller then types it."""
        if self.type_mode != "paste":
            return False
        with self._lock:
            return self._paste(text)

    def pointer(self) -> tuple[int, int]:
        pt = POINT()
        self._u.GetCursorPos(ctypes.byref(pt))
        return pt.x, pt.y


class WindowsMonitor:
    """Low-level keyboard and mouse hooks on their own thread. They never
    swallow input: every event is passed on."""

    def __init__(self):
        _need_windows()
        self._events: list[UserEvent] = []
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._tid = 0
        self._ready = threading.Event()
        self.error: str | None = None
        self._mouse = MouseClassifier()
        # Called from the hook thread with (virtual key, is_down) for every key
        # the user presses or releases. It must return at once (push-to-talk
        # only puts the event in a queue).
        self.key_observer = None
        self.chord: ChordFilter | None = None  # the hotkey's own keys are not a takeover

    def _add(self, kind: str | None) -> None:
        if kind:
            with self._lock:
                self._events.append(UserEvent(kind, time.monotonic()))
                del self._events[:-200]

    def _on_key(self, wparam: int, vk: int, flags: int, extra: int) -> None:
        kind = classify_key(wparam, vk, flags, extra)
        change = key_transition(wparam, vk, flags, extra)
        # first, so push-to-talk knows the key is down before the event is polled
        observer = self.key_observer
        if observer is not None and change is not None:
            try:
                observer(*change)
            except Exception:  # must not cost the event below (an Esc, say)
                pass
        chord = self.chord
        if chord is not None and change is not None:
            kind = chord.filter(*change, kind)
        self._add(kind)

    def _run(self) -> None:
        u, k = libs()
        hookproc = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, WPARAM, LPARAM)

        def on_key(code, wparam, lparam):
            try:
                if code >= 0:
                    info = ctypes.cast(lparam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                    self._on_key(wparam, info.vkCode, info.flags, info.dwExtraInfo)
            except Exception:
                pass
            return u.CallNextHookEx(None, code, wparam, lparam)

        def on_mouse(code, wparam, lparam):
            try:
                if code >= 0:
                    info = ctypes.cast(lparam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                    self._add(self._mouse.classify(wparam, info.flags, info.dwExtraInfo, info.pt.x, info.pt.y))
            except Exception:
                pass
            return u.CallNextHookEx(None, code, wparam, lparam)

        key_proc, mouse_proc = hookproc(on_key), hookproc(on_mouse)  # kept alive by these names
        module = k.GetModuleHandleW(None)
        hooks = []
        for hook_id, proc in ((WH_KEYBOARD_LL, key_proc), (WH_MOUSE_LL, mouse_proc)):
            handle = u.SetWindowsHookExW(hook_id, proc, module, 0) or u.SetWindowsHookExW(hook_id, proc, None, 0)
            if not handle:
                self.error = f"SetWindowsHookExW({hook_id}) falhou: erro {ctypes.get_last_error()}"
            else:
                hooks.append(handle)
        self._tid = k.GetCurrentThreadId()
        self._ready.set()
        msg = MSG()
        while u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            pass
        for handle in hooks:
            u.UnhookWindowsHookEx(handle)

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._ready.clear()
        self._thread = threading.Thread(target=self._run, name="planador-hooks", daemon=True)
        self._thread.start()
        self._ready.wait(5)

    def stop(self) -> None:
        if self._thread is not None and self._thread.is_alive() and self._tid:
            libs()[0].PostThreadMessageW(self._tid, WM_QUIT, 0, 0)
            self._thread.join(timeout=3)
        self._thread = None

    def poll(self) -> list[UserEvent]:
        with self._lock:
            out, self._events = self._events, []
        return out


# -------------------------------------------------------------- windows and dialogs
def foreground_window():
    return libs()[0].GetForegroundWindow()


def set_foreground(hwnd) -> bool:
    if not hwnd:
        return False
    return bool(libs()[0].SetForegroundWindow(hwnd))


def visible_windows() -> list[tuple[int, str]]:
    """(handle, title) of every visible top-level window that has a title."""
    u, _ = libs()
    found: list[tuple[int, str]] = []
    enum_proc = ctypes.WINFUNCTYPE(ctypes.c_int, HANDLE, LPARAM)

    def each(hwnd, _lparam):
        try:
            if hwnd and u.IsWindowVisible(hwnd):
                n = u.GetWindowTextLengthW(hwnd)
                if n > 0:
                    buf = ctypes.create_unicode_buffer(n + 1)
                    u.GetWindowTextW(hwnd, buf, n + 1)
                    if buf.value:
                        found.append((hwnd, buf.value))
        except Exception:
            pass
        return 1  # keep going

    proc = enum_proc(each)
    u.EnumWindows(proc, 0)
    return found


def bring_to_front(title: str) -> bool:
    """Put in front the window with this title, or else the first visible one
    whose title contains it (a browser adds its own name to a page's title).
    False when there is none."""
    u, _ = libs()
    hwnd = u.FindWindowW(None, title)
    if not hwnd:
        for handle, text in visible_windows():
            if title in text:
                hwnd = handle
                break
    if not hwnd:
        return False
    if u.IsIconic(hwnd):
        u.ShowWindow(hwnd, 9)  # SW_RESTORE, only when minimised (it would un-maximise a maximised window)
    return bool(u.SetForegroundWindow(hwnd))


def front_app() -> str | None:
    """Executable name of the app in front, lowercase without .exe (e.g. "notepad")."""
    u, k = libs()
    hwnd = u.GetForegroundWindow()
    if not hwnd:
        return None
    pid = DWORD()
    u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    handle = k.OpenProcess(0x1000, 0, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        size = DWORD(1024)
        buf = ctypes.create_unicode_buffer(size.value)
        if not k.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return None
        name = buf.value.replace("/", "\\").rsplit("\\", 1)[-1].lower()
        return name[:-4] if name.endswith(".exe") else name
    finally:
        k.CloseHandle(handle)


def window_rect(hwnd) -> Rect | None:
    """The visible rectangle of a window; None for a minimized one, the desktop
    and the taskbar."""
    u, _ = libs()
    if not hwnd or u.IsIconic(hwnd):
        return None
    name = ctypes.create_unicode_buffer(64)
    u.GetClassNameW(hwnd, name, 64)
    if name.value in SHELL_CLASSES:
        return None
    rect = RECT()
    try:  # without the invisible resize borders GetWindowRect counts
        dwm = ctypes.WinDLL("dwmapi")
        dwm.DwmGetWindowAttribute.argtypes = [HANDLE, DWORD, ctypes.c_void_p, DWORD]
        failed = dwm.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(rect), ctypes.sizeof(rect))
    except (AttributeError, OSError):
        failed = True
    if failed and not u.GetWindowRect(hwnd, ctypes.byref(rect)):
        return None
    return (rect.left, rect.top, rect.right, rect.bottom)


def work_area(rect: Rect, user32=None) -> Rect | None:
    """The monitor showing `rect`, without the taskbar."""
    u = user32 if user32 is not None else libs()[0]
    if user32 is None:
        u.MonitorFromRect.argtypes = [ctypes.POINTER(RECT), DWORD]
        u.MonitorFromRect.restype = HANDLE
    info = MONITORINFO()
    info.cbSize = ctypes.sizeof(MONITORINFO)
    monitor = u.MonitorFromRect(ctypes.byref(RECT(*rect)), 2)  # the nearest one
    if not u.GetMonitorInfoW(monitor, ctypes.byref(info)):
        return None
    r = info.rcWork
    return (r.left, r.top, r.right, r.bottom)


def window_at(x: int, y: int):
    """The top-level window at a screen point."""
    u, _ = libs()
    u.WindowFromPoint.argtypes = [POINT]
    u.WindowFromPoint.restype = HANDLE
    u.GetAncestor.argtypes = [HANDLE, UINT]
    u.GetAncestor.restype = HANDLE
    hwnd = u.WindowFromPoint(POINT(x, y))
    return u.GetAncestor(hwnd, 2) if hwnd else None  # GA_ROOT


_box_thread: int | None = None  # the thread whose yes/no box is open
WM_COMMAND = 0x0111
IDYES, IDNO = 6, 7


def close_confirm_box(user32=None, title: str = "Planador") -> None:
    """Answer "No" to the open yes/no box of this program. Only windows of the
    thread that opened it are looked at, so no other program's box is reached."""
    thread = _box_thread
    if thread is None:
        return
    u = user32 if user32 is not None else libs()[0]
    proc_type = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)(ctypes.c_int, HANDLE, LPARAM)

    def each(hwnd, _lparam):
        name, text = ctypes.create_unicode_buffer(32), ctypes.create_unicode_buffer(64)
        u.GetClassNameW(hwnd, name, 32)
        u.GetWindowTextW(hwnd, text, 64)
        if name.value == "#32770" and text.value == title:  # a dialog box
            u.PostMessageW(hwnd, WM_COMMAND, IDNO, 0)
        return 1

    if user32 is None:
        u.EnumThreadWindows.argtypes = [DWORD, proc_type, LPARAM]
        u.PostMessageW.argtypes = [HANDLE, UINT, WPARAM, LPARAM]
    u.EnumThreadWindows(thread, proc_type(each), 0)


def message_box_yes_no(text: str, title: str = "Planador") -> bool:
    """A topmost Yes/No box, No by default. The window that was in front gets the focus back."""
    u, _ = libs()
    before = u.GetForegroundWindow()
    # MB_YESNO | MB_ICONWARNING | MB_DEFBUTTON2 | MB_SETFOREGROUND | MB_TOPMOST
    global _box_thread
    _box_thread = libs()[1].GetCurrentThreadId()
    try:
        answer = u.MessageBoxW(None, text, title, 0x4 | 0x30 | 0x100 | 0x10000 | 0x40000)
    finally:
        _box_thread = None
    if before:
        u.SetForegroundWindow(before)
        time.sleep(0.15)
    return answer == IDYES


MODIFIER_FLAGS = {"alt": 0x1, "ctrl": 0x2, "shift": 0x4, "win": 0x8}


class HotkeyError(OSError):
    """The global hotkey could not be registered."""


def wait_hotkey(mods: tuple[str, ...], key: str, should_stop=lambda: False) -> bool:
    """Block until the global hotkey is pressed (True) or should_stop() (False).
    Polls, so Ctrl+C in the console still works."""
    u, _ = libs()
    vk, _ = key_vk(key, u.VkKeyScanW)
    flags = 0x4000  # MOD_NOREPEAT
    for m in mods:
        flags |= MODIFIER_FLAGS[m]
    if not u.RegisterHotKey(None, 1, flags, vk):
        code = ctypes.get_last_error()
        if code == 1409:  # ERROR_HOTKEY_ALREADY_REGISTERED
            raise HotkeyError("esse atalho já está em uso por outro programa")
        raise HotkeyError(f"o Windows recusou o atalho (erro {code})")
    try:
        msg = MSG()
        while not should_stop():
            while u.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                if msg.message == WM_HOTKEY:
                    return True
            time.sleep(0.05)
        return False
    finally:
        u.UnregisterHotKey(None, 1)


def windows_backend(elements: bool = False, monitor: int = 1) -> Backend:
    _need_windows()
    from .win_glow import CursorGlow

    screen = WindowsScreen(monitor)
    screen.glow = CursorGlow()
    provider = None
    if elements:
        try:
            from .win_uia import UiaElements

            provider = UiaElements()
        except ImportError as exc:
            raise RuntimeError("--elements precisa do pacote comtypes: py -m pip install comtypes") from exc
    return Backend(
        "windows", screen, WindowsInput(screen), WindowsMonitor(), provider, window_note=lambda: front_window_note(screen.rect),
        window_rect=window_rect, window_at=window_at, work_area=work_area, close_confirm=close_confirm_box, glow=screen.glow,
    )
