"""Text-to-speech with the macOS `say` command (Indonesian voice). Interruptible."""
from __future__ import annotations

import re
import shutil
import subprocess
import threading

_EMOJI = re.compile("[\U0001F000-\U0001FAFF\U00002600-\U000027BF\U0000FE0F\U0001F1E6-\U0001F1FF‍]+")


def speakable(text: str) -> str:
    t = re.sub(r"```.*?```", " ", text, flags=re.S)
    t = re.sub(r"https?://\S+", "tautan", t)
    t = re.sub(r"[*_`#>|]+", "", t)
    t = re.sub(r"^\s*[-•]\s+", "", t, flags=re.M)
    t = _EMOJI.sub("", t)
    return re.sub(r"\s+", " ", t).strip()


class SayTTS:
    def __init__(self, cfg):
        self.voice = cfg.tts.voice
        self.rate = int(getattr(cfg.tts, "rate", 190))
        self.enabled = bool(cfg.tts.enabled) and shutil.which("say") is not None
        self._proc: subprocess.Popen | None = None
        self._lock = threading.Lock()
        self.interrupted = False

    def speak(self, text: str) -> bool:
        """Blocking. Returns False if interrupted or disabled."""
        text = speakable(text)
        if not self.enabled or not text:
            return False
        with self._lock:
            self.interrupted = False
            self._proc = subprocess.Popen(["say", "-v", self.voice, "-r", str(self.rate), text],
                                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self._proc.wait()
        return not self.interrupted

    def stop(self):
        p = self._proc
        if p and p.poll() is None:
            self.interrupted = True
            p.terminate()

    @property
    def speaking(self) -> bool:
        return bool(self._proc and self._proc.poll() is None)
