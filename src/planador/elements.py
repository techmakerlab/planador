"""The element table: what the accessibility layer says is on screen.

It is optional. With it the planner can name a control (`click #7`) instead
of guessing pixels, and the safety gate knows what a click lands on.
"""

from __future__ import annotations

from dataclasses import dataclass

from .frames import Frame

# Roles, the same words on every platform.
TEXT_ROLES = {"field", "search", "document", "combobox"}
SINGLE_LINE_ROLES = {"field", "search", "combobox"}
MAX_ELEMENTS = 120
MAX_NAME_CHARS = 80


@dataclass(frozen=True)
class Element:
    id: int
    role: str  # button, field, search, document, checkbox, radio, combobox, link, menuitem, tab, listitem, other
    name: str
    rect: tuple[int, int, int, int]  # left, top, width, height in screen pixels
    password: bool = False
    focused: bool = False
    dialog: str | None = None  # text of the dialog it sits in, if any

    @property
    def center(self) -> tuple[int, int]:
        left, top, w, h = self.rect
        return left + w // 2, top + h // 2

    def contains(self, x: int, y: int) -> bool:
        left, top, w, h = self.rect
        return left <= x < left + w and top <= y < top + h


class ElementTable:
    def __init__(self, elements: list[Element] | None = None):
        self.items: dict[int, Element] = {}
        for el in (elements or [])[:MAX_ELEMENTS]:
            self.items[el.id] = el

    def __bool__(self) -> bool:
        return bool(self.items)

    @property
    def ids(self) -> set[int]:
        return set(self.items)

    def get(self, eid: int) -> Element | None:
        return self.items.get(eid)

    def at(self, x: int, y: int) -> Element | None:
        """The smallest element under a screen point."""
        hits = [el for el in self.items.values() if el.contains(x, y)]
        if not hits:
            return None
        return min(hits, key=lambda el: el.rect[2] * el.rect[3])

    def focused(self) -> Element | None:
        for el in self.items.values():
            if el.focused:
                return el
        return None

    def render(self, frame: Frame) -> str:
        """The list the planner is shown: id, role, name and centre in screenshot pixels.
        The value of a field is never part of it."""
        lines = []
        for el in self.items.values():
            x, y = frame.to_image(*el.center)
            name = " ".join(el.name.split())[:MAX_NAME_CHARS]
            flags = (" [password]" if el.password else "") + (" [focused]" if el.focused else "")
            lines.append(f'#{el.id} {el.role} "{name}" at {x} {y}{flags}')
        return "\n".join(lines)
