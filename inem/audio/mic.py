"""Microphone listener: sounddevice -> Silero VAD -> utterances (numpy, in memory only, never written to disk).

Self-voice protection: while Inem speaks (and a short tail after), mic frames are dropped.
Mute closes the stream so the macOS mic indicator turns off.
"""
from __future__ import annotations

import queue
import threading
import time

import numpy as np

from .vad import FRAME, SR, Segmenter, SileroVAD


class MicUnavailable(RuntimeError):
    pass


def input_devices() -> list[tuple[int, str]]:
    import sounddevice as sd
    try:  # re-scan so a newly plugged-in / re-allowed mic is seen
        sd._terminate()
        sd._initialize()
    except Exception:
        pass
    return [(i, d["name"]) for i, d in enumerate(sd.query_devices()) if d["max_input_channels"] > 0]


def pick_device(name_hint: str | None) -> int | None:
    devs = input_devices()
    if not devs:
        raise MicUnavailable("tidak ada mikrofon yang terdeteksi")
    if name_hint:
        for i, n in devs:
            if name_hint.lower() in n.lower():
                return i
    return None  # system default


class MicListener:
    def __init__(self, cfg, on_utterance, on_error, on_speech_start=None):
        v = cfg.vad
        from ..config import expand
        self.vad = SileroVAD(expand(v.model_path))
        self.seg = Segmenter(v.threshold, v.min_speech_ms, v.end_silence_ms, v.max_utterance_s)
        self.tail_s = v.tail_after_speaking_ms / 1000
        self.device_hint = getattr(cfg.input, "device", None)
        self.on_utterance, self.on_error, self.on_speech_start = on_utterance, on_error, on_speech_start
        self._q: queue.Queue = queue.Queue(maxsize=500)
        self._stream = None
        self._thread = None
        self._running = False
        self._speaking = False
        self._gate_until = 0.0
        self._nonzero_seen = False
        self._started_at = 0.0

    # ---- control -----------------------------------------------------------
    @property
    def is_open(self) -> bool:
        return self._stream is not None

    @property
    def in_speech(self) -> bool:
        return self.seg.in_speech

    def start(self):
        import sounddevice as sd
        dev = pick_device(self.device_hint)
        try:
            self._stream = sd.InputStream(samplerate=SR, channels=1, dtype="float32", blocksize=FRAME,
                                          device=dev, callback=self._callback)
            self._stream.start()
        except Exception as e:
            self._stream = None
            raise MicUnavailable(f"mikrofon tidak bisa dibuka ({e})") from e
        self._running, self._nonzero_seen, self._started_at = True, False, time.monotonic()
        self.seg.reset()
        self.vad.reset()
        self._thread = threading.Thread(target=self._loop, name="mic-vad", daemon=True)
        self._thread.start()

    def stop(self):
        self._running = False
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None
        self.seg.reset()

    def set_speaking(self, speaking: bool):
        """Gate the mic while Inem talks, plus a short tail afterwards."""
        self._speaking = speaking
        if speaking:
            self.seg.reset()
        else:
            self._gate_until = time.monotonic() + self.tail_s

    # ---- audio thread ------------------------------------------------------
    def _callback(self, indata, frames, t, status):
        try:
            self._q.put_nowait(indata[:, 0].copy())
        except queue.Full:
            pass

    def _loop(self):
        while self._running:
            try:
                frame = self._q.get(timeout=0.5)
            except queue.Empty:
                if self._running and time.monotonic() - self._started_at > 3 and not self._nonzero_seen:
                    self._fail("mikrofon tidak mengirim suara sama sekali")
                continue
            if not self._nonzero_seen:
                if np.any(frame != 0.0):
                    self._nonzero_seen = True
                elif time.monotonic() - self._started_at > 2.0:
                    # macOS delivers pure digital silence when mic permission is denied
                    self._fail("izin mikrofon sepertinya ditolak (macOS hanya mengirim hening). Aktifkan di "
                               "System Settings > Privacy & Security > Microphone untuk aplikasi terminal ini")
                    return
            if self._speaking or time.monotonic() < self._gate_until:
                continue
            was = self.seg.in_speech
            utt = self.seg.feed(frame, self.vad(frame))
            if not was and self.seg.in_speech and self.on_speech_start:
                self.on_speech_start()
            if utt is not None:
                self.on_utterance(utt)

    def _fail(self, reason: str):
        self._running = False
        self.on_error(reason)
