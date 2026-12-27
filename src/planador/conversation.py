"""Talking with the agent while it works.

`Conversation` is the box the user's messages wait in until the agent's next
turn; it also knows whether the user is speaking or writing right now, so the
agent can hold its next step. `OwnWindow` keeps track of the terminal Planador
runs in: text typed there would be read back as a message from the user.
"""

from __future__ import annotations

import re
import threading
import unicodedata
from typing import Callable

# A whole message that is one of these asks to stop. Folded: lowercase, no
# accents, no punctuation.
STOP_PHRASES = frozenset(
    {
        "para",
        "pare",
        "parar",
        "para para",
        "pare pare",
        "para tudo",
        "pare tudo",
        "parar tudo",
        "para ai",
        "pare ai",
        "para agora",
        "pare agora",
        "para por favor",
        "pare por favor",
        "pode parar",
        "cancela",
        "cancele",
        "cancelar",
        "cancela tudo",
        "stop",
    }
)


def is_stop(text: str) -> bool:
    """True when the WHOLE message asks to stop ("para!"), not when it only
    has the word in it ("para o vídeo", "pare de rolar")."""
    folded = "".join(c for c in unicodedata.normalize("NFKD", text.lower()) if not unicodedata.combining(c))
    return " ".join(re.sub(r"[^\w\s]", " ", folded).split()) in STOP_PHRASES


class Conversation:
    """Messages from the user that the running task has not read yet. Thread-safe."""

    def __init__(self, talking: Callable[[], bool] = lambda: False):
        self._talking = talking
        self._lock = threading.Lock()
        self._messages: list[str] = []

    def add(self, text: str) -> None:
        with self._lock:
            self._messages.append(text)

    @property
    def pending(self) -> bool:
        with self._lock:
            return bool(self._messages)

    def take(self) -> list[str]:
        """The unread messages, oldest first; they count as read from now on."""
        with self._lock:
            out, self._messages = self._messages, []
        return out

    def talking(self) -> bool:
        """The user is speaking or writing a message right now."""
        return bool(self._talking())


class OwnWindow:
    """The window of Planador's own terminal, and the last other window seen.

    Nothing is known until `remember()` says which window the terminal is."""

    def __init__(self, get_front: Callable[[], object], set_front: Callable[[object], object] | None = None):
        self._get = get_front
        self._set = set_front
        self.terminal: object = None
        self.other: object = None

    def front(self) -> object:
        try:
            return self._get()
        except Exception:  # noqa: BLE001 - never worth failing a task for
            return None

    def remember(self) -> None:
        """The window in front now is the terminal."""
        front = self.front()
        if front:
            self.terminal = front
            if self.other == front:
                self.other = None

    def sample(self) -> None:
        """Note the window in front, when it is not the terminal."""
        if self.terminal is None:
            return
        front = self.front()
        if front and front != self.terminal:
            self.other = front

    def in_front(self) -> bool:
        return self.terminal is not None and self.front() == self.terminal

    def go_back(self) -> None:
        """With the terminal in front, give the focus to the last other window."""
        if self._set is None or self.other is None or not self.in_front():
            return
        try:
            self._set(self.other)
        except Exception:  # noqa: BLE001
            pass
