"""Where the time of a turn goes.

The accounting is exclusive: one phase is current at any moment, and changing
phase credits the time gone by to the one being left, so the phases of a turn
add up to the turn's total.
"""

from __future__ import annotations

import time
from contextlib import contextmanager
from typing import Callable, Iterable, Iterator

# phase -> what the user is shown
PHASES = {
    "screen": "espera pela tela",
    "elements": "leitura dos elementos",
    "think": "modelo pensando",
    "write": "modelo escrevendo",
    "act": "comandos",
    "wait": "pausas pedidas",
    "ask": "espera pela sua resposta",
    "listen": "ouvindo você",
    "close": "fechamento do modelo",
    "other": "outros",
}
# waiting for the model after a delta: "write" or "close", known only afterwards
_PENDING = "pending"


class TurnClock:
    def __init__(self, turn: int = 0, clock: Callable[[], float] = time.monotonic):
        self.turn = turn
        self.commands = 0  # commands executed in this turn
        self._clock = clock
        self._seconds = dict.fromkeys((*PHASES, _PENDING), 0.0)
        self._current = "other"
        self._since = clock()

    def switch(self, phase: str) -> str:
        """Make `phase` the current one; returns the one it replaces."""
        now = self._clock()
        self._seconds[self._current] += now - self._since
        previous, self._current, self._since = self._current, phase, now
        return previous

    @contextmanager
    def phase(self, name: str) -> Iterator[None]:
        previous = self.switch(name)
        try:
            yield
        finally:
            self.switch(previous)

    def _settle(self, phase: str) -> None:
        self._seconds[phase] += self._seconds[_PENDING]
        self._seconds[_PENDING] = 0.0

    def stream(self, plan: Callable[[], Iterable[str]]) -> Iterator[str]:
        """Call `plan` and pass its deltas through, timing only the waits for
        them: up to the first with any text is "think", between two is "write",
        after the last (and closing the stream early) is "close". Close this generator to close
        the planner's."""
        self.switch("think")
        started = False
        deltas = None
        try:
            deltas = iter(plan())
            for delta in deltas:
                self.switch("other")  # what the caller does with the delta
                self._settle("write")
                # a blank one only ends a message, such as the call that reads the screenshot file
                started = started or bool(delta.strip())
                yield delta
                self.switch(_PENDING if started else "think")
        finally:
            if started:
                self.switch("close")
            close = getattr(deltas, "close", None)
            if close is not None:
                try:
                    close()
                except Exception:  # noqa: BLE001 - timing must not fail a task
                    pass
            self.switch("other")
            self._settle("close")

    def finish(self) -> dict[str, float]:
        """Seconds spent in each phase up to now."""
        self.switch(self._current)
        self._settle("close")
        return {name: self._seconds[name] for name in PHASES}


def summary(turns: list[dict[str, float]]) -> str:
    """The average turn, longest phase first, e.g. "modelo pensando 2,1 s, comandos 0,6 s"."""
    if not turns:
        return ""
    averages = {name: sum(t.get(name, 0.0) for t in turns) / len(turns) for name in PHASES}
    parts = []
    for name, seconds in sorted(averages.items(), key=lambda kv: -kv[1]):
        shown = f"{seconds:.1f}"
        if shown != "0.0":
            parts.append(f"{PHASES[name]} {shown.replace('.', ',')} s")
    return ", ".join(parts)
