"""Real-time simulation of "Mbak Inem" … pause … "buka Safari" through the real VAD, segmenter, Whisper and Engine.

The microphone is simulated: Master's words are synthesized with `say`, and while Inem "speaks" her rendered
voice is mixed back into the mic (like MacBook speakers -> mic), unless --no-echo (headphones). Nothing is
played out loud. The model is a stub: this checks hearing and turn-taking, not answers.

    .venv/bin/python scripts/e2e_voice_timing.py [--pauses 0.4 1 2 3.5 6] [--no-echo] [--baseline]
"""
from __future__ import annotations

import argparse
import asyncio
import subprocess
import sys
import tempfile
import threading
import time
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from conftest import FakeLLM  # noqa: E402
from inem import engine as engine_mod  # noqa: E402
from inem.audio import mic as micmod  # noqa: E402
from inem.audio.tts import SayTTS, speakable  # noqa: E402
from inem.config import load_config  # noqa: E402

SR, FRAME = 16000, 512
TMP = Path(tempfile.mkdtemp(prefix="inem-voice-"))


def synth(text: str, rate: int = 185, voice: str = "Damayanti") -> np.ndarray:
    p = TMP / f"{voice}-{abs(hash((text, rate)))}.wav"
    if not p.exists():
        subprocess.run(["say", "-v", voice, "-r", str(rate), "-o", str(p), "--file-format=WAVE",
                        "--data-format=LEI16@16000", text], check=True)
    with wave.open(str(p)) as w:
        return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768


class Room:
    """What the simulated mic hears: Master's timeline + Inem's echo while she talks."""
    def __init__(self, master: np.ndarray, echo_gain: float):
        self.master, self.echo_gain = master, echo_gain
        self.echo = np.zeros(0, np.float32)
        self.pos = 0
        self.lock = threading.Lock()
        self.rng = np.random.default_rng(1)

    def add_master(self, audio: np.ndarray, gain: float = 1.0):
        """Someone speaks now (mixed in from the current position)."""
        with self.lock:
            end = self.pos + len(audio)
            if end > len(self.master):
                self.master = np.concatenate([self.master, np.zeros(end - len(self.master), np.float32)])
            self.master[self.pos:end] += audio * gain

    def add_echo(self, audio: np.ndarray):
        with self.lock:
            self.echo = np.concatenate([self.echo, audio * self.echo_gain])

    def frame(self) -> np.ndarray:
        f = np.zeros(FRAME, np.float32)
        with self.lock:
            m = self.master[self.pos:self.pos + FRAME]
            f[:len(m)] += m
            e, self.echo = self.echo[:FRAME], self.echo[FRAME:]
        f[:len(e)] += e
        self.pos += FRAME
        return f + self.rng.normal(0, 0.002, FRAME).astype(np.float32)  # room noise


ROOM: Room | None = None


class SimMic(micmod.MicListener):
    def start(self):
        self._stream = object()
        self._running, self._nonzero_seen, self._started_at = True, False, time.monotonic()
        self.seg.reset()
        self.vad.reset()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        threading.Thread(target=self._feed, daemon=True).start()

    def _feed(self):
        t0 = time.monotonic()
        n = 0
        while self._running:
            self._q.put((time.monotonic(), ROOM.frame()))
            n += 1
            time.sleep(max(0, t0 + n * FRAME / SR - time.monotonic()))

    def stop(self):
        self._running = False
        self._stream = None


class SimTTS(SayTTS):
    """Renders her speech, 'plays' it into the room in real time (echo), never out loud."""
    def speak(self, text, on_audio=None):
        self.interrupted = False
        audio = synth(speakable(text), self.rate)
        n = int(SR * 0.05)
        rms = np.sqrt((audio[: len(audio) // n * n].reshape(-1, n) ** 2).mean(axis=1))
        if on_audio:
            on_audio([float(v / (rms.max() or 1)) for v in rms], 0.05)
        played, t0 = 0, time.monotonic()
        while played < len(audio) and not self.interrupted:  # 20 ms chunks on a fixed clock (like afplay)
            ROOM.add_echo(audio[played:played + 320])
            played += 320
            time.sleep(max(0, t0 + played / SR - time.monotonic()))
        return not self.interrupted

    def stop(self):
        self.interrupted = True


def run_case(pause: float, echo: bool, baseline: bool) -> tuple[bool, list[str]]:
    global ROOM
    cfg = load_config()
    cfg.reminders.enabled = False  # never Master's real reminders in a test run
    cfg.history.save = False
    cfg.memory.enabled = False
    cfg.tools.enabled = False
    if baseline:  # the behaviour before this fix (except the segment flush)
        cfg.vad.listen_during_wake_reply = False
        cfg.vad.wait_for_user_s = 0
        cfg.vad.join_command_s = 0
    call, cmd = synth("Mbak Inem"), synth("buka Safari")
    master = np.concatenate([np.zeros(SR), call, np.zeros(int(pause * SR)), cmd, np.zeros(SR * 14)])
    ROOM = Room(master, 0.5 if echo else 0.0)
    engine_mod.MicListener = SimMic
    eng = engine_mod.Engine(cfg, mode="voice", tts=True, llm=FakeLLM(["Baik, Master."]))
    eng.tts = SimTTS(cfg)
    eng.tts.enabled = True
    eng.stt = SHARED_STT
    eng.stt_ready = True
    log: list[str] = []
    if DEBUG:
        orig_tr, orig_lvl = SHARED_STT.transcribe, eng._on_level
        T0 = time.monotonic()
        def tr(audio, prompt=None):
            r = orig_tr(audio, prompt)
            log.append(f"[raw {time.monotonic() - T0:.1f}s len {len(audio) / SR:.1f}s: {r.text!r}]")
            return r
        eng.stt = type("S", (), {"transcribe": staticmethod(tr), "warmup": lambda self: None})()
        def lvl(rms, prob, t):
            before = eng.barged
            orig_lvl(rms, prob, t)
            if eng.barged != before:
                log.append(f"[barge at {t - T0:.2f}s]")
        eng._on_level = lvl
    eng.subscribe(lambda ev: log.append(f"{ev['type']}: {ev.get('text')}") if ev["type"] in ("user", "reply") else None)

    async def main():
        await eng.start()
        await asyncio.sleep(len(master) / SR + 1)

    try:
        asyncio.run(main())
    finally:
        eng.shutdown()
    if eng.barged:
        log.append(f"(barge-in x{eng.barged})")
    heard_cmd = any(l.startswith("user:") and "safari" in l.lower() for l in log)
    acked = any(l.startswith("reply: Yes, Master.") for l in log)
    return heard_cmd and acked, log


SHARED_STT = None
DEBUG = "--debug" in sys.argv


def main():
    global SHARED_STT
    ap = argparse.ArgumentParser()
    ap.add_argument("--pauses", type=float, nargs="+", default=[0.4, 1.0, 2.0, 3.5, 6.0])
    ap.add_argument("--no-echo", action="store_true")
    ap.add_argument("--baseline", action="store_true")
    ap.add_argument("--debug", action="store_true")
    a = ap.parse_args()
    from inem.audio.stt import WhisperSTT
    SHARED_STT = WhisperSTT(load_config())
    SHARED_STT.warmup()
    ok_all = True
    for p in a.pauses:
        ok, log = run_case(p, echo=not a.no_echo, baseline=a.baseline)
        ok_all &= ok
        print(f"pause {p:>4}s  echo={'no ' if a.no_echo else 'yes'}  {'OK  ' if ok else 'FAIL'}  " + " | ".join(log))
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(main())
