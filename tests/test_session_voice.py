"""The interactive session and the push-to-talk logic, with stand-ins for the
screen, the planner, the microphone and Whisper."""

import os
import sys
import threading
import time
import types

import numpy as np
import pytest

from planador import voice as v
from planador.backends import windows as w
from planador.backends.fake import fake_backend
from planador.loop import Settings
from planador.planner.scripted import ScriptedPlanner
from planador.session import Session

FAST = dict(settle_min_s=0.0, settle_max_s=0.0)
KEY = w.HOLD_KEYS["rctrl"]


# ------------------------------------------------------------------------ session
class FakeVoice:
    def __init__(self):
        self.enabled = True

    def set_enabled(self, on):
        self.enabled = on


def session(turns=(), mode="dry-run", **kw):
    out, slept = [], []
    backend = fake_backend(size=(2560, 1440))
    planner = ScriptedPlanner(list(turns))
    planner.model = None
    s = Session(
        backend,
        "windows",
        planner,
        Settings(mode=mode, **FAST),
        out=out.append,
        sink=lambda kind, text: out.append(f"[{kind}] {text}"),
        sleep=slept.append,
        **kw,
    )
    return s, out, slept, backend


def text_of(out):
    return "\n".join(out)


def test_banner_lists_the_commands_every_time():
    s, out, _, _ = session(hotkey="ctrl+alt+p", voice=FakeVoice(), voice_key="rctrl")
    banner = s.banner()
    for needle in (
        "Planador ",
        "DRY-RUN",
        "digite aqui e Enter",
        "segure rctrl e fale",
        "ctrl+alt+p",
        "/live",
        "/confirm risky|always|never",
        "/model",
        "/voz on|off",
        "/delay",
        "/sair",
        "Esc duas vezes",
    ):
        assert needle in banner, needle


def test_banner_says_why_there_is_no_voice():
    s, _, _, _ = session(voice_note='faltam pacotes (faster-whisper); instale com: py -m pip install -e ".[voice]"')
    assert "indisponível: faltam pacotes" in s.banner() and "segure" not in s.banner()


def test_commands_change_the_session():
    s, out, _, _ = session(voice=FakeVoice(), voice_key="rctrl")
    assert s.command("/live") and s.live and "LIVE" in out[-1]
    assert s.command("/dry") and not s.live
    s.command("/confirm never")
    assert s.settings.confirm == "never" and "Sem perguntas" in out[-1]
    s.command("/confirm talvez")
    assert s.settings.confirm == "never" and "Use: /confirm" in out[-1]
    s.command("/model sonnet")
    assert s.planner.model == "sonnet"
    s.command("/model padrao")
    assert s.planner.model is None
    s.command("/delay 0,5")
    assert s.delay_s == 0.5
    s.command("/voz off")
    assert s.voice.enabled is False and out[-1] == "Voz desligada."
    s.command("/voz on")
    assert s.voice.enabled is True
    s.command("/status")
    assert "DRY-RUN" in out[-1] and "confirmações: never" in out[-1] and "voz ligada" in out[-1]
    s.command("/nada")
    assert "Comando desconhecido" in out[-1]
    s.command("/help")
    assert "/confirm risky|always|never" in out[-1]
    for word in ("/sair", "/exit", "/quit", "/q", "/SAIR"):
        assert s.command(word) is False


def test_a_typed_task_runs_and_in_live_mode_waits_first():
    s, out, slept, backend = session(['click 640 360\n'], mode="dry-run")
    assert s.handle("line", "abre o bloco de notas") is True
    assert slept == [] and "[plan] click 640 360" in text_of(out) and backend.input.events == []

    s, out, slept, backend = session(['click 640 360\ndone "ok"\n'], mode="drive", delay_s=3.0)
    s.handle("line", "  clica no meio  ")
    assert sum(slept) > 1 and "Começo em 3 s" in out[0]
    assert ("button", "left", True) in backend.input.events and s.tasks_run == 1
    assert "clica no meio" in s.planner.calls[0][1]


def test_empty_lines_do_nothing():
    s, out, _, _ = session()
    assert s.handle("line", "   ") is True and out == [] and s.tasks_run == 0


def test_settings_changed_in_the_session_reach_the_next_task():
    s, _, _, _ = session(['done "a"\n', 'done "b"\n'])
    s.handle("line", "primeira")
    assert "cannot be undone" in s.planner.calls[0][0]
    s.command("/confirm never")
    s.handle("line", "segunda")
    assert "do not write confirm lines" in s.planner.calls[1][0]


def test_voice_task_is_shown_and_can_be_cancelled_with_esc():
    s, out, _, backend = session(['done "ok"\n'], mode="drive", voice_cancel_s=0.4)
    s.sleep = time.sleep
    threading.Timer(0.1, lambda: backend.monitor.user("esc")).start()
    s.handle("voice", "apaga tudo")
    assert 'Você disse: "apaga tudo"' in out[0] and "cancelado" in out[-1] and s.tasks_run == 0

    s, out, _, backend = session(['done "ok"\n'], mode="drive", voice_cancel_s=0.2)
    s.sleep = time.sleep
    s.handle("voice", "abre o bloco de notas")
    assert s.tasks_run == 1 and "abre o bloco de notas" in s.planner.calls[0][1]


def test_voice_task_in_dry_run_has_no_wait():
    s, out, slept, _ = session(['click 1 1\n'], mode="dry-run", voice_cancel_s=5)
    s.handle("voice", "clica")
    assert s.tasks_run == 1 and "Esc cancela" not in text_of(out)


def test_hotkey_asks_then_gives_the_focus_back():
    order = []
    s, out, slept, _ = session(
        ['done "ok"\n'],
        ask_task=lambda: order.append("ask") or "escreve oi",
        get_front=lambda: order.append("front") or 4242,
        set_front=lambda hwnd: order.append(("restore", hwnd)),
    )
    s.handle("hotkey", "")
    assert order == ["front", "ask", ("restore", 4242)] and s.tasks_run == 1
    s2, _, _, _ = session(ask_task=lambda: None, get_front=lambda: 1, set_front=lambda h: None)
    s2.handle("hotkey", "")
    assert s2.tasks_run == 0


def test_loop_runs_what_arrives_and_ends():
    prompts = []
    s, out, _, _ = session(['done "feito"\n'], show_prompt=prompts.append)
    s.post("line", "/status")
    s.post("line", "uma tarefa")
    s.post("info", "voz: pronta")
    s.post("line", "/sair")
    s.post("line", "isto nunca roda")
    assert s.loop() == 0
    joined = text_of(out)
    assert joined.startswith("Planador ") and "voz: pronta" in joined and s.tasks_run == 1
    s, out, _, _ = session()
    s.post("eof")
    assert s.loop() == 0


def test_voice_status_lines():
    s, _, _, _ = session()
    s.on_voice_status("rec", "gravando... solte a tecla para enviar")
    s.on_voice_status("heard", "1.2 s")
    s.on_voice_status("empty", "não entendi nenhuma fala")
    assert s.q.get_nowait() == ("info", "(o) gravando... solte a tecla para enviar")
    assert s.q.get_nowait() == ("info", "voz: não entendi nenhuma fala")
    assert s.q.empty()


# ------------------------------------------------------------------ push-to-talk
def test_hold_and_release_is_start_then_stop():
    p = v.PushToTalk(KEY)
    assert p.on_key(KEY, True, 10.0) == "start"
    assert p.on_key(KEY, True, 10.1) is None  # the key repeating
    assert p.on_key(KEY, False, 11.0) == "stop"
    assert p.state == "idle"


def test_a_tap_is_cancelled():
    p = v.PushToTalk(KEY)
    assert p.on_key(KEY, True, 10.0) == "start"
    assert p.on_key(KEY, False, 10.2) == "cancel"


def test_a_shortcut_with_the_key_is_cancelled():
    p = v.PushToTalk(KEY)
    c = ord("C")
    assert p.on_key(KEY, True, 10.0) == "start"
    assert p.on_key(c, True, 10.5) == "cancel"  # Ctrl+C, not speech
    assert p.on_key(c, False, 10.6) is None
    assert p.on_key(KEY, False, 12.0) is None  # no "stop" after a cancel
    assert p.on_key(KEY, True, 13.0) == "start"


def test_other_keys_alone_do_nothing():
    p = v.PushToTalk(KEY)
    assert p.on_key(ord("A"), True, 1.0) is None and p.on_key(ord("A"), False, 1.1) is None
    assert p.on_key(KEY, False, 1.2) is None


def test_hook_events_become_key_changes_only_for_the_user():
    assert w.key_transition(w.WM_KEYDOWN, KEY, 0, 0) == (KEY, True)
    assert w.key_transition(w.WM_KEYUP, KEY, 0, 0) == (KEY, False)
    assert w.key_transition(w.WM_SYSKEYUP, 0xA5, 0, 0) == (0xA5, False)
    assert w.key_transition(w.WM_KEYDOWN, KEY, 0, w.OUR_TAG) is None
    assert w.key_transition(w.WM_KEYDOWN, KEY, w.LLKHF_INJECTED, 0) is None
    assert w.HOLD_KEYS["rctrl"] == 0xA3 and w.HOLD_KEYS["f9"] == 0x78


# ----------------------------------------------------------------- text and audio
@pytest.mark.parametrize(
    "said",
    ["", "   ", "Obrigado.", "obrigado!", "Tchau.", "Thank you.", "Legendas pela comunidade Amara.org", "E aí?", "..."],
)
def test_phantom_transcripts_are_dropped(said):
    assert v.clean_transcript(said) == ""


def test_real_transcripts_are_kept_as_said():
    assert v.clean_transcript("  Abre o   Bloco de Notas e escreve: olá, mundo!  ") == "Abre o Bloco de Notas e escreve: olá, mundo!"
    assert v.clean_transcript("Obrigado, agora fecha a janela") == "Obrigado, agora fecha a janela"


def tone(seconds, level=0.3, rate=v.SAMPLE_RATE):
    t = np.arange(int(seconds * rate)) / rate
    return (level * np.sin(2 * np.pi * 220 * t)).astype("float32")


def test_audio_checks():
    assert v.check_audio(tone(1.0)) is None
    assert "curta" in v.check_audio(tone(0.2))
    assert "silêncio" in v.check_audio(tone(1.0, level=0.001))
    assert "curta" in v.check_audio(np.zeros(0, dtype="float32"))


def test_resample_keeps_duration():
    audio = tone(1.0, rate=48_000)
    out = v.resample(audio, 48_000)
    assert len(out) == v.SAMPLE_RATE and out.dtype == np.float32
    assert abs(float(np.abs(out).max()) - 0.3) < 0.02
    assert v.resample(audio, v.SAMPLE_RATE) is audio


def test_missing_packages_names_what_to_install():
    missing = v.missing_packages()
    assert isinstance(missing, list) and "numpy" not in missing


# ------------------------------------------------------------------------- wiring
class FakeRecorder:
    def __init__(self, audio):
        self.audio = audio
        self.starts = self.stops = 0
        self.fail = None

    def start(self):
        if self.fail:
            raise self.fail
        self.starts += 1

    def stop(self):
        self.stops += 1
        return self.audio


class FakeTranscriber:
    model_name = "fake"

    def __init__(self, text="abre o bloco de notas", ready=True):
        self.text = text
        self.ready = threading.Event()
        if ready:
            self.ready.set()
        self.error = None
        self.load_seconds = 0.1
        self.heard = []

    def load(self):
        self.ready.set()

    def transcribe(self, audio):
        self.heard.append(len(audio))
        return v.clean_transcript(self.text)


def voice(audio=None, **kw):
    texts, status = [], []
    rec = FakeRecorder(tone(1.5) if audio is None else audio)
    tr = kw.pop("transcriber", None) or FakeTranscriber(**kw)
    vc = v.Voice(key=KEY, recorder=rec, transcriber=tr, on_text=texts.append, on_status=lambda k, t: status.append((k, t)))
    return vc, rec, tr, texts, status


def test_hold_speak_release_gives_the_text():
    vc, rec, tr, texts, status = voice()
    vc.handle(KEY, True, 1.0)
    vc.handle(KEY, False, 2.5)
    assert texts == ["abre o bloco de notas"] and rec.starts == 1 and rec.stops == 1
    assert [k for k, _ in status] == ["rec", "work", "heard"]
    assert tr.heard == [int(1.5 * v.SAMPLE_RATE)]


def test_tap_and_shortcut_send_nothing():
    vc, rec, tr, texts, status = voice()
    vc.handle(KEY, True, 1.0)
    vc.handle(KEY, False, 1.1)
    vc.handle(KEY, True, 2.0)
    vc.handle(ord("C"), True, 2.3)
    vc.handle(KEY, False, 3.5)
    assert texts == [] and tr.heard == [] and rec.starts == 2 and rec.stops == 2
    assert [k for k, _ in status] == ["rec", "cancel", "rec", "cancel"]


def test_silence_and_phantoms_send_nothing():
    vc, _, tr, texts, status = voice(audio=tone(1.5, level=0.0005))
    vc.handle(KEY, True, 1.0)
    vc.handle(KEY, False, 2.5)
    assert texts == [] and tr.heard == [] and status[-1][0] == "empty" and "silêncio" in status[-1][1]
    vc, _, tr, texts, status = voice(text="Obrigado.")
    vc.handle(KEY, True, 1.0)
    vc.handle(KEY, False, 2.5)
    assert texts == [] and status[-1][0] == "empty"


def test_turned_off_voice_ignores_the_key():
    vc, rec, _, texts, _ = voice()
    vc.set_enabled(False)
    vc.handle(KEY, True, 1.0)
    vc.handle(KEY, False, 2.5)
    assert texts == [] and rec.starts == 0
    vc.set_enabled(True)
    vc.handle(KEY, True, 3.0)
    vc.set_enabled(False)  # turned off while recording: the recording is dropped
    assert rec.stops == 1
    vc.handle(KEY, False, 4.5)
    assert texts == []


def test_a_model_that_did_not_load_is_reported():
    tr = FakeTranscriber()
    tr.error = "RuntimeError: no model"
    vc, _, _, texts, status = voice(transcriber=tr)
    vc.handle(KEY, True, 1.0)
    vc.handle(KEY, False, 2.5)
    assert texts == [] and status[-1][0] == "error" and "no model" in status[-1][1]


def test_the_model_loads_without_the_download_librarys_warnings(monkeypatch):
    monkeypatch.setenv("HF_HUB_DISABLE_SYMLINKS_WARNING", "")  # so that it is put back afterwards
    monkeypatch.delenv("HF_HUB_DISABLE_SYMLINKS_WARNING")
    monkeypatch.setenv("HF_HUB_VERBOSITY", "debug")  # the user's own choice stays
    seen = {}

    def model(*args, **kw):
        seen.update(os.environ)
        return object()

    monkeypatch.setitem(sys.modules, "faster_whisper", types.SimpleNamespace(WhisperModel=model))
    tr = v.Transcriber()
    tr.load()
    assert tr.error is None and tr.ready.is_set()
    assert seen["HF_HUB_DISABLE_SYMLINKS_WARNING"] == "1" and seen["HF_HUB_VERBOSITY"] == "debug"


def test_the_first_message_says_the_download_can_take_a_while():
    vc, _, _, _, status = voice()
    vc.start()
    vc.stop()
    assert status[0][0] == "loading" and "Na primeira vez ele é baixado" in status[0][1]


def test_speech_waits_for_a_model_still_loading():
    tr = FakeTranscriber(ready=False)
    vc, _, _, texts, status = voice(transcriber=tr)
    threading.Timer(0.2, tr.ready.set).start()
    vc.handle(KEY, True, 1.0)
    t0 = time.monotonic()
    vc.handle(KEY, False, 2.5)
    assert time.monotonic() - t0 >= 0.15 and texts == ["abre o bloco de notas"]
    assert any("carregar" in t for _, t in status)


def test_the_worker_thread_survives_a_microphone_error():
    vc, rec, _, texts, status = voice()
    rec.fail = OSError("no microphone")
    vc.start()
    vc.observe(KEY, True)
    time.sleep(0.2)
    assert any(k == "error" and "no microphone" in t for k, t in status)
    rec.fail = None
    vc.ptt.state = "idle"
    vc.observe(KEY, True)
    time.sleep(0.5)
    vc.observe(KEY, False)
    time.sleep(0.3)
    vc.stop()
    assert texts == ["abre o bloco de notas"]


# ----------------------------------------------------------------- `planador addpath`
class FakeWinreg:
    HKEY_CURRENT_USER, KEY_READ, KEY_SET_VALUE, REG_EXPAND_SZ, REG_SZ = 1, 2, 4, 2, 1

    def __init__(self, value=None, kind=2):
        self.value, self.kind, self.writes = value, kind, []

    def OpenKey(self, root, name, reserved, access):
        assert (root, name) == (self.HKEY_CURRENT_USER, "Environment")
        assert access == self.KEY_READ | self.KEY_SET_VALUE
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def QueryValueEx(self, key, name):
        if self.value is None:
            raise FileNotFoundError(name)
        return self.value, self.kind

    def SetValueEx(self, key, name, reserved, kind, value):
        self.writes.append((name, kind, value))


def test_path_value_gets_the_folder_once():
    from planador.winpath import with_folder

    scripts = r"C:\Users\m\Python313\Scripts"
    assert with_folder(r"C:\a;C:\b", scripts) == (r"C:\a;C:\b;" + scripts, True)
    assert with_folder("C:\\a;", scripts) == ("C:\\a;" + scripts, True)
    assert with_folder("", scripts) == (scripts, True)
    for already in (scripts, scripts + "\\", '"' + scripts + '"', "C:\\a; " + scripts + " ;C:\\b"):
        assert with_folder(already, scripts) == (already, False)


def test_addpath_appends_and_keeps_the_registry_type(monkeypatch, capsys):
    from planador import winpath

    monkeypatch.setattr(winpath, "scripts_dirs", lambda: ["C:\\Py\\Scripts", "C:\\Roaming\\Scripts"])
    notified = []
    reg = FakeWinreg(value="%USERPROFILE%\\bin;C:\\tools", kind=FakeWinreg.REG_EXPAND_SZ)
    code = winpath.run(None, winreg=reg, exists=lambda p: p.startswith("C:\\Roaming"), notify=lambda: notified.append(1))
    assert code == 0 and notified == [1]
    assert reg.writes == [("Path", FakeWinreg.REG_EXPAND_SZ, "%USERPROFILE%\\bin;C:\\tools;C:\\Roaming\\Scripts")]
    assert "Feche e abra o PowerShell" in capsys.readouterr().out

    reg = FakeWinreg(value="C:\\tools;c:\\py\\scripts\\", kind=FakeWinreg.REG_SZ)
    assert winpath.run(None, winreg=reg, exists=lambda p: True, notify=lambda: None) == 0
    assert reg.writes == [] and "já está no seu PATH" in capsys.readouterr().out

    reg = FakeWinreg(value=None)
    assert winpath.run(None, winreg=reg, exists=lambda p: True, notify=lambda: None) == 0
    assert reg.writes == [("Path", FakeWinreg.REG_EXPAND_SZ, "C:\\Py\\Scripts")]

    reg = FakeWinreg(value="C:\\tools")
    assert winpath.run(None, winreg=reg, exists=lambda p: False, notify=lambda: None) == 1
    assert reg.writes == [] and "Não achei planador.exe" in capsys.readouterr().out


# ------------------------------------------------------------ 0.2.6: /continuar
def test_continuar_with_nothing_to_continue():
    s, out, _, _ = session()
    assert s.command("/continuar") is True
    assert "Nada para continuar" in text_of(out)


def test_continuar_goes_on_after_the_turn_limit():
    s, out, slept, _ = session(["click 1 1\n", "click 2 2\n", "click 3 3\n", 'done "pronto"\n'], mode="drive", delay_s=3.0)
    s.settings.max_turns = 2
    s.handle("line", "faz a xícara")
    assert s.last.status == "max_turns" and s.tasks_run == 1
    assert "/continuar retoma esta tarefa" in text_of(out)

    del out[:], slept[:]
    s.handle("line", "/continuar")
    text = text_of(out)
    assert "Continuando do turno 2, por até 2 turnos: faz a xícara" in text
    assert sum(slept) > 1  # the same wait as a typed task
    assert "[turn] turno 3" in text and "[turn] turno 4" in text and "[end] done: pronto" in text
    assert s.last.status == "done" and s.tasks_run == 1  # still the same task
    assert "/continuar retoma" not in text

    del out[:]
    s.handle("line", "/continuar")
    assert "Nada para continuar" in text_of(out)


def test_continuar_with_a_number_of_turns():
    s, out, _, _ = session(["click 1 1\n"] * 6 + ['done "ok"\n'], mode="drive", delay_s=0)
    s.settings.max_turns = 1
    s.handle("line", "tarefa")
    s.handle("line", "/continuar 3")
    assert s.last.status == "max_turns" and s.last.turns == 4
    assert s.settings.max_turns == 1  # the session's own limit is untouched
    assert "por até 3 turnos" in text_of(out)
    for bad in ("/continuar zero", "/continuar 0", "/continuar -2"):
        del out[:]
        s.handle("line", bad)
        assert "Use: /continuar" in text_of(out) and s.last.turns == 4


def test_no_continuar_hint_after_a_finished_or_planned_task():
    s, out, _, _ = session(['done "ok"\n'], mode="drive", delay_s=0)
    s.handle("line", "tarefa")
    assert "/continuar retoma" not in text_of(out)
    s2, out2, _, _ = session(["click 1 1\n"])  # dry-run
    s2.handle("line", "tarefa")
    assert s2.last.status == "planned" and "/continuar retoma" not in text_of(out2)


def test_help_lists_continuar():
    s, _, _, _ = session()
    assert "/continuar [N]" in s.banner()


# ------------------------------------------------------------ 0.2.9: /mouse and /teclado
def test_mouse_and_teclado_commands_and_the_stop_line():
    s, out, _, _ = session()
    assert s.settings.takeover_mouse is False and s.settings.takeover_keys is False
    banner = s.banner()
    assert "O seu mouse e o seu teclado não interrompem" in banner
    assert "/mouse on|off" in banner and "/teclado on|off" in banner
    s.command("/mouse on")
    assert s.settings.takeover_mouse is True and "Usar o mouse (mexer, clicar, rodinha) para a tarefa" in text_of(out)
    assert s.stop_line() == "Para parar uma tarefa: Esc duas vezes, usar o mouse, ou Ctrl+C aqui."
    s.command("/teclado on")
    assert s.settings.takeover_keys is True
    assert "usar o mouse ou o teclado" in s.stop_line()
    s.command("/mouse off")
    assert s.settings.takeover_mouse is False and "apertar qualquer tecla" in s.stop_line()
    del out[:]
    s.command("/mouse")
    assert "não para a tarefa" in text_of(out) and "Use: /mouse on|off" in text_of(out)
    s.command("/teclado off")
    assert "O seu mouse e o seu teclado não interrompem" in s.stop_line()


# ------------------------------------------------------------ 0.2.10: memory of the session's tasks
def test_the_next_task_knows_about_the_one_before():
    s, out, _, _ = session(['say "Você começa com o X."\ndone "Jogo aberto"\n', 'done "joguei"\n'], mode="drive", delay_s=0)
    s.handle("line", "abre o jogo da velha")
    s.handle("line", "mais uma partida")
    first, second = s.planner.calls[0][1], s.planner.calls[1][1]
    assert "Earlier tasks" not in first
    assert 'The user asked: "abre o jogo da velha". You told the user: "Você começa com o X.". You finished it: "Jogo aberto".' in second
    assert len(s.memory) == 2 and "memória: 2 tarefas" in s.status_text()


def test_status_names_the_api_key_only_when_it_is_in_use():
    s, _, _, _ = session([])
    assert "API key" not in s.status_text()
    s.planner.use_api_key = True
    assert "API key em uso" in s.status_text()


def test_novo_forgets_and_memoria_off_stops_remembering():
    s, out, _, _ = session(['done "a"\n', 'done "b"\n', 'done "c"\n', 'done "d"\n'], mode="drive", delay_s=0)
    s.handle("line", "tarefa um")
    s.handle("line", "/novo")
    assert s.memory == [] and "Memória apagada" in text_of(out)
    s.handle("line", "tarefa dois")
    assert "Earlier tasks" not in s.planner.calls[1][1]
    s.handle("line", "/memoria off")
    assert s.memory == [] and s.memory_on is False and "memória: desligada" in s.status_text()
    s.handle("line", "tarefa três")
    s.handle("line", "tarefa quatro")
    assert "Earlier tasks" not in s.planner.calls[3][1] and s.memory == []
    s.handle("line", "/memoria on")
    assert s.memory_on is True


def test_memoria_shows_what_is_remembered():
    s, out, _, _ = session(['done "feito"\n'], mode="drive", delay_s=0)
    s.handle("line", "/memoria")
    assert "ainda vazia" in text_of(out)
    s.handle("line", "abre o bloco de notas")
    del out[:]
    s.handle("line", "/memoria")
    assert 'The user asked: "abre o bloco de notas"' in text_of(out)


def test_continuing_a_task_replaces_its_memory_entry():
    s, out, _, _ = session(["click 1 1\n", "click 2 2\n", 'done "pronto"\n', 'done "outra"\n'], mode="drive", delay_s=0)
    s.settings.max_turns = 2
    s.handle("line", "faz a xícara")
    assert len(s.memory) == 1 and "turn limit" in s.memory[0]
    s.handle("line", "/continuar")
    assert len(s.memory) == 1 and 'You finished it: "pronto"' in s.memory[0]
    assert "Earlier tasks" not in s.planner.calls[2][1]  # a task is not its own past
    s.handle("line", "agora outra coisa")
    assert 'The user asked: "faz a xícara"' in s.planner.calls[3][1]


def test_memory_keeps_the_last_eight_tasks():
    s, _, _, _ = session(['done "ok"\n'] * 11, mode="drive", delay_s=0)
    for i in range(11):
        s.handle("line", f"tarefa {i}")
    assert len(s.memory) == 8 and '"tarefa 3"' in s.memory[0] and '"tarefa 10"' in s.memory[-1]
    last = s.planner.calls[-1][1]
    assert '"tarefa 2"' in last and '"tarefa 1"' not in last  # the eight before the eleventh


def test_help_lists_the_memory_commands():
    s, _, _, _ = session()
    assert "/novo" in s.banner() and "/memoria [on|off]" in s.banner()
