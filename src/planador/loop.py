"""The agent loop.

Per turn: wait for the screen to settle, take a screenshot, build the
context, stream the planner's reply, and run each complete line through the
safety gate and the executor while the planner keeps writing. Then look at
the screen again. The design follows Freefall's planner loop (see NOTICE).
"""

from __future__ import annotations

import json
import threading
import time
from contextlib import closing, nullcontext
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

from .backends.base import Backend, TypingBlocked
from .commands import Command, LineParser, Rejected, describe
from .conversation import Conversation, OwnWindow
from .elements import ElementTable
from .executor import Executor, Stopped
from .frames import Frame, diff_score, fine_thumbnail, make_frame, mostly_covered, same_screen, thumbnail
from .killswitch import KillSwitch
from .planner import Planner, PlannerError
from .prompt import CONFIRM_LEVELS, build_context, system_prompt
from .safety import SafetyGate, Verdict
from .timing import TurnClock, summary

MODES = ("dry-run", "drive")


# The planner is told once it has sent the very same commands in this many turns.
REPEAT_NOTICE = 3
# Turns in a row that got nowhere: from the first number on the planner is told
# to try another way; at the second the task stops as "stuck".
STUCK_WARN = 4
STUCK_STOP = 8
# Every so many turns of a run the planner is asked to check that it is getting somewhere.
CHECK_EVERY = 30
# After the user stops talking, their key and mouse events may still be queued:
# they are not a takeover.
TALK_GRACE_S = 0.3
# Refused because Planador's own terminal is in front.
OWN_WINDOW_HISTORY = (
    "Planador's own terminal window is in front, and what you type there would be read as a message from the user; "
    "click the window of the app you want first, or press alt+tab"
)
OWN_WINDOW_SHOWN = "o terminal do Planador está na frente"
OWN_DROP_HISTORY = (
    "that right click, middle click or drop lands on Planador's own terminal window, which would paste into it"
)
OWN_DROP_SHOWN = "cairia no terminal do Planador e colaria lá"
# How long the terminal is given to leave the front before text is refused, and
# how long the window in front must hold still after a command that moves the focus.
OWN_WINDOW_WAIT_S = 0.5
FOCUS_SETTLE_S = 0.08
# Points (across, down) asked over the terminal's rectangle to find what of it shows.
TERMINAL_GRID = (32, 20)


def _duration(seconds: float) -> str:
    seconds = int(round(seconds))
    return f"{seconds} s" if seconds < 60 else f"{seconds // 60} min {seconds % 60:02d} s"


@dataclass
class Settings:
    mode: str = "dry-run"
    max_edge: int = 1280  # long edge of the screenshot the planner sees
    jpeg_quality: int = 75
    max_turns: int = 200  # a safety ceiling only: a task that gets nowhere stops long before
    max_commands_per_turn: int = 10
    max_declines: int = 2
    settle_min_s: float = 0.25
    settle_max_s: float = 2.0
    # What of the user's own input stops a task while commands run. Off by default:
    # Esc twice is then the only stop (besides Ctrl+C in the terminal).
    takeover_mouse: bool = False  # moving the mouse, a click, the wheel
    takeover_keys: bool = False  # any key other than Esc
    elements: bool = True  # use the backend's element table when it has one
    debug_dir: str | None = None  # save each turn's screenshot, context and reply here (for troubleshooting)
    # How often the user is asked first: "always" (anything that sends, deletes,
    # buys...), "risky" (only what cannot be undone, reaches other people or
    # costs money) or "never" (no questions; the deny rules still apply).
    confirm: str = "risky"
    glow: bool = True  # light up the cursor during a live task, where the backend can


@dataclass
class Result:
    status: str  # done, planned, stopped, takeover, declined, failed, stuck, max_turns
    summary: str = ""
    turns: int = 0
    log: list[str] = field(default_factory=list)
    seconds: float = 0.0  # how long the task ran
    notes: list[str] = field(default_factory=list)  # what the planner noted for itself
    said: list[str] = field(default_factory=list)  # what it told the user with say
    task: str = ""
    turn_times: list[dict[str, float]] = field(default_factory=list)  # seconds per phase, this run's turns
    messages: list[tuple[int, str]] = field(default_factory=list)  # (turn, what the user said while it worked)
    seen: int = 0  # how many of `messages` the planner has already had a whole turn for

    @property
    def ok(self) -> bool:
        return self.status in ("done", "planned")


Confirm = Callable[[str, str], bool]  # (what will run, why it asks) -> yes?
Sink = Callable[[str, str], None]  # (kind, text): what the user is shown


def _no_confirm(what: str, why: str) -> bool:
    return False


def _no_sink(kind: str, text: str) -> None:
    pass


class Agent:
    def __init__(
        self,
        backend: Backend,
        planner: Planner,
        platform: str,
        *,
        settings: Settings | None = None,
        confirm: Confirm = _no_confirm,
        sink: Sink = _no_sink,
        kill: KillSwitch | None = None,
        front_app: Callable[[], str | None] | None = None,
        conversation: Conversation | None = None,
        own_window: OwnWindow | None = None,
    ):
        self.backend = backend
        self.planner = planner
        self.platform = platform
        self.s = settings or Settings()
        if self.s.mode not in MODES:
            raise ValueError(f"unknown mode {self.s.mode!r}")
        if self.s.confirm not in CONFIRM_LEVELS:
            raise ValueError(f"unknown confirm level {self.s.confirm!r}")
        self.confirm = confirm
        self.sink = sink
        self.kill = kill or KillSwitch()
        self.front_app = front_app
        self.conversation = conversation  # what the user says while the task runs
        self.own_window = own_window  # Planador's terminal: never typed into
        self._planning = False  # a plan() call is being read
        self._talked_at = float("-inf")  # when the user was last seen talking
        self.gate = SafetyGate(platform)
        self.executor = Executor(backend.input, should_stop=self._should_stop, may_type=self._may_type)
        self._input_lock = threading.Lock()  # a command running, or held keys being let go
        self._let_go: list[str] = []  # let go of by the watcher, not yet in the history
        self._cancel_lock = threading.Lock()  # for _planning and _canceller
        self._canceller: threading.Thread | None = None
        self._confirm_open = False
        self._acting = False  # commands are running: the user's input is a takeover
        self._ignore_user = False  # a confirmation is open: the user's input is their answer
        self._takeover = False
        self._clock: TurnClock | None = None  # the turn being timed
        self._task_started = ""
        self._last_before: object = None  # planner.last before this turn's plan() call
        self._planned = False  # plan() was called in this turn
        self._watch_stop = threading.Event()
        self._watcher: threading.Thread | None = None

    # ---------------------------------------------------------------- user input
    def _should_stop(self) -> bool:
        return self.kill.stopped or self._takeover

    def _watch(self) -> None:
        mon = self.backend.monitor
        while not self._watch_stop.is_set():
            try:
                events = mon.poll() if mon is not None else []
            except Exception:
                events = []
            talking = self._talking()
            if talking:
                self._talked_at = time.monotonic()
            speaking = talking or time.monotonic() - self._talked_at < TALK_GRACE_S
            for ev in events:
                if ev.kind == "esc":  # also with a question open: the box itself ignores Esc
                    self.kill.on_escape(ev.t)
                elif self._ignore_user:
                    continue
                elif not speaking and (
                    (ev.kind in ("mouse", "move") and self.s.takeover_mouse)
                    or (ev.kind == "activity" and self.s.takeover_keys)
                ) and (self._acting or self._holding()):
                    self._takeover = True
            if self.own_window is not None and not (speaking or self._ignore_user):
                self.own_window.sample()
            # on a stop too: the main thread may still be busy closing the planner's process
            if talking or self._pending() or self._should_stop():
                self._let_go_of_keys()
            if self._should_stop():
                self._set_glow(False)
            if self._confirm_open and self.kill.stopped:
                self._answer_no()
            # repeated while it applies: plan() clears an earlier cancel when it starts
            with self._cancel_lock:
                if self._should_stop() or (self._planning and self._pending()):
                    self._cancel_in_background()
            self._watch_stop.wait(0.02)

    def _holding(self) -> bool:
        return bool(self.executor.held_keys or self.executor.held_buttons)

    def _let_go_of_keys(self) -> None:
        """The user is talking or writing: nothing stays held down. Not while a
        command runs; the watcher must never wait for one."""
        if not self._holding() or not self._input_lock.acquire(blocking=False):
            return
        try:
            self._let_go += self.executor.release_all()
        finally:
            self._input_lock.release()

    def _note_let_go(self, history: list[str], turn: int) -> bool:
        """Tell the planner what was let go of. Call with _input_lock held."""
        if not self._let_go:
            return False
        history.append(
            f"turn {turn}: what you held ({', '.join(self._let_go)}) was let go because the user was talking "
            "or writing; hold it again if you still need it"
        )
        self._let_go = []
        return True

    def _answer_no(self) -> None:
        if self.backend.close_confirm is not None:
            try:
                self.backend.close_confirm()
            except Exception:  # noqa: BLE001 - the box then waits for the user, as before
                pass

    # ----------------------------------------------------------------- planner
    def _cancel_in_background(self) -> None:
        """planner.cancel() can take a while (taskkill) and the watcher has Esc to
        read. One at a time. Call with _cancel_lock held."""
        if self._canceller is None or not self._canceller.is_alive():
            self._canceller = threading.Thread(target=self._cancel_planner, name="planador-cancel", daemon=True)
            self._canceller.start()

    def _cancel_planner(self) -> None:
        try:
            self.planner.cancel()
        except Exception:  # noqa: BLE001
            pass

    def _wait_for_cancel(self) -> None:
        """A cancel meant for an earlier call must be over before the next plan()."""
        with self._cancel_lock:
            canceller = self._canceller
        if canceller is not None:
            canceller.join(timeout=15)

    # ------------------------------------------------------------- conversation
    def _pending(self) -> bool:
        return self.conversation is not None and self.conversation.pending

    def _talking(self) -> bool:
        return self.conversation is not None and self.conversation.talking()

    def _listen(self, clock: TurnClock) -> None:
        """Hold while the user is speaking or writing. A stop ends the wait."""
        if not self._talking():
            return
        with clock.phase("listen"):
            while self._talking():
                if self._should_stop():
                    raise Stopped()
                time.sleep(0.02)

    def _message_waiting(self, clock: TurnClock) -> bool:
        """Asked before the task ends: once the user is done talking, is there a message?"""
        self._listen(clock)
        if self._should_stop():
            raise Stopped()
        return self._pending()

    def _take_messages(self, res: Result) -> bool:
        if self.conversation is None:
            return False
        taken = self.conversation.take()
        res.messages.extend((res.turns, text) for text in taken)
        return bool(taken)

    # ------------------------------------------------------- Planador's terminal
    def _may_type(self) -> bool:
        return self.own_window is None or not self.own_window.in_front()

    def _leaves_window(self, cmd: Command) -> bool:
        """win alone and alt+tab take the focus elsewhere."""
        if cmd.verb != "press":
            return False
        key, mods = cmd.args["key"], {*cmd.args["mods"], *self.executor.held_keys}
        return (key is None and mods == {"win"}) or (key == "tab" and "alt" in mods)

    def _settle_focus(self) -> None:
        """Wait, briefly, for the window in front to stop changing."""
        front, since = self.own_window.front(), time.monotonic()
        end = since + OWN_WINDOW_WAIT_S
        while time.monotonic() < min(end, since + FOCUS_SETTLE_S):
            self.executor.pause(0.02)
            now = self.own_window.front()
            if now != front:
                front, since = now, time.monotonic()

    def _own_window_refusal(self, cmd: Command, frame: Frame, state: _Turn) -> tuple[str, str] | None:
        """(for the history, for the user) when the command would put text into
        Planador's own terminal."""
        own = self.own_window
        if own is None or own.terminal is None:
            return None
        if cmd.verb in ("type", "el_type", "press"):
            if self._leaves_window(cmd):
                return None
            if state.focus_moving:
                self._settle_focus()
                state.focus_moving = False  # waited for: not again until something moves it
            end = time.monotonic() + OWN_WINDOW_WAIT_S
            while own.in_front() and time.monotonic() < end:
                self.executor.pause(0.02)
            return (OWN_WINDOW_HISTORY, OWN_WINDOW_SHOWN) if own.in_front() else None
        if self.backend.window_at is None:
            return None
        try:
            if cmd.verb == "drag":
                point = frame.to_screen(cmd.args["x2"], cmd.args["y2"])
            elif cmd.verb == "click" and cmd.args["button"] != "left":
                point = frame.to_screen(cmd.args["x"], cmd.args["y"])
            elif cmd.verb == "release_mouse" or (cmd.verb == "hold_mouse" and cmd.args["button"] != "left"):
                point = self.backend.input.pointer()
            else:
                return None
            hit = self.backend.window_at(*point) == own.terminal
        except Exception:  # noqa: BLE001
            return None
        return (OWN_DROP_HISTORY, OWN_DROP_SHOWN) if hit else None

    # -------------------------------------------------------------------- screen
    def _uncounted(self, frame: Frame) -> list:
        """The parts of the thumbnail whose changes say nothing about the task:
        what shows of Planador's terminal (it prints on every turn) and what is
        outside the work area (the taskbar's clock). Empty when nothing is known."""
        left, top, width, height = frame.screen
        screen = (left, top, left + width, top + height)
        rects = []
        try:
            work = self.backend.work_area(screen) if self.backend.work_area else None
            if work is not None:
                rects += [
                    (screen[0], screen[1], screen[2], work[1]), (screen[0], work[3], screen[2], screen[3]),
                    (screen[0], screen[1], work[0], screen[3]), (work[2], screen[1], screen[2], screen[3]),
                ]  # fmt: skip
        except Exception:  # noqa: BLE001 - then the taskbar counts
            pass
        try:
            rects += self._terminal_showing(screen)
        except Exception:  # noqa: BLE001 - then the terminal counts
            pass
        return [box for rect in rects if (box := frame.fine_box(rect))]

    def _terminal_showing(self, screen: tuple[int, int, int, int]) -> list[tuple[int, int, int, int]]:
        """The cells of the terminal's rectangle, cut to `screen`, where the
        window on top really is the terminal: an app covering it is not masked."""
        terminal = self.own_window.terminal if self.own_window is not None else None
        if terminal is None or self.backend.window_rect is None or self.backend.window_at is None:
            return []
        rect = self.backend.window_rect(terminal)
        if rect is None:
            return []
        left, top = max(rect[0], screen[0]), max(rect[1], screen[1])
        width, height = min(rect[2], screen[2]) - left, min(rect[3], screen[3]) - top
        if width <= 0 or height <= 0:
            return []
        across, down = TERMINAL_GRID
        xs = [left + width * i // across for i in range(across + 1)]
        ys = [top + height * j // down for j in range(down + 1)]
        return [
            (x0, y0, x1, y1)
            for x0, x1 in zip(xs, xs[1:])
            for y0, y1 in zip(ys, ys[1:])
            if self.backend.window_at((x0 + x1) // 2, (y0 + y1) // 2) == terminal
        ]

    def _grab(self) -> tuple[Frame, object]:
        raw, origin = self.backend.screen.grab()
        frame = make_frame(raw, origin, self.s.max_edge)
        return frame, thumbnail(frame.image)

    def _window_note(self) -> str | None:
        """What the backend says about a window in front that the screenshot does not show."""
        note = getattr(self.backend, "window_note", None)
        if note is None:
            return None
        try:
            return note() or None
        except Exception:  # noqa: BLE001 - a hint only; never worth failing a turn for
            return None

    def _settled_frame(self) -> tuple[Frame, object]:
        """A screenshot taken once the screen has stopped changing (or after settle_max_s)."""
        t0 = time.monotonic()
        self.executor.pause(self.s.settle_min_s)
        glow = getattr(self.backend, "glow", None)
        # once around all the grabs: in a screen recording the glow blinks once per turn, not once per grab
        with glow.unseen() if glow is not None else nullcontext():
            frame, thumb = self._grab()
            while time.monotonic() - t0 < self.s.settle_max_s:
                self.executor.pause(0.15)
                nxt, nthumb = self._grab()
                still = diff_score(thumb, nthumb) < 0.4
                frame, thumb = nxt, nthumb
                if still:
                    break
        return frame, thumb

    def _set_glow(self, on: bool) -> None:
        """Only a live task lights the cursor up: a dry run never moves it."""
        glow = getattr(self.backend, "glow", None)
        if glow is None or not self.s.glow or self.s.mode != "drive":
            return
        try:
            glow.show() if on else glow.hide()
        except Exception:  # noqa: BLE001 - decoration: never worth failing a task for
            pass

    def _tell_glow_error(self) -> None:
        glow = getattr(self.backend, "glow", None)
        error = getattr(glow, "error", None)
        if error and self.s.glow and self.s.mode == "drive":
            glow.error = None  # it never comes back: said once is enough
            self.sink("glow", error)

    # ---------------------------------------------------------------------- run
    def run(self, task: str, resume: Result | None = None, earlier: list[str] | None = None) -> Result:
        """Run `task`. With `resume`, go on from where that earlier run of the
        same task stopped: its history and notes come along and the turns keep
        counting, so the planner does not start over. `earlier` are lines about
        the tasks before this one (prompt.remember_line), shown in every turn."""
        res = Result("failed", task=task)
        self._earlier = list(earlier or [])
        if resume is not None:
            res.turns = resume.turns
            res.log = list(resume.log)
            res.notes = list(resume.notes)
            res.said = list(resume.said)
            res.messages = list(resume.messages)
            res.seen = resume.seen
            res.log.append(
                f"turn {resume.turns}: the task stopped here ({resume.status}); the user asked to continue it. "
                "The screen may have changed since: look before you act"
            )
        started = time.monotonic()
        self._task_started = datetime.now().astimezone().isoformat(timespec="milliseconds")
        self._clock = None
        self._takeover = False
        self._planning = False
        self._talked_at = float("-inf")
        self._let_go = []
        self._pressed_at = None
        mon = self.backend.monitor
        if mon is not None:
            mon.start()
            try:
                mon.poll()  # what the user did before this task (an old Esc, say) is not about it
            except Exception:
                pass
        self._watch_stop.clear()
        self._watcher = threading.Thread(target=self._watch, name="planador-watch", daemon=True)
        self._watcher.start()
        try:
            self._set_glow(True)
            self._run(task, res, was_stuck=resume is not None and resume.status == "stuck")
        except Stopped:
            self._finish_stopped(res)
        except PlannerError as exc:
            if self._should_stop():
                self._finish_stopped(res)
            else:
                res.status, res.summary = "failed", f"planner: {exc}"
        finally:
            phases = self._clock.finish() if self._clock is not None else None
            self._acting = False
            self._watch_stop.set()
            try:
                if self._watcher is not None:
                    self._watcher.join(timeout=1)
            finally:  # a second Ctrl+C may cut the wait short
                try:
                    # keys first: cancelling the planner can take a while
                    released = self.executor.release_all()
                finally:
                    self._set_glow(False)
            with self._input_lock:
                if self._should_stop():  # the watcher may have got there first
                    released, self._let_go = self._let_go + released, []
                self._note_let_go(res.log, res.turns)
            if released:
                res.log.append("released: " + ", ".join(released))
            self._cancel_planner()
            self._wait_for_cancel()
            # last: it may write to disk, and a slow disk must not delay letting go of the keys
            self._end_turn(res, phases)
        self._tell_glow_error()
        res.seconds = time.monotonic() - started
        self.sink("end", f"{res.status}: {res.summary}".rstrip(": "))
        took = f"{res.turns} {'turno' if res.turns == 1 else 'turnos'} em {_duration(res.seconds)}"
        phases = summary(res.turn_times)
        self.sink("time", f"{took}; média por turno: {phases}" if phases else took)
        return res

    def _end_turn(self, res: Result, phases: dict[str, float] | None = None) -> None:
        """Keep the times of the turn that just ended, however it ended.
        `phases` are its times when they were already taken."""
        clock, self._clock = self._clock, None
        if clock is None:
            return
        if phases is None:
            phases = clock.finish()
        res.turn_times.append(phases)
        if not self.s.debug_dir:
            return
        try:
            row: dict = {
                "task_started": self._task_started,
                "turn": clock.turn,
                "phases": {name: round(s, 3) for name, s in phases.items()},
                "total": round(sum(phases.values()), 3),
                "commands": clock.commands,
            }
            last = getattr(self.planner, "last", None)
            # only what this turn's call wrote, and only numbers, the model's name and the effort
            if self._planned and last and last is not self._last_before:
                for key in ("model", "effort"):
                    if isinstance(last.get(key), str):
                        row[key] = last[key]
                for key in ("first_token_s", "duration_s", "cost_usd"):
                    if isinstance(last.get(key), (int, float)):
                        row[key] = last[key]
                usage = last.get("usage")
                if isinstance(usage, dict):
                    keys = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")
                    row["usage"] = {k: usage[k] for k in keys if isinstance(usage.get(k), (int, float))}
            folder = Path(self.s.debug_dir)
            folder.mkdir(parents=True, exist_ok=True)
            with (folder / "timing.jsonl").open("a", encoding="utf-8") as f:
                f.write(json.dumps(row) + "\n")
        except Exception:  # noqa: BLE001 - troubleshooting only; never fails the run
            pass

    def _finish_stopped(self, res: Result) -> None:
        if self.kill.stopped:
            res.status, res.summary = "stopped", self.kill.reason or "parado"
        else:
            res.status, res.summary = "takeover", "você usou o mouse ou o teclado; parei"

    def _run(self, task: str, res: Result, was_stuck: bool = False) -> None:
        s = self.s
        history = res.log
        notes = res.notes
        first = res.turns + 1  # 1, or the turn after the one a resumed task stopped at
        limit = res.turns + s.max_turns
        declines = 0
        empties = 0
        prev_fine = None
        prev_skip: list = []
        last: _Turn | None = None  # the turn before this one
        progress = _Progress()
        seen: dict[tuple[str, ...], int] = {}  # the commands of each turn -> in how many turns they were sent
        repeated: tuple[int, str] | None = None
        use_elements = s.elements and self.backend.elements is not None
        system = system_prompt(self.platform, elements=use_elements, confirm=s.confirm)

        turn = res.turns
        while True:
            if turn >= limit:
                # a message that arrived as the limit was reached still gets a turn
                if self._clock is None or not self._message_waiting(self._clock):
                    break
                limit += 1
            turn += 1
            self._end_turn(res)  # the one before
            res.turns = turn
            clock = self._clock = TurnClock(turn)
            self._planned = False
            frame, thumb, fine = self._look(clock)
            same = prev_fine is not None and same_screen(prev_fine, fine)
            unchanged = last is not None and last.acted and same
            skip = self._uncounted(frame)
            stayed: bool | None = False  # for progress; None: too little on show to tell
            if prev_fine is not None:
                both = prev_skip + skip  # the terminal may have moved in between
                stayed = None if mostly_covered(both) else same_screen(prev_fine, fine, skip=both)
            prev_fine, prev_skip = fine, skip
            if last is not None:
                progress.after(last, stayed)
            if progress.stalled >= STUCK_STOP and not self._message_waiting(clock):
                res.turns = turn - 1  # this one only looked at the screen
                self._clock = None
                res.status, res.summary = "stuck", progress.summary()
                return
            table = ElementTable()
            if use_elements:
                with clock.phase("elements"):
                    try:
                        table = ElementTable(self.backend.elements.snapshot())
                    except Exception as exc:  # the table is a help, never a requirement
                        res.log.append(f"elements: {exc}")
            try:
                pointer = frame.to_image(*self.backend.input.pointer())
            except Exception:
                pointer = None
            if self._take_messages(res):
                progress.reset()
                declines = empties = 0
            new_messages = len(res.messages) - res.seen
            with self._input_lock:
                self._note_let_go(history, turn - 1)
            check_progress = (turn - first + 1) % CHECK_EVERY == 0
            if hasattr(self.planner, "careful"):  # optional, see planner.Planner
                self.planner.careful = (
                    progress.stalled >= 1 or repeated is not None or check_progress or (was_stuck and turn == first)
                )
            context = build_context(
                task=task,
                frame=frame,
                turn=turn,
                mode=s.mode,
                history=history,
                notes=notes,
                held=self.executor.held_keys + [f"mouse {b}" for b in self.executor.held_buttons],
                pointer=pointer,
                table=table if table else None,
                unchanged=unchanged,
                repeated=repeated,
                window_note=self._window_note(),
                earlier_tasks=getattr(self, "_earlier", None),
                messages=res.messages,
                new_messages=new_messages,
                stalled=progress.stalled if progress.stalled >= STUCK_WARN else 0,
                check_progress=check_progress,
            )
            state = self._reply(res, turn, clock, frame, table, system, context)
            last = state
            state.answered = bool(new_messages and state.said)
            if state.declined:
                declines += 1
            repeated = None
            if state.ran:
                key = tuple(state.ran)
                seen[key] = seen.get(key, 0) + 1
                if seen[key] >= REPEAT_NOTICE:
                    repeated = (seen[key], state.ran[0])

            if state.interrupted or self._pending():
                state.interrupted = True
                if self._pending():
                    history.append(
                        f"turn {turn}: the user sent a message, so the rest of your reply was not run; "
                        "read it and go on from the screen"
                    )
                continue
            res.seen = len(res.messages)

            if state.pending_confirm and not state.aborted and state.done is None and s.mode == "drive":
                history.append(f"turn {turn}: confirm had no step after it; write the step right after confirm")
            end: tuple[str, str] | None = None
            if state.done is not None:
                end = ("done", state.done)
            elif s.mode == "dry-run":
                end = ("planned", "dry-run: mostrei o que faria e não executei nada")
            elif state.said and state.steps == 0 and not state.aborted:
                # the planner only spoke: it is waiting for the user, so the task ends
                # here, unless it was answering a message and may still be working
                if not new_messages:
                    end = ("done", state.said)
            elif declines >= s.max_declines:
                end = ("declined", "você recusou os passos que pediam confirmação")
            elif state.count == 0:
                empties += 1
                if empties >= 2:
                    end = ("failed", "o planner respondeu sem nenhum comando")
                else:
                    history.append(f"turn {turn}: your reply had no command lines")
            if state.count:
                empties = 0
            if end is None:
                continue
            if not self._message_waiting(clock):
                res.status, res.summary = end
                return
            history.append(f"turn {turn}: the task did not end yet: the user sent a message")
            declines = empties = 0
        res.status, res.summary = "max_turns", f"parei depois de {res.turns} turnos sem concluir"

    def _look(self, clock: TurnClock) -> tuple[Frame, object, object]:
        """The turn's screenshot, taken while the user is not talking."""
        while True:
            self._listen(clock)
            with clock.phase("screen"):
                frame, thumb = self._settled_frame()
                fine = fine_thumbnail(frame.image)
            if not self._talking():
                return frame, thumb, fine

    def _reply(
        self, res: Result, turn: int, clock: TurnClock, frame: Frame, table: ElementTable, system: str, context: str
    ) -> _Turn:
        """Call the planner and run its lines as they arrive."""
        s = self.s
        history = res.log
        parser = LineParser(frame.size, table.ids if table else None)
        self.sink("turn", f"turno {turn}")
        state = _Turn()

        def handle(item) -> None:
            if state.aborted or state.done is not None or state.interrupted:
                return
            self._listen(clock)
            if self._pending():
                state.interrupted = True
                return
            self._handle(item, state, res, turn, clock, frame, table)

        jpeg = frame.jpeg(s.jpeg_quality)
        reply: list[str] = []
        self._debug(turn, jpeg=jpeg, context=context)
        self._last_before = getattr(self.planner, "last", None)
        self._planned = True
        self._wait_for_cancel()
        self._planning = True
        try:
            # closed on every way out, so a break or a stop closes the planner's stream at once
            with closing(clock.stream(lambda: self.planner.plan(system, context, [jpeg]))) as deltas:
                for delta in deltas:
                    reply.append(delta)
                    if self._should_stop():
                        raise Stopped()
                    if self._pending():
                        state.interrupted = True
                    for item in parser.feed(delta):
                        handle(item)
                        if self._should_stop():
                            raise Stopped()
                    if state.aborted or state.done is not None or state.interrupted:
                        clock.switch("close")
                        self.planner.cancel()
                        break
                else:
                    if self._should_stop():
                        raise Stopped()
                    # a stream cancelled for a message ends like any other: its last,
                    # unfinished line must not run
                    if not self._pending():
                        for item in parser.flush():
                            handle(item)
        except PlannerError:
            if not (state.interrupted or self._pending()):
                raise
            state.interrupted = True  # the call was being cut off anyway
        finally:
            with self._cancel_lock:
                self._planning = False
        self._acting = False
        self._debug(turn, reply="".join(reply), history=history)
        if self._should_stop():
            raise Stopped()
        return state

    def _handle(
        self, item, state: _Turn, res: Result, turn: int, clock: TurnClock, frame: Frame, table: ElementTable
    ) -> None:
        """One line of the reply."""
        s = self.s
        history = res.log
        if isinstance(item, Rejected):
            history.append(f"turn {turn}: {item.raw} -> refused: {item.reason}")
            self.sink("refused", f"{item.raw}  ({item.reason})")
            state.count += 1
            state.aborted = True
            state.problem = f"linha inválida: {item.raw} ({item.reason})"
            return
        cmd: Command = item
        line = describe(cmd)
        state.count += 1
        if state.count > s.max_commands_per_turn:
            history.append(f"turn {turn}: {line} -> skipped: too many lines in one turn")
            state.aborted = True
            return
        if cmd.verb == "say":
            self.sink("say", cmd.args["text"])
            res.said.append(cmd.args["text"])
            history.append(f"turn {turn}: {line} -> shown to the user")
            state.said = cmd.args["text"]
            res.seen = len(res.messages)  # answered, even if the turn is cut off later
            return
        if cmd.verb == "note":
            res.notes.append(cmd.args["text"])
            self.sink("note", cmd.args["text"])
            return
        if cmd.verb == "done":
            state.done = cmd.args["text"]
            return
        target = focused = None
        if table:
            lands_on_focus = cmd.verb == "type" or (
                cmd.verb == "press" and cmd.args["key"] in ("enter", "space")
            )
            if state.focus_moved and lands_on_focus:
                # the focus was moved earlier in this turn: ask the platform
                # again, so typing never lands in a password field unseen
                with clock.phase("elements"):
                    try:
                        state.focus_table = ElementTable(self.backend.elements.snapshot())
                    except Exception:
                        state.focus_table = ElementTable()
                state.focus_moved = False
            focused = (state.focus_table if state.focus_table is not None else table).focused()
            if cmd.verb in ("el_press", "el_focus", "el_type"):
                target = table.get(cmd.args["id"])
            elif cmd.verb in ("click", "double"):
                target = table.at(*frame.to_screen(cmd.args["x"], cmd.args["y"]))
            elif cmd.verb == "drag":
                target = table.at(*frame.to_screen(cmd.args["x2"], cmd.args["y2"]))
        app = None
        if self.front_app is not None:
            try:
                app = self.front_app()
            except Exception:
                app = None
        state.steps += 1
        verdict: Verdict = self.gate.check(
            cmd, target=target, focused=focused, front_app=app, held=self.executor.held_keys
        )
        if verdict.kind == "deny":
            history.append(f"turn {turn}: {line} -> refused by the safety gate: {verdict.reason}")
            self.sink("denied", f"{line}  ({verdict.reason})")
            state.aborted = True
            state.problem = f"recusado pelo safety gate: {line} ({verdict.reason})"
            return
        if s.mode == "dry-run":
            note = f"  (pediria confirmação: {verdict.reason})" if verdict.kind == "confirm" else ""
            self.sink("plan", line + note)
            history.append(f"turn {turn}: {line} -> planned, not executed (dry run)")
            return
        if cmd.verb == "confirm":
            if s.confirm == "never":
                return  # no questions were asked for; the line is not a step
            # the planner announces its next step; the question is asked when that step arrives
            state.pending_confirm = cmd.args["text"]
            return
        ask = None
        if verdict.kind == "confirm":
            ask = (state.pending_confirm or line, verdict.reason)
        elif state.pending_confirm and cmd.mutating:
            ask = (state.pending_confirm, "o planner avisou antes deste passo")
        if ask is not None and s.confirm == "never":
            self.sink("unasked", f"{line}  ({ask[1]})")
            ask = None
        if ask is not None:
            if self._should_stop():
                raise Stopped()
            with clock.phase("ask"):
                yes = self._ask(ask[0], ask[1], line)
            if self._should_stop():
                raise Stopped()  # the box was closed by a stop: neither a yes nor the user's no
            if not yes:
                state.declined = True
                history.append(f"turn {turn}: {line} -> the user said no")
                self.sink("declined", line)
                state.aborted = True
                return
            state.pending_confirm = None
        self._run_command(cmd, line, state, res, turn, clock, frame, table)

    def _run_command(
        self, cmd: Command, line: str, state: _Turn, res: Result, turn: int, clock: TurnClock, frame: Frame,
        table: ElementTable,
    ) -> None:  # fmt: skip
        history = res.log
        while True:
            # last look before acting: the user may have spoken while the question was open
            self._listen(clock)
            if self._pending():
                history.append(f"turn {turn}: {line} -> not run: the user sent a message")
                state.interrupted = True
                return
            refusal = self._own_window_refusal(cmd, frame, state)
            with self._input_lock:
                if self._talking() or self._pending():
                    continue  # began since the last look: hold again
                if self._note_let_go(history, turn):
                    # the rest of the reply counted on what is no longer held
                    history.append(f"turn {turn}: {line} -> not run, nor the rest of your reply")
                    state.interrupted = True
                    return
                if refusal is not None:
                    if cmd.verb == "release_mouse" and self._release_away_from_terminal(cmd.args["button"], frame):
                        history.append(f"turn {turn}: the {cmd.args['button']} button was let go away from the terminal")
                    history.append(f"turn {turn}: {line} -> refused: {refusal[0]}")
                    self.sink("denied", f"{line}  ({refusal[1]})")
                    state.aborted = True
                    state.problem = f"recusado: {line} ({refusal[1]})"
                    return
                self.sink("run", line)
                self._acting = True
                try:
                    with clock.phase("wait" if cmd.verb == "wait" else "act"):
                        self.executor.run(cmd, frame, table if table else None)
                except Stopped:
                    raise
                except TypingBlocked as exc:
                    self._cut_typing(cmd, line, exc.typed, state, history, turn)
                    return
                except Exception as exc:
                    history.append(f"turn {turn}: {line} -> failed: {exc}")
                    self.sink("error", f"{line}  ({exc})")
                    state.aborted = True
                    state.problem = f"falhou: {line} ({exc})"
                    return
            break
        clock.commands += 1
        if cmd.verb == "hold_mouse":
            self._pressed_at = self._pointer()
        self.gate.record(cmd)
        res.seen = len(res.messages)  # acted on, even if the turn is cut off later
        if self.own_window is not None:
            self.own_window.sample()
        state.acted = state.acted or cmd.mutating
        if cmd.mutating and cmd.verb not in ("type", "el_type", "scroll"):
            state.focus_moved = True
        if self._leaves_window(cmd) or cmd.verb in ("click", "double", "drag", "el_press", "el_focus", "release_mouse"):
            state.focus_moving = True
        history.append(f"turn {turn}: {line} -> ok")
        if cmd.verb != "wait":
            state.ran.append(line)
        else:
            state.waited = True

    def _pointer(self) -> tuple[int, int] | None:
        try:
            return self.backend.input.pointer()
        except Exception:  # noqa: BLE001
            return None

    def _release_away_from_terminal(self, button: str, frame: Frame) -> bool:
        """A refused release must not leave the button down: take the pointer to
        where it was pressed, or else to any point not over the terminal, and
        let go there."""
        if button not in self.executor.held_buttons:
            return False
        left, top, width, height = frame.screen
        xs, ys = (left + 1, left + width // 2, left + width - 2), (top + 1, top + height // 2, top + height - 2)
        for point in [self._pressed_at, *((x, y) for y in ys for x in xs)]:
            try:
                if point is None or self.backend.window_at(*point) == self.own_window.terminal:
                    continue
                self.backend.input.move(*point)
                self.executor.run(Command("release_mouse", {"button": button}), frame)
            except Stopped:
                raise
            except Exception:  # noqa: BLE001 - run() lets go of it at the end
                return False
            return True
        return False

    def _cut_typing(self, cmd: Command, line: str, typed: int, state: _Turn, history: list[str], turn: int) -> None:
        """The terminal came to the front while the text was going out."""
        total = len(cmd.args.get("text", ""))
        history.append(
            f"turn {turn}: {line} -> stopped after {typed} of {total} characters: {OWN_WINDOW_HISTORY}"
        )
        self.sink("denied", f"{line}  (parei depois de {typed} de {total} caracteres: {OWN_WINDOW_SHOWN})")
        if typed:  # the gate must know what is in the field now
            self.gate.record(Command(cmd.verb, {**cmd.args, "text": cmd.args["text"][:typed]}))
            state.acted = True
        state.aborted = True
        state.problem = f"recusado: {line} ({OWN_WINDOW_SHOWN})"

    def _debug(self, turn: int, *, jpeg: bytes | None = None, context: str | None = None,
               reply: str | None = None, history: list[str] | None = None) -> None:  # fmt: skip
        """Troubleshooting files, only when a folder was asked for. Never fails the run."""
        if not self.s.debug_dir:
            return
        try:
            folder = Path(self.s.debug_dir)
            folder.mkdir(parents=True, exist_ok=True)
            if jpeg is not None:
                (folder / f"turn-{turn:02d}.jpg").write_bytes(jpeg)
            if context is not None:
                (folder / f"turn-{turn:02d}-context.txt").write_text(context, encoding="utf-8")
            if reply is not None:
                tail = "\n".join(h for h in (history or []) if h.startswith(f"turn {turn}:"))
                (folder / f"turn-{turn:02d}-reply.txt").write_text(
                    reply + "\n\n--- what happened ---\n" + tail + "\n", encoding="utf-8"
                )
        except OSError:
            pass

    def _ask(self, what: str, why: str, line: str) -> bool:
        """Ask the user. Their clicks and keys while the question is open are the answer, not a takeover."""
        self._acting = False
        self._ignore_user = True
        self._confirm_open = True
        try:
            text = what if what == line else f"{what}\n\n{line}"
            return bool(self.confirm(text, why))
        except Exception:
            return False
        finally:
            self._confirm_open = False
            # let the answer's own key-up and click-up pass (the watcher drops
            # them while _ignore_user is set) before watching again
            time.sleep(0.3)
            self._ignore_user = False


@dataclass
class _Turn:
    count: int = 0
    acted: bool = False
    aborted: bool = False
    done: str | None = None
    pending_confirm: str | None = None
    focus_moved: bool = False
    said: str | None = None
    steps: int = 0  # lines that went to the safety gate (everything but say, note and done)
    ran: list[str] = field(default_factory=list)  # the lines that were executed (waits aside)
    focus_table: ElementTable | None = None
    waited: bool = False
    answered: bool = False  # said something to a new message
    focus_moving: bool = False  # a command that may move the focus to another window ran
    declined: bool = False  # the user said no to a step
    interrupted: bool = False  # the user sent a message: the rest was not run
    problem: str = ""  # why the turn was cut short by a refusal or a failure (for the user)


@dataclass
class _Progress:
    """How many turns in a row got nowhere."""

    stalled: int = 0
    problem: str = ""  # the last refusal or failure among them

    def after(self, turn: _Turn, same_screen_now: bool | None) -> None:
        """Count `turn`, now that the screen it left behind is known. A turn
        that only waited, one the user said no to and one cut off by the user do
        not count against the task; one that did nothing at all does."""
        if turn.problem:
            self.stalled += 1
            self.problem = turn.problem
        elif turn.declined or turn.interrupted:
            if (turn.acted or turn.ran) and same_screen_now is False:
                self.reset()
        elif turn.acted or turn.ran:
            if same_screen_now:
                self.stalled += 1
            elif same_screen_now is False:
                self.reset()
        elif turn.waited:
            if same_screen_now is False:
                self.reset()
        elif not turn.answered:
            self.stalled += 1

    def reset(self) -> None:
        self.stalled, self.problem = 0, ""

    def summary(self) -> str:
        text = f"parei: {self.stalled} turnos seguidos sem avançar (a tela não mudava, o passo não passava ou nada era feito)"
        return f"{text}. Último problema: {self.problem}" if self.problem else text
