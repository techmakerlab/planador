"""Key names and combos, the same on every platform.

Canonical names: single characters (lowercase letters, digits, punctuation),
the named keys in NAMED, and the modifiers ctrl, alt, shift, win.
"""

from __future__ import annotations

MODIFIERS = ("ctrl", "alt", "shift", "win")

NAMED = {
    "enter",
    "tab",
    "esc",
    "space",
    "backspace",
    "delete",
    "insert",
    "up",
    "down",
    "left",
    "right",
    "home",
    "end",
    "pageup",
    "pagedown",
    "capslock",
    "printscreen",
    "menu",
} | {f"f{i}" for i in range(1, 25)}

ALIASES = {
    "return": "enter",
    "escape": "esc",
    "control": "ctrl",
    "ctl": "ctrl",
    "option": "alt",
    "opt": "alt",
    # Off macOS the planner is told to use ctrl; `cmd` is the Windows key, as in Freefall.
    "cmd": "win",
    "command": "win",
    "super": "win",
    "meta": "win",
    "windows": "win",
    "del": "delete",
    "forwarddelete": "delete",
    "ins": "insert",
    "pgup": "pageup",
    "pgdn": "pagedown",
    "page_up": "pageup",
    "page_down": "pagedown",
    "spacebar": "space",
    "bksp": "backspace",
    "arrowup": "up",
    "arrowdown": "down",
    "arrowleft": "left",
    "arrowright": "right",
    "plus": "+",
    "minus": "-",
    "comma": ",",
    "period": ".",
    "slash": "/",
    "prtsc": "printscreen",
    "apps": "menu",
}


class KeyError_(ValueError):
    """An unknown key name."""


def normalize_key(name: str) -> str:
    """Canonical name of one key, or KeyError_."""
    raw = name.strip()
    if len(raw) == 1 and not raw.isspace():
        return raw.lower()
    k = raw.lower().replace(" ", "")
    k = ALIASES.get(k, k)
    if k in NAMED or k in MODIFIERS:
        return k
    if len(k) == 1:
        return k
    raise KeyError_(f"unknown key {name!r}")


def parse_combo(text: str) -> tuple[tuple[str, ...], str | None]:
    """`ctrl+shift+t` -> (("ctrl", "shift"), "t"). A lone modifier (`win`) gives
    (("win",), None). `ctrl++` and `ctrl+plus` are ctrl and the plus key."""
    s = text.strip()
    if not s:
        raise KeyError_("empty key")
    raw = s.split("+")
    parts = [p for p in raw if p.strip()]
    empties = len(raw) - len(parts)
    if empties >= 2:  # "+" alone or "ctrl++": the plus key itself
        parts.append("+")
    elif empties == 1:
        raise KeyError_(f"dangling + in {text!r}")
    keys = [normalize_key(p) for p in parts]
    mods: list[str] = []
    main: str | None = None
    for k in keys:
        if k in MODIFIERS:
            if k not in mods:
                mods.append(k)
        elif main is None:
            main = k
        else:
            raise KeyError_(f"more than one key in {text!r}")
    if main is None and not mods:
        raise KeyError_(f"no key in {text!r}")
    mods.sort(key=MODIFIERS.index)
    return tuple(mods), main


def combo_name(mods: tuple[str, ...] | list[str], key: str | None) -> str:
    return "+".join([*mods, *([key] if key else [])])
