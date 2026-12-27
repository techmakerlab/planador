"""Kill switch: Esc twice within one second stops everything. Pure logic + flag.
Also the wait before a task starts, which a single Esc calls off."""

from __future__ import annotations

import threading
import time


class KillSwitch:
    def __init__(self, window_s: float = 1.0):
        self.window_s = window_s
        self._last_esc: float | None = None
        self._stopped = threading.Event()
        self.reason: str | None = None

    def on_escape(self, t: float) -> bool:
        """Feed an Esc key-down at time t (seconds). True if this triggers the stop."""
        if self._last_esc is not None and 0 <= t - self._last_esc <= self.window_s:
            self.trigger("Esc duas vezes")
            self._last_esc = None
            return True
        self._last_esc = t
        return False

    def trigger(self, reason: str) -> None:
        if not self._stopped.is_set():
            self.reason = reason
            self._stopped.set()

    @property
    def stopped(self) -> bool:
        return self._stopped.is_set()


def called_off(monitor, seconds: float, sleep=time.sleep, stopped=lambda: False) -> bool:
    """Wait `seconds` before a task; True as soon as the user presses Esc or
    `stopped()` says so. No task is running yet, so nobody else reads the monitor."""

    def poll() -> list:
        try:
            return monitor.poll() if monitor is not None else []
        except Exception:  # noqa: BLE001
            return []

    if monitor is not None:
        try:
            monitor.start()  # without push-to-talk nothing has started it yet
        except Exception:  # noqa: BLE001
            pass
    poll()  # an old Esc is not about this task
    left = seconds
    while left > 0:
        if stopped():
            return True
        step, before = min(0.05, left), time.monotonic()
        sleep(step)
        left -= max(step, time.monotonic() - before)
        if any(ev.kind == "esc" for ev in poll()):
            return True
    return stopped()
