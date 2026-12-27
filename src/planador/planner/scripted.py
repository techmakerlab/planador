"""Planners that need no model: a fixed script, and one that finds targets by colour.

Used by the tests, the demo and `planador selftest`, so that capture, the
coordinate mapping and input can be checked on a real screen without Claude.
"""

from __future__ import annotations

import io
from typing import Callable, Iterator, Sequence

from PIL import Image

from . import PlannerError


class ScriptedPlanner:
    """Replies with the next entry of `turns` on every call."""

    name = "scripted"

    def __init__(self, turns: Sequence[str | Callable[[str, Sequence[bytes]], str]], chunk: int = 7):
        self.turns = list(turns)
        self.calls: list[tuple[str, str, int]] = []
        self.chunk = chunk
        self._cancelled = False

    def plan(self, system: str, context: str, images: Sequence[bytes]) -> Iterator[str]:
        self._cancelled = False
        i = len(self.calls)
        self.calls.append((system, context, len(images)))
        if i >= len(self.turns):
            raise PlannerError("scripted planner has no more turns")
        turn = self.turns[i]
        text = turn(context, images) if callable(turn) else turn
        # in small pieces, like a stream
        for j in range(0, len(text), self.chunk):
            if self._cancelled:
                return
            yield text[j : j + self.chunk]

    def cancel(self) -> None:
        self._cancelled = True


def find_color(jpeg: bytes, rgb: tuple[int, int, int], tolerance: int = 45, min_pixels: int = 150):
    """Centre (x, y) and pixel count of the area of `rgb` in the image, or None.
    Works on the JPEG the planner gets, so it also checks the downscale. The
    centre is the median, so a few stray pixels elsewhere do not move it."""
    img = Image.open(io.BytesIO(jpeg)).convert("RGB")
    w, _ = img.size
    r0, g0, b0 = rgb
    xs: list[int] = []
    ys: list[int] = []
    data = img.get_flattened_data() if hasattr(img, "get_flattened_data") else img.getdata()
    for i, (r, g, b) in enumerate(data):
        if abs(r - r0) <= tolerance and abs(g - g0) <= tolerance and abs(b - b0) <= tolerance:
            xs.append(i % w)
            ys.append(i // w)
    if len(xs) < min_pixels:
        return None
    xs.sort()
    ys.sort()
    return xs[len(xs) // 2], ys[len(ys) // 2], len(xs)


PROBE_PREFIX = "probe:"


def probe_lines(context: str, jpeg: bytes | None) -> str:
    """What a planner that can see would write for the fixture page
    (planador.fixture), found by colour alone: click the pink field, type the
    text after `probe:` in the task, click the green OK button, done.

    The stage is read from the history in the context, since every call is a
    fresh one. It is the model-free stand-in used by the tests and by
    `planador selftest` to check capture, coordinates and input on a real screen."""
    from ..fixture import FIELD_RGB, OK_RGB

    task = ""
    for line in context.splitlines():
        if line.startswith("Task from the user:"):
            task = line.split(":", 1)[1].strip()
            break
    text = task.split(PROBE_PREFIX, 1)[1].strip() if PROBE_PREFIX in task else "planador"
    done_lines = [ln for ln in context.splitlines() if ln.rstrip().endswith("-> ok")]
    typed = any(": type " in ln for ln in done_lines)
    clicks = sum(1 for ln in done_lines if ": click " in ln)
    if jpeg is None:
        return 'say "no screenshot"\ndone "probe failed: no screenshot"\n'
    if not typed:
        hit = find_color(jpeg, FIELD_RGB)
        if hit is None:
            return 'done "probe failed: field colour not found on screen"\n'
        escaped = text.replace("\\", "\\\\").replace('"', '\\"')
        return f'click {hit[0]} {hit[1]}\ntype "{escaped}"\n'
    if clicks < 2:
        hit = find_color(jpeg, OK_RGB)
        if hit is None:
            return 'done "probe failed: button colour not found on screen"\n'
        return f"click {hit[0]} {hit[1]}\n"
    return 'done "probe ok"\n'


class ProbePlanner:
    """`probe_lines` as a planner, with no CLI in between."""

    name = "probe"

    def __init__(self):
        self.calls = 0

    def plan(self, system: str, context: str, images: Sequence[bytes]) -> Iterator[str]:
        self.calls += 1
        yield probe_lines(context, images[-1] if images else None)

    def cancel(self) -> None:
        pass
