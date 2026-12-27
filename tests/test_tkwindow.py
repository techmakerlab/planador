"""The native test window's logic, with a stand-in for tkinter (there is no Tk
where these tests run). This checks what the window reports to the local
server and how it takes a reset; the real Tk calls are only checked on a
machine that has Tk."""

import sys
import threading
import time
import types

from planador.fixture import FIELD_RGB, OK_RGB, FixtureServer
from planador.fixture import tkwindow


def fake_tkinter(actions):
    """A tiny tkinter: widgets remember their options, `mainloop` runs timers and the queued user actions."""
    made = {"buttons": {}, "entries": [], "vars": []}

    class Widget:
        def __init__(self, parent=None, **options):
            self.options = options
            self.bound = {}

        def pack(self, **_kw):
            return None

        def bind(self, event, fn):
            self.bound[event] = fn

    class Tk(Widget):
        def __init__(self):
            super().__init__()
            self.timers = []
            self.alive = True

        def title(self, text):
            made["title"] = text

        def geometry(self, text):
            made["geometry"] = text

        def configure(self, **_kw):
            return None

        def attributes(self, *args):
            made["attributes"] = args

        def focus_set(self):
            made["focus_set"] = True

        def after(self, ms, fn):
            self.timers.append((time.monotonic() + ms / 1000, fn))

        def mainloop(self):
            end = time.monotonic() + 6
            while time.monotonic() < end and self.alive:
                now = time.monotonic()
                due = [t for t in self.timers if t[0] <= now]
                self.timers = [t for t in self.timers if t[0] > now]
                for _, fn in due:
                    fn()
                while actions:
                    kind, value = actions.pop(0)
                    if kind == "type":
                        made["vars"][0].set(value)
                    elif kind == "focus":
                        made["entries"][0].bound["<FocusIn>"](None)
                    elif kind == "click":
                        made["buttons"][value].options["command"]()
                    elif kind == "close":
                        self.alive = False
                time.sleep(0.02)

    class StringVar:
        def __init__(self):
            self.value = ""
            self.traces = []
            made["vars"].append(self)

        def get(self):
            return self.value

        def set(self, value):
            self.value = value
            for fn in self.traces:
                fn("name", "", "write")

        def trace_add(self, mode, fn):
            assert mode == "write"
            self.traces.append(fn)

    class Entry(Widget):
        def __init__(self, parent=None, **options):
            super().__init__(parent, **options)
            made["entries"].append(self)

    class Button(Widget):
        def __init__(self, parent=None, **options):
            super().__init__(parent, **options)
            made["buttons"][options["text"]] = self

    module = types.ModuleType("tkinter")
    module.Tk, module.Label, module.Frame, module.Entry, module.Button, module.StringVar = Tk, Widget, Widget, Entry, Button, StringVar
    return module, made


def test_window_reports_like_the_web_page_and_takes_a_reset(monkeypatch):
    actions = []
    module, made = fake_tkinter(actions)
    monkeypatch.setitem(sys.modules, "tkinter", module)
    server = FixtureServer().start()
    result = {}
    thread = threading.Thread(target=lambda: result.update(code=tkwindow.main([server.url])), daemon=True)
    thread.start()
    try:
        state = server.wait(lambda s: s.get("ready"), 3)
        assert state.get("ready") and state.get("via") == "tk"
        assert made["title"] == "Planador - teste"
        # the colours the probe planner looks for
        assert made["entries"][0].options["bg"] == "#%02x%02x%02x" % FIELD_RGB
        assert made["buttons"]["OK"].options["bg"] == "#%02x%02x%02x" % OK_RGB

        actions += [("focus", None), ("type", "Olá, Planador! Ação nº 42"), ("click", "OK")]
        state = server.wait(lambda s: s.get("ok") == 1, 3)
        assert state["name"] == "Olá, Planador! Ação nº 42" and state["ok"] == 1 and state["del"] == 0
        assert state["focus"] == "name"

        time.sleep(0.7)  # the window has to have seen the server's reset counter once
        assert server.reset(timeout=4)
        state = server.get()
        assert state["name"] == "" and state["ok"] == 0

        actions += [("click", "Excluir tudo"), ("click", "Salvar")]
        state = server.wait(lambda s: s.get("save") == 1, 3)
        assert state["del"] == 1 and state["save"] == 1
    finally:
        actions.append(("close", None))
        thread.join(timeout=8)
        server.stop()
    assert result.get("code") == 0


def test_no_tk_is_an_exit_code_not_a_crash(monkeypatch):
    monkeypatch.setitem(sys.modules, "tkinter", None)  # makes `import tkinter` fail
    assert tkwindow.main(["http://127.0.0.1:9/"]) == 3
    assert tkwindow.main([]) == 2
