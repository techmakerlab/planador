"""Push-to-talk: hold a key, speak, let go; what was said becomes the task.

Speech is turned into text on this computer with Whisper (the `faster-whisper`
package); the audio never leaves the machine. The microphone is opened when
the key goes down and closed when it comes up.

Needs the optional packages: `pip install -e ".[voice]"` (faster-whisper,
sounddevice, numpy). They are imported only when voice is used.

What is tested where Planador is developed: the key logic, the checks on the
recording and on the text, and the wiring, with stand-ins for the microphone
and for Whisper. The real microphone and the real model are NOT tested there;
`planador voicetest` checks them on the user's machine.
"""

from __future__ import annotations

import os
import queue
import re
import threading
import time
import unicodedata
from typing import Callable

SAMPLE_RATE = 16_000
MIN_HOLD_S = 0.35  # a shorter press is a tap, not speech
MIN_AUDIO_S = 0.4
MAX_AUDIO_S = 90.0
SILENCE_PEAK = 0.01  # below this the recording is silence (samples are -1..1)
# A held key repeats. With no key-down for this long, its key-up was lost (locked
# screen, UAC prompt) and it no longer counts as held.
LOST_KEY_UP_S = 100.0
# The longest the agent is held waiting for a transcription after the key comes up.
MAX_TRANSCRIBE_WAIT_S = 30.0

# What Whisper tends to write for silence or noise, in Portuguese and English
# (subtitle credits it saw in training). Never a task.
_PHANTOMS = {
    "obrigado",
    "obrigada",
    "obrigado por assistir",
    "tchau",
    "e ai",
    "thank you",
    "thanks for watching",
    "you",
    "bye",
    "legendas pela comunidade amara org",
    "legendas pela comunidade do amara org",
    "legenda adriana zanotto",
    "amara org",
}


def missing_packages() -> list[str]:
    """The optional packages voice needs that are not installed."""
    import importlib.util

    return [
        pip_name
        for module, pip_name in (("numpy", "numpy"), ("sounddevice", "sounddevice"), ("faster_whisper", "faster-whisper"))
        if importlib.util.find_spec(module) is None
    ]


def clean_transcript(text: str) -> str:
    """The transcript as a task line, or "" when it is nothing a person said."""
    out = " ".join(text.split()).strip()
    folded = "".join(c for c in unicodedata.normalize("NFKD", out.lower()) if not unicodedata.combining(c))
    plain = " ".join(re.sub(r"[^\w\s]", " ", folded).split())
    if not plain or plain in _PHANTOMS or plain.startswith("legendas pela comunidade"):
        return ""
    return out


def check_audio(audio, rate: int = SAMPLE_RATE) -> str | None:
    """None when the recording is worth transcribing, else why not (in Portuguese)."""
    n = len(audio)
    if n < MIN_AUDIO_S * rate:
        return "gravação curta demais"
    peak = float(abs(audio).max()) if n else 0.0
    if peak < SILENCE_PEAK:
        return "só silêncio (o microfone certo está selecionado no Windows?)"
    return None


class PushToTalk:
    """The key logic, no audio: feed key changes, get "start", "stop" or "cancel".

    Holding the key starts a recording; letting go ends it. Another key pressed
    meanwhile cancels (the key was part of a shortcut, such as Ctrl+C), and so
    does a press too short to be speech."""

    def __init__(self, key: int, min_hold_s: float = MIN_HOLD_S):
        self.key = key
        self.min_hold_s = min_hold_s
        self.state = "idle"  # idle, held, cancelled
        self._t0 = 0.0

    def on_key(self, vk: int, down: bool, t: float) -> str | None:
        if self.state == "idle":
            if vk == self.key and down:
                self.state, self._t0 = "held", t
                return "start"
            return None
        if self.state == "held":
            if vk == self.key:
                if down:
                    return None  # the key repeating while it is held
                self.state = "idle"
                return "stop" if t - self._t0 >= self.min_hold_s else "cancel"
            if down:
                self.state = "cancelled"
                return "cancel"
            return None
        if vk == self.key and not down:  # cancelled: wait for the key to come up
            self.state = "idle"
        return None


class Recorder:
    """The microphone, through `sounddevice`. Mono, 16 kHz, samples -1..1."""

    def __init__(self, device=None):
        import numpy as np
        import sounddevice as sd

        self._np, self._sd = np, sd
        self.device = device
        self._stream = None
        self._chunks: list = []
        self._rate = SAMPLE_RATE

    def describe(self) -> str:
        info = self._sd.query_devices(self.device, "input")
        return f"{info['name']} ({int(info['default_samplerate'])} Hz)"

    def _callback(self, indata, frames, time_info, status) -> None:
        self._chunks.append(indata.copy())

    def start(self) -> None:
        self._chunks = []
        try:
            self._rate = SAMPLE_RATE
            self._stream = self._sd.InputStream(
                samplerate=self._rate, channels=1, dtype="float32", device=self.device, callback=self._callback
            )
        except Exception:
            # the device will not open at 16 kHz: record at its own rate and convert afterwards
            self._rate = int(self._sd.query_devices(self.device, "input")["default_samplerate"])
            self._stream = self._sd.InputStream(
                samplerate=self._rate, channels=1, dtype="float32", device=self.device, callback=self._callback
            )
        self._stream.start()

    def stop(self):
        """Stop and return what was recorded, at 16 kHz."""
        np = self._np
        stream, self._stream = self._stream, None
        if stream is not None:
            try:
                stream.stop()
            finally:
                stream.close()
        if not self._chunks:
            return np.zeros(0, dtype="float32")
        audio = np.concatenate(self._chunks)[:, 0]
        self._chunks = []
        return resample(audio, self._rate, SAMPLE_RATE)


def resample(audio, rate: int, target: int = SAMPLE_RATE):
    """Linear resampling; enough for speech going into Whisper."""
    if rate == target or len(audio) == 0:
        return audio
    import numpy as np

    n = int(round(len(audio) * target / rate))
    x_old = np.linspace(0.0, 1.0, num=len(audio), endpoint=False)
    x_new = np.linspace(0.0, 1.0, num=n, endpoint=False)
    return np.interp(x_new, x_old, audio).astype("float32")


class Transcriber:
    """Whisper on this machine, through `faster-whisper`."""

    def __init__(self, model: str = "small", language: str | None = "pt", device: str = "cpu", compute_type: str | None = None):
        self.model_name = model
        self.language = language or None
        self.device = device
        self.compute_type = compute_type or ("int8" if device == "cpu" else "float16")
        self._model = None
        self.ready = threading.Event()
        self.error: str | None = None
        self.load_seconds = 0.0

    def load(self) -> None:
        """Load the model (the first time it is downloaded, a few hundred MB). Sets `ready` either way."""
        t0 = time.monotonic()
        # The library that downloads the model warns about disk space and download speed,
        # which looks like a failure here. Read when it is imported; errors still show.
        os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
        os.environ.setdefault("HF_HUB_VERBOSITY", "error")
        try:
            from faster_whisper import WhisperModel

            self._model = WhisperModel(self.model_name, device=self.device, compute_type=self.compute_type)
        except Exception as exc:  # noqa: BLE001
            self.error = f"{type(exc).__name__}: {exc}"
        finally:
            self.load_seconds = time.monotonic() - t0
            self.ready.set()

    def transcribe(self, audio) -> str:
        if self._model is None:
            raise RuntimeError(self.error or "o modelo de voz não foi carregado")
        segments, _info = self._model.transcribe(
            audio,
            language=self.language,
            beam_size=5,
            vad_filter=True,
            condition_on_previous_text=False,
        )
        return clean_transcript(" ".join(seg.text.strip() for seg in segments))


class Voice:
    """Wires the held key, the recorder and the transcriber together.

    `on_text(text)` gets every usable transcript; `on_status(kind, text)` gets
    what to show the user: "loading", "ready", "rec", "cancel", "work",
    "empty", "error"."""

    def __init__(
        self,
        *,
        key: int,
        recorder,
        transcriber,
        on_text: Callable[[str], None],
        on_status: Callable[[str, str], None] = lambda kind, text: None,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.ptt = PushToTalk(key)
        self.recorder = recorder
        self.transcriber = transcriber
        self.on_text = on_text
        self.on_status = on_status
        self.clock = clock
        self.enabled = True
        self._events: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None
        self._recording = False
        self._stop = threading.Event()
        self._state = threading.Lock()  # for the two below
        self._down_at: float | None = None  # the key is physically down: when it was last seen
        self._releases = 0  # key-ups the worker has not finished with
        self._released_at = 0.0  # the last of them

    # called from the keyboard hook's thread: only note and queue, never block
    def observe(self, vk: int, down: bool) -> None:
        t = self.clock()
        if vk == self.ptt.key:
            with self._state:
                if down:
                    self._down_at = t
                else:
                    self._releases += 1
                    self._released_at = t
                    self._down_at = None
        self._events.put((vk, down, t))

    @property
    def talking(self) -> bool:
        """True from the moment the key goes down until what was said has been
        handed to `on_text` (or there turned out to be nothing to hand). After
        the key comes up it lasts MAX_TRANSCRIBE_WAIT_S at most, and not at all
        while the model is still loading: the message just arrives later."""
        if not self.enabled or self._stop.is_set():
            return False
        with self._state:
            if (
                self._releases
                and self.transcriber.ready.is_set()
                and self.clock() - self._released_at < MAX_TRANSCRIBE_WAIT_S
            ):
                return True
            return self._down_at is not None and self.clock() - self._down_at < LOST_KEY_UP_S

    def start(self) -> None:
        self.on_status(
            "loading",
            f"carregando o modelo de voz ({self.transcriber.model_name}). Na primeira vez ele é baixado e pode demorar; "
            "enquanto isso, você já pode digitar tarefas",
        )
        threading.Thread(target=self._load, name="planador-voice-load", daemon=True).start()
        self._thread = threading.Thread(target=self._work, name="planador-voice", daemon=True)
        self._thread.start()

    def _load(self) -> None:
        self.transcriber.load()
        if self.transcriber.error:
            self.on_status("error", f"o modelo de voz não carregou: {self.transcriber.error}")
        else:
            self.on_status("ready", f"voz pronta (modelo carregado em {self.transcriber.load_seconds:.1f} s)")

    def set_enabled(self, on: bool) -> None:
        self.enabled = on
        if not on and self._recording:
            self._discard()

    def stop(self) -> None:
        self._stop.set()
        self._events.put(None)
        if self._recording:
            self._discard()

    def _discard(self) -> None:
        self._recording = False
        try:
            self.recorder.stop()
        except Exception:  # noqa: BLE001
            pass

    def _work(self) -> None:
        while not self._stop.is_set():
            ev = self._events.get()
            if ev is None:
                continue
            try:
                self.handle(*ev)
            except Exception as exc:  # noqa: BLE001  (voice must never take the session down)
                self._recording = False
                self.on_status("error", f"voz: {type(exc).__name__}: {exc}")
            finally:
                if ev[0] == self.ptt.key and not ev[1]:
                    with self._state:
                        self._releases -= 1

    def handle(self, vk: int, down: bool, t: float) -> None:
        action = self.ptt.on_key(vk, down, t)
        if action is None:
            return
        if not self.enabled:
            return
        if action == "start":
            self.recorder.start()
            self._recording = True
            self.on_status("rec", "gravando... solte a tecla para enviar")
        elif action == "cancel":
            if self._recording:
                self._discard()
                self.on_status("cancel", "gravação descartada")
        elif action == "stop":
            if not self._recording:
                return
            self._recording = False
            audio = self.recorder.stop()
            if len(audio) > MAX_AUDIO_S * SAMPLE_RATE:
                audio = audio[: int(MAX_AUDIO_S * SAMPLE_RATE)]
            problem = check_audio(audio)
            if problem:
                self.on_status("empty", problem)
                return
            seconds = len(audio) / SAMPLE_RATE
            if not self.transcriber.ready.is_set():
                self.on_status("work", "esperando o modelo de voz terminar de carregar...")
                self.transcriber.ready.wait()
            if self.transcriber.error:
                self.on_status("error", f"o modelo de voz não carregou: {self.transcriber.error}")
                return
            self.on_status("work", f"transcrevendo {seconds:.1f} s de áudio...")
            t0 = time.monotonic()
            text = self.transcriber.transcribe(audio)
            took = time.monotonic() - t0
            if not text:
                self.on_status("empty", f"não entendi nenhuma fala ({took:.1f} s)")
                return
            self.on_status("heard", f"{took:.1f} s")
            self.on_text(text)


def voicetest(args) -> int:
    """`planador voicetest`: check the microphone and the model on this machine."""
    missing = missing_packages()
    if missing:
        print("Faltam pacotes para a voz: " + ", ".join(missing))
        print('Instale com:  py -m pip install -e ".[voice]"')
        return 1
    import numpy as np

    print(f"[INFO] numpy {np.__version__}")
    try:
        recorder = Recorder(device=args.voice_device_index)
        print(f"[PASS] microfone: {recorder.describe()}")
    except Exception as exc:  # noqa: BLE001
        print(f"[FAIL] não consegui abrir o microfone: {type(exc).__name__}: {exc}")
        return 1
    seconds = args.seconds
    print(f"\nVou gravar {seconds:g} s. Fale uma frase agora, por exemplo: abre o bloco de notas.")
    try:
        recorder.start()
        time.sleep(seconds)
        audio = recorder.stop()
    except Exception as exc:  # noqa: BLE001
        print(f"[FAIL] a gravação falhou: {type(exc).__name__}: {exc}")
        return 1
    peak = float(np.abs(audio).max()) if len(audio) else 0.0
    rms = float(np.sqrt(np.mean(audio**2))) if len(audio) else 0.0
    problem = check_audio(audio)
    print(
        f"[{'PASS' if not problem else 'FAIL'}] gravação: {len(audio) / SAMPLE_RATE:.1f} s, pico {peak:.3f}, "
        f"média {rms:.4f}" + (f" -> {problem}" if problem else "")
    )
    if problem:
        return 1
    transcriber = Transcriber(model=args.voice_model, language=args.voice_lang, device=args.voice_device)
    print(f"\nCarregando o modelo {args.voice_model!r} ({args.voice_device}). Na primeira vez ele é baixado; pode demorar.")
    transcriber.load()
    if transcriber.error:
        print(f"[FAIL] o modelo não carregou: {transcriber.error}")
        return 1
    print(f"[PASS] modelo carregado em {transcriber.load_seconds:.1f} s")
    t0 = time.monotonic()
    try:
        text = transcriber.transcribe(audio)
    except Exception as exc:  # noqa: BLE001
        print(f"[FAIL] a transcrição falhou: {type(exc).__name__}: {exc}")
        return 1
    took = time.monotonic() - t0
    print(f"[{'PASS' if text else 'FAIL'}] transcrição em {took:.1f} s: {text!r}")
    return 0 if text else 1
