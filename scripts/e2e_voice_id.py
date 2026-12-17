"""Voice ID end to end (real VAD, speaker model, Whisper, Engine; simulated room, nothing played out loud).

A built-in English macOS voice plays "Master" (enrolls by answering Inem's prompts), other voices play other
people and a TV in the background. Checks: Master's commands work ("Inem …", "Mbak Inem" … pause … command),
other people saying the same things are ignored, her own echo is ignored.

    .venv/bin/python scripts/e2e_voice_id.py [--master Daniel] [--others Samantha Karen Rishi]
"""
from __future__ import annotations

import argparse
import asyncio
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT))
import e2e_voice_timing as sim  # noqa: E402
from e2e_voice_timing import SR, Room, SimMic, SimTTS, synth  # noqa: E402
from conftest import FakeLLM  # noqa: E402
from inem import engine as engine_mod  # noqa: E402
from inem.config import load_config  # noqa: E402


async def wait_quiet(eng, extra=0.8, timeout=40):
    """Until Inem has finished talking and her queue is idle."""
    t0 = time.monotonic()
    await asyncio.sleep(0.3)
    while time.monotonic() - t0 < timeout:
        if eng.activity == "" and eng.queue.empty() and not (eng.mic and eng.mic.in_speech) and not eng.agent.busy:
            await asyncio.sleep(extra)
            if eng.activity == "" and eng.queue.empty() and not eng.agent.busy:
                return
        await asyncio.sleep(0.1)


async def say(eng, voice, text, gain=1.0, rate=175):
    sim.ROOM.add_master(synth(text, rate, voice), gain)
    await asyncio.sleep(len(synth(text, rate, voice)) / SR)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--master", default="Daniel")
    ap.add_argument("--others", nargs="+", default=["Samantha", "Karen", "Rishi"])
    a = ap.parse_args()
    cfg = load_config()
    cfg.history.save = False
    cfg.memory.enabled = False
    cfg.tools.enabled = False
    cfg.speaker.voiceprint = str(Path(tempfile.mkdtemp()) / "voiceprint.npz")
    cfg.reminders.enabled = False  # never Master's real reminders in a test run
    sim.ROOM = Room(np.zeros(SR, np.float32), 0.5)
    engine_mod.MicListener = SimMic
    from inem.audio.stt import WhisperSTT
    stt = WhisperSTT(cfg)
    stt.warmup()
    eng = engine_mod.Engine(cfg, mode="voice", tts=True, llm=FakeLLM(["Baik, Master."]))
    eng.tts = SimTTS(cfg)
    eng.tts.enabled = True
    eng.stt, eng.stt_ready = stt, True
    log: list[str] = []
    eng.subscribe(lambda ev: log.append(f"{ev['type']}: {ev.get('text') or ev.get('reason')}")
                  if ev["type"] in ("user", "reply", "ignored") else None)
    results = []

    def mark(name, ok):
        results.append((name, ok))
        print(f"{'OK  ' if ok else 'FAIL'} {name}")

    async def scenario():
        await eng.start()
        # 1. enrollment
        await eng.start_enrollment()
        from inem.audio.speaker import ENROLL_PHRASES
        for ph in ENROLL_PHRASES:
            await wait_quiet(eng)
            await say(eng, a.master, ph)
        await wait_quiet(eng)
        mark(f"enrollment ({a.master}) saved", eng.voice_id == "on")
        print("     ", " | ".join(l for l in log if l.startswith("reply"))[-260:])

        async def attempt(name, steps, expect_cmd: bool, mode_after="STANDBY"):
            eng.agent.go_standby()
            log.clear()
            for voice, text, gain, pause in steps:
                await say(eng, voice, text, gain)
                await asyncio.sleep(pause)
            await wait_quiet(eng, extra=1.2)
            got = any(l == "reply: Yes, Master." for l in log)
            mark(name, got == expect_cmd)
            print("      " + " | ".join(log)[:300])

        await attempt("Master: 'Inem buka Google Chrome'", [(a.master, "Inem buka Google Chrome", 1, 0)], True)
        await attempt("Master: 'Mbak Inem buka Google Chrome'", [(a.master, "Mbak Inem buka Google Chrome", 1, 0)], True)
        await attempt("Master: 'Mbak Inem' ... 5 s ... 'buka Safari'",
                      [(a.master, "Mbak Inem", 1, 5.0), (a.master, "buka Safari", 1, 0)], True)
        for o in a.others:
            await attempt(f"other person ({o}): 'Inem buka Google Chrome' -> ignored",
                          [(o, "Inem buka Google Chrome", 1, 0)], False)
        # Master talks while a TV voice chatters further away
        eng.agent.go_standby()
        log.clear()
        tv = synth("Selamat malam pemirsa, berita hari ini tentang cuaca di Jakarta yang sangat panas.", 170, a.others[0])
        sim.ROOM.add_master(tv, 0.12)
        await asyncio.sleep(1.0)
        await say(eng, a.master, "Mbak Inem, buka Safari")
        await wait_quiet(eng, extra=1.5)
        mark("Master with a TV in the background", any(l == "reply: Yes, Master." for l in log))
        print("      " + " | ".join(log)[:300])

    try:
        asyncio.run(scenario())
    finally:
        eng.shutdown()
    print(f"\n{sum(ok for _, ok in results)}/{len(results)} passed; ignored utterances: {eng.ignored}")
    return 0 if all(ok for _, ok in results) else 1


if __name__ == "__main__":
    sys.exit(main())
