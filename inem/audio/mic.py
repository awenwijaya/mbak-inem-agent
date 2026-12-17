"""Microphone listener: sounddevice -> Silero VAD -> utterances (numpy, in memory only, never written to disk).

Self-voice protection: while Inem speaks (and a short tail after), mic frames are dropped.
Mute closes the stream so the macOS mic indicator turns off.
"""
from __future__ import annotations

import queue
import threading
import time

import numpy as np

from .devices import default_input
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


FOLLOW = (None, "", "system", "auto", "default")


def pick_device(name_hint: str | None) -> tuple[int | None, str]:
    """(PortAudio index, name). No hint (or "system"): the mic macOS is using now."""
    devs = input_devices()
    if not devs:
        raise MicUnavailable("tidak ada mikrofon yang terdeteksi")
    if name_hint not in FOLLOW:
        for i, n in devs:
            if name_hint.lower() in n.lower():
                return i, n
    cur = default_input()
    if cur and cur[1]:
        for i, n in devs:
            if n == cur[1]:
                return i, n
    try:
        import sounddevice as sd
        i = sd.default.device[0]
        return None, (sd.query_devices(i)["name"] if i is not None and i >= 0 else "")
    except Exception:
        return None, ""


class MicListener:
    def __init__(self, cfg, on_utterance, on_error, on_speech_start=None):
        v = cfg.vad
        from ..config import expand
        self.vad = SileroVAD(expand(v.model_path))
        self.seg = Segmenter(v.threshold, v.min_speech_ms, v.end_silence_ms, v.max_utterance_s)
        self.tail_s = v.tail_after_speaking_ms / 1000
        self.device_hint = getattr(cfg.input, "device", None)
        self.follow_system = self.device_hint in FOLLOW  # switch along when Master picks another mic in macOS
        self.device_name = ""
        self._grace = 2.0
        self.on_utterance, self.on_error, self.on_speech_start = on_utterance, on_error, on_speech_start
        self._q: queue.Queue = queue.Queue(maxsize=500)
        self._stream = None
        self._thread = None
        self._running = False
        self._speaking = False
        self._listen_through = False  # mic stays open while Inem speaks (wake reply), echo removed later
        self._flush_req = False
        self.on_level = None  # (rms, speech_prob, time) while listening through Inem's speech (barge-in)
        self.noise_rms = 0.003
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

    def start(self, grace: float = 2.0):
        """grace: seconds of pure silence allowed before blaming mic permission (Bluetooth needs longer)."""
        import sounddevice as sd
        dev, self.device_name = pick_device(self.device_hint)
        self._grace = grace
        try:
            self._stream = sd.InputStream(samplerate=SR, channels=1, dtype="float32", blocksize=FRAME,
                                          device=dev, callback=self._callback)
            self._stream.start()
        except Exception as e:
            self._stream = None
            raise MicUnavailable(f"mikrofon tidak bisa dibuka ({e})") from e
        while not self._q.empty():  # frames from the previous mic
            try:
                self._q.get_nowait()
            except queue.Empty:
                break
        self._running, self._nonzero_seen, self._started_at = True, False, time.monotonic()
        self.seg.reset()
        self.vad.reset()
        self._thread = threading.Thread(target=self._loop, name="mic-vad", daemon=True)
        self._thread.start()

    def stop(self, wait: bool = False):
        """wait=True (only for a restart, off the event loop): let the old VAD thread finish first."""
        self._running = False
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None
        t = self._thread
        if wait and t is not None and t is not threading.current_thread():
            t.join(timeout=1.5)  # before a restart: never two VAD loops on one queue
        self.seg.reset()

    def set_speaking(self, speaking: bool, listen: bool = False):
        """Gate the mic while Inem talks, plus a short tail afterwards.

        listen=True keeps listening (used for the short wake reply); the caller strips her echo from what is heard.
        Speech Master was in the middle of is never thrown away: it is handed over as an utterance first.
        """
        if speaking:
            self._listen_through = listen
            if not listen:
                self._flush_req = True
            self._speaking = not listen
        else:
            if self._listen_through:
                self._listen_through = False
            else:
                self._gate_until = time.monotonic() + self.tail_s
            self._speaking = False

    # ---- audio thread ------------------------------------------------------
    def _callback(self, indata, frames, t, status):
        try:
            self._q.put_nowait((time.monotonic(), indata[:, 0].copy()))  # stamped at capture time
        except queue.Full:
            pass

    def _loop(self):
        while self._running:
            try:
                item = self._q.get(timeout=0.5)
            except queue.Empty:
                if self._running and time.monotonic() - self._started_at > self._grace + 1 and not self._nonzero_seen:
                    self._fail("mikrofon tidak mengirim suara sama sekali")
                continue
            t_cap, frame = item if isinstance(item, tuple) else (time.monotonic(), item)
            if not self._nonzero_seen:
                if np.any(frame != 0.0):
                    self._nonzero_seen = True
                elif time.monotonic() - self._started_at > self._grace:
                    # macOS delivers pure digital silence when mic permission is denied
                    self._fail("izin mikrofon sepertinya ditolak (macOS hanya mengirim hening). Aktifkan di "
                               "System Settings > Privacy & Security > Microphone untuk aplikasi terminal ini")
                    return
            if self._flush_req:
                self._flush_req = False
                utt = self.seg.flush()
                if utt is not None:
                    self.on_utterance(utt)
            if self._speaking or time.monotonic() < self._gate_until:
                continue
            was = self.seg.in_speech
            prob = self.vad(frame)
            rms = float(np.sqrt(np.mean(frame * frame)))
            if self._listen_through and self.on_level:
                self.on_level(rms, prob, t_cap)
            elif not self.seg.in_speech and prob < 0.3:
                self.noise_rms = 0.95 * self.noise_rms + 0.05 * rms
            utt = self.seg.feed(frame, prob)
            if not was and self.seg.in_speech and self.on_speech_start:
                self.on_speech_start()
            if utt is not None:
                self.on_utterance(utt)

    def _fail(self, reason: str):
        self._running = False
        self.on_error(reason)
