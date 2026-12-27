"""What a platform has to provide. The core only talks to these interfaces."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, ContextManager, Protocol

from PIL import Image

BUTTONS = ("left", "right", "middle")


class TypingBlocked(Exception):
    """Text must not go to the window in front; `typed` characters of it already went."""

    def __init__(self, typed: int = 0):
        super().__init__(typed)
        self.typed = typed


class Screen(Protocol):
    def grab(self) -> tuple[Image.Image, tuple[int, int]]:
        """A screenshot of the screen Planador works on, in physical pixels,
        and the top-left of that area in the coordinates `Input` uses."""
        ...


class Input(Protocol):
    """Posts real input. Coordinates are screen pixels."""

    def move(self, x: int, y: int) -> None: ...

    def button(self, name: str, down: bool) -> None: ...

    def scroll(self, notches_x: int, notches_y: int) -> None:
        """Wheel notches at the pointer: positive y scrolls down, positive x right."""
        ...

    def key(self, name: str, down: bool) -> None:
        """A key by canonical name (keys.py): a modifier, a named key or one character."""
        ...

    def type_text(self, text: str) -> None: ...

    def pointer(self) -> tuple[int, int]: ...


@dataclass(frozen=True)
class UserEvent:
    # "esc" (Esc key down), "activity" (any other key), "mouse" (a button or the wheel)
    # or "move" (the pointer travelled)
    kind: str
    t: float


class Monitor(Protocol):
    """Watches the user's own keyboard and mouse (never the agent's input)."""

    def start(self) -> None: ...

    def stop(self) -> None: ...

    def poll(self) -> list[UserEvent]:
        """Events since the last call."""
        ...


class Elements(Protocol):
    def snapshot(self) -> list:
        """Elements (elements.Element) of the app in front, or [] when unknown."""
        ...


class Glow(Protocol):
    """A light around the cursor while a task runs. Only decoration: no call raises,
    and show() and hide() return at once."""

    error: str | None  # why it gave up for good; the loop tells the user and clears it

    def show(self) -> None: ...

    def hide(self) -> None: ...

    def unseen(self) -> ContextManager[None]:
        """Screenshots taken inside do not show the glow. Can be nested."""
        ...


@dataclass
class Backend:
    name: str
    screen: Screen
    input: Input
    monitor: Monitor | None = None
    elements: Elements | None = None
    # Says, in a sentence for the planner, that the window in front is somewhere
    # the screenshot does not show (another monitor); None when all is in view.
    window_note: Callable[[], str | None] | None = None
    # The rest is optional window knowledge, None where the platform gives none.
    window_rect: Callable[[object], tuple[int, int, int, int] | None] | None = None  # (left, top, right, bottom)
    window_at: Callable[[int, int], object] | None = None  # the top-level window at a screen point
    work_area: Callable[[tuple], tuple[int, int, int, int] | None] | None = None  # a monitor without its taskbar
    close_confirm: Callable[[], object] | None = None  # answer "No" to our own open question, if any
    glow: Glow | None = None

    def close(self) -> None:
        if self.monitor is not None:
            self.monitor.stop()
        for part in (self.input, self.screen, self.elements, self.glow):
            closer = getattr(part, "close", None)
            if callable(closer):
                try:
                    closer()
                except Exception:
                    pass
