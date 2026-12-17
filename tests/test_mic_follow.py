"""Following the mic Master picks in macOS (AirPods on -> AirPods), and one voiceprint per mic."""
import asyncio
from pathlib import Path

import numpy as np

import inem.audio.mic as micmod
import inem.engine as engine_mod
from inem.audio.devices import default_input
from inem.audio.speaker import Enrollment
from inem.engine import Engine
from conftest import FakeLLM
from test_speaker import make, tone, unit

MAC, AIRPODS = "MacBook Pro Microphone", "AirPods Pro Awen"


def test_default_input_reads_coreaudio():
    cur = default_input()  # real call on this Mac; None only off macOS / without any input
    assert cur is None or (isinstance(cur[0], int) and isinstance(cur[1], str))


def test_pick_device_follows_system_or_fixed_name(monkeypatch):
    monkeypatch.setattr(micmod, "input_devices", lambda: [(1, MAC), (4, AIRPODS)])
    monkeypatch.setattr(micmod, "default_input", lambda: (99, AIRPODS))
    assert micmod.pick_device("system") == (4, AIRPODS)
    assert micmod.pick_device(None) == (4, AIRPODS)
    assert micmod.pick_device("MacBook") == (1, MAC)  # fixed mic in config: macOS choice ignored


def test_voiceprint_per_mic(tmp_path):
    sp = make(tmp_path)
    sp.embed = lambda a: unit([1, 0, 0]) if sp.device == MAC else unit([0, 1, 0])
    sp.device = MAC
    en = Enrollment()
    for _ in en.phrases:
        en.embeddings.append(unit([1, 0, 0]))
        en.levels.append(-22.0)
    assert sp.finish(en)[0] and sp.enrolled_here and sp.master_level == -22.0

    sp.device = AIRPODS  # not enrolled with AirPods yet: loudness not compared, Mac voiceprint still used
    assert not sp.enrolled_here and sp.master_level is None and sp.ready
    en = Enrollment()
    for _ in en.phrases:
        en.embeddings.append(unit([0, 1, 0]))
        en.levels.append(-35.0)
    assert sp.finish(en)[0]

    sp2 = make(tmp_path)  # reload: both kept
    assert {e["device"] for e in sp2.prints} == {MAC, AIRPODS}
    sp2.embed = lambda a: unit([0, 1, 0])
    sp2.device = AIRPODS
    assert sp2.master_level == -35.0 and sp2.check(tone(-35)).accepted
    sp2.device = MAC
    assert sp2.check(tone(-22)).accepted  # any of Master's voiceprints may match
    sp2.embed = lambda a: unit([0, 0, 1])  # someone else
    assert not sp2.check(tone(-22)).accepted
    sp2.forget()
    assert not sp2.prints and not make(tmp_path).ready


def test_old_single_voiceprint_counts_as_builtin_mic(tmp_path):
    np.savez(tmp_path / "vp.npz", centroid=unit([1, 0, 0]), level=-22.0, n=3)
    sp = make(tmp_path)
    sp.device = MAC
    assert sp.enrolled_here and sp.master_level == -22.0
    sp.device = AIRPODS
    assert not sp.enrolled_here and sp.master_level is None and sp.ready


class _FollowMic:
    follow_system = True

    def __init__(self, name):
        self.device_name, self.is_open, self.in_speech, self.starts = name, True, False, []
        self.noise_rms = 0.003

    def stop(self, wait=False):
        self.is_open = False

    def start(self, grace=2.0):
        self.device_name = engine_mod.default_input()[1]
        self.is_open = True
        self.starts.append(grace)

    def set_speaking(self, *a, **k):
        pass


def test_engine_switches_mic_when_macos_does(cfg, monkeypatch):
    cfg.tools.enabled = False
    eng = Engine(cfg, mode="text", tts=False, llm=FakeLLM())
    eng.speaker.model_path = Path(__file__)  # 'available' without loading the real model
    eng.speaker.prints = [{"device": MAC, "centroid": unit([1, 0, 0]), "level": -22.0}]
    events = []
    eng.subscribe(events.append)
    eng.mic = _FollowMic(MAC)
    eng.input_mode = "voice"
    eng.speaker.device = MAC
    seq = iter([(1, MAC), (7, AIRPODS), (1, MAC)] + [(7, AIRPODS)] * 3 + [(1, MAC)] * 3)
    last = [(1, MAC)]

    def fake_default():
        last[0] = next(seq, last[0])
        return last[0]
    monkeypatch.setattr(engine_mod, "default_input", fake_default)

    async def go():
        eng.loop = asyncio.get_running_loop()
        task = asyncio.create_task(eng.device_watcher(poll_s=0.01))
        await asyncio.sleep(0.4)
        task.cancel()
    asyncio.run(go())
    eng.shutdown()
    infos = [e["text"] for e in events if e["type"] == "info" and "Mic pindah" in e["text"]]
    # the one-poll flap to AirPods is ignored; then AirPods, then back to the MacBook mic
    assert infos == [f"🎤 Mic pindah: {MAC} → {AIRPODS}", f"🎤 Mic pindah: {AIRPODS} → {MAC}"]
    assert eng.mic.starts == [8.0, 8.0] and eng.speaker.device == MAC
    hints = [e["text"] for e in events if e["type"] == "hint"]
    assert any("belum pernah dikenali lewat " + AIRPODS in h for h in hints)
