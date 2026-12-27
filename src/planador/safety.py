"""Safety gate: allow / confirm / deny every command before it runs.

Order of checks (the design follows Freefall's gate, see NOTICE; this one has
rules only, no second model scoring risk):

1. Deny: typing dangerous shell text (vendor/freefall_deny.py), also when it
   is typed in pieces and then sent with Enter; typing into a password field.
2. Always confirm: key combos that close, quit, delete for good, send, open
   Run or lock the PC; text with a line break (it presses Enter mid-text,
   which can send a message) outside a known editor; Enter after a typed
   sentence when the field is not known to be a search or address box.
3. Name floor: a click, Enter or Space that lands on an element whose own
   name is a risky word ("Send", "Delete", "Pay", "Enviar", "Excluir"), or on
   a button of a dialog whose text is risky, unless the button backs out.
   This needs the element table; without it the gate cannot know what a
   pixel click lands on, and only rules 1-2 and rule 4 apply.
4. The planner's own `confirm "..."` line always asks.

Everything else is allowed.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from .commands import Command
from .elements import SINGLE_LINE_ROLES, Element
from .vendor.freefall_deny import LINE_BREAKS, denied, spelled_in_escapes

TYPED_LINE_CAP = 4000

# Action words, in English and Portuguese. More words only ever ask for more
# confirmations. Past participles stay out ("Deleted Items", "Enviados").
RISKY = re.compile(
    r"\b("
    r"send(?:s|ing)?|submit(?:s|ting)?|repl(?:y|ies|ying)(?:\s+all)?|forward(?:s|ing)?|publish(?:es|ing)?|"
    r"post(?:s|ing)?|tweet(?:s|ing)?|delet(?:e|es|ing|ion)|remov(?:e|es|ing|al)|eras(?:e|es|ing)|"
    r"trash|discard(?:s|ing)?|permanently|uninstall(?:s|ing)?|format|reset|buy(?:s|ing)?|"
    r"purchas(?:e|es|ing)|pay(?:s|ing)?|payments?|checkout|order\s+now|plac(?:e|ing)\s+(?:an?\s+|the\s+|your\s+)?order|"
    r"transfer(?:s|ring)?|unsubscribe|sign[\s-]*in|log[\s-]*in|login|sign[\s-]*out|log[\s-]*out|"
    r"empty\s+(?:the\s+)?(?:trash|recycle\s+bin)|"
    r"envi(?:ar|a|e|ando|o)|mandar|respond(?:er|a)|encaminh(?:ar|a|e)|public(?:ar|a|ue)|post(?:ar|a|e)|"
    r"exclu(?:ir|i|a|indo|são)|apag(?:ar|a|ue|ando)|delet(?:ar|a|e)|remov(?:er|a|endo)|descart(?:ar|a|e)|"
    r"desinstal(?:ar|a|e)|formatar|redefinir|restaurar|compr(?:ar|a|e)|pag(?:ar|a|ue|amento|amentos)|"
    r"finalizar\s+(?:compra|pedido)|fazer\s+pedido|transfer(?:ir|e|ência)|cancelar\s+(?:assinatura|inscrição|conta|pedido)|"
    r"entrar|sair|esvaziar\s+(?:a\s+)?lixeira|definitivamente|permanentemente"
    r")\b",
    re.I,
)
# Button names that back out of a dialog.
BACKS_OUT = re.compile(
    r"^(cancel|no|not now|don['\u2019]?t\b.*|keep\b.*|close|back|dismiss|never mind|"
    r"cancelar|não|nao|agora não|fechar|voltar|manter\b.*)$",
    re.I,
)
SEARCH_OR_ADDRESS = re.compile(
    r"\b(search|address|url|find|pesquis\w*|busca\w*|endereço|localizar|procurar)\b",
    re.I,
)
URLISH = re.compile(r"^\s*(?:[a-z][a-z0-9+.-]*://\S+|(?:[\w-]+\.)+[a-z]{2,}(?:/\S*)?|[a-z]:[\\/].*|\\\\.*|[~/]\S.*|\.{1,2}[\\/].*)\s*$", re.I)

CLOSE_COMBOS = [{"alt", "f4"}, {"ctrl", "f4"}, {"ctrl", "w"}, {"ctrl", "q"}]
DELETE_COMBOS = [{"shift", "delete"}]
SEND_COMBOS = [{"ctrl", "enter"}, {"alt", "s"}]
SYSTEM_COMBOS = [{"win", "r"}, {"win", "l"}]

# Apps where a line break in typed text is just a line break (lowercase
# executable names, without .exe).
EDITOR_APPS = frozenset(
    {
        "notepad",
        "notepad++",
        "wordpad",
        "winword",
        "code",
        "cursor",
        "sublime_text",
        "devenv",
        "pycharm64",
        "idea64",
        "rider64",
        "gedit",
        "kate",
        "gnome-text-editor",
        "libreoffice",
        "soffice",
    }
)


@dataclass(frozen=True)
class Verdict:
    kind: str  # "allow", "confirm", "deny"
    reason: str = ""

    @property
    def allowed(self) -> bool:
        return self.kind == "allow"


ALLOW = Verdict("allow")


def _plain(text: str) -> str:
    """Lowercase, without accents: `Excluír` reads as `excluir` too."""
    nfkd = unicodedata.normalize("NFKD", text)
    return "".join(c for c in nfkd if not unicodedata.combining(c)).lower()


def risky(text: str) -> bool:
    return bool(text) and bool(RISKY.search(text) or RISKY.search(_plain(text)))


def backs_out(name: str) -> bool:
    return bool(BACKS_OUT.match(name.strip()))


def has_line_break(text: str) -> bool:
    return any(ch in LINE_BREAKS for ch in text)


def looks_like_message(text: str) -> bool:
    """A typed line that reads as a sentence, not as a search term, name, URL or path."""
    t = text.strip()
    return len(t) >= 25 and " " in t and not URLISH.match(t)


class SafetyGate:
    def __init__(self, platform: str):
        self.platform = platform
        self.typed_line = ""
        self.typed_overflow = False

    # ------------------------------------------------------------ typed line
    def record(self, cmd: Command) -> None:
        """Call after a command ran, to keep the record of what was typed since the last Enter."""
        v = cmd.verb
        if v == "type":
            self._typed(cmd.args["text"])
        elif v == "el_type":
            self.typed_line, self.typed_overflow = "", False
            self._typed(cmd.args["text"])
        elif v == "press":
            key, mods = cmd.args["key"], cmd.args["mods"]
            if key == "enter" or key in ("esc", "tab"):
                self.typed_line, self.typed_overflow = "", False
            elif key == "backspace" and not mods:
                self.typed_line = self.typed_line[:-1]
            elif key == "space" and not mods:
                self._typed(" ")
            elif key and len(key) == 1 and set(mods) <= {"shift"}:
                self._typed(key)
        elif v in ("click", "double", "el_press", "el_focus", "drag"):
            self.typed_line, self.typed_overflow = "", False

    def _typed(self, text: str) -> None:
        for brk in LINE_BREAKS:
            if brk in text:
                text = text.rsplit(brk, 1)[1]
                self.typed_line = ""
        self.typed_line += text
        if len(self.typed_line) > TYPED_LINE_CAP:
            self.typed_line = self.typed_line[-TYPED_LINE_CAP:]
            self.typed_overflow = True

    # ----------------------------------------------------------------- rules
    def _text_rules(self, text: str) -> Verdict | None:
        if denied(text, self.platform) or (self.typed_line and denied(self.typed_line + text, self.platform)):
            return Verdict("deny", "texto de shell perigoso")
        if spelled_in_escapes(text):
            return Verdict("confirm", "digita texto escrito em códigos de escape")
        return None

    def _name_floor(self, el: Element | None, action: str) -> Verdict | None:
        if el is None:
            return None
        name = el.name.strip()
        if name and risky(name):
            return Verdict("confirm", f'{action} "{name}"')
        if el.dialog and risky(el.dialog) and not backs_out(name) and el.role in ("button", "link", "other"):
            return Verdict("confirm", f'{action} "{name}" no diálogo "{el.dialog[:80]}"')
        return None

    def check(
        self,
        cmd: Command,
        *,
        target: Element | None = None,
        focused: Element | None = None,
        front_app: str | None = None,
        held: tuple[str, ...] | list[str] = (),
    ) -> Verdict:
        """`target` is what a pointer command lands on, `focused` what has the
        keyboard focus (both from the element table, None when unknown),
        `front_app` the executable name of the app in front, `held` the
        modifier keys the agent is holding."""
        v = cmd.verb
        a = cmd.args

        if v == "confirm":
            return Verdict("confirm", a["text"])

        if v in ("type", "el_type"):
            text = a["text"]
            field = target if v == "el_type" else focused
            if field is not None and field.password:
                return Verdict("deny", "campo de senha: digite a senha você mesmo")
            verdict = self._text_rules(text)
            if verdict:
                return verdict
            if has_line_break(text):
                app = (front_app or "").lower().removesuffix(".exe")
                in_editor = app in EDITOR_APPS and (field is None or field.role == "document")
                if not in_editor:
                    return Verdict("confirm", "o texto tem quebra de linha: aperta Enter no meio, o que pode enviar")
            if v == "el_type":
                floor = self._name_floor(target, "digita em")
                if floor and target is not None and target.role not in SINGLE_LINE_ROLES | {"document"}:
                    return floor
            return ALLOW

        if v == "press":
            combo = set(a["mods"]) | set(held)
            if a["key"]:
                combo.add(a["key"])
            for group, reason in (
                (DELETE_COMBOS, "apaga sem passar pela Lixeira"),
                (CLOSE_COMBOS, "fecha a janela, aba ou app"),
                (SEND_COMBOS, "atalho de envio"),
                (SYSTEM_COMBOS if self.platform == "windows" else [], "abre o Executar ou bloqueia o PC"),
            ):
                if any(c <= combo for c in group):
                    return Verdict("confirm", f"{a['combo']}: {reason}")
            mods_only = set(a["mods"]) | set(held)
            if a["key"] in ("enter", "space") and not (mods_only - {"shift"}):
                floor = self._name_floor(focused, "aciona")
                if floor and focused is not None and focused.role not in SINGLE_LINE_ROLES | {"document"}:
                    return floor
            if a["key"] == "enter" and not mods_only:
                if self.typed_line and denied(self.typed_line, self.platform):
                    return Verdict("deny", "texto de shell perigoso")
                known_safe = (
                    focused is not None
                    and focused.role in SINGLE_LINE_ROLES
                    and (focused.role == "search" or bool(SEARCH_OR_ADDRESS.search(focused.name)))
                )
                if not known_safe and looks_like_message(self.typed_line):
                    return Verdict("confirm", "Enter depois de um texto digitado: pode enviar a mensagem")
            return ALLOW

        if v in ("click", "double", "el_press", "drag", "release_mouse"):
            floor = self._name_floor(target, "clica em")
            if floor:
                return floor
            return ALLOW

        return ALLOW
