"""Recognise Master's voice, so Inem ignores other people, the TV and her own voice from the speakers.

Fully local: a small speaker-embedding model (WeSpeaker ResNet34, via sherpa-onnx) turns an utterance into
256 numbers; Master's voiceprint is the average of a few enrollment sentences. Only those numbers are stored
(data/voiceprint.npz), never the audio. Delete the voiceprint any time and everything works as before.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

SR = 16000

ENROLL_PHRASES = [
    "Mbak Inem, buka Safari ya.",
    "Inem, jam berapa sekarang?",
    "Tolong carikan file laporan bulan ini.",
    "Hari ini cuacanya cerah sekali, Inem.",
    "Ingatkan saya rapat jam tiga sore nanti.",
]


def level_db(audio: np.ndarray) -> float:
    """Loudness of the speech part (95th percentile of 32 ms frame RMS), in dBFS."""
    n = 512
    if len(audio) < n:
        return float(20 * np.log10(np.sqrt(np.mean(audio ** 2)) + 1e-9))
    frames = audio[: len(audio) // n * n].reshape(-1, n)
    rms = np.sqrt((frames ** 2).mean(axis=1))
    return float(20 * np.log10(np.percentile(rms, 95) + 1e-9))


@dataclass
class Check:
    accepted: bool
    score: float | None = None  # similarity to Master's voiceprint (None = voice ID not set up)
    reason: str = ""


@dataclass
class Enrollment:
    phrases: list[str] = field(default_factory=lambda: list(ENROLL_PHRASES))
    embeddings: list[np.ndarray] = field(default_factory=list)
    levels: list[float] = field(default_factory=list)

    @property
    def index(self) -> int:
        return len(self.embeddings)

    @property
    def done(self) -> bool:
        return self.index >= len(self.phrases)

    @property
    def phrase(self) -> str:
        return self.phrases[min(self.index, len(self.phrases) - 1)]


class SpeakerID:
    def __init__(self, cfg):
        from ..config import expand
        s = getattr(cfg, "speaker", None)
        g = lambda k, d: getattr(s, k, d) if s is not None else d
        self.enabled = bool(g("enabled", True))
        self.model_path = expand(g("model_path", "data/models/speaker_resnet34_LM.onnx"))
        self.path = expand(g("voiceprint", "data/voiceprint.npz"))
        self.threshold = float(g("threshold", 0.45))
        self.short_threshold = float(g("short_threshold", 0.35))
        self.short_s = float(g("short_seconds", 1.2))
        self.min_level_db = float(g("min_level_db", -50))  # quieter than this: far away / background
        self.max_below_master_db = float(g("max_below_master_db", 18))
        self.window_s = float(g("window_seconds", 1.5))  # also score parts of the clip (TV/echo around Master)
        self.max_windows = int(g("max_windows", 10))
        self._ext = None
        self._lock = threading.Lock()
        # one voiceprint per microphone: AirPods (Bluetooth) sound different from the MacBook mic
        self.prints: list[dict] = []  # {"device": name ("" = old file, made with the built-in mic), "centroid", "level"}
        self.device = ""  # the mic in use now (set by the Engine)
        self._load()

    # ---- voiceprints per microphone -----------------------------------------------------
    def _entry(self, device: str | None = None) -> dict | None:
        device = self.device if device is None else device
        for e in self.prints:
            if e["device"] == device:
                return e
        if _builtin(device):  # a voiceprint from before per-mic prints was made with the built-in mic
            return next((e for e in self.prints if e["device"] == ""), None)
        return None

    @property
    def centroid(self) -> np.ndarray | None:
        e = self._entry() or (self.prints[0] if self.prints else None)
        return e["centroid"] if e else None

    @centroid.setter
    def centroid(self, c):
        e = self._entry()
        if c is None:
            self.prints = [x for x in self.prints if x is not e]
        elif e:
            e["centroid"] = c
        else:
            self.prints.append({"device": self.device, "centroid": c, "level": None})

    @property
    def master_level(self) -> float | None:
        """Master's loudness on THIS mic (None if he hasn't enrolled with it: then loudness isn't compared)."""
        e = self._entry()
        return e["level"] if e else None

    @master_level.setter
    def master_level(self, v):
        e = self._entry()
        if e:
            e["level"] = v

    @property
    def enrolled_here(self) -> bool:
        return self._entry() is not None

    # ---- model ----------------------------------------------------------------------
    @property
    def available(self) -> bool:
        return self.enabled and self.model_path.exists()

    @property
    def ready(self) -> bool:
        """Voice ID is on: model present and Master enrolled."""
        return self.available and bool(self.prints)

    def embed(self, audio: np.ndarray) -> np.ndarray:
        import sherpa_onnx as so
        with self._lock:
            if self._ext is None:
                self._ext = so.SpeakerEmbeddingExtractor(
                    so.SpeakerEmbeddingExtractorConfig(model=str(self.model_path), num_threads=2))
            st = self._ext.create_stream()
            st.accept_waveform(SR, np.ascontiguousarray(audio, dtype=np.float32))
            st.input_finished()
            v = np.array(self._ext.compute(st), dtype=np.float32)
        return v / (np.linalg.norm(v) + 1e-9)

    # ---- decisions --------------------------------------------------------------------
    def check(self, audio: np.ndarray, lenient: bool = False, voice: bool = True) -> Check:
        """Is this Master speaking (and close enough to the Mac)? Without a voiceprint only loudness is checked.

        voice=False: loudness only (the clip is mostly Inem's own reply mixed with Master, see Engine).
        """
        lvl = level_db(audio)
        if lvl < self.min_level_db:
            return Check(False, None, f"terlalu pelan ({lvl:.0f} dB)")
        if self.master_level is not None and lvl < self.master_level - self.max_below_master_db:
            return Check(False, None, f"jauh lebih pelan dari suara Master ({lvl:.0f} dB)")
        if not self.ready:
            return Check(True, None, "voice ID belum diatur")
        if not voice:
            return Check(True, None, "menyambung panggilan Master")
        score = self.score(audio)
        short = len(audio) / SR < self.short_s
        thr = self.short_threshold if (short or lenient) else self.threshold
        return Check(score >= thr, score, "" if score >= thr else f"bukan suara Master ({score:.2f})")

    def score(self, audio: np.ndarray) -> float:
        """Best similarity to Master over the whole clip and over windows of it.

        A clip can hold more than Master: the TV before he starts, or Inem's own reply he talked over. The
        whole-clip voiceprint is then a mix and scores low, but a window that is mostly Master still matches.
        Other people never match in any window, so this does not let them through.
        """
        C = np.stack([e["centroid"] for e in self.prints])  # any of Master's voiceprints may match
        best = float(np.max(C @ self.embed(audio)))
        w = int(self.window_s * SR)
        if len(audio) >= int(w * 1.5):
            n = min(self.max_windows, 1 + (len(audio) - w) // (w // 2))
            for start in np.linspace(0, len(audio) - w, n).astype(int):
                best = max(best, float(np.max(C @ self.embed(audio[start:start + w]))))
        return best

    # ---- voiceprint -------------------------------------------------------------------
    def _load(self):
        self.prints = []
        if self.path.exists():
            try:
                d = np.load(self.path)
                if "centroids" in d:
                    for dev, c, lvl in zip(d["devices"], d["centroids"], d["levels"]):
                        self.prints.append({"device": str(dev), "centroid": c.astype(np.float32),
                                            "level": None if np.isnan(lvl) else float(lvl)})
                else:  # old single voiceprint
                    self.prints.append({"device": "", "centroid": d["centroid"].astype(np.float32),
                                        "level": float(d["level"]) if "level" in d else None})
            except Exception:
                self.prints = []

    def _save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        np.savez(self.path, devices=np.array([e["device"] for e in self.prints]),
                 centroids=np.stack([e["centroid"] for e in self.prints]),
                 levels=np.array([np.nan if e["level"] is None else e["level"] for e in self.prints], dtype=np.float64))

    def finish(self, en: Enrollment) -> tuple[bool, float]:
        """Build the voiceprint from enrollment; returns (ok, consistency). Saved only if consistent."""
        E = np.stack(en.embeddings)
        c = E.mean(axis=0)
        c /= np.linalg.norm(c) + 1e-9
        consistency = float(min(E @ c))
        if consistency < 0.5:
            return False, consistency  # probably several people or lots of noise: don't save
        level = float(np.median(en.levels))
        old = self._entry()
        self.prints = [e for e in self.prints if e is not old]  # replaces only this mic's voiceprint
        self.prints.append({"device": self.device, "centroid": c, "level": level})
        self._save()
        return True, consistency

    def forget(self):
        self.path.unlink(missing_ok=True)
        self.prints = []


def _builtin(device: str) -> bool:
    d = (device or "").lower()
    return "macbook" in d or "built-in" in d or "internal" in d
