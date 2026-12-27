"""Line-command grammar and incremental parser.

One command per line; a line can be run as soon as its newline arrives. The
grammar is a subset of Freefall's (see NOTICE):

    move X Y            click X Y [left|right|middle] [xN]     double X Y
    drag X1 Y1 X2 Y2    scroll X Y DX DY                        type "text"
    press KEY[+KEY]     hold KEY | release KEY                  wait MS
    hold mouse [left|right|middle] | release mouse
    say "short reply"   note "text"     confirm "what happens next"
    done "summary"
    click #N | press #N     type #N "text"     focus #N     (element table)

Coordinates are pixels of the screenshot the planner was shown. The parser is
lenient with what models write: bullets, numbering, backticks, code fences,
commas between numbers, `click(10, 20)` and smart quotes are accepted. A line
that does not start with a verb is prose and is ignored.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .keys import MODIFIERS, KeyError_, combo_name, parse_combo

VERBS = {
    "move",
    "click",
    "double",
    "drag",
    "scroll",
    "type",
    "press",
    "hold",
    "release",
    "wait",
    "say",
    "note",
    "confirm",
    "done",
    "focus",
}
VERB_ALIASES = {
    "doubleclick": "double",
    "double_click": "double",
    "double-click": "double",
    "dblclick": "double",
    "rightclick": "click",
    "right_click": "click",
    "right-click": "click",
    "mouse_move": "move",
    "hover": "move",
    "key": "press",
    "hotkey": "press",
    "keypress": "press",
    "sleep": "wait",
    "finish": "done",
    "write": "type",
}
RIGHT_CLICK_ALIASES = {"rightclick", "right_click", "right-click"}
# Internal verbs for element lines (`click #N`, `type #N "..."`, `focus #N`).
ELEMENT_VERBS = {"el_press", "el_type", "el_focus"}
# Commands that change something outside Planador.
MUTATING = {"click", "double", "drag", "type", "press", "hold", "release", "scroll"} | ELEMENT_VERBS
POINTER = {"move", "click", "double", "drag", "scroll"}

MAX_WAIT_MS = 10_000
MAX_TYPE_CHARS = 2_000
MAX_SAY_CHARS = 2_000
MAX_CLICK_COUNT = 5
MAX_ELEMENT_ID = 100_000
BUTTONS = ("left", "right", "middle")

_OPEN_QUOTES = "\"\u201c\u201d\u201e\u00ab"
_CLOSE_QUOTES = "\"\u201d\u201c\u00bb"
_BULLET = re.compile(r"^\s*(?:[-*\u2022>]+\s+|\d{1,3}[.)]\s+)?")
_CALL = re.compile(r"^([A-Za-z_-]+)\s*\((.*)\)\s*;?\s*$", re.S)
_ELEMENT = re.compile(r"^#(\d{1,6})\b\s*(.*)$", re.S)
_INT = re.compile(r"^[+-]?\d+(?:\.\d+)?$")


@dataclass(frozen=True)
class Command:
    verb: str
    args: dict = field(default_factory=dict)
    raw: str = ""

    @property
    def mutating(self) -> bool:
        return self.verb in MUTATING

    def describe(self) -> str:
        return describe(self)


@dataclass(frozen=True)
class Rejected:
    """A line that starts with a verb but is not a valid command."""

    raw: str
    reason: str


def quote(text: str) -> str:
    s = text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\t", "\\t")
    return f'"{s}"'


def _unquote(rest: str) -> str:
    """The string argument of type/say/note/done/confirm. Quoted text is read
    with its escapes; unquoted text is taken as it stands."""
    s = rest.strip()
    if len(s) >= 2 and s[0] in _OPEN_QUOTES and s[-1] in _CLOSE_QUOTES:
        body = s[1:-1]
    elif s[:1] in _OPEN_QUOTES and s.count('"') == 1:
        body = s[1:]  # the closing quote is missing
    else:
        return s
    out = []
    i = 0
    while i < len(body):
        ch = body[i]
        if ch == "\\" and i + 1 < len(body):
            nxt = body[i + 1]
            mapped = {"n": "\n", "t": "\t", '"': '"', "\\": "\\", "r": ""}.get(nxt)
            if mapped is not None:
                out.append(mapped)
                i += 2
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def _numbers(tokens: list[str], n: int) -> list[int] | None:
    if len(tokens) < n:
        return None
    out = []
    for t in tokens[:n]:
        if not _INT.match(t):
            return None
        out.append(int(round(float(t))))
    return out


def _clean(line: str) -> str:
    s = line.strip()
    if s.startswith("```") or s.startswith("~~~"):
        return ""
    s = _BULLET.sub("", s, count=1).strip()
    # backticks around the whole line
    while len(s) >= 2 and s[0] == "`" and s[-1] == "`":
        s = s[1:-1].strip()
    return s


def parse_line(line: str, size: tuple[int, int] | None = None, element_ids: set[int] | None = None):
    """One line -> Command, Rejected, or None for an empty line or prose.

    `size` is the screenshot's (width, height): coordinates outside it are
    rejected. `element_ids` are the ids of the element table the planner was
    shown; an element line with another id, or with no table, is rejected.
    """
    raw = line.strip()
    s = _clean(line)
    if not s:
        return None
    call = _CALL.match(s)
    if call and call.group(1).lower() in VERBS | set(VERB_ALIASES):
        s = f"{call.group(1)} {call.group(2)}"
    head, _, rest = s.partition(" ")
    word = head.lower().rstrip(":")
    verb = VERB_ALIASES.get(word, word)
    if verb not in VERBS:
        return None
    rest = rest.strip()

    def bad(reason: str) -> Rejected:
        return Rejected(raw, reason)

    def in_frame(x: int, y: int) -> bool:
        if x < 0 or y < 0:
            return False
        return size is None or (x < size[0] and y < size[1])

    if verb in ("type", "say", "note", "done", "confirm", "focus", "press", "click") and rest.startswith("#"):
        m = _ELEMENT.match(rest)
        if not m:
            return bad("bad element id")
        eid = int(m.group(1))
        tail = m.group(2).strip()
        if verb in ("say", "note", "done", "confirm"):
            pass  # text that happens to start with '#'
        else:
            if eid > MAX_ELEMENT_ID or element_ids is None or eid not in element_ids:
                return bad(f"no element #{eid} in the list you were shown")
            if verb == "type":
                text = _unquote(tail)
                if not text:
                    return bad("type needs text")
                if len(text) > MAX_TYPE_CHARS:
                    return bad(f"type takes at most {MAX_TYPE_CHARS} characters; split it")
                return Command("el_type", {"id": eid, "text": text}, raw)
            if tail:
                return bad(f"{verb} #N takes nothing after the id")
            return Command("el_focus" if verb == "focus" else "el_press", {"id": eid}, raw)

    if verb in ("say", "note", "done", "confirm", "type"):
        text = _unquote(rest)
        if verb == "type":
            if not text:
                return bad("type needs text")
            if len(text) > MAX_TYPE_CHARS:
                return bad(f"type takes at most {MAX_TYPE_CHARS} characters; split it")
        elif verb in ("say", "note", "confirm") and not text:
            return bad(f"{verb} needs text")
        return Command(verb, {"text": text[:MAX_SAY_CHARS] if verb != "type" else text}, raw)

    if verb == "focus":
        return bad("focus needs an element id, e.g. focus #3")

    if verb in ("press", "hold", "release"):
        if not rest:
            return bad(f"{verb} needs a key")
        low = rest.lower().split()
        if verb in ("hold", "release") and low[0] == "mouse":
            button = low[1] if len(low) > 1 else "left"
            if button not in BUTTONS:
                return bad(f"unknown mouse button {button!r}")
            return Command(f"{verb}_mouse", {"button": button}, raw)
        if verb == "release" and low[0] == "all":
            return Command("release_all", {}, raw)
        try:
            mods, key = parse_combo(rest.replace(" ", "") if "+" in rest else rest)
        except KeyError_ as exc:
            return bad(str(exc))
        if verb == "press":
            return Command("press", {"mods": list(mods), "key": key, "combo": combo_name(mods, key)}, raw)
        if key is not None or len(mods) != 1:
            return bad(f"{verb} takes one modifier key ({', '.join(MODIFIERS)}) or `mouse`")
        return Command(verb, {"key": mods[0]}, raw)

    tokens = [t for t in re.split(r"[\s,]+", rest) if t]

    if verb == "wait":
        nums = _numbers(tokens, 1)
        if nums is None or nums[0] < 0:
            return bad("wait needs milliseconds, e.g. wait 500")
        return Command("wait", {"ms": min(nums[0], MAX_WAIT_MS)}, raw)

    if verb in ("move", "double"):
        nums = _numbers(tokens, 2)
        if nums is None:
            return bad(f"{verb} needs X Y")
        if not in_frame(*nums):
            return bad("coordinates outside the screenshot")
        return Command(verb, {"x": nums[0], "y": nums[1]}, raw)

    if verb == "click":
        nums = _numbers(tokens, 2)
        if nums is None:
            return bad("click needs X Y")
        if not in_frame(*nums):
            return bad("coordinates outside the screenshot")
        button = "right" if word in RIGHT_CLICK_ALIASES else "left"
        count = 1
        for t in tokens[2:]:
            tl = t.lower()
            if tl in BUTTONS:
                button = tl
            elif re.fullmatch(r"x\d+", tl):
                count = int(tl[1:])
            else:
                return bad(f"unexpected {t!r} after click X Y")
        if not 1 <= count <= MAX_CLICK_COUNT:
            return bad(f"click count must be 1 to {MAX_CLICK_COUNT}")
        return Command("click", {"x": nums[0], "y": nums[1], "button": button, "count": count}, raw)

    if verb == "drag":
        nums = _numbers(tokens, 4)
        if nums is None:
            return bad("drag needs X1 Y1 X2 Y2")
        if not (in_frame(nums[0], nums[1]) and in_frame(nums[2], nums[3])):
            return bad("coordinates outside the screenshot")
        return Command("drag", {"x1": nums[0], "y1": nums[1], "x2": nums[2], "y2": nums[3]}, raw)

    if verb == "scroll":
        nums = _numbers(tokens, 4)
        if nums is None:
            return bad("scroll needs X Y DX DY")
        if not in_frame(nums[0], nums[1]):
            return bad("coordinates outside the screenshot")
        if nums[2] == 0 and nums[3] == 0:
            return bad("scroll needs a non-zero DX or DY")
        return Command("scroll", {"x": nums[0], "y": nums[1], "dx": nums[2], "dy": nums[3]}, raw)

    return bad("unknown command")


def describe(cmd: Command) -> str:
    """The command as a canonical line (what is shown to the user and fed back to the planner)."""
    a = cmd.args
    v = cmd.verb
    if v in ("move", "double"):
        return f"{v} {a['x']} {a['y']}"
    if v == "click":
        extra = ("" if a["button"] == "left" else f" {a['button']}") + ("" if a["count"] == 1 else f" x{a['count']}")
        return f"click {a['x']} {a['y']}{extra}"
    if v == "drag":
        return f"drag {a['x1']} {a['y1']} {a['x2']} {a['y2']}"
    if v == "scroll":
        return f"scroll {a['x']} {a['y']} {a['dx']} {a['dy']}"
    if v in ("type", "say", "note", "done", "confirm"):
        return f"{v} {quote(a['text'])}"
    if v == "press":
        return f"press {a['combo']}"
    if v in ("hold", "release"):
        return f"{v} {a['key']}"
    if v in ("hold_mouse", "release_mouse"):
        return f"{v.split('_')[0]} mouse {a['button']}"
    if v == "release_all":
        return "release all"
    if v == "wait":
        return f"wait {a['ms']}"
    if v == "el_press":
        return f"click #{a['id']}"
    if v == "el_focus":
        return f"focus #{a['id']}"
    if v == "el_type":
        return f"type #{a['id']} {quote(a['text'])}"
    return cmd.raw


class LineParser:
    """Feeds text deltas, returns the commands of every line completed so far."""

    def __init__(self, size: tuple[int, int] | None = None, element_ids: set[int] | None = None):
        self.size = size
        self.element_ids = element_ids
        self._buf = ""
        self.prose: list[str] = []

    def _take(self, line: str) -> list:
        item = parse_line(line, self.size, self.element_ids)
        if item is None:
            if line.strip() and not line.strip().startswith(("```", "~~~")):
                self.prose.append(line.strip())
            return []
        return [item]

    def feed(self, text: str) -> list:
        self._buf += text
        out: list = []
        while True:
            cut = self._buf.find("\n")
            if cut < 0:
                break
            line, self._buf = self._buf[:cut], self._buf[cut + 1 :]
            out += self._take(line)
        return out

    def flush(self) -> list:
        line, self._buf = self._buf, ""
        return self._take(line) if line.strip() else []
