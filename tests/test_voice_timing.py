"""Call, pause, command: nothing Master says may be lost while Inem answers the call."""
import asyncio
import time

import numpy as np

from conftest import FakeLLM
from inem.agent.wake import detect_wake
from inem.audio.echo import BargeIn, strip_echo
from inem.audio.vad import Segmenter
from inem.engine import Engine

WAKE = "Yes Master, ada yang bisa Inem bantu?"


def test_strip_echo_keeps_only_master():
    assert strip_echo(WAKE, WAKE) == ""
    assert strip_echo("Yes Master, ada yang bisa Inem bantu? Buka Safari.", WAKE) == "Buka Safari"
    assert strip_echo("yang bisa Inem bantu buka safari", WAKE) == "buka safari"
    assert strip_echo("Yes master ada yang bisa inem bantu", WAKE) == ""
    assert strip_echo("Yes, Master, ada yang bisa Inem bantu? Terima kasih", WAKE) == "Terima kasih"
    assert strip_echo("Buka Safari", WAKE) == "Buka Safari"
    assert strip_echo("Mbak", WAKE) == "" and strip_echo("Mbak Inem.", WAKE) == ""  # scraps of her cut-off voice


def test_more_misheard_calls_wake_her():
    for t in ["Mbak Inam", "Makinem", "Mak Inem, buka Safari"]:
        assert detect_wake(t).found, t
    assert not detect_wake("semakinem").found and not detect_wake("rumahinem bagus").found


def test_segmenter_flush_hands_over_unfinished_speech():
    seg = Segmenter(0.5, 100, 700, 15)
    for _ in range(10):
        seg.feed(np.ones(512, np.float32) * 0.1, 0.9)
    audio = seg.flush()
    assert audio is not None and len(audio) >= 10 * 512 and not seg.in_speech
    assert seg.flush() is None


def _env(n=60):
    return [0.2 + 0.8 * abs(np.sin(i / 3)) for i in range(n)]


def test_barge_in_ignores_her_own_echo_and_hears_master():
    env = _env()
    b = BargeIn(env, 0.05, t_play=0.0, noise=0.002, latency=0.0)
    t = 0.0
    while t < 2.5:  # only her voice leaking at 0.5
        assert not b.feed(0.5 * b.expected(t) * 0.1, 0.9, t)
        t += 0.032
    b2 = BargeIn(env, 0.05, t_play=0.0, noise=0.002, latency=0.0)
    fired, t = None, 0.0
    while t < 2.5:  # Master starts talking loudly at 1.0 s
        rms = 0.05 * b2.expected(t) + (0.3 if t >= 1.0 else 0.0)
        if b2.feed(rms, 0.9, t):
            fired = t
            break
        t += 0.032
    assert fired is not None and 1.0 <= fired < 1.4


def test_barge_in_never_fires_after_her_sentence_ended():
    b = BargeIn(_env(20), 0.05, t_play=0.0, noise=0.002, latency=0.0)
    for k in range(40):
        b.feed(0.05, 0.9, k * 0.032)  # calibrate on her voice
    assert not b.feed(1.0, 0.99, 5.0)


class _Mic:
    def __init__(self):
        self.is_open, self.in_speech, self.calls, self.noise_rms = True, False, [], 0.003
    def set_speaking(self, speaking, listen=False):
        self.calls.append((speaking, listen))
    def stop(self):
        self.is_open = False


def _engine(cfg, tmp_path):
    cfg.memory.enabled = False
    cfg.history.save = False
    cfg.tools.enabled = False
    eng = Engine(cfg, mode="text", tts=False, llm=FakeLLM(["Baik, Master."]))
    eng.mic = _Mic()
    eng.input_mode = "voice"
    return eng


def test_call_then_command_while_still_talking_is_one_request(cfg, tmp_path):
    eng = _engine(cfg, tmp_path)
    seen = []
    eng.subscribe(lambda ev: seen.append((ev["type"], ev.get("text"))) if ev["type"] in ("user", "reply") else None)

    async def run():
        eng.loop = asyncio.get_running_loop()
        worker = asyncio.create_task(eng.worker())
        eng.mic.in_speech = True  # Master keeps talking after "Mbak Inem"
        await eng.queue.put(("Mbak Inem.", "voice"))
        await asyncio.sleep(0.2)
        eng.mic.in_speech = False
        await eng.queue.put(("buka Safari", "voice"))
        for _ in range(100):
            await asyncio.sleep(0.02)
            if any(t == "reply" and x != "Yes, Master." for t, x in seen):
                break
        worker.cancel()

    try:
        asyncio.run(run())
    finally:
        eng.shutdown()
    assert ("user", "Mbak Inem, buka Safari") in seen
    assert any(t == "reply" and x.startswith("Yes, Master.") for t, x in seen)
    assert not any(x and x.startswith("Yes Master, ada yang") for _, x in seen)


def test_wake_reply_keeps_mic_open_and_other_replies_gate_it(cfg, tmp_path):
    eng = _engine(cfg, tmp_path)
    eng.tts.enabled = True
    eng.tts.speak = lambda text, on_audio=None: (on_audio and on_audio([1.0] * 10, 0.05)) or True

    async def run():
        eng.loop = asyncio.get_running_loop()
        await eng.speak(WAKE, listen=True)
        await eng.speak("Safari sudah dibuka, Master.")

    try:
        asyncio.run(run())
    finally:
        eng.shutdown()
    assert eng.mic.calls == [(True, True), (False, False), (True, False), (False, False)]
    assert eng._echo and eng._echo[0] == WAKE and eng._echo[2] is not None
    # an utterance heard during the wake reply is matched to it; one long after is not
    assert eng._echo_for(eng._echo[1] + 0.1, eng._echo[2] + 0.3) == WAKE
    assert eng._echo_for(eng._echo[2] + 5, eng._echo[2] + 6) is None


def test_speaking_waits_for_master_to_finish(cfg, tmp_path):
    eng = _engine(cfg, tmp_path)
    eng.mic.in_speech = True
    eng.wait_user_s = 0.3

    async def run():
        t0 = time.monotonic()
        await eng._wait_user_done()
        return time.monotonic() - t0

    try:
        assert 0.28 <= asyncio.run(run()) < 0.6  # waits, but never forever
    finally:
        eng.shutdown()
