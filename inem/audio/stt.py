"""Speech-to-text with mlx-whisper. Call all methods from ONE thread (MLX streams are per-thread)."""
from __future__ import annotations

import re
from dataclasses import dataclass

import numpy as np

# Whisper hallucinations on noise/silence (esp. Indonesian YouTube-subtitle artefacts)
_HALLUCINATIONS = re.compile(
    r"^\W*(terima kasih (telah|sudah) menonton|thanks? for watching|subtitle[s]? by|sampai jumpa di video|"
    r"jangan lupa (like|subscribe)|please subscribe|\[?musik\]?|\[?music\]?|\.+)\W*$", re.I)


@dataclass
class Transcript:
    text: str
    no_speech_prob: float = 0.0
    avg_logprob: float = 0.0
    compression_ratio: float = 1.0  # Whisper's own loop check: > 2.4 = the same words over and over


class WhisperSTT:
    def __init__(self, cfg):
        self.model = cfg.stt.model
        self.language = cfg.stt.language
        self.prompt = getattr(cfg.stt, "initial_prompt", None)

    def warmup(self):
        self.transcribe(np.zeros(16000, dtype=np.float32))

    def transcribe(self, audio: np.ndarray, prompt: str | None = None) -> Transcript:
        import mlx_whisper
        r = mlx_whisper.transcribe(audio.astype(np.float32), path_or_hf_repo=self.model, language=self.language,
                                   initial_prompt=prompt or self.prompt, condition_on_previous_text=False, verbose=None,
                                   temperature=(0.0, 0.2, 0.4))
        segs = r.get("segments") or []
        nsp = max((s.get("no_speech_prob", 0) for s in segs), default=1.0)
        alp = min((s.get("avg_logprob", 0) for s in segs), default=-9.0)
        cr = max((s.get("compression_ratio", 1.0) for s in segs), default=1.0)
        return Transcript(r.get("text", "").strip(), nsp, alp, cr)


def repeats_itself(text: str) -> bool:
    """Whisper stuck in a loop on noise: "Mbak Mbak Mbak Mbak Mbak ...", "ya ya ya ya ya ya"."""
    words = re.findall(r"\w+", text.lower())
    if len(words) < 5:
        return False
    top = max(words.count(w) for w in set(words))
    return top >= 5 and top * 2 > len(words)


def is_garbage(t: Transcript) -> bool:
    """True for empty text, known hallucinations, or what Whisper itself is unsure is speech (noise, mumbling)."""
    text = t.text.strip()
    if len(re.sub(r"\W", "", text)) < 2 or _HALLUCINATIONS.match(text) or repeats_itself(text):
        return True
    if t.compression_ratio > 2.4:  # the threshold Whisper itself uses to spot a looping (made-up) transcript
        return True
    if t.avg_logprob < -1.25:  # very unsure: background chatter, music, clatter
        return True
    return t.no_speech_prob > 0.6 and t.avg_logprob < -0.8
