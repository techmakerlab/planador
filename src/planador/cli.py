"""Command line: run, hotkey, doctor, selftest, demo."""

from __future__ import annotations

import argparse
import os
import re
import sys
import time

from . import __version__
from .keys import KeyError_, parse_combo
from .killswitch import called_off
from .loop import Agent, Result, Settings
from .planner import PlannerError
from .planner.claude_code import ENV_DROP, IMAGE_MODES, ClaudeCodePlanner
from .ui import ask_task, confirm_fn, console_sink, front_app_fn, make_backend, setup_console

NEVER_NOTICE = (
    "--confirm never: não vou perguntar antes de fechar, enviar ou apagar. Só as regras de bloqueio "
    "(comandos de shell perigosos e, com --elements, campo de senha) continuam valendo. Esc duas vezes para tudo."
)
SHARE_NOTICE = (
    "Aviso: a cada passo um screenshot da sua tela principal vai para o Claude, "
    "pela conta em que o seu Claude Code está logado. Esc duas vezes para tudo."
)
API_KEY_HELP = (
    "usa a API key da variável ANTHROPIC_API_KEY em vez do login do Claude Code; "
    "cada passo é cobrado na sua conta da API (desligado por padrão)"
)
SET_KEY_HOWTO = (
    "Para definir a chave só neste terminal, rode no PowerShell (ele pede a chave sem mostrá-la):\n"
    '  $chave = Read-Host "Cole a API key" -AsSecureString\n'
    '  $env:ANTHROPIC_API_KEY = [System.Net.NetworkCredential]::new("", $chave).Password\n'
    "Depois, na mesma janela, abra o Planador de novo com --api-key (sem a chave no comando)."
)
NO_KEY = "Você usou --api-key, mas a variável ANTHROPIC_API_KEY está vazia ou não existe neste terminal.\n" + SET_KEY_HOWTO
KEY_ON_COMMAND_LINE = (
    "Não escreva a API key no comando: ela vai na variável ANTHROPIC_API_KEY, e a opção --api-key não recebe valor. "
    "Parei sem enviar nada ao Claude.\n"
    "Se você escreveu uma chave de verdade, ela pode ter ficado no histórico do terminal; "
    "o mais seguro é apagá-la no Claude Console e criar outra.\n" + SET_KEY_HOWTO
)


def key_on_command_line(argv: list[str]) -> bool:
    """Whether a key, or a value for --api-key, was typed. Checked before argparse, whose
    own errors repeat the argument, and with or without the flag: a misspelt or missing
    one would print the key or make it a task."""
    return any(
        a.lower().startswith("--api-key=") or re.search(r"(?<![\w-])sk-ant-[\w-]{8,}", a, re.I) for a in argv
    )


def shortened_api_key(argv: list[str]) -> bool:
    """argparse takes `--a` for --api-key; an option that costs money must be written out."""
    return any(len(a) > 2 and a != "--api-key" and "--api-key".startswith(a.split("=")[0]) for a in argv)


def share_notice(args) -> str:
    """The privacy notice, naming the monitor that is captured, plus a line about
    the other monitors when there are any."""
    monitor = getattr(args, "monitor", 1)
    text = SHARE_NOTICE if monitor == 1 else SHARE_NOTICE.replace("da sua tela principal", f"do seu monitor {monitor}")
    if getattr(args, "api_key", False):
        text = text.replace(
            "pela conta em que o seu Claude Code está logado", "usando a sua API key, e cada passo é cobrado na sua conta da API"
        )
    if sys.platform == "win32":
        try:
            from .backends.windows import list_monitors, monitors_text

            more = monitors_text(list_monitors(), monitor)
        except Exception:  # noqa: BLE001 - information only
            more = None
        if more:
            text += "\n" + more
    return text


def add_common(p: argparse.ArgumentParser) -> None:
    p.add_argument("--live", action="store_true", help="age de verdade (sem isso é dry-run: planeja e mostra)")
    p.add_argument("--model", help="modelo do Claude Code (ex.: sonnet, haiku, opus)")
    p.add_argument(
        "--effort",
        help="nível de esforço do Claude Code em todos os turnos (low, medium, high, xhigh, max); sem isso é automático: "
        "low, e o padrão do seu Claude Code nos turnos em que a tarefa não avança, repete os mesmos comandos pela terceira vez, é hora de conferir ou a tarefa retomada tinha travado",
    )
    p.add_argument("--image-mode", choices=IMAGE_MODES, default="inline", help="como o screenshot chega ao Claude")
    p.add_argument("--claude-bin", help="caminho do executável do Claude Code")
    p.add_argument("--api-key", action="store_true", help=API_KEY_HELP)
    p.add_argument(
        "--max-turns",
        type=int,
        default=200,
        help="teto de segurança de turnos por tarefa (padrão: 200); antes disso ele para sozinho se não estiver avançando",
    )
    p.add_argument("--max-edge", type=int, default=1280, help="lado maior do screenshot enviado, em pixels")
    p.add_argument("--monitor", type=int, default=1, help="qual monitor eu enxergo e uso: 1 é o principal (padrão)")
    p.add_argument("--elements", action="store_true", help="usa UI Automation (experimental, precisa de comtypes)")
    p.add_argument("--takeover-mouse", action="store_true", help="para a tarefa quando você usa o mouse (mexer, clicar, rodinha); desligado por padrão")
    p.add_argument("--takeover-keys", action="store_true", help="para a tarefa quando você aperta qualquer tecla; desligado por padrão")
    p.add_argument("--takeover-move", action="store_true", help=argparse.SUPPRESS)  # 0.2.8 name of --takeover-mouse
    p.add_argument("--no-takeover", action="store_true", help=argparse.SUPPRESS)  # the default since 0.2.9
    p.add_argument("--no-glow", action="store_true", help="sem o brilho em volta do cursor enquanto uma tarefa roda no modo live")
    p.add_argument("--timeout", type=float, default=180.0, help="segundos de espera por resposta do Claude")
    p.add_argument("--debug-dir", help="salva nesta pasta o screenshot, o contexto, a resposta e os tempos de cada turno")
    p.add_argument(
        "--confirm",
        choices=["risky", "always", "never"],
        default="risky",
        help="quando perguntar antes de agir: risky (padrão) só no que não tem volta, envia algo ou custa dinheiro; "
        "always como nas primeiras versões; never não pergunta nada",
    )
    p.add_argument(
        "--type-mode",
        choices=["unicode", "vk", "paste"],
        help="como escrever texto no Windows: paste (padrão, cola pela área de transferência), unicode (caractere por caractere) ou vk (teclas de verdade)",
    )
    p.add_argument("--type-pause-ms", type=float, help="pausa entre caracteres digitados, em ms (padrão 30 no Windows)")
    p.add_argument("--type-word-pause-ms", type=float, help="pausa depois de espaço ou pontuação, em ms (padrão 120)")


def add_voice(p: argparse.ArgumentParser) -> None:
    p.add_argument("--voice-model", default="small", help="modelo do Whisper: tiny, base, small, medium, large-v3-turbo")
    p.add_argument("--voice-lang", default="pt", help="idioma falado (pt, en...); vazio = detectar")
    p.add_argument("--voice-device", default="cpu", choices=["cpu", "cuda", "auto"], help="onde rodar o Whisper")


def settings_from(args) -> Settings:
    return Settings(
        mode="drive" if args.live else "dry-run",
        max_edge=args.max_edge,
        max_turns=args.max_turns,
        takeover_mouse=(args.takeover_mouse or args.takeover_move) and not args.no_takeover,
        takeover_keys=args.takeover_keys and not args.no_takeover,
        elements=args.elements,
        debug_dir=args.debug_dir,
        confirm=args.confirm,
        glow=not args.no_glow,
    )


def planner_from(args) -> ClaudeCodePlanner:
    return ClaudeCodePlanner(
        claude_bin=args.claude_bin,
        model=args.model,
        effort=args.effort,
        image_mode=args.image_mode,
        timeout_s=args.timeout,
        use_api_key=args.api_key,
    )


def run_task(task: str, args, backend, platform: str, planner) -> Result:
    agent = Agent(
        backend,
        planner,
        platform,
        settings=settings_from(args),
        confirm=confirm_fn(),
        sink=console_sink,
        front_app=front_app_fn(),
    )
    return agent.run(task)


def cmd_run(args) -> int:
    task = " ".join(args.task).strip()
    if not task:
        print("Diga a tarefa, por exemplo: planador run \"abre o Bloco de Notas\"")
        return 2
    try:
        backend, platform = make_backend(elements=args.elements, type_mode=args.type_mode, type_pause_ms=args.type_pause_ms, type_word_pause_ms=args.type_word_pause_ms, monitor=args.monitor)
    except Exception as exc:  # noqa: BLE001
        print(f"Não consegui preparar a tela/input: {exc}")
        return 1
    planner = planner_from(args)
    try:
        print(share_notice(args))
        if args.confirm == "never" and args.live:
            print(NEVER_NOTICE)
        if args.live and args.delay > 0:
            print(f"Começo em {args.delay:g} s: deixe na frente a janela em que devo trabalhar (Esc cancela).")
            if called_off(backend.monitor, args.delay):
                print("   cancelado.")
                return 130
        result = run_task(task, args, backend, platform, planner)
    except KeyboardInterrupt:
        print("\nInterrompido.")
        return 130
    finally:
        planner.close()
        backend.close()
    return 0 if result.ok else 1


def _setup_voice(args, backend, platform, session):
    """Push-to-talk for the session, or the reason there is none."""
    if args.no_voice:
        return None, "desligada com --no-voice"
    if platform != "windows" or not hasattr(backend.monitor, "key_observer"):
        return None, "só no Windows"
    from . import voice as v
    from .backends.windows import HOLD_KEYS

    missing = v.missing_packages()
    if missing:
        return None, 'faltam pacotes (' + ", ".join(missing) + '); instale com: py -m pip install -e ".[voice]"'
    key = args.voice_key.lower()
    if key not in HOLD_KEYS:
        return None, f"tecla {args.voice_key!r} desconhecida; opções: " + ", ".join(sorted(HOLD_KEYS)[:12]) + "..."
    try:
        recorder = v.Recorder()
    except Exception as exc:  # noqa: BLE001
        return None, f"não consegui abrir o microfone ({type(exc).__name__}: {exc})"
    transcriber = v.Transcriber(model=args.voice_model, language=args.voice_lang, device=args.voice_device)
    voice = v.Voice(
        key=HOLD_KEYS[key],
        recorder=recorder,
        transcriber=transcriber,
        on_text=lambda text: session.post("voice", text),
        on_status=session.on_voice_status,
    )
    backend.monitor.key_observer = voice.observe
    backend.monitor.start()
    voice.start()
    return voice, None


def cmd_chat(args) -> int:
    """The interactive session: what `planador` alone starts."""
    from .session import Session, start_threads

    # first of all, while the window in front is still the one the user started us from
    interactive = bool(sys.stdin and sys.stdin.isatty())
    terminal = None
    if interactive and sys.platform == "win32":
        from .backends.windows import foreground_window

        terminal = foreground_window()

    try:
        backend, platform = make_backend(
            elements=args.elements, type_mode=args.type_mode, type_pause_ms=args.type_pause_ms, type_word_pause_ms=args.type_word_pause_ms, monitor=args.monitor
        )
    except Exception as exc:  # noqa: BLE001
        print(f"Não consegui preparar a tela/input: {exc}")
        return 1
    planner = planner_from(args)
    hotkey = None if args.no_hotkey else args.key
    waiter = get_front = set_front = None
    if sys.platform == "win32":
        from .backends.windows import foreground_window, set_foreground

        get_front, set_front = foreground_window, set_foreground
    if sys.platform == "win32" and hotkey:
        from .backends.windows import ChordFilter, key_vk, libs, wait_hotkey

        try:
            mods, key = parse_combo(hotkey)
            if key is None or not mods:
                raise KeyError_("precisa de modificador e tecla")
        except KeyError_ as exc:
            print(f"Atalho inválido ({exc}); sigo sem atalho global.")
            hotkey = None
        else:
            waiter = lambda: wait_hotkey(mods, key)  # noqa: E731
            if hasattr(backend.monitor, "chord"):
                try:
                    backend.monitor.chord = ChordFilter(mods, key_vk(key, libs()[0].VkKeyScanW)[0])
                except (ValueError, OSError):
                    pass  # the hotkey thread reports a key it cannot register
    else:
        hotkey = None
    session = Session(
        backend,
        platform,
        planner,
        settings_from(args),
        sink=console_sink,
        confirm=confirm_fn(),
        front_app=front_app_fn(),
        delay_s=args.delay,
        hotkey=hotkey,
        ask_task=ask_task,
        get_front=get_front,
        set_front=set_front,
        terminal=terminal,
        interactive=interactive,
        show_prompt=lambda text: (sys.stdout.write(text), sys.stdout.flush()) and None,
    )
    session.voice, session.voice_note = _setup_voice(args, backend, platform, session)
    session.memory_on = not args.no_memory
    session.voice_key = args.voice_key if session.voice is not None else None
    print(share_notice(args))
    first = " ".join(args.task).strip()
    if first:
        session.post("line", first)  # before the reader starts, so it runs even when the input ends at once
    start_threads(session, waiter)
    try:
        return session.loop()
    finally:
        if session.voice is not None:
            session.voice.stop()
        planner.close()
        backend.close()


def cmd_addpath(args) -> int:
    from .winpath import run

    return run(args)


def cmd_voicetest(args) -> int:
    from .voice import voicetest

    return voicetest(args)


def cmd_hotkey(args) -> int:
    if sys.platform != "win32":
        print("O modo hotkey é só para Windows. Use: planador run \"...\"")
        return 2
    from .backends.windows import HotkeyError, foreground_window, set_foreground, wait_hotkey

    try:
        mods, key = parse_combo(args.key)
    except KeyError_ as exc:
        print(f"Atalho inválido: {exc}")
        return 2
    if key is None or not mods:
        print("O atalho precisa de modificador e tecla, ex.: ctrl+alt+p")
        return 2
    backend, platform = make_backend(elements=args.elements, type_mode=args.type_mode, type_pause_ms=args.type_pause_ms, type_word_pause_ms=args.type_word_pause_ms, monitor=args.monitor)
    planner = planner_from(args)
    print(share_notice(args))
    if args.confirm == "never" and args.live:
        print(NEVER_NOTICE)
    print(f"Pronto. Aperte {args.key} para dar uma tarefa. Ctrl+C aqui para sair.")
    print("Modo: " + ("LIVE (age de verdade)" if args.live else "dry-run (só planeja; use --live para agir)"))
    try:
        while True:
            wait_hotkey(mods, key)
            front = foreground_window()
            task = ask_task()
            if not task:
                continue
            set_foreground(front)
            time.sleep(0.4)
            print(f"\nTarefa: {task}")
            run_task(task, args, backend, platform, planner)
    except HotkeyError as exc:
        print(f"\nNão consegui usar o atalho {args.key}: {exc}.")
        print("Escolha outro com --key, por exemplo: planador hotkey --key ctrl+alt+j")
        return 1
    except KeyboardInterrupt:
        print("\nSaindo.")
        return 0
    finally:
        planner.close()
        backend.close()


def cmd_demo(args) -> int:
    """The loop with nothing real: a fake screen, a scripted planner. Shows the output format."""
    from .backends.fake import fake_backend
    from .planner.scripted import ScriptedPlanner

    planner = ScriptedPlanner(
        [
            'say "Vou abrir o Bloco de Notas."\npress win\n',
            'type "notepad"\npress enter\n',
            'type "Olá do Planador"\n',
            'press alt+f4\n',
            'done "Escrevi no Bloco de Notas (demonstração: nada foi feito de verdade)"\n',
        ]
    )
    agent = Agent(
        fake_backend(),
        planner,
        "windows",
        settings=Settings(mode="drive", settle_min_s=0.0, settle_max_s=0.0),
        confirm=lambda what, why: print(f"   ? confirmação: {what}  ({why}) -> sim (demo)") or True,
        sink=console_sink,
    )
    print("Demonstração: tela e input falsos, planner com roteiro fixo.")
    return 0 if agent.run("abre o Bloco de Notas e escreve uma saudação").ok else 1


def cmd_typetest(args) -> int:
    from .typetest import run

    return run(args)


def cmd_doctor(args) -> int:
    from .selftest import SelfTest

    return SelfTest(args, light=True).run()


def cmd_selftest(args) -> int:
    from .selftest import SelfTest

    return SelfTest(args).run()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="planador",
        description="Agente de tela que usa o Claude Code da sua conta como planner.",
    )
    parser.add_argument("--version", action="version", version=f"planador {__version__}")
    sub = parser.add_subparsers(dest="command")

    p = sub.add_parser("chat", help="sessão interativa (é o que `planador` sozinho abre)")
    p.add_argument("task", nargs="*", help="uma primeira tarefa, opcional")
    p.add_argument("--delay", type=float, default=3.0, help="segundos antes de uma tarefa digitada, no modo live")
    p.add_argument("--key", default="ctrl+alt+p", help="atalho global que abre a caixinha de tarefa")
    p.add_argument("--no-hotkey", action="store_true", help="sem atalho global")
    p.add_argument("--no-memory", action="store_true", help="cada tarefa começa do zero, sem lembrar das anteriores da sessão")
    p.add_argument("--no-voice", action="store_true", help="sem push-to-talk")
    p.add_argument("--voice-key", default="rctrl", help="tecla para segurar e falar (padrão: rctrl, o Ctrl direito)")
    add_voice(p)
    add_common(p)
    p.set_defaults(fn=cmd_chat)

    p = sub.add_parser("voicetest", help="testa o microfone e o modelo de voz")
    p.add_argument("--seconds", type=float, default=4.0, help="quanto tempo gravar")
    p.add_argument("--voice-device-index", type=int, help="índice do microfone (padrão: o do Windows)")
    add_voice(p)
    p.set_defaults(fn=cmd_voicetest)

    p = sub.add_parser("addpath", help="faz o comando `planador` funcionar em qualquer terminal (Windows)")
    p.set_defaults(fn=cmd_addpath)

    p = sub.add_parser("run", help="executa uma tarefa")
    p.add_argument("task", nargs="+", help="a tarefa, em linguagem natural")
    p.add_argument("--delay", type=float, default=3.0, help="segundos antes de começar no modo --live")
    add_common(p)
    p.set_defaults(fn=cmd_run)

    p = sub.add_parser("hotkey", help="fica esperando um atalho global e pergunta a tarefa (Windows)")
    # not ctrl+alt+space: the Claude desktop app already takes that one on Windows
    p.add_argument("--key", default="ctrl+alt+p", help="o atalho global (padrão: ctrl+alt+p)")
    add_common(p)
    p.set_defaults(fn=cmd_hotkey)

    p = sub.add_parser("doctor", help="verifica o ambiente sem mexer em nada")
    p.add_argument("--claude-bin")
    p.set_defaults(fn=cmd_doctor)

    p = sub.add_parser("selftest", help="testa captura, input e o Claude Code numa página de teste local")
    p.add_argument("--claude-bin")
    p.add_argument("--api-key", action="store_true", help=API_KEY_HELP)
    p.add_argument("--model")
    p.add_argument("--no-claude", action="store_true", help="pula os passos que usam o Claude (não gasta o plano)")
    p.add_argument("--no-browser", action="store_true", help="pula os passos que abrem a página de teste")
    p.add_argument("--browser", help="executável do navegador para a página de teste")
    p.add_argument(
        "--page",
        choices=["auto", "app", "default", "tk", "manual"],
        default="auto",
        help="como abrir a página de teste (auto tenta todos, nesta ordem)",
    )
    p.add_argument("--page-wait", type=float, default=20.0, help="segundos de espera por cada jeito de abrir a página")
    p.add_argument("--out", default="planador-selftest.txt", help="arquivo do relatório")
    p.add_argument("--timeout", type=float, default=180.0)
    p.set_defaults(fn=cmd_selftest)

    p = sub.add_parser("typetest", help="digita a mesma linha de vários jeitos, para ver qual sai exata num app")
    p.add_argument("--reps", type=int, default=3, help="quantas vezes cada jeito")
    p.add_argument("--countdown", type=float, default=5.0, help="segundos antes de começar")
    p.add_argument("--only", help="só estes jeitos, ex.: BE")
    p.add_argument(
        "--over-selection",
        action="store_true",
        help="antes de cada linha escreve um texto, seleciona e digita por cima (como o agente faz ao substituir texto)",
    )
    p.set_defaults(fn=cmd_typetest)

    p = sub.add_parser("demo", help="mostra o loop com tela e planner falsos")
    p.set_defaults(fn=cmd_demo)
    return parser


COMMANDS = ("chat", "run", "hotkey", "doctor", "selftest", "typetest", "voicetest", "addpath", "demo")


def main(argv: list[str] | None = None) -> int:
    setup_console()
    parser = build_parser()
    argv = list(sys.argv[1:] if argv is None else argv)
    # `planador` alone, or with only options or a task, is the interactive session
    if not argv or (argv[0] not in COMMANDS and argv[0] not in ("-h", "--help", "--version")):
        argv = ["chat", *argv]
    if key_on_command_line(argv):
        print(KEY_ON_COMMAND_LINE)
        return 2
    if shortened_api_key(argv):
        print("Para usar a API key, escreva a opção inteira: --api-key. Ela faz cada passo ser cobrado na sua conta da API.")
        return 2
    args = parser.parse_args(argv)
    if getattr(args, "api_key", False) and not any(os.environ.get(k, "").strip() for k in ENV_DROP):
        print(NO_KEY)
        return 2
    if not getattr(args, "fn", None):
        parser.print_help()
        return 2
    try:
        return args.fn(args)
    except PlannerError as exc:
        print(f"Planner: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
