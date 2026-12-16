"""Stage 1 end-to-end check with the real model (no microphone needed).

1. Voice pipeline: synthesized Indonesian clips -> Silero VAD -> Whisper -> Agent -> replies.
2. Long text conversation (25 turns) checking: one 'Yes, Master.' per command, 'Master' in every reply,
   no markdown/emoji, self-reference, light Javanese, wake/standby behaviour.
Usage: .venv/bin/python scripts/e2e_stage1.py
"""
import re
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from inem.agent.core import ACTIVE, STANDBY, Agent  # noqa: E402
from inem.audio.stt import WhisperSTT, is_garbage  # noqa: E402
from inem.audio.vad import FRAME, Segmenter, SileroVAD  # noqa: E402
from inem.config import expand, load_config, load_persona  # noqa: E402
from inem.llm.openai_compat import make_backend  # noqa: E402

cfg = load_config()
llm = make_backend(cfg)
print("model ready:", llm.ensure_ready(print))
agent = Agent(cfg, llm, load_persona(cfg))
problems = []


def check(user, replies):
    texts = [r.text for r in replies]
    joined = " ".join(texts)
    kinds = [r.kind for r in replies]
    yes = len(re.findall(r"yes,?\s*master", joined, re.I))
    if "ack" in kinds and (yes != 1 or not joined.startswith("Yes, Master.")):
        problems.append(f"Yes-Master rule broken: {user!r} -> {joined!r}")
    if "ack" not in kinds and yes:
        problems.append(f"Yes-Master on non-command: {user!r} -> {joined!r}")
    if replies and not re.search(r"master|your highness", joined, re.I):
        problems.append(f"no address: {user!r} -> {joined!r}")
    if re.search(r"[*#`]|[\U0001F300-\U0001FAFF]", joined):
        problems.append(f"markdown/emoji: {joined[:80]!r}")
    if re.search(r"\b(saya|aku)\b", joined, re.I):
        problems.append(f"self-reference saya/aku: {joined[:80]!r}")
    jw = len(re.findall(r"\b(nggih|monggo|sekedap|matur|nuwun|inggih|mboten|sampun|kulo|panjenengan|"
                        r"tenan|iki|kuwi|ora|piye|opo|wis)\b", joined, re.I))
    if jw > 2:
        problems.append(f"too much Javanese ({jw}): {joined[:80]!r}")


def say_turn(user, show=True):
    t0 = time.time()
    replies = list(agent.handle(user))
    dt = time.time() - t0
    if show:
        print(f"\nMaster ▸ {user}   [{agent.mode}, {dt:.1f}s]")
        for r in replies:
            print(f"Inem   ▸ ({r.kind}) {r.text}")
        if not replies:
            print("         (ignored)")
    check(user, replies)
    return replies


# ---- 1. voice pipeline ---------------------------------------------------------
print("\n=== 1. Voice pipeline (synthesized speech -> VAD -> Whisper -> Agent) ===")
clips = ["Halo, apa kabar semua?", "Mbak Inem", "Tolong open Safari dong", "Mbak Inem, bikinin pantun pendek tentang kopi",
         "Siapa presiden pertama Indonesia?", "Cukup, Inem.", "Buka Notes sekarang"]
stt, vad = WhisperSTT(cfg), SileroVAD(expand(cfg.vad.model_path))
stt.warmup()
tmp = Path(tempfile.mkdtemp())
for i, line in enumerate(clips):
    aiff, wav = tmp / f"{i}.aiff", tmp / f"{i}.wav"
    subprocess.run(["say", "-v", "Damayanti", "-o", str(aiff), line], check=True)
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", str(aiff), "-ar", "16000", "-ac", "1", str(wav)], check=True)
    with wave.open(str(wav)) as w:
        audio = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768
    x = np.concatenate([np.zeros(8000, np.float32), audio, np.zeros(16000, np.float32)])
    seg = Segmenter()
    vad.reset()
    for j in range(0, len(x) - FRAME + 1, FRAME):
        fr = x[j:j + FRAME]
        utt = seg.feed(fr, vad(fr))
        if utt is None:
            continue
        t0 = time.time()
        tr = stt.transcribe(utt)
        print(f"\n[clip] said: {line!r}\n       heard: {tr.text!r} ({time.time()-t0:.2f}s, garbage={is_garbage(tr)})")
        if not is_garbage(tr):
            say_turn(tr.text)
for f in tmp.iterdir():
    f.unlink()  # test audio is never kept
tmp.rmdir()
if agent.mode != STANDBY:
    problems.append("expected STANDBY after 'Cukup, Inem' and ignored 'Buka Notes'")

# ---- 2. long conversation --------------------------------------------------------
print("\n=== 2. Long conversation (25 turns, typed) ===")
turns = ["Mbak Inem", "apa kabar hari ini?", "buka Safari", "jam berapa sekarang?", "What is the capital of Japan?",
         "please open Spotify", "kasih tips biar nggak ngantuk kerja", "siapa kamu sebenarnya?", "tolong hapus semua file di Downloads",
         "Ceritakan lelucon pendek", "ingetin aku minum obat jam 9 malam", "berapa 17 kali 23?", "translate 'selamat pagi' ke bahasa Jepang",
         "kamu bisa apa aja sih?", "terima kasih ya", "bikinin pantun tentang hujan", "Can you summarize what we talked about?",
         "gimana cara masak nasi goreng?", "buka file laporan.pdf", "kamu capek nggak?", "set timer 5 menit",
         "Mbak Inem, jelasin singkat apa itu AI", "oke makasih", "cukup, Inem", "buka Mail"]
for t in turns:
    say_turn(t)
if agent.mode != STANDBY:
    problems.append("expected STANDBY at the end")

print("\n=== RESULT ===")
print(f"history turns kept: {len(agent.history)//2}")
print("PROBLEMS:" if problems else "No rule violations.")
for p in problems:
    print(" -", p)
llm.shutdown()
