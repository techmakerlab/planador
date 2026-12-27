import json

import pytest

from planador.backends.fake import fake_backend
from planador.elements import Element
from planador.loop import Agent, Settings
from planador.planner import PlannerError
from planador.planner.scripted import ScriptedPlanner
from planador.timing import PHASES, TurnClock, summary


class Clock:
    """A clock that only moves when told to."""

    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t

    def tick(self, s):
        self.t += s


def spent(times):
    return {k: round(v, 6) for k, v in times.items() if v}


def test_phases_are_exclusive_and_add_up_to_the_total():
    now = Clock()
    c = TurnClock(1, now)
    now.tick(1)
    c.switch("screen")
    now.tick(2)
    c.switch("elements")
    now.tick(3)
    times = c.finish()
    assert spent(times) == {"other": 1, "screen": 2, "elements": 3}
    assert set(times) == set(PHASES) and sum(times.values()) == 6


def test_a_nested_phase_goes_back_to_the_one_before_even_on_error():
    now = Clock()
    c = TurnClock(1, now)
    with c.phase("act"):
        now.tick(1)
        with pytest.raises(OSError), c.phase("elements"):
            now.tick(2)
            raise OSError
        now.tick(4)
    now.tick(8)
    assert spent(c.finish()) == {"act": 5, "elements": 2, "other": 8}


def plan_taking(now, *steps, tail=0.0, closing=0.0):
    """A planner stream: each step is (seconds before the delta, delta)."""

    def plan():
        try:
            for seconds, delta in steps:
                now.tick(seconds)
                yield delta
            now.tick(tail)
        finally:
            now.tick(closing)

    return plan


def test_the_wait_after_a_delta_is_write_or_close():
    now = Clock()
    c = TurnClock(1, now)
    for _delta in c.stream(plan_taking(now, (5, "a"), (2, "b"), tail=3, closing=1)):
        now.tick(0.5)  # the caller's own work
    times = c.finish()
    assert spent(times) == {"think": 5, "write": 2, "close": 4, "other": 1}


def test_closing_the_stream_early_is_close():
    now = Clock()
    c = TurnClock(1, now)
    deltas = c.stream(plan_taking(now, (5, "a"), (2, "b"), closing=3))
    assert next(deltas) == "a"
    c.switch("close")
    now.tick(1)  # cancel()
    deltas.close()
    assert spent(c.finish()) == {"think": 5, "close": 4}


def test_a_failure_before_the_first_delta_is_think():
    now = Clock()
    c = TurnClock(1, now)

    def plan():
        now.tick(2)
        raise PlannerError("x")

    with pytest.raises(PlannerError):
        list(c.stream(plan))
    assert spent(c.finish()) == {"think": 2}


def test_a_planner_iterator_without_close_is_fine():
    c = TurnClock(1, Clock())
    assert list(c.stream(lambda: ["a", "b"])) == ["a", "b"]


class _Fake:
    """A fake time source for the whole loop: commands and the model tick it."""

    def __init__(self, monkeypatch):
        self.now = Clock()
        monkeypatch.setattr("planador.loop.TurnClock", lambda turn: TurnClock(turn, self.now))

    def agent(self, planner, **kw):
        kw.setdefault("mode", "drive")
        shown = []
        a = Agent(
            fake_backend(),
            planner,
            "windows",
            settings=Settings(settle_min_s=0.0, settle_max_s=0.0, **kw),
            sink=lambda k, t: shown.append((k, t)),
        )
        real = a.executor.run

        def run(cmd, frame, table=None):
            self.now.tick(10 if cmd.verb == "wait" else 1)
            real(cmd.__class__(cmd.verb, {**cmd.args, "ms": 0}) if cmd.verb == "wait" else cmd, frame, table)

        a.executor.run = run
        return a, shown


class _Planner:
    """Each entry of `turns` is one call's deltas."""

    name = "timed"

    def __init__(self, now, *turns):
        self.now, self.turns, self.closed_after_cancel = now, list(turns), []
        self.cancelled = False

    def plan(self, system, context, images):
        self.cancelled = False
        deltas = self.turns.pop(0)
        self.last = {
            "argv": ["--secret-flag"],
            "model": "m-1",
            "effort": "low",
            "first_token_s": 4.0,
            "duration_s": 7.0,
            "usage": {"input_tokens": 5, "output_tokens": 9, "service_tier": "x", "cache_creation": {"a": 1}},
            "cost_usd": 0.5,
        }
        try:
            self.now.tick(4)
            for d in deltas:
                yield d
                self.now.tick(2)
        finally:
            self.closed_after_cancel.append(self.cancelled)
            self.now.tick(3)

    def cancel(self):
        self.cancelled = True


def test_a_command_in_the_middle_of_the_stream_is_not_write_and_wait_is_apart(monkeypatch):
    fake = _Fake(monkeypatch)
    planner = _Planner(fake.now, ["click 1 1\n", "wait 500\n", 'done "ok"\n'])
    a, _ = fake.agent(planner)
    res = a.run("x")
    assert res.status == "done"
    # done ends the stream early: the generator's 3 s of closing count as close
    assert spent(res.turn_times[0]) == {"think": 4, "write": 4, "act": 1, "wait": 10, "close": 3}
    assert planner.closed_after_cancel == [True]


def test_a_stream_that_runs_out_counts_the_tail_as_close(monkeypatch):
    fake = _Fake(monkeypatch)
    a, _ = fake.agent(_Planner(fake.now, ["click 1 1\n", "click 2 2\n"]), max_turns=1)
    res = a.run("x")
    assert spent(res.turn_times[0]) == {"think": 4, "write": 2, "act": 2, "close": 5}


def test_the_confirmation_is_ask(monkeypatch):
    fake = _Fake(monkeypatch)
    a, _ = fake.agent(_Planner(fake.now, ["press alt+f4\n", 'done "ok"\n']), max_turns=1)
    a.confirm = lambda what, why: fake.now.tick(6) or True
    res = a.run("x")
    assert res.turn_times[0]["ask"] == 6 and res.turn_times[0]["act"] == 1


def test_a_turn_cut_short_by_the_planner_is_recorded(monkeypatch):
    fake = _Fake(monkeypatch)

    class Failing(_Planner):
        def plan(self, system, context, images):
            fake.now.tick(4)
            yield "click 1 1\n"
            fake.now.tick(2)
            raise PlannerError("boom")

    a, _ = fake.agent(Failing(fake.now))
    res = a.run("x")
    assert res.status == "failed"
    assert [spent(t) for t in res.turn_times] == [{"think": 4, "act": 1, "close": 2}]


def test_a_stopped_turn_is_recorded_and_closes_the_stream(monkeypatch):
    fake = _Fake(monkeypatch)
    planner = _Planner(fake.now, ["click 1 1\n", "click 2 2\n"])
    a, _ = fake.agent(planner)
    real = a.executor.run

    def run(cmd, frame, table=None):
        real(cmd, frame, table)
        for t in (1.0, 1.1):
            a.kill.on_escape(t)

    a.executor.run = run
    res = a.run("x")
    assert res.status == "stopped" and len(planner.closed_after_cancel) == 1
    assert [spent(t) for t in res.turn_times] == [{"think": 4, "act": 1, "close": 3}]


def test_resume_keeps_only_this_runs_times():
    a = Agent(fake_backend(), ScriptedPlanner(["click 1 1\n"] * 2 + ["click 2 2\n"] * 2), "windows",
              settings=Settings(mode="drive", settle_min_s=0.0, settle_max_s=0.0, max_turns=2))  # fmt: skip
    first = a.run("x")
    second = a.run("x", resume=first)
    assert (len(first.turn_times), len(second.turn_times), second.turns) == (2, 2, 4)


def test_timing_file_has_numbers_and_nothing_of_the_task(monkeypatch, tmp_path):
    fake = _Fake(monkeypatch)
    planner = _Planner(fake.now, ['type "segredo"\n'], ['done "ok"\n'])
    a, _ = fake.agent(planner, debug_dir=str(tmp_path))
    a.run("tarefa confidencial")
    text = (tmp_path / "timing.jsonl").read_text(encoding="utf-8")
    for leak in ("confidencial", "segredo", "type", "argv", "secret-flag", "service_tier"):
        assert leak not in text
    rows = [json.loads(line) for line in text.splitlines()]
    assert [r["turn"] for r in rows] == [1, 2] and [r["commands"] for r in rows] == [1, 0]
    assert rows[0]["task_started"] == rows[1]["task_started"]
    assert rows[0]["total"] == pytest.approx(sum(rows[0]["phases"].values()))
    assert rows[0]["effort"] == "low"
    assert rows[0]["model"] == "m-1" and rows[0]["cost_usd"] == 0.5 and rows[0]["first_token_s"] == 4.0
    assert rows[0]["usage"] == {"input_tokens": 5, "output_tokens": 9}


def test_timing_file_does_not_repeat_the_previous_turns_call(tmp_path):
    class Stale(ScriptedPlanner):
        def plan(self, system, context, images):
            if self.calls:
                raise PlannerError("failed before the call was recorded")
            self.last = {"model": "m-1", "cost_usd": 0.5}
            return super().plan(system, context, images)

    a = Agent(fake_backend(), Stale(["click 1 1\n"]), "windows",
              settings=Settings(mode="drive", settle_min_s=0.0, settle_max_s=0.0, debug_dir=str(tmp_path)))  # fmt: skip
    assert a.run("x").status == "failed"
    rows = [json.loads(x) for x in (tmp_path / "timing.jsonl").read_text(encoding="utf-8").splitlines()]
    assert rows[0]["model"] == "m-1" and "model" not in rows[1] and "cost_usd" not in rows[1]


def test_nothing_is_written_without_a_debug_dir(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    fake = _Fake(monkeypatch)
    a, _ = fake.agent(_Planner(fake.now, ['done "ok"\n']))
    a.run("x")
    assert list(tmp_path.iterdir()) == []


def test_a_disk_failure_does_not_fail_the_task(tmp_path):
    (tmp_path / "file").write_text("not a folder")
    a = Agent(fake_backend(), ScriptedPlanner(['done "ok"\n']), "windows",
              settings=Settings(mode="drive", settle_min_s=0.0, settle_max_s=0.0, debug_dir=str(tmp_path / "file")))  # fmt: skip
    assert a.run("x").status == "done"


def test_the_summary_line():
    turns = [{"think": 2.0, "screen": 0.9, "act": 0.6, "other": 0.04}, {"think": 2.2, "screen": 0.9, "act": 0.6}]
    assert summary(turns) == "modelo pensando 2,1 s, espera pela tela 0,9 s, comandos 0,6 s"
    assert summary([]) == "" and summary([{"other": 0.01}]) == ""


def test_the_time_line_carries_the_breakdown(monkeypatch):
    fake = _Fake(monkeypatch)
    a, shown = fake.agent(_Planner(fake.now, ['done "ok"\n']))
    a.run("x")
    assert shown[-1] == ("time", "1 turno em 0 s; média por turno: modelo pensando 4,0 s, fechamento do modelo 3,0 s")


def test_elements_time_includes_the_second_snapshot(monkeypatch):
    fake = _Fake(monkeypatch)
    b = fake_backend(elements=[Element(1, "field", "Nome", (200, 100, 100, 20))])
    real = b.elements.snapshot
    b.elements.snapshot = lambda: fake.now.tick(1) or real()
    a = Agent(b, ScriptedPlanner(['click 5 5\ntype "a"\n']), "windows",
              settings=Settings(mode="drive", settle_min_s=0.0, settle_max_s=0.0, max_turns=1))  # fmt: skip
    assert a.run("x").turn_times[0]["elements"] == 2


def test_a_blank_delta_does_not_end_the_thinking():
    # --image-mode file: the message that only reads the screenshot ends with a bare newline
    now = Clock()
    c = TurnClock(1, now)
    assert list(c.stream(plan_taking(now, (1, "\n"), (4, "a"), (2, "b")))) == ["\n", "a", "b"]
    assert spent(c.finish()) == {"think": 5, "write": 2}


def test_keys_are_let_go_before_the_times_are_written(tmp_path):
    a = Agent(fake_backend(), ScriptedPlanner(['hold ctrl\ndone "ok"\n']), "windows",
              settings=Settings(mode="drive", settle_min_s=0.0, settle_max_s=0.0, debug_dir=str(tmp_path)))  # fmt: skip
    order = []
    release, end_turn = a.executor.release_all, a._end_turn

    def release_all():
        released = release()
        order.append(("released", released))
        return released

    def write(*args):
        if a._clock is not None:
            order.append("written")
        end_turn(*args)

    a.executor.release_all, a._end_turn = release_all, write
    a.run("x")
    assert order == [("released", ["ctrl"]), "written"]
    assert (tmp_path / "timing.jsonl").exists()
