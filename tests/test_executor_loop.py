import threading
import time

import pytest
from PIL import Image

from planador.backends.fake import fake_backend
from planador.commands import parse_line
from planador.elements import Element, ElementTable
from planador.executor import Executor, Stopped
from planador.frames import Frame, fit_size, make_frame
from planador.killswitch import KillSwitch
from planador.loop import Agent, Settings
from planador.planner import PlannerError
from planador.planner.scripted import ScriptedPlanner

FAST = dict(settle_min_s=0.0, settle_max_s=0.0)


def frame(img=(1280, 720), screen=(0, 0, 2560, 1440)):
    return Frame(Image.new("RGB", img), screen, 0.0)


# ------------------------------------------------------------------------- frames
def test_fit_size_and_mapping():
    assert fit_size(3840, 2160, 1280) == (1280, 720)
    assert fit_size(800, 600, 1280) == (800, 600)
    f = frame()
    assert f.to_screen(0, 0) == (1, 1)
    assert f.to_screen(640, 360) == (1281, 721)
    assert f.to_screen(1279, 719) == (2559, 1439)
    assert f.to_image(1281, 721) == (640, 360)
    # a second monitor to the left: negative origin
    g = frame(screen=(-1920, 0, 1920, 1080))
    assert g.to_screen(0, 0)[0] == -1920 + 0
    assert g.to_image(*g.to_screen(500, 300)) == (500, 300)


def test_make_frame_downscales_and_keeps_the_screen_rect():
    f = make_frame(Image.new("RGB", (3840, 2160)), (0, 0), 1280)
    assert f.size == (1280, 720) and f.screen == (0, 0, 3840, 2160)
    assert f.jpeg()[:2] == b"\xff\xd8"


def test_round_trip_every_pixel_lands_inside_its_cell():
    f = frame(img=(1280, 800), screen=(0, 0, 1920, 1200))
    for x in (0, 1, 333, 1279):
        for y in (0, 7, 799):
            assert f.to_image(*f.to_screen(x, y)) == (x, y)


# ----------------------------------------------------------------------- executor
def run(line, backend=None, table=None, f=None):
    b = backend or fake_backend()
    ex = Executor(b.input, sleep=lambda s: None)
    ex.run(parse_line(line, element_ids=table.ids if table else None), f or frame(), table)
    return b.input.events, ex


def test_click_and_double():
    ev, _ = run("click 640 360")
    assert ev == [("move", 1281, 721), ("button", "left", True), ("button", "left", False)]
    ev, _ = run("click 10 10 right x2")
    assert [e for e in ev if e[0] == "button"] == [("button", "right", True), ("button", "right", False)] * 2
    ev, _ = run("double 10 10")
    assert len([e for e in ev if e[0] == "button"]) == 4


def test_press_orders_modifiers():
    ev, _ = run("press ctrl+shift+t")
    assert ev == [
        ("key", "ctrl", True),
        ("key", "shift", True),
        ("key", "t", True),
        ("key", "t", False),
        ("key", "shift", False),
        ("key", "ctrl", False),
    ]
    ev, _ = run("press win")
    assert ev == [("key", "win", True), ("key", "win", False)]


def test_type_goes_out_in_pieces_and_whole():
    text = "Olá, João! " * 5
    ev, _ = run(f'type "{text}"')
    assert "".join(e[1] for e in ev) == text and len(ev) > 1


def test_scroll_converts_pixels_to_notches():
    ev, _ = run("scroll 100 100 0 300")  # 300 image px = 600 screen px = 6 notches down
    assert ev[-1] == ("scroll", 0, 6)
    ev, _ = run("scroll 100 100 0 -40")
    assert ev[-1] == ("scroll", 0, -1)
    ev, _ = run("scroll 100 100 120 0")
    assert ev[-1] == ("scroll", 2, 0)


def test_drag_presses_moves_and_releases():
    ev, ex = run("drag 0 0 100 50")
    kinds = [e[0] for e in ev]
    assert kinds[0] == "move" and kinds[1] == "button" and kinds[-1] == "button"
    assert ev[1] == ("button", "left", True) and ev[-1] == ("button", "left", False)
    assert ev[-2] == ("move", *frame().to_screen(100, 50))
    assert ex.held_buttons == []


def test_hold_release_and_release_all():
    b = fake_backend()
    ex = Executor(b.input, sleep=lambda s: None)
    f = frame()
    ex.run(parse_line("hold shift"), f)
    ex.run(parse_line("hold mouse"), f)
    assert ex.held_keys == ["shift"] and ex.held_buttons == ["left"]
    ex.run(parse_line("press shift+a"), f)  # shift already held: not pressed again
    assert b.input.events[-2:] == [("key", "a", True), ("key", "a", False)]
    assert sorted(ex.release_all()) == ["mouse left", "shift"]
    assert b.input.events[-2:] == [("button", "left", False), ("key", "shift", False)]
    assert ex.held_keys == [] and ex.held_buttons == []


def test_element_commands_click_the_centre():
    table = ElementTable([Element(4, "field", "Name", (200, 100, 100, 20))])
    ev, _ = run('type #4 "Ana"', table=table)
    assert ev[0] == ("move", 250, 110) and ev[-1] == ("text", "Ana")


def test_stop_in_the_middle_lets_go_of_the_key():
    b = fake_backend()
    calls = {"n": 0}

    def should_stop():
        calls["n"] += 1
        return calls["n"] > 2

    ex = Executor(b.input, sleep=lambda s: None, should_stop=should_stop)
    with pytest.raises(Stopped):
        ex.run(parse_line("press ctrl+a"), frame())
    downs = [e for e in b.input.events if e[0] == "key" and e[2]]
    ups = [e for e in b.input.events if e[0] == "key" and not e[2]]
    assert {e[1] for e in downs} == {e[1] for e in ups}


# --------------------------------------------------------------------------- loop
def agent(turns, mode="drive", elements=None, confirm=None, confirm_level="risky", **kw):
    b = fake_backend(size=(2560, 1440), elements=elements)
    said = []
    a = Agent(
        b,
        ScriptedPlanner(turns),
        "windows",
        settings=Settings(mode=mode, confirm=confirm_level, **FAST, **kw),
        confirm=confirm or (lambda what, why: False),
        sink=lambda kind, text: said.append((kind, text)),
    )
    return a, b, said


def test_dry_run_plans_one_turn_and_posts_nothing():
    a, b, said = agent(['click 640 360\ntype "oi"\npress alt+f4\n'], mode="dry-run")
    r = a.run("abre o bloco de notas")
    assert r.status == "planned" and r.turns == 1 and r.ok
    assert b.input.events == []
    plans = [t for k, t in said if k == "plan"]
    assert plans[0] == "click 640 360" and "pediria confirmação" in plans[2]
    system, context, n_images = a.planner.calls[0]
    assert "DRY RUN" in context and "abre o bloco de notas" in context and n_images == 1
    assert "1280x720" in context and "Windows" in system


def test_drive_runs_lines_and_finishes_on_done():
    a, b, said = agent(['click 640 360\ntype "oi"\n', 'press enter\ndone "feito"\n'])
    r = a.run("escreve oi")
    assert r.status == "done" and r.summary == "feito" and r.turns == 2
    assert ("move", 1281, 721) in b.input.events and b.input.typed() == "oi"
    assert ("key", "enter", True) in b.input.events
    # the second turn is told what the first did
    assert "click 640 360 -> ok" in a.planner.calls[1][1]


def test_rejected_line_ends_the_turn_and_is_reported():
    a, b, _ = agent(['click 99999 5\ntype "never"\n', 'done "ok"\n'])
    r = a.run("x")
    assert r.status == "done" and b.input.typed() == ""
    assert "refused: coordinates outside the screenshot" in a.planner.calls[1][1]


def test_denied_text_is_not_typed_and_the_turn_ends():
    a, b, said = agent(['type "rm -rf ~"\npress enter\n', 'done "ok"\n'])
    r = a.run("x")
    assert b.input.events == [] and r.status == "done"
    assert any(k == "denied" for k, _ in said)
    assert "refused by the safety gate" in a.planner.calls[1][1]


def test_confirm_yes_runs_and_no_stops_the_turn():
    asked = []
    a, b, _ = agent(['press alt+f4\n', 'done "ok"\n'], confirm=lambda what, why: asked.append((what, why)) or True)
    assert a.run("fecha").status == "done"
    assert ("key", "f4", True) in b.input.events and "fecha" in asked[0][1]

    a, b, _ = agent(['press alt+f4\ntype "depois"\n', 'press alt+f4\n', 'done "never"\n'])
    r = a.run("fecha")
    assert r.status == "declined" and b.input.events == [] and r.turns == 2
    assert "the user said no" in a.planner.calls[1][1]


def test_planner_announced_step_asks_with_its_words():
    asked = []
    a, b, _ = agent(
        ['confirm "Enviar o email para Ana"\nclick 100 100\n', 'done "ok"\n'],
        confirm=lambda what, why: asked.append(what) or True,
    )
    assert a.run("manda").status == "done"
    assert asked and asked[0].startswith("Enviar o email para Ana") and "click 100 100" in asked[0]
    assert ("button", "left", True) in b.input.events

    a, b, _ = agent(['confirm "Enviar"\nclick 100 100\n', 'say "ok, não envio"\ndone "cancelado"\n'])
    r = a.run("manda")
    assert r.status == "done" and b.input.events == []


def test_name_floor_uses_the_element_under_a_pixel_click():
    send = Element(1, "button", "Enviar", (1000, 600, 200, 80))
    asked = []
    a, b, _ = agent(
        ["click 550 320\n", 'done "ok"\n'],
        elements=[send],
        confirm=lambda what, why: asked.append(why) or False,
    )
    a.run("x")
    assert asked and "Enviar" in asked[0] and b.input.events == []
    # the planner was shown the table, with the centre in screenshot pixels
    assert '#1 button "Enviar" at 550 320' in a.planner.calls[0][1]


def test_element_line_runs_through_the_table():
    name = Element(7, "field", "Nome", (200, 100, 100, 20))
    a, b, _ = agent(['type #7 "Ana"\n', 'done "ok"\n'], elements=[name])
    assert a.run("x").status == "done"
    assert b.input.events[0] == ("move", 250, 110) and b.input.typed() == "Ana"


def test_password_field_is_never_typed_into():
    pw = Element(2, "field", "Senha", (200, 100, 100, 20), password=True)
    a, b, _ = agent(['type #2 "hunter2"\n', 'done "ok"\n'], elements=[pw])
    a.run("x")
    assert b.input.typed() == ""
    assert "[password]" in a.planner.calls[0][1]


def test_say_and_note_and_history():
    a, b, said = agent(['note "o botão fica à direita"\nsay "Um momento"\nclick 5 5\n', 'done "ok"\n'])
    a.run("x")
    assert ("say", "Um momento") in said
    assert "o botão fica à direita" in a.planner.calls[1][1]


def test_too_many_lines_in_one_turn_are_skipped():
    a, b, _ = agent(["click 1 1\n" * 30, 'done "ok"\n'], max_commands_per_turn=4)
    a.run("x")
    assert len([e for e in b.input.events if e == ("button", "left", True)]) == 4
    assert "too many lines" in a.planner.calls[1][1]


def test_empty_replies_stop_the_task():
    a, _, _ = agent(["I am not sure what to do.\n", "Still thinking.\n", 'done "never"\n'])
    r = a.run("x")
    assert r.status == "failed" and r.turns == 2


def test_max_turns():
    a, _, _ = agent(["click 1 1\n"] * 5, max_turns=3)
    r = a.run("x")
    assert r.status == "max_turns" and r.turns == 3


def test_planner_error_is_reported():
    a, _, _ = agent([])
    r = a.run("x")
    assert r.status == "failed" and "planner" in r.summary


def test_unchanged_screen_is_pointed_out():
    a, b, _ = agent(["click 1 1\n", 'done "ok"\n'])
    a.run("x")
    assert "looks the same" in a.planner.calls[1][1]


def test_esc_twice_stops_and_releases():
    def slow_turn(context, images):
        return "hold shift\nwait 5000\nclick 5 5\n"

    a, b, _ = agent([slow_turn])

    def user():
        time.sleep(0.3)
        b.monitor.user("esc")
        time.sleep(0.1)
        b.monitor.user("esc")

    threading.Thread(target=user, daemon=True).start()
    t0 = time.monotonic()
    r = a.run("x")
    assert r.status == "stopped" and time.monotonic() - t0 < 3
    assert ("key", "shift", False) in b.input.events
    assert ("button", "left", True) not in b.input.events
    assert a.kill.stopped


def test_one_esc_does_not_stop():
    k = KillSwitch()
    assert not k.on_escape(1.0) and not k.on_escape(2.5) and not k.stopped
    assert k.on_escape(3.0) and k.stopped


def test_user_input_while_acting_is_a_takeover():
    a, b, _ = agent(["click 5 5\nwait 5000\nclick 9 9\n"], takeover_keys=True)

    def user():
        time.sleep(0.3)
        b.monitor.user("activity")

    threading.Thread(target=user, daemon=True).start()
    r = a.run("x")
    assert r.status == "takeover"
    assert ("move", *frame().to_screen(9, 9)) not in b.input.events


def test_user_input_while_the_planner_thinks_is_not_a_takeover():
    b_holder = {}

    def thinking(context, images):
        b_holder["b"].monitor.user("activity")
        time.sleep(0.2)
        return 'done "ok"\n'

    a, b, _ = agent([thinking], takeover_keys=True, takeover_mouse=True)
    b_holder["b"] = b
    assert a.run("x").status == "done"


def test_answering_a_confirmation_is_not_a_takeover():
    holder = {}

    def confirm(what, why):
        holder["b"].monitor.user("activity")
        holder["b"].monitor.user("mouse")
        holder["b"].monitor.user("esc")  # one Esc is nothing; two stop the task (test_review_fixes.py)
        time.sleep(0.1)
        return True

    a, b, _ = agent(["click 5 5\npress alt+f4\n", 'done "ok"\n'], confirm=confirm, takeover_keys=True, takeover_mouse=True)
    holder["b"] = b
    r = a.run("x")
    assert r.status == "done" and ("key", "f4", True) in b.input.events


def test_planner_error_type():
    with pytest.raises(PlannerError):
        list(ScriptedPlanner([]).plan("s", "c", []))


def test_debug_dir_keeps_each_turn(tmp_path):
    a, _, _ = agent(['click 5 5\n', 'done "ok"\n'], debug_dir=str(tmp_path / "dbg"))
    a.run("x")
    names = sorted(p.name for p in (tmp_path / "dbg").iterdir())
    assert names == [
        "timing.jsonl",
        "turn-01-context.txt", "turn-01-reply.txt", "turn-01.jpg",
        "turn-02-context.txt", "turn-02-reply.txt", "turn-02.jpg",
    ]  # fmt: skip
    reply = (tmp_path / "dbg" / "turn-01-reply.txt").read_text(encoding="utf-8")
    assert "click 5 5" in reply and "-> ok" in reply
    assert (tmp_path / "dbg" / "turn-01.jpg").read_bytes()[:2] == b"\xff\xd8"


def test_a_turn_that_only_speaks_ends_the_task():
    a, b, said = agent(['say "Preciso que você digite a senha."\n', 'click 1 1\n'])
    r = a.run("entra no site")
    assert r.status == "done" and r.turns == 1 and "senha" in r.summary
    assert b.input.events == []


# ------------------------------------------------------------ confirmation levels
def test_default_level_tells_the_planner_to_ask_only_for_what_cannot_be_undone():
    from planador.prompt import system_prompt

    risky = system_prompt("windows")
    assert "cannot be undone" in risky and "Do NOT write confirm for ordinary work" in risky
    assert "deleting text in a document" in risky.replace("replacing or ", "")
    always = system_prompt("windows", confirm="always")
    assert "Before any step that sends, deletes" in always and "Do NOT write confirm" not in always
    never = system_prompt("windows", confirm="never")
    assert "do not write confirm lines" in never and 'confirm "what is about to happen"' not in never
    a, _, _ = agent(['done "ok"\n'])
    a.run("x")
    assert "cannot be undone" in a.planner.calls[0][0]  # the agent's default is the risky level


def test_gate_rules_still_ask_at_the_default_level():
    asked = []
    a, b, _ = agent(['press alt+f4\n', 'done "ok"\n'], confirm=lambda what, why: asked.append(why) or False)
    a.run("x")
    assert asked and b.input.events == []


def test_never_level_asks_nothing_and_says_what_it_let_through():
    asked = []
    a, b, said = agent(
        ['confirm "Vou fechar a janela"\npress alt+f4\n', 'done "ok"\n'],
        confirm=lambda what, why: asked.append(what) or False,
        confirm_level="never",
    )
    assert a.run("fecha").status == "done"
    assert asked == [] and ("key", "f4", True) in b.input.events
    assert [t for k, t in said if k == "unasked"] == ["press alt+f4  (alt+f4: fecha a janela, aba ou app)"]


def test_never_level_keeps_the_deny_rules():
    pw = Element(2, "field", "Senha", (200, 100, 100, 20), password=True)
    a, b, said = agent(['type "rm -rf ~"\n', 'type #2 "hunter2"\n', 'done "ok"\n'], elements=[pw], confirm_level="never")
    a.run("x")
    assert b.input.typed() == "" and len([k for k, _ in said if k == "denied"]) == 2


def test_unknown_level_is_refused():
    with pytest.raises(ValueError):
        agent([], confirm_level="sometimes")


# ------------------------------------------------------------ 0.2.5: memory across turns
def _agent(script, **kw):
    from planador.backends.fake import fake_backend
    from planador.loop import Agent, Settings
    from planador.planner.scripted import ScriptedPlanner

    backend = fake_backend()
    planner = ScriptedPlanner(script)
    shown = []
    settings = Settings(mode="drive", settle_min_s=0.0, settle_max_s=0.0, **kw)
    agent = Agent(backend, planner, "windows", settings=settings, sink=lambda k, t: shown.append((k, t)))
    return agent, planner, backend, shown


def test_earlier_keys_keeps_what_was_typed_and_pressed():
    from planador.prompt import earlier_keys

    lines = [
        "turn 1: click 900 9 -> ok",
        "turn 1: press ctrl+n -> ok",
        'turn 5: type "3-Point Arc" -> ok',
        'turn 7: type "25" -> ok',
        "turn 7: press enter -> ok",
        'turn 9: type "x" -> refused by the safety gate: no',
        'turn 11: type "Revolve" -> ok',
        'turn 12: type #3 "abc def" -> ok',
        "turn 13: wait 500 -> ok",
        "turn 14: move 5 5 -> ok",
    ]
    assert earlier_keys(lines) == 'ctrl+n, "3-Point Arc", "25", enter, "Revolve", "abc def"'
    assert earlier_keys(["turn 1: click 1 1 -> ok"]) == ""
    many = [f"turn {i}: press f{1 + i % 12} -> ok" for i in range(100)]
    out = earlier_keys(many, limit=10)
    assert out.startswith("\u2026, ") and out.count(",") == 10
    long_text = earlier_keys(['turn 1: type "' + "a" * 200 + '" -> ok'])
    assert len(long_text) <= 40 and long_text.endswith("\u2026")


def test_context_lists_earlier_keys_only_for_lines_left_out():
    from PIL import Image

    from planador.frames import Frame
    from planador.prompt import build_context

    frame = Frame(Image.new("RGB", (1280, 800)), (0, 0, 1280, 800), 0.0)
    old = ['turn 1: type "Revolve" -> ok', "turn 2: press ctrl+n -> ok"]
    recent = [f"turn {3 + i}: click {i} {i} -> ok" for i in range(20)]
    common = dict(task="t", frame=frame, turn=30, mode="drive", notes=[], held=[], pointer=None)
    ctx = build_context(history=old + recent, **common)
    assert 'you typed or pressed, in order: "Revolve", ctrl+n' in ctx
    assert "the first 2 lines are left out" in ctx
    assert ctx.index("Earlier in this task") < ctx.index("What happened so far")
    assert "Earlier in this task" not in build_context(history=recent, **common)
    assert "Earlier in this task" not in build_context(history=recent[:1] + recent, **common)  # nothing typed in it


def test_context_repeat_notice():
    from PIL import Image

    from planador.frames import Frame
    from planador.prompt import build_context

    frame = Frame(Image.new("RGB", (1280, 800)), (0, 0, 1280, 800), 0.0)
    common = dict(task="t", frame=frame, turn=9, mode="drive", history=[], notes=[], held=[], pointer=None)
    assert "same commands" not in build_context(**common)
    ctx = build_context(repeated=(3, "click 607 89"), **common)
    assert "exactly the same commands in 3 turns" in ctx and "`click 607 89`" in ctx


def test_planner_is_told_when_it_repeats_itself():
    loop = "click 607 89\nmove 600 157\n"
    agent, planner, _backend, _shown = _agent([loop, loop, "click 10 10\n", loop, 'done "ok"\n'])
    assert agent.run("x").status == "done"
    contexts = [c[1] for c in planner.calls]
    assert all("same commands" not in c for c in contexts[:4])  # two repeats are not yet a pattern
    assert "exactly the same commands in 3 turns" in contexts[4] and "`click 607 89`" in contexts[4]


def test_repeat_notice_goes_away_and_waits_do_not_count():
    agent, planner, _backend, _shown = _agent(["wait 10\n"] * 4 + ["click 1 1\n"] * 3 + ["click 2 2\n", 'done "ok"\n'])
    assert agent.run("x").status == "done"
    contexts = [c[1] for c in planner.calls]
    assert all("same commands" not in c for c in contexts[:7])  # only waits, then two equal turns
    assert "same commands" in contexts[7]  # after the third `click 1 1`
    assert "same commands" not in contexts[8]  # a different turn ends it


def test_notes_are_shown_and_come_back():
    agent, planner, _backend, shown = _agent(['note "corpo pronto: Revolve"\nclick 5 5\n', 'done "ok"\n'])
    assert agent.run("x").status == "done"
    assert ("note", "corpo pronto: Revolve") in shown
    assert "Your notes:\n- corpo pronto: Revolve" in planner.calls[1][1]


def test_old_stages_stay_visible_past_the_history_window():
    script = ['type "Revolve"\npress enter\n'] + [f"click {i} {i}\nclick {i} {i + 1}\n" for i in range(1, 14)] + ['done "ok"\n']
    agent, planner, backend, _shown = _agent(script)
    # the screen changes with every step, or so many turns of clicks would count as stuck
    backend.screen.grab = lambda: (Image.new("RGB", (640, 360), (len(backend.input.events) * 37 % 256,) * 3), (0, 0))
    assert agent.run("x").status == "done"
    last = planner.calls[-1][1]
    assert 'type "Revolve" -> ok' not in last  # out of the 20-line window...
    assert 'you typed or pressed, in order: "Revolve", enter' in last  # ...but not forgotten


def test_end_reports_turns_and_time():
    agent, _planner, _backend, shown = _agent(["click 5 5\n", 'done "ok"\n'])
    res = agent.run("x")
    assert shown[-2] == ("end", "done: ok")
    assert shown[-1][0] == "time" and shown[-1][1].startswith("2 turnos em ")
    assert res.seconds >= 0


def test_duration_text():
    from planador.loop import _duration

    assert _duration(0.4) == "0 s" and _duration(59.4) == "59 s"
    assert _duration(60) == "1 min 00 s" and _duration(125.2) == "2 min 05 s"


def test_prompt_has_the_new_rules():
    from planador.prompt import system_prompt

    for level in ("risky", "always", "never"):
        text = system_prompt("windows", confirm=level)
        assert "Do not write wait after ordinary clicks" in text
        assert "You remember nothing between turns" in text
        assert "hidden or off screen, not gone" in text
        assert "do not send them again" in text


# ------------------------------------------------------------ 0.2.5: text pasted in one piece
class _Paster:
    """An input that can paste, like the Windows one."""

    def __init__(self, can_paste=True):
        self.can_paste = can_paste
        self.pasted, self.typed = [], []

    def paste_text(self, text):
        if self.can_paste:
            self.pasted.append(text)
        return self.can_paste

    def type_text(self, text):
        self.typed.append(text)


def test_text_is_pasted_in_one_piece():
    from planador.executor import Executor

    inp = _Paster()
    text = "O rato roeu a roupa do rei de Roma 1234567890"
    Executor(inp)._type(text)
    assert inp.pasted == [text] and inp.typed == []


def test_text_is_typed_in_chunks_when_it_cannot_be_pasted():
    from planador.executor import TYPE_CHUNK, Executor

    inp = _Paster(can_paste=False)
    text = "O rato roeu a roupa do rei de Roma 1234567890"
    Executor(inp)._type(text)
    assert inp.pasted == [] and "".join(inp.typed) == text and max(map(len, inp.typed)) == TYPE_CHUNK


def test_a_stop_before_the_paste_pastes_nothing():
    import pytest

    from planador.executor import Executor, Stopped

    inp = _Paster()
    with pytest.raises(Stopped):
        Executor(inp, should_stop=lambda: True)._type("abc")
    assert inp.pasted == [] and inp.typed == []


# ------------------------------------------------------------ 0.2.6: going on with a task
def test_a_task_can_be_continued_from_where_it_stopped():
    script = ['note "corpo pronto"\nclick 1 1\n', "click 2 2\n", "click 3 3\n", 'done "alça pronta"\n']
    agent, planner, backend, shown = _agent(script, max_turns=2)
    first = agent.run("faz a xícara")
    assert first.status == "max_turns" and first.turns == 2 and "depois de 2 turnos" in first.summary
    assert first.notes == ["corpo pronto"] and first.task == "faz a xícara"

    second = agent.run(first.task, resume=first)
    assert second.status == "done" and second.summary == "alça pronta" and second.turns == 4
    ctx = planner.calls[2][1]  # the first context after resuming
    assert "Turn 3." in ctx  # the turns keep counting
    assert "Your notes:\n- corpo pronto" in ctx
    assert "turn 1: click 1 1 -> ok" in ctx and "turn 2: click 2 2 -> ok" in ctx
    assert "turn 2: the task stopped here (max_turns); the user asked to continue it" in ctx
    assert ("turn", "turno 3") in shown and ("turn", "turno 4") in shown
    assert "turn 3: click 3 3 -> ok" in second.log
    assert first.log[-1] == "turn 2: click 2 2 -> ok"  # the earlier result is left as it was


def test_continuing_again_reports_the_total_turns():
    agent, _planner, _backend, _shown = _agent(["click 1 1\n"] * 5, max_turns=2)
    a = agent.run("x")
    b = agent.run("x", resume=a)
    assert (a.turns, b.turns) == (2, 4) and b.status == "max_turns" and "depois de 4 turnos" in b.summary
    c = agent.run("x", resume=b)
    assert c.turns == 6 and c.status == "failed"  # turn 5 ran; in turn 6 the stand-in planner had nothing more


def test_prompt_asks_for_short_notes_at_stage_ends():
    from planador.prompt import system_prompt

    text = system_prompt("windows")
    assert "(not every turn)" in text and "15 words at most" in text


# ------------------------------------------------------------ 0.2.7: a window the screenshot does not show
def test_context_carries_the_window_note_and_the_wait_reminder():
    from PIL import Image

    from planador.frames import Frame
    from planador.prompt import build_context

    frame = Frame(Image.new("RGB", (1280, 800)), (0, 0, 1280, 800), 0.0)
    common = dict(task="t", frame=frame, turn=2, mode="drive", history=[], notes=[], held=[], pointer=None)
    plain = build_context(**common)
    assert "another monitor" not in plain
    assert plain.rstrip().endswith("Use wait only while something slow is still loading.")
    assert "No wait after a click or a key press" in plain
    noted = build_context(window_note='The window in front, "Chrome", is on another monitor.', **common)
    assert 'The window in front, "Chrome", is on another monitor.' in noted


def test_the_backend_tells_the_planner_about_a_window_out_of_view():
    agent, planner, backend, _shown = _agent(["click 5 5\n", 'done "ok"\n'])
    answers = iter([None, 'The window in front, "Chrome", is on another monitor.'])
    backend.window_note = lambda: next(answers)
    assert agent.run("x").status == "done"
    assert "another monitor" not in planner.calls[0][1]
    assert 'The window in front, "Chrome", is on another monitor.' in planner.calls[1][1]


def test_a_failing_window_note_does_not_fail_the_turn():
    agent, planner, backend, _shown = _agent(['done "ok"\n'])

    def boom():
        raise OSError("no such window")

    backend.window_note = boom
    assert agent.run("x").status == "done"


def test_prompt_knows_about_other_monitors_on_windows_only():
    from planador.prompt import system_prompt

    windows, linux = system_prompt("windows"), system_prompt("linux")
    assert "win+shift+left and win+shift+right" in windows and "You see one monitor only" in windows
    assert "win+shift" not in linux


def test_moving_a_window_to_the_next_monitor_is_allowed_by_the_gate():
    from planador.commands import parse_line
    from planador.safety import SafetyGate

    gate = SafetyGate("windows")
    for line in ("press win+shift+left", "press win+shift+right"):
        assert gate.check(parse_line(line, (1280, 800), None)).kind == "allow"
    assert gate.check(parse_line("press shift+left", (1280, 800), None), held=["win"]).kind == "allow"
    assert gate.check(parse_line("press win+l", (1280, 800), None)).kind == "confirm"  # still asks


# ------------------------------------------------------------ 0.2.9: only Esc twice stops, unless asked
def _run_with_user(kind, **settings):
    """Run a task that takes a while and have the "user" do `kind` in the middle."""
    from planador.backends.fake import fake_backend
    from planador.loop import Agent, Settings
    from planador.planner.scripted import ScriptedPlanner

    backend = fake_backend()
    planner = ScriptedPlanner(["click 5 5\nwait 1500\nclick 9 9\n", 'done "ok"\n'])
    agent_ = Agent(backend, planner, "windows", settings=Settings(mode="drive", settle_min_s=0.0, settle_max_s=0.0, **settings))

    def user():
        time.sleep(0.3)
        for k in kind.split():
            backend.monitor.user(k)

    threading.Thread(target=user, daemon=True).start()
    return agent_.run("x").status


def test_by_default_nothing_the_user_does_stops_a_task_but_esc_twice():
    for kind in ("move", "mouse", "activity"):
        assert _run_with_user(kind) == "done", kind
    assert _run_with_user("esc esc") == "stopped"


def test_the_mouse_stops_the_task_when_asked_to():
    for kind in ("move", "mouse"):
        assert _run_with_user(kind, takeover_mouse=True) == "takeover", kind
    assert _run_with_user("activity", takeover_mouse=True) == "done"  # keys are a separate switch


def test_the_keyboard_stops_the_task_when_asked_to():
    assert _run_with_user("activity", takeover_keys=True) == "takeover"
    for kind in ("move", "mouse"):
        assert _run_with_user(kind, takeover_keys=True) == "done", kind


# ------------------------------------------------------------ 0.2.10: what came before in the session
def test_remember_line_says_what_was_asked_and_how_it_ended():
    from planador.prompt import remember_line

    line = remember_line("abre o jogo da velha", "done", "Jogo aberto, esperando a jogada", ["Você começa com o X."], ["sou o O"])
    assert line == (
        'The user asked: "abre o jogo da velha". You told the user: "Você começa com o X.". '
        'You finished it: "Jogo aberto, esperando a jogada". Your notes then: sou o O.'
    )
    assert "stopped at the turn limit" in remember_line("x", "max_turns", "parei depois de 30 turnos", [], [])
    assert "The user stopped it" in remember_line("x", "stopped", "Esc duas vezes", [], [])
    assert "It failed: planner: not signed in." in remember_line("x", "failed", "planner: not signed in", [], [])
    assert "only planned" in remember_line("x", "planned", "", [], [])
    long = remember_line("a" * 900 + "\nsecond line", "done", "b" * 900, ["c" * 900], ["d" * 900] * 9)
    assert "\n" not in long and len(long) < 1300  # one line, bounded


def test_context_lists_earlier_tasks_before_the_task():
    from PIL import Image

    from planador.frames import Frame
    from planador.prompt import build_context

    frame = Frame(Image.new("RGB", (1280, 800)), (0, 0, 1280, 800), 0.0)
    common = dict(task="mais uma partida", frame=frame, turn=1, mode="drive", history=[], notes=[], held=[], pointer=None)
    assert "Earlier tasks" not in build_context(**common)
    ctx = build_context(earlier_tasks=['The user asked: "abre o jogo da velha". You finished it.'], **common)
    assert ctx.startswith('Earlier tasks in this session, oldest first:\n- The user asked: "abre o jogo da velha".')
    assert ctx.index("Earlier tasks") < ctx.index("Task from the user: mais uma partida")


def test_earlier_tasks_reach_every_turn_and_say_is_kept():
    agent, planner, _backend, _shown = _agent(['say "Sou o X."\nclick 1 1\n', 'done "ok"\n'])
    res = agent.run("joga", earlier=['The user asked: "abre o jogo". You finished it.'])
    assert res.said == ["Sou o X."]
    assert all('- The user asked: "abre o jogo". You finished it.' in c[1] for c in planner.calls)
    again = _agent(['done "ok"\n'])
    again[0].run("x")
    assert "Earlier tasks" not in again[1].calls[0][1]


def test_prompt_explains_the_earlier_tasks():
    from planador.prompt import system_prompt

    assert "earlier tasks of this session" in system_prompt("windows")
