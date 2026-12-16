"""Stage 2 end-to-end check with the real model, using a temporary memory DB (your real one is untouched).

Session 1: tell Inem things (explicit + casual). "Restart". Session 2: does she remember and use it?
Then delete by voice with the strict confirmation.
Usage: .venv/bin/python scripts/e2e_stage2.py
"""
import re
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from inem.agent.core import Agent  # noqa: E402
from inem.config import load_config, load_persona  # noqa: E402
from inem.llm.openai_compat import make_backend  # noqa: E402
from inem.memory.manager import MemoryManager  # noqa: E402
from inem.memory.store import MemoryStore  # noqa: E402

cfg = load_config()
llm = make_backend(cfg)
print("model ready:", llm.ensure_ready(print))
db = Path(tempfile.mkdtemp()) / "memory.db"
problems = []


def session():
    mm = MemoryManager(cfg, llm, store=MemoryStore(db))
    return Agent(cfg, llm, load_persona(cfg), memory=mm), mm


def turn(agent, text, source="text", expect=None):
    t0 = time.time()
    replies = list(agent.handle(text, source))
    dt = time.time() - t0
    print(f"\nMaster ▸ {text}   [{source}, {dt:.1f}s]")
    for r in replies:
        print(f"Inem   ▸ ({r.kind}) {r.text}")
    t1 = time.time()
    new = agent.post_turn()
    for m in new:
        print(f"         🧠 mengingat #{m.id}: {m.content}  ({time.time()-t1:.1f}s)")
    joined = " ".join(r.text for r in replies)
    if replies and not re.search(r"master|your highness", joined, re.I):
        problems.append(f"no address: {joined!r}")
    if len(re.findall(r"yes,?\s*master", joined, re.I)) > 1:
        problems.append(f"double Yes Master: {joined!r}")
    if expect and not re.search(expect, joined, re.I):
        problems.append(f"expected /{expect}/ in reply to {text!r}: {joined!r}")
    return replies


print("\n=== Session 1: telling Inem things ===")
a, mm = session()
turn(a, "Mbak Inem")
turn(a, "ingat ya, aku alergi udang", expect="udang")
turn(a, "aku punya kucing namanya Mochi, dia suka tidur di sofa")
turn(a, "istriku namanya Sari, ulang tahunnya tanggal 3 Maret")
turn(a, "apa kabar hari ini?")
turn(a, "ingat ya, password wifi rumah itu Melati2026", expect="Maaf")
print("\nstored:", [m.content for m in mm.store.all()])

print("\n=== Session 2: after a restart (empty chat history, same memory DB) ===")
a, mm = session()
turn(a, "Mbak Inem")
turn(a, "malam ini enaknya masak seafood apa ya buat aku?", expect="udang|alergi")
turn(a, "siapa nama kucingku?", expect="Mochi")
turn(a, "kapan ulang tahun istriku?", expect="3 Maret|tiga Maret")
turn(a, "apa saja yang kamu ingat tentang aku?")

print("\n=== Deleting by voice ===")
n0 = mm.store.count()
turn(a, "lupakan soal kucing", "voice")
turn(a, "ya", "voice")  # unclear -> must NOT delete
if mm.store.count() != n0:
    problems.append("deleted on unclear 'ya'")
turn(a, "lupakan soal kucing", "voice")
turn(a, "Ya, lanjut.", "voice")
if mm.store.search("Mochi"):
    problems.append("Mochi still remembered after confirmed delete")
turn(a, "siapa nama kucingku?")

print("\n=== RESULT ===")
print("memories left:", [m.content for m in mm.store.all()])
print("PROBLEMS:" if problems else "No problems.")
for p in problems:
    print(" -", p)
db.unlink()
llm.shutdown()
