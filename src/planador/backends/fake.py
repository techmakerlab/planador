"""A backend that touches nothing: it records what would be posted. For tests and demos."""

from __future__ import annotations

import threading
import time

from PIL import Image

from .base import Backend, UserEvent


class FakeScreen:
    def __init__(self, size: tuple[int, int] = (1920, 1080), origin: tuple[int, int] = (0, 0)):
        self.size = size
        self.origin = origin
        self.image = Image.new("RGB", size, (30, 30, 30))
        self.grabs = 0

    def grab(self):
        self.grabs += 1
        return self.image.copy(), self.origin


class FakeInput:
    def __init__(self):
        self.events: list[tuple] = []
        self.pos = (0, 0)

    def move(self, x, y):
        self.pos = (x, y)
        self.events.append(("move", x, y))

    def button(self, name, down):
        self.events.append(("button", name, down))

    def scroll(self, notches_x, notches_y):
        self.events.append(("scroll", notches_x, notches_y))

    def key(self, name, down):
        self.events.append(("key", name, down))

    def type_text(self, text):
        self.events.append(("text", text))

    def pointer(self):
        return self.pos

    def typed(self) -> str:
        return "".join(e[1] for e in self.events if e[0] == "text")


class FakeMonitor:
    def __init__(self):
        self.queue: list[UserEvent] = []
        self._lock = threading.Lock()
        self.running = False

    def start(self):
        self.running = True

    def stop(self):
        self.running = False

    def poll(self):
        with self._lock:
            out, self.queue = self.queue, []
        return out

    def user(self, kind: str) -> None:
        with self._lock:
            self.queue.append(UserEvent(kind, time.monotonic()))


class FakeElements:
    def __init__(self, elements=None):
        self.elements = list(elements or [])

    def snapshot(self):
        return list(self.elements)


def fake_backend(size=(1920, 1080), origin=(0, 0), elements=None) -> Backend:
    return Backend(
        "fake",
        FakeScreen(size, origin),
        FakeInput(),
        FakeMonitor(),
        FakeElements(elements) if elements is not None else None,
    )
