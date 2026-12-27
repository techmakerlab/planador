"""Planners: whatever turns a screenshot and a task into command lines."""

from __future__ import annotations

from typing import Iterator, Protocol, Sequence


class PlannerError(RuntimeError):
    """The planner could not answer (not signed in, CLI missing, bad reply...)."""


class Planner(Protocol):
    """A planner may also have a `careful: bool` attribute. If it does, the loop sets
    it before each `plan()`: True when the task is not advancing, repeats itself or
    is due for a check, so the turn deserves more thought; False otherwise."""

    name: str

    def plan(self, system: str, context: str, images: Sequence[bytes]) -> Iterator[str]:
        """Yield text deltas of the reply. `images` are JPEG bytes, newest last."""
        ...

    def cancel(self) -> None:
        """Stop a `plan()` that is running (called from another thread)."""
        ...
