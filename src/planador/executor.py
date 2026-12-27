"""Turns a command into input events on a backend.

Tracks what the agent holds (modifier keys, mouse buttons) so that a stop,
an error or the end of a task always lets go of it.
"""

from __future__ import annotations

import time
from typing import Callable

from .backends.base import Input, TypingBlocked
from .commands import Command
from .elements import ElementTable
from .frames import Frame
from .keys import MODIFIERS

SCROLL_PX_PER_NOTCH = 100  # screen pixels one wheel notch moves, roughly
MAX_NOTCHES = 30
DRAG_STEPS = 12
TYPE_CHUNK = 16


class Stopped(Exception):
    """The kill switch or a takeover fired while a command was running."""


class Executor:
    def __init__(
        self,
        inp: Input,
        *,
        sleep: Callable[[float], None] = time.sleep,
        should_stop: Callable[[], bool] = lambda: False,
        click_pause_s: float = 0.04,
        may_type: Callable[[], bool] = lambda: True,
    ):
        self.inp = inp
        self._sleep = sleep
        self.should_stop = should_stop
        self.click_pause_s = click_pause_s
        self.held_keys: list[str] = []
        self.held_buttons: list[str] = []
        self.may_type = may_type  # asked right before text goes out
        if hasattr(inp, "may_type"):
            inp.may_type = may_type  # it pastes and types char by char: it asks too

    # ------------------------------------------------------------------ helpers
    def pause(self, seconds: float) -> None:
        """Sleep in small steps so a stop is noticed quickly."""
        end = time.monotonic() + seconds
        while True:
            if self.should_stop():
                raise Stopped()
            left = end - time.monotonic()
            if left <= 0:
                return
            self._sleep(min(0.05, left))

    def _check(self) -> None:
        if self.should_stop():
            raise Stopped()

    def _click_at(self, x: int, y: int, button: str = "left", count: int = 1) -> None:
        self.inp.move(x, y)
        self.pause(self.click_pause_s)
        for i in range(count):
            self.inp.button(button, True)
            try:
                self.pause(0.02)
            finally:
                self.inp.button(button, False)
            if i + 1 < count:
                self.pause(0.08)

    def _type(self, text: str) -> None:
        """A backend that can paste gets the whole text at once: one Ctrl+V,
        which is over in an instant. Otherwise type in short pieces, so a stop
        lands between them, not after the whole text."""
        paste = getattr(self.inp, "paste_text", None)
        if paste is not None:
            self._check()
            if not self.may_type():
                raise TypingBlocked(0)
            if paste(text):
                return
        for i in range(0, len(text), TYPE_CHUNK):
            self._check()
            if not self.may_type():
                raise TypingBlocked(i)
            try:
                self.inp.type_text(text[i : i + TYPE_CHUNK])
            except TypingBlocked as exc:
                raise TypingBlocked(i + exc.typed) from None

    def release_all(self) -> list[str]:
        """Let go of every key and button the agent holds. Never raises."""
        released = []
        for b in reversed(self.held_buttons):
            try:
                self.inp.button(b, False)
            except Exception:
                pass
            released.append(f"mouse {b}")
        for k in reversed(self.held_keys):
            try:
                self.inp.key(k, False)
            except Exception:
                pass
            released.append(k)
        self.held_buttons.clear()
        self.held_keys.clear()
        return released

    # --------------------------------------------------------------------- run
    def run(self, cmd: Command, frame: Frame, table: ElementTable | None = None) -> None:
        """Run one command. Coordinates in `cmd` are pixels of `frame`."""
        self._check()
        a = cmd.args
        v = cmd.verb
        if v == "move":
            self.inp.move(*frame.to_screen(a["x"], a["y"]))
        elif v == "click":
            self._click_at(*frame.to_screen(a["x"], a["y"]), a["button"], a["count"])
        elif v == "double":
            self._click_at(*frame.to_screen(a["x"], a["y"]), "left", 2)
        elif v == "drag":
            x1, y1 = frame.to_screen(a["x1"], a["y1"])
            x2, y2 = frame.to_screen(a["x2"], a["y2"])
            self.inp.move(x1, y1)
            self.pause(self.click_pause_s)
            self.inp.button("left", True)
            self.held_buttons.append("left")
            try:
                for i in range(1, DRAG_STEPS + 1):
                    self.pause(0.015)
                    self.inp.move(x1 + (x2 - x1) * i // DRAG_STEPS, y1 + (y2 - y1) * i // DRAG_STEPS)
                self.pause(self.click_pause_s)
            finally:
                self.inp.button("left", False)
                self.held_buttons.remove("left")
        elif v == "scroll":
            self.inp.move(*frame.to_screen(a["x"], a["y"]))
            self.pause(self.click_pause_s)
            scale = frame.scroll_scale()
            nx, ny = (_notches(a["dx"] * scale), _notches(a["dy"] * scale))
            self.inp.scroll(nx, ny)
        elif v == "type":
            self._type(a["text"])
        elif v == "press":
            mods = [m for m in a["mods"] if m not in self.held_keys]
            for m in mods:
                self.inp.key(m, True)
            try:
                if a["key"] is not None:
                    self.inp.key(a["key"], True)
                    try:
                        self.pause(0.02)
                    finally:
                        self.inp.key(a["key"], False)
                else:
                    self.pause(0.02)
            finally:
                for m in reversed(mods):
                    self.inp.key(m, False)
        elif v == "hold":
            if a["key"] not in MODIFIERS:
                raise ValueError("only modifier keys can be held")
            if a["key"] not in self.held_keys:
                self.inp.key(a["key"], True)
                self.held_keys.append(a["key"])
        elif v == "release":
            if a["key"] in self.held_keys:
                self.inp.key(a["key"], False)
                self.held_keys.remove(a["key"])
        elif v == "hold_mouse":
            if a["button"] not in self.held_buttons:
                self.inp.button(a["button"], True)
                self.held_buttons.append(a["button"])
        elif v == "release_mouse":
            if a["button"] in self.held_buttons:
                self.inp.button(a["button"], False)
                self.held_buttons.remove(a["button"])
        elif v == "release_all":
            self.release_all()
        elif v == "wait":
            self.pause(a["ms"] / 1000)
        elif v in ("el_press", "el_focus", "el_type"):
            el = table.get(a["id"]) if table else None
            if el is None:
                raise ValueError(f"no element #{a['id']}")
            self._click_at(*el.center)
            if v == "el_type":
                self.pause(0.08)
                self._type(a["text"])
        else:
            raise ValueError(f"cannot run {v}")


def _notches(pixels: float) -> int:
    if pixels == 0:
        return 0
    n = max(1, round(abs(pixels) / SCROLL_PX_PER_NOTCH))
    n = min(n, MAX_NOTCHES)
    return n if pixels > 0 else -n
