"""Text-to-speech with the macOS `say` command (Indonesian voice). Interruptible.

When a listener wants the voice level (for the avatar's speaking ring), speech is rendered to a temporary
WAV first, its loudness envelope is computed, then it is played with `afplay`. The file is deleted right away.
"""
from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
import threading
import wave
from pathlib import Path

import numpy as np

_EMOJI = re.compile("[\U0001F000-\U0001FAFF\U00002600-\U000027BF\U0000FE0F\U0001F1E6-\U0001F1FF‍]+")
FRAME_S = 0.05


def speakable(text: str) -> str:
    t = re.sub(r"```.*?```", " ", text, flags=re.S)
    t = re.sub(r"https?://\S+", "tautan", t)
    t = re.sub(r"[*_`#>|]+", "", t)
    t = re.sub(r"^\s*[-•]\s+", "", t, flags=re.M)
    t = _EMOJI.sub("", t)
    return re.sub(r"\s+", " ", t).strip()


def envelope(wav_path: Path, frame_s: float = FRAME_S) -> list[float]:
    """Loudness per frame, 0..1, for animating the speaking ring."""
    with wave.open(str(wav_path)) as w:
        sr = w.getframerate()
        x = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768
    n = max(1, int(sr * frame_s))
    frames = x[: len(x) // n * n].reshape(-1, n) if len(x) >= n else x.reshape(1, -1)
    rms = np.sqrt((frames ** 2).mean(axis=1))
    peak = float(rms.max()) or 1.0
    return [round(float(v / peak), 2) for v in rms]


class SayTTS:
    def __init__(self, cfg):
        self.voice = cfg.tts.voice
        self.rate = int(getattr(cfg.tts, "rate", 190))
        self.enabled = bool(cfg.tts.enabled) and shutil.which("say") is not None
        self._proc: subprocess.Popen | None = None
        self._lock = threading.Lock()
        self.interrupted = False

    def _run(self, args) -> bool:
        with self._lock:
            if self.interrupted:
                return False
            self._proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self._proc.wait()
        return not self.interrupted

    def speak(self, text: str, on_audio=None) -> bool:
        """Blocking. Returns False if interrupted or disabled. on_audio(envelope, frame_s) is called before playback."""
        text = speakable(text)
        if not self.enabled or not text:
            return False
        self.interrupted = False
        base = ["say", "-v", self.voice, "-r", str(self.rate)]
        if on_audio is None:
            return self._run(base + [text])
        with tempfile.TemporaryDirectory(prefix="inem-tts-") as d:
            wav_path = Path(d) / "s.wav"
            if not self._run(base + ["-o", str(wav_path), "--file-format=WAVE", "--data-format=LEI16@22050", text]):
                return False
            try:
                on_audio(envelope(wav_path), FRAME_S)
            except Exception:
                pass
            return self._run(["afplay", str(wav_path)])

    def play(self, wav_path: str | Path, on_audio=None) -> bool:
        """Play a ready .wav (a song) the same interruptible way. Returns False if interrupted or disabled."""
        if not self.enabled or not Path(wav_path).exists():
            return False
        self.interrupted = False
        if on_audio is not None:
            try:
                on_audio(envelope(Path(wav_path)), FRAME_S)
            except Exception:
                pass
        return self._run(["afplay", str(wav_path)])

    def stop(self):
        self.interrupted = True
        p = self._proc
        if p and p.poll() is None:
            p.terminate()

    @property
    def speaking(self) -> bool:
        return bool(self._proc and self._proc.poll() is None)
