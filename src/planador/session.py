"""The interactive session: type `planador`, get a prompt, give tasks.

Tasks come from three places and run one at a time, in the order they arrive:
a line typed at the prompt, the global hotkey (which opens a small box), and
push-to-talk. Lines that start with `/` are commands of the session itself.

While a task runs, what comes from those same places is part of the
conversation with it (see `post`): the thread that received it handles it at
once, because the main thread is busy running the task.
"""

from __future__ import annotations

import queue
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, replace
from typing import Callable, Iterator

from . import __version__
from .backends.base import Backend
from .conversation import Conversation, OwnWindow, is_stop
from .killswitch import KillSwitch, called_off
from .loop import Agent, Settings
from .prompt import CONFIRM_LEVELS, remember_line

HELP = """Como dar uma tarefa:
  digite aqui e Enter          {typed_note}
{voice_line}{hotkey_line}
Enquanto trabalho (modo live) você pode continuar falando, digitando ou usando o atalho:
  eu leio na hora e ajusto o que estou fazendo. Só "para" (ou /parar) interrompe a tarefa,
  e fecha com Não uma confirmação aberta.

Comandos:
  /live   /dry                 agir de verdade, ou só mostrar o que faria
  /confirm risky|always|never  quando perguntar antes de agir
  /model sonnet|opus|haiku|padrao
  /voz on|off                  liga ou desliga o push-to-talk
  /delay 3                     segundos de espera antes de uma tarefa digitada aqui
  /parar                       para a tarefa em andamento
  /continuar [N]               retoma a última tarefa de onde parou (N = quantos turnos a mais)
  /novo                        apaga a memória das tarefas anteriores desta sessão
  /memoria [on|off]            mostra, liga ou desliga essa memória (padrão: ligada)
  /mouse on|off                o seu mouse para a tarefa, ou não (padrão: não)
  /teclado on|off              o seu teclado para a tarefa, ou não (padrão: não)
  /status   /help   /sair

{stop_line}"""

EXIT_WORDS = {"/sair", "/exit", "/quit", "/q"}
# how a task can end and still be worth going on with
CONTINUABLE = ("max_turns", "stuck", "stopped", "takeover", "failed", "declined")
# how many earlier tasks of the session the planner is told about
MEMORY_TASKS = 8
STOP_COMMANDS = ("/parar", "/pare", "/stop")
# answered at once even while a task runs; other commands wait for it to end
ANYTIME_COMMANDS = ("/status", "/help", "/ajuda", "/?")
NOTHING_TO_STOP = "Não há nada em andamento para parar."


@dataclass
class _Job:
    """The task in progress, from its countdown until it has ended."""

    kill: KillSwitch
    conversation: Conversation | None  # None in dry-run: messages wait for their turn as tasks
    discard: bool = False  # the user called it off: what was still unread goes with it


class Session:
    def __init__(
        self,
        backend: Backend,
        platform: str,
        planner,
        settings: Settings,
        *,
        out: Callable[[str], None] = print,
        sink: Callable[[str, str], None] | None = None,
        confirm: Callable[[str, str], bool] = lambda what, why: False,
        front_app: Callable[[], str | None] | None = None,
        delay_s: float = 3.0,
        voice=None,
        voice_key: str | None = None,
        voice_note: str | None = None,
        hotkey: str | None = None,
        ask_task: Callable[[], str | None] | None = None,
        get_front: Callable[[], object] | None = None,
        set_front: Callable[[object], object] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        voice_cancel_s: float = 1.5,
        show_prompt: Callable[[str], None] | None = None,
        terminal: object = None,  # the window of the terminal, taken as the program started
        interactive: bool = True,  # stdin is a person at a terminal
    ):
        self.backend = backend
        self.platform = platform
        self.planner = planner
        self.settings = settings
        self.out = out
        self.sink = sink or (lambda kind, text: out(f"   [{kind}] {text}"))
        self.confirm = confirm
        self.front_app = front_app
        self.delay_s = delay_s
        self.voice = voice
        self.voice_key = voice_key
        self.voice_note = voice_note  # why there is no voice, when there is none
        self.hotkey = hotkey
        self.ask_task = ask_task
        self.get_front = get_front
        self.set_front = set_front
        self.sleep = sleep
        self.voice_cancel_s = voice_cancel_s
        self.show_prompt = show_prompt  # writes the prompt without a line break; None: no prompt
        self.q: queue.Queue = queue.Queue()
        self.tasks_run = 0
        self.last = None  # the Result of the last task, for /continuar
        # What the planner is told about the tasks before the current one. Kept
        # in memory only: it is gone when the session ends.
        self.memory: list[str] = []
        self.memory_on = True
        self._remembered_last = False  # the last entry of `memory` is the task in `last`
        self.window = OwnWindow(get_front, set_front) if get_front else None
        if self.window is not None:
            self.window.terminal = terminal
        self.interactive = interactive
        self._lock = threading.RLock()  # for _job and _box_open: inputs come from other threads
        self._job: _Job | None = None
        self._box_open = False  # the hotkey's task box is on screen
        self._quit = False  # /sair arrived while a task was running

    # ------------------------------------------------------------------ inputs
    def post(self, kind: str, text: str = "") -> None:
        """Thread-safe: something for the session to handle (line, voice, box,
        hotkey, info, eof). With no task in progress it is queued; during one,
        what the user says and what there is to show are handled right here."""
        running = self._job
        if running is not None and kind in ("line", "voice", "box") and is_stop(text):
            # before the lock and before any printing: a stuck console must not delay it
            running.kill.trigger("você pediu para parar")
        with self._lock:
            job = self._job
            if job is None or kind not in ("line", "voice", "box", "info"):
                self.q.put((kind, text))
            elif kind == "info":
                self.out(text)
            else:
                self._during(job, kind, text)

    def _during(self, job: _Job, kind: str, text: str) -> None:
        line = text.strip()
        if not line:
            return
        if kind != "voice" and line.startswith("/"):
            self._command_during(job, line)
        elif is_stop(line):
            self._stop(job, "você pediu para parar")
        elif job.conversation is None:
            self.q.put((kind, text))
        else:
            self.out(f'Você disse: "{line}"' if kind == "voice" else f"Você: {line}")
            if kind == "line" and self.window is not None:
                self.window.go_back()  # typing put the terminal in front of the work
            job.conversation.add(line)

    def _stop(self, job: _Job, reason: str) -> None:
        """At once, from whichever thread asked: the model has no say in it."""
        job.kill.trigger(reason)
        self.out("   parando.")

    def _command_during(self, job: _Job, line: str) -> None:
        name = line.split()[0].lower()
        if name in STOP_COMMANDS:
            self._stop(job, "você pediu para parar")
        elif name in EXIT_WORDS:
            self._quit = True
            self._stop(job, "você pediu para sair")
            self.q.put(("quit", ""))
        elif name in ANYTIME_COMMANDS:
            self.command(line)
        else:
            self.q.put(("line", line))
            self.out(f"   {name} fica para quando esta tarefa terminar.")

    def talking(self) -> bool:
        """The user is speaking or writing to the agent right now."""
        return self._box_open or bool(getattr(self.voice, "talking", False))

    def hotkey_pressed(self) -> None:
        """Called on the hotkey's thread. With no task in progress the main
        thread opens the box; during one it opens here, at once."""
        with self._lock:
            if self._box_open:
                return
            if self._job is None:
                self.q.put(("hotkey", ""))
                return
            self._box_open = True
        try:
            task = self._ask_in_box()
            if task:
                if self.window is not None:
                    self.window.go_back()  # the box was opened from the terminal
                self.post("box", task)
        finally:
            self._box_open = False  # only now: the message is in before the agent goes on

    def _ask_in_box(self) -> str | None:
        """The task box; the focus goes back to where it was."""
        front = self.get_front() if self.get_front else None
        task = self.ask_task() if self.ask_task else None
        if self.set_front and front:
            self.set_front(front)
            self.sleep(0.4)
        return task

    def read_stdin(self) -> None:
        """Reads lines typed at the prompt; run it on its own thread."""
        while True:
            try:
                line = input()
            except Exception:  # noqa: BLE001  (end of input, or the console gone)
                if self.window is not None:
                    self.window.terminal = None  # nobody reads what is typed there any more
                self.post("eof")
                return
            # A line typed with nothing running: this window is the terminal. During
            # a task the focus may already be back on the work (two pasted lines).
            if self.window is not None and self.interactive and self._job is None:
                self.window.remember()
            self.post("line", line)

    def on_voice_status(self, kind: str, text: str) -> None:
        if kind == "heard":
            return
        mark = {"rec": "(o)", "work": "...", "ready": "voz:", "loading": "voz:", "error": "voz:", "cancel": "voz:", "empty": "voz:"}
        self.post("info", f"{mark.get(kind, 'voz:')} {text}")

    # ------------------------------------------------------------------ texts
    @property
    def live(self) -> bool:
        return self.settings.mode == "drive"

    def mode_line(self) -> str:
        if self.live:
            return "Modo: LIVE (age de verdade). /dry para só planejar."
        return "Modo: DRY-RUN (só mostra o que faria). /live para agir de verdade."

    def help_text(self) -> str:
        typed = f"(no modo live começo {self.delay_s:g} s depois: deixe a janela certa na frente)"
        if self.voice is not None:
            state = "" if self.voice.enabled else "  [desligado: /voz on]"
            voice_line = f"  segure {self.voice_key} e fale{' ' * max(1, 14 - len(self.voice_key or ''))}voz, em qualquer app{state}\n"
        else:
            voice_line = f"  voz                          indisponível: {self.voice_note or 'não instalada'}\n"
        hotkey_line = f"  {self.hotkey:<29}abre uma caixinha pedindo a tarefa, em qualquer app\n" if self.hotkey else ""
        return HELP.format(typed_note=typed, voice_line=voice_line, hotkey_line=hotkey_line, stop_line=self.stop_line())

    def stop_line(self) -> str:
        """How to stop a task, as the settings stand."""
        mouse, keys = self.settings.takeover_mouse, self.settings.takeover_keys
        if mouse and keys:
            return "Para parar uma tarefa: Esc duas vezes, usar o mouse ou o teclado, ou Ctrl+C aqui."
        if mouse:
            return "Para parar uma tarefa: Esc duas vezes, usar o mouse, ou Ctrl+C aqui."
        if keys:
            return "Para parar uma tarefa: Esc duas vezes, apertar qualquer tecla, ou Ctrl+C aqui."
        return (
            "Para parar uma tarefa: Esc duas vezes, ou Ctrl+C aqui. "
            "O seu mouse e o seu teclado não interrompem (/mouse on e /teclado on mudam isso)."
        )

    def banner(self) -> str:
        model = getattr(self.planner, "model", None) or "padrão do Claude Code"
        return (
            f"Planador {__version__}  |  modelo: {model}  |  confirmações: {self.settings.confirm}\n"
            f"{self.mode_line()}\n\n{self.help_text()}\n"
        )

    def status_text(self) -> str:
        model = getattr(self.planner, "model", None) or "padrão do Claude Code"
        voice = "sem voz" if self.voice is None else ("voz ligada" if self.voice.enabled else "voz desligada")
        return (
            f"{'LIVE' if self.live else 'DRY-RUN'} | modelo: {model} | confirmações: {self.settings.confirm} | "
            f"{voice} | espera: {self.delay_s:g} s | tarefas nesta sessão: {self.tasks_run} | "
            f"memória: {('%d tarefas' % len(self.memory)) if self.memory_on else 'desligada'}"
            + (" | API key em uso" if getattr(self.planner, "use_api_key", False) else "")
        )

    # ---------------------------------------------------------------- commands
    def command(self, line: str) -> bool:
        """Handle a `/command`. False when the session should end."""
        parts = line.split()
        name, args = parts[0].lower(), parts[1:]
        if name in EXIT_WORDS:
            return False
        if name in STOP_COMMANDS:
            self.out(NOTHING_TO_STOP)
        elif name in ("/help", "/ajuda", "/?"):
            self.out(self.mode_line() + "\n\n" + self.help_text())
        elif name == "/live":
            self.settings.mode = "drive"
            self.out(self.mode_line())
        elif name in ("/dry", "/dryrun", "/dry-run"):
            self.settings.mode = "dry-run"
            self.out(self.mode_line())
        elif name == "/confirm":
            if len(args) == 1 and args[0].lower() in CONFIRM_LEVELS:
                self.settings.confirm = args[0].lower()
                self.out(f"Confirmações: {self.settings.confirm}")
                if self.settings.confirm == "never":
                    self.out("Sem perguntas: fechar, enviar e apagar passam direto. As regras de bloqueio continuam.")
            else:
                self.out(f"Use: /confirm {'|'.join(CONFIRM_LEVELS)}  (agora: {self.settings.confirm})")
        elif name in ("/model", "/modelo"):
            if len(args) == 1:
                value = args[0]
                self.planner.model = None if value.lower() in ("padrao", "padrão", "default") else value
                self.out(f"Modelo: {self.planner.model or 'padrão do Claude Code'}")
            else:
                self.out("Use: /model sonnet|opus|haiku|padrao")
        elif name in ("/voz", "/voice"):
            if self.voice is None:
                self.out(f"Voz indisponível: {self.voice_note or 'não instalada'}")
            elif len(args) == 1 and args[0].lower() in ("on", "off"):
                self.voice.set_enabled(args[0].lower() == "on")
                self.out("Voz ligada: segure " + (self.voice_key or "a tecla") + " e fale." if self.voice.enabled else "Voz desligada.")
            else:
                self.out(f"Voz {'ligada' if self.voice.enabled else 'desligada'} (tecla: {self.voice_key}). Use: /voz on|off")
        elif name in ("/mouse", "/teclado"):
            field = "takeover_mouse" if name == "/mouse" else "takeover_keys"
            what = "Usar o mouse (mexer, clicar, rodinha)" if name == "/mouse" else "Apertar qualquer tecla"
            if args and args[0].lower() in ("on", "off"):
                setattr(self.settings, field, args[0].lower() == "on")
            state = "para a tarefa" if getattr(self.settings, field) else "não para a tarefa"
            self.out(f"{what} {state}. Esc duas vezes para sempre. Use: {name} on|off")
        elif name == "/delay":
            try:
                self.delay_s = max(0.0, float(args[0].replace(",", ".")))
                self.out(f"Espera antes de uma tarefa digitada aqui: {self.delay_s:g} s")
            except (IndexError, ValueError):
                self.out("Use: /delay 3")
        elif name in ("/continuar", "/continue", "/mais"):
            self.continue_task(args)
        elif name in ("/novo", "/nova", "/new", "/esquecer"):
            self.memory.clear()
            self.last = None
            self.out("Memória apagada: a próxima tarefa começa do zero.")
        elif name in ("/memoria", "/memória", "/memory"):
            if args and args[0].lower() in ("on", "off"):
                self.memory_on = args[0].lower() == "on"
                if not self.memory_on:
                    self.memory.clear()
                self.out("Memória entre tarefas ligada." if self.memory_on else "Memória entre tarefas desligada e apagada.")
            elif not self.memory_on:
                self.out("Memória entre tarefas desligada. Use: /memoria on")
            elif not self.memory:
                self.out("Memória ligada, ainda vazia. /novo apaga, /memoria off desliga.")
            else:
                self.out(f"O que o modelo recebe sobre as últimas {len(self.memory)} tarefas (em inglês, como vai para ele):")
                for line in self.memory:
                    self.out("  - " + line)
                self.out("/novo apaga, /memoria off desliga.")
        elif name == "/status":
            self.out(self.status_text())
        else:
            self.out(f"Comando desconhecido: {name}. /help mostra a lista.")
        return True

    # ------------------------------------------------------------------- tasks
    @contextmanager
    def _task_in_progress(self) -> Iterator[_Job]:
        """From here on, what the user says is about this task. Re-entrant."""
        if self._job is not None:
            yield self._job
            return
        job = _Job(KillSwitch(), Conversation(self.talking) if self.live else None)
        with self._lock:
            self._job = job
        try:
            yield job
        except BaseException:
            job.discard = True
            raise
        finally:
            self._release(job)

    def _release(self, job: _Job) -> None:
        """The task is over. A message that came too late for it is not lost."""
        with self._lock:  # what is posted from now on is queued as usual
            self._job = None
            left = job.conversation.take() if job.conversation is not None else []
            if not left:
                return
            text = "; ".join(left)
            if job.discard or job.kill.stopped:
                self.out(f'A tarefa foi parada; descartei o que ela ainda não tinha lido: "{text}"')
            else:
                self.q.put(("followup", text))

    def run_task(self, task: str, resume=None, settings: Settings | None = None) -> None:
        with self._task_in_progress() as job:
            self._run_agent(job, task, resume, settings)

    def _run_agent(self, job: _Job, task: str, resume, settings: Settings | None) -> None:
        agent = Agent(
            self.backend,
            self.planner,
            self.platform,
            settings=settings or self.settings,
            confirm=self.confirm,
            sink=self.sink,
            front_app=self.front_app,
            kill=job.kill,
            conversation=job.conversation,
            own_window=self.window,
        )
        if resume is None:
            self.tasks_run += 1
        elif self.memory and self._remembered_last:
            self.memory.pop()  # the task being continued: its new ending replaces the old one
        self.last = None
        self._remembered_last = False
        earlier = self.memory[-MEMORY_TASKS:] if self.memory_on else None
        try:
            self.last = agent.run(task, resume=resume, earlier=earlier)
        except KeyboardInterrupt:
            job.discard = True
            self.out("\nTarefa interrompida (Ctrl+C). A sessão continua; /sair para fechar.")
            return
        job.discard = self.last.status in ("stopped", "takeover")
        if self.memory_on:
            r = self.last
            self.memory.append(remember_line(r.task, r.status, r.summary, r.said, r.notes, r.messages))
            del self.memory[:-MEMORY_TASKS]
            self._remembered_last = True
        if self.last.status in CONTINUABLE and self.live:
            self.out("   /continuar retoma esta tarefa de onde parou.")

    def continue_task(self, args: list[str]) -> None:
        """`/continuar [N]`: go on with the last task, keeping its history and notes."""
        last = self.last
        if last is None or last.status in ("done", "planned"):
            self.out("Nada para continuar: a última tarefa terminou, ou ainda não houve nenhuma nesta sessão.")
            return
        settings = None
        if args:
            try:
                extra = int(args[0])
            except ValueError:
                extra = 0
            if extra < 1:
                self.out("Use: /continuar  ou  /continuar 20  (quantos turnos a mais)")
                return
            settings = replace(self.settings, max_turns=extra)
        turns = (settings or self.settings).max_turns
        self.out(f"Continuando do turno {last.turns}, por até {turns} turnos: {last.task}")
        with self._task_in_progress() as job:
            if self._countdown(job):
                self.run_task(last.task, resume=last, settings=settings)

    def _countdown(self, job: _Job) -> bool:
        """The wait before a typed task, in live mode. False: it was called off meanwhile."""
        if self.live and self.delay_s > 0:
            self.out(f"Começo em {self.delay_s:g} s: deixe na frente a janela em que devo trabalhar (Esc cancela).")
            if self._escaped(self.delay_s, job.kill):
                job.discard = True
                self.out("   cancelado.")
                return False
        if job.kill.stopped:
            self.out("   cancelado.")
        return not job.kill.stopped

    def _escaped(self, seconds: float, kill: KillSwitch) -> bool:
        """Wait `seconds`; True if the user pressed Esc or asked to stop meanwhile."""
        return called_off(self.backend.monitor, seconds, self.sleep, lambda: kill.stopped)

    def handle(self, kind: str, text: str) -> bool:
        """One item of the queue. False when the session should end."""
        if kind in ("eof", "quit") or self._quit:
            return False
        if kind == "info":
            self.out(text)
        elif kind == "hotkey":
            self._box_open = True
            try:
                task = self._ask_in_box()
            finally:
                self._box_open = False
            if task:
                self._from_box(task)
        elif kind == "line" and text.strip().startswith("/"):
            return self.command(text.strip())
        elif text.strip():
            if is_stop(text):
                self.out(NOTHING_TO_STOP)
            elif kind == "line":
                self._typed(text.strip())
            elif kind == "voice":
                self._spoken(text)
            elif kind == "box":
                self._from_box(text)
            elif kind == "followup":
                self.out(f'Chegou quando a tarefa já terminava; vira uma tarefa nova: "{text}"')
                self._typed(text)
        return True

    def _typed(self, task: str) -> None:
        with self._task_in_progress() as job:
            if self._countdown(job):
                self.run_task(task)

    def _from_box(self, task: str) -> None:
        self.out(f"Tarefa: {task}")
        self.run_task(task)

    def _spoken(self, task: str) -> None:
        self.out(f'Você disse: "{task}"')
        with self._task_in_progress() as job:
            if self.live and self.voice_cancel_s > 0:
                self.out(f"   começo em {self.voice_cancel_s:g} s (Esc cancela)")
                if self._escaped(self.voice_cancel_s, job.kill):
                    job.discard = True
                    self.out("   cancelado.")
                    return
            self.run_task(task)

    def loop(self, prompt: str = "planador> ") -> int:
        """Run until /sair, the end of the input, or Ctrl+C at the prompt."""
        self.out(self.banner())
        show_prompt = True
        while True:
            if show_prompt and self.q.empty():
                if self.show_prompt is not None:
                    self.show_prompt(prompt)
                show_prompt = False
            try:
                kind, text = self.q.get(timeout=0.2)
            except queue.Empty:
                continue
            except KeyboardInterrupt:
                self.out("\nSaindo.")
                return 0
            try:
                if not self.handle(kind, text):
                    return 0
            except KeyboardInterrupt:
                self.out("\nSaindo.")
                return 0
            show_prompt = True


def start_threads(session: Session, hotkey_waiter: Callable[[], bool] | None = None) -> None:
    """The stdin reader and, where there is one, the global-hotkey watcher."""
    threading.Thread(target=session.read_stdin, name="planador-stdin", daemon=True).start()
    if hotkey_waiter is not None:

        def watch() -> None:
            while True:
                try:
                    if hotkey_waiter():
                        session.hotkey_pressed()
                except Exception as exc:  # noqa: BLE001
                    session.post("info", f"Atalho {session.hotkey} indisponível: {exc}. Troque com --key.")
                    session.hotkey = None
                    return

        threading.Thread(target=watch, name="planador-hotkey", daemon=True).start()
