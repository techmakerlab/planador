"""Talking with the agent while it works: the agent's side."""

import threading
import time

import pytest

from planador.backends import windows as w
from planador.backends.fake import fake_backend
from planador.conversation import Conversation, OwnWindow, is_stop
from planador.elements import Element
from planador.killswitch import KillSwitch
from planador.loop import Agent, Settings
from planador.planner import PlannerError
from planador.prompt import build_context, remember_line, system_prompt
from planador.timing import PHASES

FAST = dict(settle_min_s=0.0, settle_max_s=0.0)
NOT_RUN = "the user sent a message, so the rest of your reply was not run"


class Planner:
    """Each turn is a string, or a function that gets the planner and yields
    deltas. Like the real one, plan() forgets an earlier cancel when it starts."""

    name = "test"

    def __init__(self, *turns):
        self.turns = list(turns)
        self.contexts = []
        self.cancelled = threading.Event()

    def plan(self, system, context, images):
        self.cancelled.clear()
        self.contexts.append(context)
        if len(self.contexts) > len(self.turns):
            raise PlannerError("no more turns")
        turn = self.turns[len(self.contexts) - 1]
        if callable(turn):
            yield from turn(self)
        else:
            yield turn

    def cancel(self):
        self.cancelled.set()

    def wait_cancel(self):
        assert self.cancelled.wait(3), "the stream was not cancelled"


class User:
    """The conversation and whether the user is talking."""

    def __init__(self):
        self.speaking = False
        self.conversation = Conversation(lambda: self.speaking)

    def says(self, text):
        self.conversation.add(text)

    def starts_talking(self, text=None, seconds=0.15):
        """Talking from now; after `seconds` the message (if any) is in and the talking over."""
        self.speaking = True

        def finish():
            if text:
                self.says(text)
            self.speaking = False

        threading.Timer(seconds, finish).start()


def agent(planner, user=None, confirm=lambda what, why: False, elements=None, window=None, **kw):
    user = user or User()
    backend = fake_backend(size=(1280, 720), elements=elements)
    shown = []
    kw.setdefault("mode", "drive")
    a = Agent(backend, planner, "windows", settings=Settings(**FAST, **kw), confirm=confirm,
              sink=lambda k, t: shown.append((k, t)), conversation=user.conversation, own_window=window)  # fmt: skip
    return a, backend, user, shown


def clicks(backend):
    return [e for e in backend.input.events if e == ("button", "left", True)]


def moves(backend):
    return [e[1] for e in backend.input.events if e[0] == "move"]


# ------------------------------------------------------------------------- stopping
@pytest.mark.parametrize(
    "said", ["para", "Pare!", "PARAR.", "para tudo", "Para aí.", "pare ai", "pode parar", "Cancela", "cancelar", "stop", "Para, para!"]
)  # fmt: skip
def test_a_whole_message_asking_to_stop(said):
    assert is_stop(said)


@pytest.mark.parametrize(
    "said", ["para o vídeo", "pare de rolar", "cancela a reunião de amanhã", "não para", "parabéns", "", "...", "para onde?"]
)  # fmt: skip
def test_a_message_that_only_has_the_word_is_not_a_stop(said):
    assert not is_stop(said)


# ----------------------------------------------------------------------- the context
def test_a_message_waiting_before_the_first_turn_is_shown_as_new():
    planner = Planner('done "ok"\n', 'done "ok"\n')
    a, _, user, _ = agent(planner)
    user.says("use o navegador")
    res = a.run("abre o site")
    ctx = planner.contexts[0]
    assert "[turn 1, NEW] use o navegador" in ctx
    assert ctx.index("Task from the user: abre o site") < ctx.index("NEW] use o navegador") < ctx.index("Turn 1.")
    assert res.messages == [(1, "use o navegador")] and res.seen == 1 and res.status == "done"


def test_old_messages_are_marked_seen_and_go_in_every_turn():
    user = User()

    def says(text, line):
        def turn(p):
            yield line
            user.says(text)
            p.wait_cancel()

        return turn

    planner = Planner(says("primeira", "click 1 1\n"), says("segunda", "click 2 2\n"), "click 3 3\n", 'done "ok"\n')
    a, _, _, _ = agent(planner, user)
    res = a.run("x")
    second, third, fourth = planner.contexts[1:4]
    assert "[turn 2, NEW] primeira" in second
    # that turn was interrupted: still waiting for an answer
    # that turn was cut off, but it had already acted on the first one
    assert "[turn 2, already seen] primeira" in third and "[turn 3, NEW] segunda" in third
    assert "[turn 2, already seen] primeira" in fourth and "[turn 3, already seen] segunda" in fourth
    assert fourth.index("] primeira") < fourth.index("] segunda")
    assert res.status == "done"


def test_the_messages_shown_are_limited_in_number_and_size():
    frame_agent = Planner('done "ok"\n')
    a, _, user, _ = agent(frame_agent)
    for i in range(20):
        user.says(f"mensagem {i} " + "x" * 900)
    a.run("x")
    lines = [ln for ln in frame_agent.contexts[0].splitlines() if ln.startswith("- [turn")]
    assert len(lines) == 12 and "mensagem 8 " in lines[0] and "mensagem 19 " in lines[-1]
    assert all(len(ln) < 540 for ln in lines)


def test_messages_come_along_when_continued_and_are_remembered():
    planner = Planner("click 1 1\n", 'done "ok"\n')
    a, _, user, _ = agent(planner, max_turns=1)
    user.says("de azul")
    first = a.run("pinta")
    a.run("pinta", resume=first)
    assert "[turn 1, already seen] de azul" in planner.contexts[1]
    line = remember_line("pinta", "done", "", [], [], first.messages)
    assert 'While you worked the user also said: "de azul".' in line


def test_the_prompt_says_the_user_can_talk():
    text = system_prompt("windows")
    assert "The user can talk to you while you work" in text and "Do not answer again" in text
    assert "Messages the user sent" not in build_context_without_messages()


def build_context_without_messages():
    from PIL import Image

    from planador.frames import Frame

    frame = Frame(Image.new("RGB", (100, 100)), (0, 0, 100, 100), 0.0)
    return build_context(task="t", frame=frame, turn=1, mode="drive", history=[], notes=[], held=[], pointer=None)


# ---------------------------------------------------------------- a message mid-task
def test_a_message_while_the_model_writes_cancels_it_and_drops_the_half_line():
    user = User()

    def writing(p):
        yield "click 1 1\nclick 500 5"
        user.says("não, o outro botão")
        p.wait_cancel()

    planner = Planner(writing, 'done "ok"\n')
    a, backend, _, _ = agent(planner, user)
    res = a.run("x")
    assert len(clicks(backend)) == 1 and res.status == "done" and res.turns == 2
    assert NOT_RUN in planner.contexts[1] and "NEW] não, o outro botão" in planner.contexts[1]


def test_a_message_that_beats_the_start_of_the_call_still_cancels_it():
    user = User()
    planner = Planner(None, 'done "ok"\n')
    a, _, _, _ = agent(planner, user)
    real = planner.plan
    first = []

    def plan(system, context, images):
        if not first:
            first.append(1)
            user.says("espera")
            time.sleep(0.1)  # the cancel fired now is forgotten when plan() starts
        yield from real(system, context, images)

    planner.plan = plan
    planner.turns[0] = lambda p: (p.wait_cancel(), iter(()))[1]
    assert a.run("x").status == "done"
    assert "NEW] espera" in planner.contexts[1]


def test_a_cancelled_call_that_errors_is_not_a_failure():
    user = User()

    def dies(p):
        user.says("muda")
        p.wait_cancel()
        raise PlannerError("killed")
        yield

    a, _, _, _ = agent(Planner(dies, 'done "ok"\n'), user)
    assert a.run("x").status == "done"


def test_a_message_while_a_command_runs_lets_it_finish_and_runs_no_other():
    planner = Planner("click 1 1\nclick 2 2\nclick 3 3\n", 'done "ok"\n')
    a, backend, user, _ = agent(planner)
    real = backend.input.button

    def button(name, down):
        real(name, down)
        if down and len(clicks(backend)) == 1:
            user.says("chega de clicar, escreve")

    backend.input.button = button
    res = a.run("x")
    assert len(clicks(backend)) == 1 and ("button", "left", False) in backend.input.events
    assert res.status == "done" and NOT_RUN in planner.contexts[1]


def test_a_message_while_the_question_is_open_stops_the_step_even_after_yes():
    user = User()

    def confirm(what, why):
        user.says("não")
        return True

    planner = Planner("press alt+f4\n", 'done "ok"\n')
    a, backend, _, _ = agent(planner, user, confirm=confirm)
    assert a.run("x").status == "done"
    assert backend.input.events == [] and "not run: the user sent a message" in planner.contexts[1]


def test_the_user_still_talking_when_they_say_yes_holds_the_step():
    user = User()

    def confirm(what, why):
        user.starts_talking("não faz isso", seconds=0.7)  # still talking after the box's own pause
        return True

    a, backend, _, _ = agent(Planner("press alt+f4\n", 'done "ok"\n'), user, confirm=confirm)
    a.run("x")
    assert backend.input.events == []


def test_a_stop_while_the_question_is_open_stops_even_after_yes():
    kill = KillSwitch()

    def confirm(what, why):
        kill.trigger("você pediu para parar")
        return True

    a, backend, _, _ = agent(Planner("press alt+f4\n"), confirm=confirm)
    a.kill = kill
    res = a.run("x")
    assert res.status == "stopped" and res.summary == "você pediu para parar" and backend.input.events == []


def test_interrupted_turns_are_not_empty_replies():
    user = User()

    def interrupted(p):
        user.says("oi")
        p.wait_cancel()
        yield from ()

    a, _, _, _ = agent(Planner(interrupted, interrupted, interrupted, 'done "ok"\n'), user)
    assert a.run("x").status == "done"


# --------------------------------------------------------------- endings put off
def says_then(user, line, text="mais uma coisa"):
    """A turn whose message arrives while its ending line is being handled."""

    def turn(p):
        user.starts_talking(text)
        yield line

    return turn


def test_done_with_a_message_pending_is_ignored():
    user = User()

    def done(p):
        yield "click 1 1\n"
        user.says("espera, falta um")
        yield 'done "pronto"\n'

    a, _, _, _ = agent(Planner(done, 'done "agora sim"\n'), user)
    res = a.run("x")
    assert res.summary == "agora sim" and res.turns == 2


def test_done_while_the_user_is_talking_waits_for_the_message():
    user = User()
    planner = Planner(says_then(user, 'done "pronto"\n'), 'done "agora sim"\n')
    a, _, _, _ = agent(planner, user)
    res = a.run("x")
    assert res.summary == "agora sim" and "NEW] mais uma coisa" in planner.contexts[1]


def test_done_ends_when_the_talking_brought_nothing():
    user = User()
    a, _, _, _ = agent(Planner(says_then(user, 'done "pronto"\n', None)), user)
    res = a.run("x")
    assert res.summary == "pronto" and res.turns == 1


@pytest.mark.parametrize(
    "first, settings",
    [
        ('say "Qual?"\n', {}),
        ('done "x"\n', {}),
        ("click 1 1\n", {"max_turns": 1}),
        ("press alt+f4\n", {"max_declines": 1}),
    ],
)
def test_no_normal_ending_wins_over_the_user_talking(first, settings):
    user = User()

    def declining(what, why):
        user.starts_talking("mais uma coisa", seconds=0.7)
        return False

    turn = first if first.startswith("press") else says_then(user, first)
    a, _, _, _ = agent(Planner(turn, 'done "fim"\n'), user, confirm=declining, **settings)
    res = a.run("x")
    assert res.status == "done" and res.summary == "fim" and res.messages == [(2, "mais uma coisa")]


def test_two_empty_replies_do_not_end_it_while_the_user_is_talking():
    user = User()
    planner = Planner("hmm\n", says_then(user, "hmm\n"), 'done "fim"\n')
    a, _, _, _ = agent(planner, user)
    assert a.run("x").status == "done"


def test_stuck_does_not_end_it_while_the_user_is_talking():
    user = User()
    turns = ["click 1 1\n"] * 7 + [says_then(user, "click 1 1\n"), 'done "fim"\n']
    planner = Planner(*turns)
    a, _, _, _ = agent(planner, user)
    res = a.run("x")
    assert res.status == "done" and res.summary == "fim"


def test_a_message_starts_the_stuck_count_again():
    user = User()

    def message(p):
        user.says("tenta de outro jeito")
        p.wait_cancel()
        yield from ()

    planner = Planner(*["click 1 1\n"] * 6, message, *["click 1 1\n"] * 7, 'done "fim"\n')
    a, _, _, _ = agent(planner, user)
    assert a.run("x").status == "done"


def test_a_reply_that_only_speaks_goes_on_after_answering_a_message():
    planner = Planner('say "São 3 arquivos."\n', 'say "Pronto."\n')
    a, _, user, _ = agent(planner)
    user.says("quantos são?")
    res = a.run("x")
    assert res.turns == 2 and res.status == "done" and res.summary == "Pronto."


# ------------------------------------------------------------------------- talking
def test_the_screenshot_and_the_call_wait_until_the_user_is_done():
    planner = Planner('done "ok"\n')
    a, backend, user, _ = agent(planner)
    user.starts_talking("usa o outro", seconds=0.25)
    res = a.run("x")
    assert "NEW] usa o outro" in planner.contexts[0] and res.turn_times[0]["listen"] >= 0.2
    assert PHASES["listen"] == "ouvindo você"


def test_the_next_command_waits_until_the_user_is_done():
    user = User()
    times = []

    def turn(p):
        yield "click 1 1\n"
        times.append(time.monotonic())
        user.starts_talking(None, seconds=0.25)
        yield "click 2 2\n"

    a, backend, _, _ = agent(Planner(turn, 'done "ok"\n'), user)
    real = backend.input.button
    pressed = []
    backend.input.button = lambda n, d: (pressed.append(time.monotonic()) if d else None, real(n, d))
    a.run("x")
    assert len(pressed) == 2 and pressed[1] - times[0] >= 0.2


@pytest.mark.parametrize("how", ["trigger", "esc"])
def test_a_stop_is_noticed_while_holding(how):
    user = User()

    def turn(p):
        user.speaking = True
        if how == "trigger":
            threading.Timer(0.15, a.kill.trigger, ["parar"]).start()
        else:
            threading.Timer(0.15, lambda: [backend.monitor.user("esc"), backend.monitor.user("esc")]).start()
        yield "click 1 1\n"

    a, backend, _, _ = agent(Planner(turn), user)
    t0 = time.monotonic()
    assert a.run("x").status == "stopped" and backend.input.events == [] and time.monotonic() - t0 < 3


def test_talking_is_not_a_takeover_but_using_the_mouse_afterwards_is():
    user = User()

    def turn(p):
        yield "click 1 1\n"
        user.speaking = True
        backend.monitor.user("activity")
        backend.monitor.user("mouse")
        backend.monitor.user("move")
        time.sleep(0.1)
        user.speaking = False
        yield "wait 100\n"

    a, backend, _, _ = agent(Planner(turn, 'done "ok"\n'), user, takeover_keys=True, takeover_mouse=True)
    assert a.run("x").status == "done"

    def later(p):
        yield "click 1 1\n"
        time.sleep(0.45)  # past the grace after talking
        backend.monitor.user("activity")
        yield "wait 2000\n"

    a, backend, _, _ = agent(Planner(later), takeover_keys=True)
    assert a.run("x").status == "takeover"


# -------------------------------------------------------------- Planador's terminal
class Windows:
    def __init__(self, front="app"):
        self.front = front
        self.set = []
        self.own = OwnWindow(lambda: self.front, self.set_front)
        self.front = "terminal"
        self.own.remember()
        self.front = front

    def set_front(self, hwnd):
        self.set.append(hwnd)
        self.front = hwnd


@pytest.mark.parametrize("line", ['type "oi"', "press enter", "press ctrl+v", 'type #1 "oi"'])
def test_nothing_is_typed_into_planadors_own_terminal(line):
    windows = Windows("terminal")
    field = Element(1, "field", "Nome", (10, 10, 100, 20))
    planner = Planner(line + "\n", 'done "ok"\n')
    a, backend, _, shown = agent(planner, window=windows.own, elements=[field])
    a.run("x")
    assert backend.input.events == []
    assert "Planador's own terminal window is in front" in planner.contexts[1]
    assert any(k == "denied" and "terminal do Planador" in t for k, t in shown)


@pytest.mark.parametrize("lines", ["press win", "press alt+tab", "press alt+shift+tab", "hold alt\npress tab", "click 5 5"])
def test_leaving_the_terminal_is_allowed(lines):
    windows = Windows("terminal")
    a, backend, _, shown = agent(Planner(lines + "\n", 'done "ok"\n'), window=windows.own)
    a.run("x")
    assert backend.input.events and not [1 for k, _ in shown if k == "denied"]


def test_the_front_window_is_checked_when_the_command_runs():
    windows = Windows("app")
    a, backend, _, _ = agent(Planner('type "a"\nclick 5 5\ntype "b"\n', 'done "ok"\n'), window=windows.own)
    real = backend.input.button

    def button(name, down):
        real(name, down)
        windows.front = "terminal"  # the click landed on the terminal

    backend.input.button = button
    a.run("x")
    assert backend.input.typed() == "a" and windows.own.other == "app"


def test_the_focus_goes_back_to_the_last_window_that_was_not_the_terminal():
    windows = Windows("app")
    windows.own.sample()
    windows.own.go_back()
    assert windows.set == []  # not in front: nothing to do
    windows.front = "terminal"
    windows.own.sample()
    windows.own.go_back()
    assert windows.set == ["app"]
    unknown = OwnWindow(lambda: pytest.fail("not asked before the terminal is known"), None)
    unknown.sample()
    assert not unknown.in_front()


# ------------------------------------------------------------------ the hotkey keys
def test_the_hotkey_itself_is_not_activity():
    chord = w.ChordFilter(("ctrl", "alt"), ord("P"))
    ctrl, alt, p, c = 0xA2, 0xA4, ord("P"), ord("C")
    seen = [
        chord.filter(ctrl, True, "activity"),
        chord.filter(alt, True, "activity"),
        chord.filter(p, True, "activity"),
        chord.filter(p, False, None),
        chord.filter(alt, False, None),
        chord.filter(ctrl, False, None),
    ]
    assert seen == [None] * 6
    assert chord.filter(ctrl, True, "activity") is None and chord.filter(c, True, "activity") == "activity"
    assert chord.filter(ctrl, False, None) is None
    assert chord.filter(ctrl, True, "activity") is None and chord.filter(ctrl, False, None) == "activity"
    assert chord.filter(p, True, "activity") == "activity" and chord.filter(0x1B, True, "esc") == "esc"
