"""The test page as a native window (Tk), for when no browser shows the web one.

Started as its own process by `planador selftest`:

    python -m planador.fixture.tkwindow http://127.0.0.1:PORT/

It has the same pink "Nome" field and green OK button as the web page and
reports to the same local server, so the self-test checks it the same way.
Standard library only.

NOT TESTED where Planador was developed (no Tk there); the self-test treats
any failure here as "this way did not work" and says so.
"""

from __future__ import annotations

import json
import queue
import sys
import threading
import time
import urllib.request

from . import FIELD_RGB, OK_RGB

TITLE = "Planador - teste"


def _hex(rgb: tuple[int, int, int]) -> str:
    return "#%02x%02x%02x" % rgb


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if not args:
        print("uso: python -m planador.fixture.tkwindow http://127.0.0.1:PORTA/")
        return 2
    base = args[0].rstrip("/")
    try:
        import tkinter as tk
    except ImportError:
        return 3

    # straight to the local server, never through a proxy set in Windows
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    state = {
        "name": "",
        "notes": "",
        "pw_len": 0,
        "ok": 0,
        "del": 0,
        "save": 0,
        "pad": {"clicks": 0, "dbl": 0, "ctx": 0, "down": None, "up": None},
        "scroll": 0,
        "keys": [],
        "focus": "",
        "ready": True,
        "via": "tk",
    }
    outbox: queue.Queue = queue.Queue()
    reset_seen = {"server": None, "wanted": None}

    def sender() -> None:  # one thread, so states arrive in order
        while True:
            body = outbox.get()
            try:
                req = urllib.request.Request(base + "/event", data=body, method="POST")
                opener.open(req, timeout=3).read()
            except OSError:
                pass

    def poller() -> None:
        while True:
            try:
                with opener.open(base + "/poll", timeout=3) as r:
                    n = json.loads(r.read()).get("reset")
                if reset_seen["server"] is None:
                    reset_seen["server"] = n
                elif n != reset_seen["server"]:
                    reset_seen["server"] = n
                    reset_seen["wanted"] = n  # picked up by the window's own thread
            except (OSError, ValueError):
                pass
            time.sleep(0.3)

    def push() -> None:
        outbox.put(json.dumps(state).encode("utf-8"))

    root = tk.Tk()
    root.title(TITLE)
    root.geometry("900x460+60+60")
    root.configure(bg="white")
    root.attributes("-topmost", True)

    tk.Label(root, text="Planador - janela de teste", bg="white", font=("Segoe UI", 16)).pack(
        anchor="w", padx=24, pady=(20, 10)
    )

    row = tk.Frame(root, bg="white")
    row.pack(anchor="w", padx=24, pady=10)
    tk.Label(row, text="Nome", bg="white", font=("Segoe UI", 14), width=8, anchor="w").pack(side="left")
    name = tk.StringVar()
    entry = tk.Entry(
        row,
        textvariable=name,
        font=("Segoe UI", 18, "bold"),
        width=28,
        bg=_hex(FIELD_RGB),
        fg="white",
        insertbackground="white",
        relief="flat",
        highlightthickness=0,
    )
    entry.pack(side="left", ipady=10)

    def on_name(*_args) -> None:
        state["name"] = name.get()
        push()

    name.trace_add("write", on_name)

    def on_focus(_event) -> None:
        state["focus"] = "name"
        push()

    entry.bind("<FocusIn>", on_focus)

    buttons = tk.Frame(root, bg="white")
    buttons.pack(anchor="w", padx=24, pady=20)

    def bump(key: str):
        def run() -> None:
            state[key] += 1
            push()

        return run

    tk.Button(
        buttons,
        text="OK",
        font=("Segoe UI", 16, "bold"),
        bg=_hex(OK_RGB),
        activebackground=_hex(OK_RGB),
        fg="#003333",
        width=14,
        height=2,
        relief="flat",
        command=bump("ok"),
    ).pack(side="left", padx=(0, 24))
    tk.Button(buttons, text="Excluir tudo", font=("Segoe UI", 14), width=14, height=2, command=bump("del")).pack(
        side="left", padx=(0, 24)
    )
    tk.Button(buttons, text="Salvar", font=("Segoe UI", 14), width=14, height=2, command=bump("save")).pack(side="left")

    def tick() -> None:
        wanted = reset_seen["wanted"]
        if wanted is not None:
            reset_seen["wanted"] = None
            name.set("")
            state.update(name="", ok=0, save=0, keys=[], focus="")
            state["del"] = 0
            state["reset"] = wanted
            root.focus_set()
            push()
        root.after(150, tick)

    threading.Thread(target=sender, daemon=True).start()
    threading.Thread(target=poller, daemon=True).start()
    push()
    root.after(150, tick)
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
