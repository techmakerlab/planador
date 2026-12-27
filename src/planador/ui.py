"""What the user sees and answers: console output, confirmations, the task box."""

from __future__ import annotations

import gc
import sys
import threading
from typing import Callable

from .backends.base import Backend

PREFIX = {
    "turn": "\n-- {} --",
    "plan": "   planejado: {}",
    "run": "   > {}",
    "say": "Planador: {}",
    "denied": "   x negado pelo safety gate: {}",
    "refused": "   x linha inválida: {}",
    "declined": "   x você disse não: {}",
    "unasked": "   ! sem perguntar (--confirm never): {}",
    "error": "   x falhou: {}",
    "note": "   nota: {}",
    "glow": "   ! o brilho do cursor foi desligado: {}. A tarefa não é afetada.",
    "time": "   ({})",
    "end": "\n== {} ==",
}


def setup_console() -> None:
    """Never let a character the console cannot show crash the run."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass


def console_sink(kind: str, text: str) -> None:
    print(PREFIX.get(kind, "{}").format(text), flush=True)


def make_backend(
    elements: bool = False,
    type_mode: str | None = None,
    type_pause_ms: float | None = None,
    type_word_pause_ms: float | None = None,
    monitor: int = 1,
) -> tuple[Backend, str]:
    """The backend for this machine and the platform name the planner is told.
    `type_mode` and `type_pause_ms` change how text is typed, where the backend has the choice."""
    if sys.platform == "win32":
        from .backends.windows import windows_backend

        backend, platform = windows_backend(elements=elements, monitor=monitor), "windows"
    elif sys.platform.startswith("linux"):
        from .backends.x11 import x11_backend

        backend, platform = x11_backend(), "linux"
    else:
        raise RuntimeError("O Planador roda em Windows (e em Linux com X11, para testes).")
    if type_mode and hasattr(backend.input, "type_mode"):
        backend.input.type_mode = type_mode
    if type_pause_ms is not None and hasattr(backend.input, "char_pause_s"):
        backend.input.char_pause_s = max(0.0, type_pause_ms) / 1000
    if type_word_pause_ms is not None and hasattr(backend.input, "word_pause_s"):
        backend.input.word_pause_s = max(0.0, type_word_pause_ms) / 1000
    return backend, platform


def front_app_fn() -> Callable[[], str | None] | None:
    if sys.platform == "win32":
        from .backends.windows import front_app

        return front_app
    return None


def confirm_fn() -> Callable[[str, str], bool]:
    """Asks yes or no. On Windows a topmost box (the console is usually not the
    window in front); elsewhere the console. No answer counts as no."""
    if sys.platform == "win32":
        from .backends.windows import message_box_yes_no

        def ask_box(what: str, why: str) -> bool:
            print(f"   ? confirmação: {what}  ({why})", flush=True)
            return message_box_yes_no(f"O Planador quer fazer isto:\n\n{what}\n\nMotivo da pergunta: {why}\n\nPermitir?")

        return ask_box

    def ask_console(what: str, why: str) -> bool:
        if not sys.stdin or not sys.stdin.isatty():
            print(f"   ? confirmação: {what}  ({why}) -> sem terminal para responder: não", flush=True)
            return False
        try:
            answer = input(f"   ? {what}\n     motivo: {why}\n     permitir? [s/N] ")
        except (EOFError, KeyboardInterrupt):
            return False
        return answer.strip().lower() in ("s", "sim", "y", "yes")

    return ask_console


def ask_task() -> str | None:
    """A small box asking what to do (hotkey mode). Falls back to the console."""
    try:
        import tkinter as tk
        from tkinter import simpledialog

        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        try:
            text = simpledialog.askstring("Planador", "O que você quer que eu faça?", parent=root)
        finally:
            root.destroy()
            # the box may run on the hotkey's thread: let Tk's objects die on that same thread
            del root
            gc.collect()
        return text.strip() if text and text.strip() else None
    except Exception as exc:  # noqa: BLE001  (no tkinter, no display...)
        if threading.current_thread() is not threading.main_thread():
            # during a task another thread is reading the terminal: input() here would fight it
            print(f"Não consegui abrir a caixinha ({type(exc).__name__}); escreva a mensagem aqui no terminal.", flush=True)
            return None
        try:
            text = input("O que você quer que eu faça? ")
        except (EOFError, KeyboardInterrupt):
            return None
        return text.strip() or None
