"""`planador typetest`: types the same line several ways into whatever has the focus,
so the user can see which way comes out exact in a given app.

No model is involved and nothing is read back: the user (or the test) reads
what the app shows. Each line starts with a code (A1, A2, ... B1, ...) that
says which way typed it.
"""

from __future__ import annotations

import time

from .killswitch import KillSwitch, called_off

LINE = "O rato roeu a roupa do rei de Roma 1234567890"
FILLER = "texto antigo que deve sumir"


def variants(inp) -> list[tuple[str, str, object]]:
    """(code, description, type(text)) for this backend's input."""
    if hasattr(inp, "type_with"):  # Windows
        def way(**kw):
            return lambda t: inp.type_with(t, **kw)

        return [
            ("A", "15 ms entre caracteres (como era na 0.1.1)", way(mode="unicode", pause_s=0.015, word_pause_s=0)),
            ("B", "30 ms (0.1.2 a 0.2.1)", way(mode="unicode", pause_s=0.030, word_pause_s=0)),
            ("C", "60 ms", way(mode="unicode", pause_s=0.060, word_pause_s=0)),
            ("J", "30 ms, e 120 ms depois de espaço ou pontuação (usado quando não dá para colar)", way(mode="unicode", pause_s=0.030, word_pause_s=0.120)),
            ("K", "30 ms, e 250 ms depois de espaço ou pontuação", way(mode="unicode", pause_s=0.030, word_pause_s=0.250)),
            ("L", "15 ms, e 120 ms depois de espaço ou pontuação", way(mode="unicode", pause_s=0.015, word_pause_s=0.120)),
            ("P", "colar pela área de transferência (padrão atual)", way(mode="paste")),
        ]

    def paced(seconds: float):
        def run(text: str) -> None:
            old = inp.char_pause_s
            inp.char_pause_s = seconds
            try:
                inp.type_text(text)
            finally:
                inp.char_pause_s = old

        return run

    return [
        ("A", "4 ms entre caracteres", paced(0.004)),
        ("B", "15 ms", paced(0.015)),
        ("C", "30 ms", paced(0.030)),
    ]


def run(args) -> int:
    from .ui import make_backend

    try:
        backend, _ = make_backend()
    except Exception as exc:  # noqa: BLE001
        print(f"Não consegui preparar o input: {exc}")
        return 1
    ways = variants(backend.input)
    only = [c.upper() for c in (args.only or "")]
    if only:
        ways = [w for w in ways if w[0] in only]
    print("Teste de digitação. Vou digitar a mesma linha de vários jeitos onde o cursor estiver.")
    if args.over_selection:
        print(f'Modo "por cima da seleção": antes de cada linha escrevo "{FILLER}", seleciono e digito por cima.')
    print("Deixe o cursor num documento VAZIO (por exemplo uma aba nova do Bloco de Notas).")
    print("Não toque no teclado nem no mouse até acabar. Esc duas vezes cancela.\n")
    for code, text, _ in ways:
        print(f"  {code} = {text}")
    print(f"\nLinha esperada (depois do código): {LINE}")
    if args.countdown > 0:
        print(f"\nComeço em {args.countdown:g} s: clique no documento agora (Esc cancela).", flush=True)
        if called_off(backend.monitor, args.countdown):
            print("\nCancelado.")
            backend.close()
            return 130
    kill = KillSwitch()
    monitor = backend.monitor
    if monitor is not None:
        monitor.start()
        time.sleep(0.2)
        monitor.poll()

    def stopped() -> bool:
        if monitor is not None:
            for ev in monitor.poll():
                if ev.kind == "esc":
                    kill.on_escape(ev.t)
        return kill.stopped

    try:
        for code, _, type_fn in ways:
            for rep in range(1, args.reps + 1):
                if stopped():
                    print("\nCancelado.")
                    return 130
                if args.over_selection:
                    # what the agent does when it replaces text: select, then type over the selection at once
                    backend.input.type_text(FILLER)
                    time.sleep(0.15)
                    backend.input.key("shift", True)
                    backend.input.key("home", True)
                    backend.input.key("home", False)
                    backend.input.key("shift", False)
                type_fn(f"{code}{rep} {LINE}")
                backend.input.key("enter", True)
                backend.input.key("enter", False)
                time.sleep(0.35)
    except KeyboardInterrupt:
        print("\nInterrompido.")
        return 130
    finally:
        backend.close()
    print("\nPronto. Confira o documento: os jeitos em que as 3 linhas saíram perfeitas são os confiáveis neste app.")
    return 0


def expected(codes: list[str], reps: int) -> str:
    """What a document shows when every way typed exactly (used by the tests)."""
    return "".join(f"{code}{rep} {LINE}\n" for code in codes for rep in range(1, reps + 1))

