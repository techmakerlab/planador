"""End to end on a virtual screen: a real browser showing the fixture page, real
screenshots, real mouse and keyboard through X11, and the full agent loop.

The screen is 2560x1440 and the planner's image 1280x720, so every coordinate
goes through the same downscale-and-map-back path a 4K desktop would."""

import threading
import time

import pytest

from planador.backends.x11 import X11Input
from planador.elements import Element
from planador.loop import Agent, Settings
from planador.planner.claude_code import ClaudeCodePlanner
from planador.planner.scripted import ProbePlanner, ScriptedPlanner

pytestmark = pytest.mark.e2e
TEXT = "Olá, João! Ação nº 123 (é só um teste) €"


def make_agent(stage, planner, mode="drive", confirm=None, elements=None, **kw):
    said = []
    if elements is not None:
        stage.backend.elements = elements
    agent = Agent(
        stage.backend,
        planner,
        "linux",
        settings=Settings(mode=mode, settle_min_s=0.15, settle_max_s=1.0, **kw),
        confirm=confirm or (lambda what, why: False),
        sink=lambda kind, text: said.append((kind, text)),
    )
    return agent, said


def test_probe_planner_finds_clicks_and_types(stage):
    agent, _ = make_agent(stage, ProbePlanner())
    result = agent.run("probe: " + TEXT)
    assert result.status == "done", result
    state = stage.wait(lambda s: s["ok"] == 1)
    assert state["name"] == TEXT and state["ok"] == 1 and state["del"] == 0


def test_whole_loop_through_the_claude_cli_protocol(stage, fake_claude, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-not-for-the-cli")
    fake_claude.mode("probe")
    planner = ClaudeCodePlanner(claude_bin=fake_claude.bin)
    agent, _ = make_agent(stage, planner)
    result = agent.run("probe: " + TEXT)
    planner.close()
    assert result.status == "done" and result.summary == "probe ok", result
    state = stage.wait(lambda s: s["ok"] == 1)
    assert state["name"] == TEXT and state["ok"] == 1
    calls = fake_claude.calls()
    assert len(calls) == 3
    assert all(c["image_size"] == [1280, 720] and c["images"] == 1 and c["tools"] == [] for c in calls)
    assert not any(c["has_api_key"] for c in calls)
    assert "-> ok" in calls[1]["text"]  # the second turn was told what the first did


def test_whole_loop_with_the_screenshot_as_a_file(stage, fake_claude):
    fake_claude.mode("probe")
    planner = ClaudeCodePlanner(claude_bin=fake_claude.bin, image_mode="file")
    agent, _ = make_agent(stage, planner)
    result = agent.run("probe: via arquivo")
    planner.close()
    assert result.status == "done", result
    assert stage.wait(lambda s: s["ok"] == 1)["name"] == "via arquivo"


def test_dry_run_touches_nothing(stage):
    agent, said = make_agent(stage, ProbePlanner(), mode="dry-run")
    result = agent.run("probe: nada")
    assert result.status == "planned"
    time.sleep(0.5)
    state = stage.state()
    assert state["name"] == "" and state["ok"] == 0 and state["focus"] != "name"
    assert [k for k, _ in said if k == "plan"] == ["plan", "plan"]


def test_pointer_commands_land_where_the_planner_pointed(stage):
    px, py = stage.image_point("#pad")
    x1, y1 = stage.image_point("#pad", fx=0.2)
    x2, y2 = stage.image_point("#pad", fx=0.8)
    sx, sy = stage.image_point("#scrollbox")
    planner = ScriptedPlanner(
        [
            f"double {px} {py}\nclick {px} {py} right\n",
            f"drag {x1} {y1} {x2} {y2}\n",
            f"scroll {sx} {sy} 0 300\n",
            'done "ok"\n',
        ]
    )
    agent, _ = make_agent(stage, planner)
    assert agent.run("mexe no pad").status == "done"
    state = stage.wait(lambda s: s["scroll"] > 0 and s["pad"]["up"])
    pad = state["pad"]
    assert pad["dbl"] == 1 and pad["ctx"] == 1
    left, top, w, h = stage.screen_rect("#pad")
    # the drag started and ended where it was told to, within the 2 px a 1280 px image can resolve
    assert abs(pad["down"][0] - (left + w * 0.2)) <= 3 and abs(pad["down"][1] - (top + h * 0.5)) <= 3
    assert abs(pad["up"][0] - (left + w * 0.8)) <= 3
    assert state["scroll"] >= 300


def test_keyboard_shortcuts_and_multiline_text(stage):
    nx, ny = stage.image_point("#notes")
    asked = []
    planner = ScriptedPlanner(
        [
            f'click {nx} {ny}\ntype "linha um\\nlinha dois"\n',
            'press ctrl+a\ntype "trocado"\npress tab\n',
            'done "ok"\n',
        ]
    )
    agent, _ = make_agent(stage, planner, confirm=lambda what, why: asked.append(why) or True)
    assert agent.run("escreve notas").status == "done"
    state = stage.wait(lambda s: s["notes"] == "trocado")
    assert state["notes"] == "trocado"
    assert "ctrl+a" in state["keys"] and "Tab" in state["keys"]
    assert asked and "quebra de linha" in asked[0]  # the line break asked first


class DomElements:
    """The page's controls as an element table (a stand-in for UI Automation in these tests)."""

    def __init__(self, stage):
        self.stage = stage

    def snapshot(self):
        out = []
        specs = [
            ("#name", "field", "Nome", False),
            ("#ok", "button", "OK", False),
            ("#delete", "button", "Excluir tudo", False),
            ("#save", "button", "Salvar", False),
            ("#pw", "field", "Senha", True),
        ]
        focus = self.stage.page.evaluate("document.activeElement ? document.activeElement.id : ''")
        for i, (sel, role, name, password) in enumerate(specs, start=1):
            out.append(
                Element(i, role, name, self.stage.screen_rect(sel), password=password, focused=sel == "#" + focus)
            )
        return out


def test_element_lines_and_the_name_floor(stage):
    asked = []
    planner = ScriptedPlanner(
        [
            'type #1 "Maria"\nclick #4\n',  # Nome, Salvar
            "click #3\n",  # Excluir tudo: asks, the user says no
            'done "ok"\n',
        ]
    )
    agent, _ = make_agent(
        stage, planner, elements=DomElements(stage), confirm=lambda what, why: asked.append(why) or False
    )
    result = agent.run("preenche")
    assert result.status == "done"
    state = stage.wait(lambda s: s["save"] == 1)
    assert state["name"] == "Maria" and state["save"] == 1 and state["del"] == 0
    assert asked == ['clica em "Excluir tudo"']
    assert '#3 button "Excluir tudo"' in planner.calls[0][1]


def test_pixel_click_on_a_risky_button_asks_too(stage):
    dx, dy = stage.image_point("#delete")
    asked = []
    planner = ScriptedPlanner([f"click {dx} {dy}\n", f"click {dx} {dy}\n", 'done "ok"\n'])
    answers = iter([False, True])
    agent, _ = make_agent(
        stage, planner, elements=DomElements(stage), confirm=lambda what, why: asked.append(why) or next(answers)
    )
    agent.run("x")
    state = stage.wait(lambda s: s["del"] == 1)
    assert len(asked) == 2 and state["del"] == 1  # only the click the user approved went through


def test_password_field_gets_nothing(stage):
    planner = ScriptedPlanner(['type #5 "hunter2"\n', 'click #5\ntype "hunter2"\n', 'done "ok"\n'])
    agent, said = make_agent(stage, planner, elements=DomElements(stage))
    agent.run("x")
    time.sleep(0.4)
    assert stage.state()["pw_len"] == 0
    assert len([k for k, _ in said if k == "denied"]) == 2


def test_dangerous_text_never_reaches_the_app(stage):
    nx, ny = stage.image_point("#name")
    planner = ScriptedPlanner([f'click {nx} {ny}\ntype "rm -rf ~"\n', 'done "ok"\n'])
    agent, _ = make_agent(stage, planner)
    agent.run("x")
    time.sleep(0.4)
    assert stage.state()["name"] == ""


def _user(xdisplay):
    """A second X connection that is not the agent's: what it posts is the user's input."""
    return X11Input(xdisplay)


def test_esc_twice_stops_a_running_task(stage, xdisplay):
    px, py = stage.image_point("#pad")
    planner = ScriptedPlanner([f"hold shift\nwait 9000\nclick {px} {py}\n"])
    agent, _ = make_agent(stage, planner)
    user = _user(xdisplay)

    def press_esc_twice():
        time.sleep(1.2)
        for _ in range(2):
            user.key("esc", True)
            time.sleep(0.06)
            user.key("esc", False)
            time.sleep(0.15)

    thread = threading.Thread(target=press_esc_twice, daemon=True)
    thread.start()
    t0 = time.monotonic()
    result = agent.run("x")
    took = time.monotonic() - t0
    thread.join()
    user.close()
    assert result.status == "stopped" and took < 5, (result, took)
    assert "shift" in " ".join(result.log)  # what it held was let go
    assert stage.state()["pad"]["clicks"] == 0


def test_the_agents_own_esc_is_not_a_stop(stage):
    planner = ScriptedPlanner(["press esc\npress esc\n", 'done "ok"\n'])
    agent, _ = make_agent(stage, planner)
    assert agent.run("x").status == "done"


def test_moving_the_mouse_takes_over_when_asked_to(stage, xdisplay):
    px, py = stage.image_point("#pad")
    ox, oy = stage.image_point("#ok")
    planner = ScriptedPlanner([f"click {px} {py}\nwait 9000\nclick {ox} {oy}\n"])
    agent, _ = make_agent(stage, planner, takeover_mouse=True)
    user = _user(xdisplay)

    def move():
        time.sleep(1.5)
        for i in range(5):
            user.move(300 + i * 40, 900)
            time.sleep(0.05)

    thread = threading.Thread(target=move, daemon=True)
    thread.start()
    t0 = time.monotonic()
    result = agent.run("x")
    took = time.monotonic() - t0
    thread.join()
    user.close()
    assert result.status == "takeover" and took < 5, (result, took)
    assert stage.state()["ok"] == 0


def test_agent_moving_its_own_mouse_is_not_a_takeover(stage):
    px, py = stage.image_point("#pad")
    lines = "".join(f"move {px + i * 5} {py}\nwait 60\n" for i in range(4))
    planner = ScriptedPlanner([lines + f"click {px} {py}\n", 'done "ok"\n'], )
    agent, _ = make_agent(stage, planner)
    assert agent.run("x").status == "done"
    assert stage.wait(lambda s: s["pad"]["clicks"] == 1)["pad"]["clicks"] == 1


def test_moving_the_mouse_is_not_a_takeover_by_default(stage, xdisplay):
    px, py = stage.image_point("#pad")
    ox, oy = stage.image_point("#ok")
    planner = ScriptedPlanner([f"click {px} {py}\nwait 2500\nclick {ox} {oy}\n", 'done "ok"\n'])
    agent, _ = make_agent(stage, planner)
    user = _user(xdisplay)

    def move():
        time.sleep(1.0)
        for i in range(5):
            user.move(300 + i * 40, 900)
            time.sleep(0.05)

    thread = threading.Thread(target=move, daemon=True)
    thread.start()
    result = agent.run("x")
    thread.join()
    user.close()
    assert result.status == "done", result
    assert stage.state()["ok"] == 1  # the click after the wait still happened
