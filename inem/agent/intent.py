"""Decide whether an input is a COMMAND (gets "Yes, Master.") or CHAT (question / small talk).

Rules first (instant); if they can't decide, optionally ask the model with a tiny prompt.
"""
from __future__ import annotations

import re

COMMAND, CHAT, NONSENSE = "command", "chat", "nonsense"

_VERBS = (
    # Indonesian (incl. casual -in / -kan forms)
    "buka bukain bukakan tutup tutupin buat bikin buatkan buatin bikinin cari cariin carikan hapus hapusin "
    "catat catatkan catetin tulis tuliskan tulisin ingatkan ingetin ingatin kirim kirimin kirimkan putar puterin "
    "putarkan setel matikan matiin nyalakan nyalain jalankan jalanin tambah tambahkan tambahin ubah ubahin ganti "
    "gantiin pindahkan pindahin salin copy terjemahkan terjemahin hitung hitungin jelaskan jelasin ceritakan "
    "ceritain kasih kasihkan berikan sebutkan sebutin rangkum rangkumin ringkas ringkaskan baca bacain bacakan "
    "tampilkan tunjukkan tunjukin cek cekin periksa simpan simpenin unduh download install instal pasang atur "
    "aturkan jadwalkan bantu bantuin rekomendasikan susun susunin daftarkan list "
    "jeda jedain pause skip mainkan setelin putarin kecilkan kecilin besarkan besarin keraskan kerasin pelankan "
    # English
    "open close create make find search delete remove write note remind send play run start stop set add "
    "change rename move translate calculate explain tell give summarize summarise read show check save "
    "schedule help recommend pause skip"
).split()
_VERB_RE = re.compile(r"\b(?:" + "|".join(sorted(map(re.escape, _VERBS), key=len, reverse=True)) + r")\b", re.I)
_POLITE = r"(?:tolong|coba|please|pls|mohon|minta|bisa|bisakah|bisa\s+tolong|can\s+you|could\s+you|would\s+you|" \
          r"would\s+you\s+please|mbak|mba|inem|dong|ya|yuk|ayo)"
_POLITE_RE = re.compile(rf"^\W*(?:{_POLITE}\W+)*", re.I)
_QUESTION_RE = re.compile(
    r"^\W*(?:apa|apakah|siapa|kapan|kenapa|mengapa|bagaimana|gimana|berapa|dimana|di\s+mana|kemana|ke\s+mana|"
    r"darimana|mana|what|who|when|where|why|how|which|is|are|do|does|did|was|were)\b", re.I)
_SMALLTALK_RE = re.compile(
    r"^\W*(?:halo|hai|hi|hello|selamat\s+\w+|terima\s*kasih|makasih|thanks|thank\s+you|apa\s+kabar|"
    r"good\s+\w+|oke|ok|sip|mantap|wah|hehe|haha)\b", re.I)


def classify_rules(text: str) -> str | None:
    t = (text or "").strip()
    if not t:
        return CHAT
    head = _POLITE_RE.sub("", t)
    first_words = " ".join(head.split()[:3])
    asked_politely = head != t.lstrip() and re.match(r"^\W*(bisa|bisakah|can|could|would)\b", t, re.I)
    if _VERB_RE.match(head) or (asked_politely and _VERB_RE.search(first_words)):
        return COMMAND
    if _QUESTION_RE.match(t) or _SMALLTALK_RE.match(t):
        return CHAT
    if _SELF_RE.match(t):  # "aku ...", "istriku ...", "my ..." = telling, unless "aku mau kamu buka ..."
        return COMMAND if _WANT_RE.match(t) and _VERB_RE.search(" ".join(t.split()[:7])) else CHAT
    if _VERB_RE.search(first_words):
        return COMMAND
    if t.endswith("?"):
        return CHAT
    return None


_SELF_RE = re.compile(r"^\W*(?:aku|saya|gue|gua|kami|i|i'm|im|my|we|our|\w{3,}ku|\w{3,}nya)\b", re.I)
_WANT_RE = re.compile(r"^\W*(?:aku|saya|gue|gua|i)\W+(?:mau|ingin|pengen|pingin|minta|want|need|would\s+like)\b", re.I)

_LLM_PROMPT = ("Klasifikasikan input pengguna untuk asisten pribadi. Jawab SATU kata saja: PERINTAH jika "
               "pengguna menyuruh asisten melakukan atau membuat sesuatu. OBROLAN jika bertanya, mengobrol, atau "
               "bercerita / memberi informasi tentang dirinya. ANEH jika input sama sekali tidak bisa dipahami: "
               "kata-kata acak, kalimat tanpa makna, atau permintaan yang mustahil dimengerti.\nInput: {text}")


def classify(text: str, llm=None) -> str:
    r = classify_rules(text)
    if r is not None:
        return r
    if llm is not None:
        try:
            out = llm.chat([{"role": "user", "content": _LLM_PROMPT.format(text=text)}], max_tokens=4,
                           temperature=0).content.upper()
            if "ANEH" in out:
                return NONSENSE
            return COMMAND if "PERINTAH" in out else CHAT
        except Exception:
            pass
    return CHAT
