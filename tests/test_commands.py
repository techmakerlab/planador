import pytest

from planador.commands import Command, LineParser, Rejected, describe, parse_line
from planador.keys import KeyError_, normalize_key, parse_combo


def cmd(line, **kw):
    out = parse_line(line, **kw)
    assert isinstance(out, Command), out
    return out


def test_basic_pointer_commands():
    assert cmd("click 10 20").args == {"x": 10, "y": 20, "button": "left", "count": 1}
    assert cmd("click 10 20 right").args["button"] == "right"
    assert cmd("click 10 20 x3").args["count"] == 3
    assert cmd("double 5 6").verb == "double"
    assert cmd("move 1 2").args == {"x": 1, "y": 2}
    assert cmd("drag 1 2 30 40").args == {"x1": 1, "y1": 2, "x2": 30, "y2": 40}
    assert cmd("scroll 100 200 0 300").args == {"x": 100, "y": 200, "dx": 0, "dy": 300}
    assert cmd("wait 500").args == {"ms": 500}
    assert cmd("wait 99999").args == {"ms": 10_000}


@pytest.mark.parametrize(
    "line",
    [
        "- click 10 20",
        "1. click 10 20",
        "2) click 10 20",
        "`click 10 20`",
        "click(10, 20)",
        "click 10, 20",
        "Click 10 20",
        "  click   10   20  ",
        "* click 10.0 20.4",
    ],
)
def test_lenient_forms(line):
    assert cmd(line).args["x"] == 10 and cmd(line).args["y"] == 20


def test_aliases():
    assert cmd("rightclick 3 4").args["button"] == "right"
    assert cmd("doubleclick 3 4").verb == "double"
    assert cmd("hover 3 4").verb == "move"
    assert cmd("key enter").verb == "press"
    assert cmd("sleep 10").verb == "wait"
    assert cmd('write "x"').verb == "type"


def test_strings_and_escapes():
    assert cmd('type "hello world"').args["text"] == "hello world"
    assert cmd(r'type "a\nb\t\"q\" \\ end"').args["text"] == 'a\nb\t"q" \\ end'
    assert cmd("type \u201cOlá, João\u201d").args["text"] == "Olá, João"
    assert cmd("type no quotes here").args["text"] == "no quotes here"
    assert cmd('say "Pronto!"').args["text"] == "Pronto!"
    assert cmd('done "Tudo feito"').verb == "done"
    assert cmd("done").args["text"] == ""
    assert cmd('confirm "Enviar o email para Ana"').verb == "confirm"
    assert cmd('note "#3 is the search box"').args["text"] == "#3 is the search box"


def test_type_limits():
    assert isinstance(parse_line('type ""'), Rejected)
    assert isinstance(parse_line('type "' + "a" * 2001 + '"'), Rejected)
    assert cmd('type "' + "a" * 2000 + '"').verb == "type"


def test_press_and_hold():
    assert cmd("press ctrl+l").args == {"mods": ["ctrl"], "key": "l", "combo": "ctrl+l"}
    assert cmd("press Control+Shift+T").args["combo"] == "ctrl+shift+t"
    assert cmd("press ctrl + l").args["combo"] == "ctrl+l"
    assert cmd("press return").args["key"] == "enter"
    assert cmd("press cmd").args == {"mods": ["win"], "key": None, "combo": "win"}
    assert cmd("press shift+alt+f4").args["combo"] == "alt+shift+f4"
    assert cmd("hold shift").args == {"key": "shift"}
    assert cmd("release shift").verb == "release"
    assert cmd("hold mouse").args == {"button": "left"}
    assert cmd("release mouse right").verb == "release_mouse"
    assert cmd("release all").verb == "release_all"
    assert isinstance(parse_line("hold a"), Rejected)
    assert isinstance(parse_line("press nosuchkey"), Rejected)
    assert isinstance(parse_line("press"), Rejected)


def test_combo_parsing():
    assert parse_combo("ctrl++") == (("ctrl",), "+")
    assert parse_combo("+") == ((), "+")
    assert parse_combo("ctrl+plus") == (("ctrl",), "+")
    assert parse_combo("Alt+F4") == (("alt",), "f4")
    with pytest.raises(KeyError_):
        parse_combo("ctrl+")
    with pytest.raises(KeyError_):
        parse_combo("a+b")
    assert normalize_key("Escape") == "esc"
    assert normalize_key("PgDn") == "pagedown"
    assert normalize_key("É") == "é"


def test_coordinates_checked_against_the_screenshot():
    assert cmd("click 1279 719", size=(1280, 720)).args["x"] == 1279
    assert isinstance(parse_line("click 1280 10", size=(1280, 720)), Rejected)
    assert isinstance(parse_line("click 10 720", size=(1280, 720)), Rejected)
    assert isinstance(parse_line("click -1 5"), Rejected)
    assert isinstance(parse_line("drag 1 1 5000 1", size=(1280, 720)), Rejected)
    assert isinstance(parse_line("click ten twenty"), Rejected)
    assert isinstance(parse_line("click 10 20 sideways"), Rejected)
    assert isinstance(parse_line("click 10 20 x9"), Rejected)
    assert isinstance(parse_line("scroll 10 10 0 0"), Rejected)


def test_element_lines_need_the_table():
    assert isinstance(parse_line("click #3"), Rejected)
    assert isinstance(parse_line("click #3", element_ids={1, 2}), Rejected)
    assert cmd("click #3", element_ids={3}).verb == "el_press"
    assert cmd("press #3", element_ids={3}).args == {"id": 3}
    assert cmd("focus #3", element_ids={3}).verb == "el_focus"
    t = cmd('type #3 "olá"', element_ids={3})
    assert t.verb == "el_type" and t.args == {"id": 3, "text": "olá"}
    assert isinstance(parse_line("click #3 now", element_ids={3}), Rejected)
    assert isinstance(parse_line("focus 3"), Rejected)


def test_prose_and_fences_are_ignored():
    for line in ["", "   ", "```", "```text", "I will now click the button.", "Sure! Here are the commands:", "# heading"]:
        assert parse_line(line) is None, line


def test_describe_round_trips():
    for line in [
        "move 1 2",
        "click 10 20",
        "click 10 20 right x2",
        "double 3 4",
        "drag 1 2 3 4",
        "scroll 5 6 0 -300",
        'type "a\\nb \\"c\\""',
        "press ctrl+shift+t",
        "press win",
        "hold shift",
        "release shift",
        "hold mouse left",
        "release mouse left",
        "release all",
        "wait 250",
        'say "oi"',
        'done "fim"',
        'confirm "enviar"',
    ]:
        c = cmd(line)
        assert describe(c) == line
        assert parse_line(describe(c)) == Command(c.verb, c.args, line)


def test_line_parser_streams():
    p = LineParser(size=(100, 100))
    out = []
    text = 'click 10 20\ntype "ol\u00e1 mundo"\nSome prose here\n```\npress enter\ndone "ok"'
    for i in range(0, len(text), 3):
        out += p.feed(text[i : i + 3])
    assert [c.verb for c in out] == ["click", "type", "press"]
    out += p.flush()
    assert out[-1].verb == "done"
    assert p.prose == ["Some prose here"]
    assert p.flush() == []


def test_line_parser_yields_a_line_only_when_complete():
    p = LineParser()
    assert p.feed("click 10 2") == []
    assert p.feed("0") == []
    got = p.feed("0\n")
    assert got[0].args["y"] == 200
