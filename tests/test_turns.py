"""How many turns a task takes: the agent stops by itself when it gets nowhere."""

from PIL import Image

from planador import cli
from planador.backends.fake import fake_backend
from planador.loop import Agent, Settings
from planador.planner.scripted import ScriptedPlanner
from planador.prompt import remember_line
from planador.session import CONTINUABLE, Session

FAST = dict(settle_min_s=0.0, settle_max_s=0.0)
STUCK_NOTICE = "turns in a row got nowhere"
CHECK_NOTICE = "This has been a long task"


def changing(backend):
    """A screen that looks different after every input event."""
    backend.screen.grab = lambda: (Image.new("RGB", (640, 360), (len(backend.input.events) * 37 % 256,) * 3), (0, 0))
    return backend


def agent(turns, moving=False, confirm=lambda what, why: False, **kw):
    backend = fake_backend(size=(640, 360))
    if moving:
        changing(backend)
    planner = ScriptedPlanner(turns)
    a = Agent(backend, planner, "windows", settings=Settings(mode="drive", **FAST, **kw), confirm=confirm)
    return a, planner, backend


def contexts(planner):
    return [c[1] for c in planner.calls]


def test_the_turn_limit_is_only_a_ceiling():
    assert Settings().max_turns == 200
    args = cli.build_parser().parse_args(["run", "x"])
    assert args.max_turns == 200 and cli.settings_from(args).max_turns == 200
    helped = cli.build_parser()._subparsers._group_actions[0].choices["run"].format_help()
    assert "teto de segurança" in helped


def test_eight_turns_without_the_screen_changing_is_stuck():
    a, planner, _ = agent(["click 5 5\n"] * 20)
    res = a.run("x")
    assert res.status == "stuck" and res.turns == 8 and len(planner.calls) == 8
    assert "8 turnos seguidos sem avançar" in res.summary and "Último problema" not in res.summary
    seen = contexts(planner)
    assert all(STUCK_NOTICE not in c for c in seen[:4])
    assert f"4 {STUCK_NOTICE}" in seen[4] and f"7 {STUCK_NOTICE}" in seen[7]


def test_clicking_next_many_times_is_work_not_stuck():
    a, planner, _ = agent(["click 5 5\n"] * 20 + ['done "ok"\n'], moving=True)
    res = a.run("x")
    assert res.status == "done" and res.turns == 21
    assert all(STUCK_NOTICE not in c for c in contexts(planner))
    assert "exactly the same commands" in contexts(planner)[-1]  # the old notice stays


def test_refused_denied_and_failed_turns_count_even_with_the_screen_changing():
    for line, word in (("click 99999 5\n", "linha inválida"), ('type "rm -rf ~"\n', "safety gate")):
        a, _, _ = agent([line] * 20, moving=True)
        res = a.run("x")
        assert res.status == "stuck" and res.turns == 8 and word in res.summary, res.summary


def test_a_command_that_fails_counts():
    a, _, backend = agent(["press enter\n"] * 20, moving=True)

    def boom(name, down):
        raise OSError("sem teclado")

    backend.input.key = boom
    res = a.run("x")
    assert res.status == "stuck" and "falhou: press enter (sem teclado)" in res.summary


def test_what_the_user_refuses_does_not_count():
    a, _, _ = agent(["press alt+f4\n"] * 12 + ['done "ok"\n'], max_declines=100)
    assert a.run("x").status == "done"


def test_waiting_does_not_count():
    a, planner, _ = agent(["wait 1\n"] * 12 + ['done "ok"\n'])
    assert a.run("x").status == "done"
    assert all(STUCK_NOTICE not in c for c in contexts(planner))


def test_progress_starts_the_count_again():
    turns = ["click 5 5\n"] * 7 + ["click 6 6\n"] + ["click 5 5\n"] * 7 + ['done "ok"\n']
    a, planner, backend = agent(turns)
    colours = [30]

    def grab():
        return Image.new("RGB", (640, 360), (colours[0],) * 3), (0, 0)

    backend.screen.grab = grab
    real = backend.input.move

    def move(x, y):
        real(x, y)
        if x == 6:
            colours[0] = 200  # only `click 6 6` changes anything

    backend.input.move = move
    res = a.run("x")
    assert res.status == "done" and res.turns == 16


def test_every_thirty_turns_of_a_run_the_planner_checks_itself():
    a, planner, _ = agent(["click 5 5\n"] * 70, moving=True, max_turns=61)
    res = a.run("x")
    assert res.status == "max_turns" and res.turns == 61
    assert [i for i, c in enumerate(contexts(planner)) if CHECK_NOTICE in c] == [29, 59]
    # a continued task counts its own run's turns
    a.planner = ScriptedPlanner(["click 5 5\n"] * 31)
    a.s.max_turns = 31
    a.run("x", resume=res)
    assert [i for i, c in enumerate(contexts(a.planner)) if CHECK_NOTICE in c] == [29]


class CarefulPlanner(ScriptedPlanner):
    """Notes, for each call, what the loop had set."""

    def __init__(self, turns):
        super().__init__(turns)
        self.careful = False
        self.seen = []

    def plan(self, system, context, images):
        self.seen.append(self.careful)
        return super().plan(system, context, images)


def test_a_turn_that_got_nowhere_makes_the_next_one_careful_until_it_moves_again():
    a, _, _ = agent([], moving=True)
    a.planner = CarefulPlanner(["click 5 5\n", "click 99999 5\n", "click 6 6\n", "click 7 7\n", 'done "ok"\n'])
    assert a.run("x").status == "done"
    assert a.planner.seen == [False, False, True, False, False]


def test_repeating_the_same_commands_makes_the_next_turn_careful():
    a, _, _ = agent([], moving=True)
    a.planner = CarefulPlanner(["click 5 5\n"] * 3 + ["click 6 6\n", 'done "ok"\n'])
    assert a.run("x").status == "done"
    assert a.planner.seen == [False, False, False, True, False]


def test_the_check_turn_is_careful():
    a, _, _ = agent([], moving=True)
    a.planner = CarefulPlanner([f"click {i + 1} 5\n" for i in range(31)] + ['done "ok"\n'])
    assert a.run("x").status == "done"
    assert [i for i, careful in enumerate(a.planner.seen) if careful] == [29]


def test_going_on_with_a_stuck_task_starts_careful():
    a, _, _ = agent([], moving=True)
    a.planner = CarefulPlanner(["click 5 5\n", 'done "ok"\n'] * 2)
    res = a.run("x")
    res.status = "stuck"
    a.run("x", resume=res)
    assert a.planner.seen == [False, False, True, False]


def test_a_planner_without_the_attribute_is_left_alone():
    a, planner, _ = agent(["click 99999 5\n", 'done "ok"\n'], moving=True)
    assert a.run("x").status == "done" and not hasattr(planner, "careful")


def test_the_effort_option_explains_the_automatic_default():
    helped = cli.build_parser()._subparsers._group_actions[0].choices["run"].format_help()
    assert "sem isso é automático" in " ".join(helped.split())
    assert cli.planner_from(cli.build_parser().parse_args(["run", "x"])).effort is None


def test_stuck_can_be_continued_and_is_remembered():
    assert "stuck" in CONTINUABLE
    assert "not getting anywhere" in remember_line("x", "stuck", "parei", [], [])
    out = []
    planner = ScriptedPlanner(["click 5 5\n"] * 8 + ['done "ok"\n'])
    planner.model = None
    s = Session(fake_backend(), "windows", planner, Settings(mode="drive", **FAST), out=out.append,
                sink=lambda k, t: None, delay_s=0)  # fmt: skip
    s.handle("line", "tarefa")
    assert s.last.status == "stuck" and "/continuar retoma" in "\n".join(out)
    s.handle("line", "/continuar")
    assert s.last.status == "done"
