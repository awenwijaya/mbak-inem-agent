"""Decide whether an input is a COMMAND (gets "Yes, Master.") or CHAT (question / small talk).

Rules first (instant); if they can't decide, optionally ask the model with a tiny prompt.
"""
from __future__ import annotations

import re

COMMAND, CHAT, NONSENSE, IGNORE = "command", "chat", "nonsense", "ignore"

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


# ---- overheard speech: ACTIVE, heard by the mic, no "Mbak Inem" in it ----------------------------------------
# While ACTIVE the mic also hears other people, the TV, song lyrics and Whisper's guesses on noise ("Enam.",
# "You are my sleep"). Those must not get an answer: only what is clearly said TO Inem does.
_OVERHEARD_PROMPT = (
    "Kamu penyaring untuk asisten suara bernama Inem. Mikrofon menangkap ucapan TANPA nama Inem di dalamnya. "
    "Di ruangan bisa ada orang lain yang mengobrol, TV, lagu, atau suara yang salah ditulis.\n"
    "Ucapan Inem sebelumnya: \"{prev}\"\nYang tertangkap mikrofon: \"{text}\"\n"
    "Jawab SATU kata saja: PERINTAH jika jelas menyuruh Inem melakukan sesuatu. OBROLAN jika jelas bertanya atau "
    "berbicara ke Inem, atau menjawab ucapan Inem sebelumnya. ABAIKAN jika potongan kalimat, kata acak, kalimat "
    "tanpa makna, obrolan dengan orang lain, lirik lagu, suara TV, atau ragu.")
_ASK_WORD_RE = re.compile(r"\b(?:apa|siapa|kapan|kenapa|mengapa|bagaimana|gimana|berapa|mana)\b", re.I)  # "jam berapa"
_SHORT_WORDS = 3  # fewer words than this, not a command / question / greeting: a fragment or a mishearing


def _asks(prev: str) -> bool:
    """Inem's last words asked Master something, so a short answer ("Safari", "yang kedua") is expected."""
    return (prev or "").rstrip().endswith("?")


def classify_overheard(text: str, prev: str = "", llm=None) -> str:
    """Like classify(), but for speech heard while ACTIVE without the wake word: may return IGNORE."""
    t = (text or "").strip()
    if not re.search(r"\w", t):
        return IGNORE
    head = _POLITE_RE.sub("", t)
    if _VERB_RE.match(head):
        return COMMAND
    if _QUESTION_RE.match(t) or _SMALLTALK_RE.match(t) or t.endswith("?") or _ASK_WORD_RE.search(" ".join(t.split()[:3])):
        return CHAT
    if len(re.findall(r"\w+", t)) < _SHORT_WORDS and not _asks(prev):
        return IGNORE
    if llm is not None:
        try:
            out = llm.chat([{"role": "user", "content": _OVERHEARD_PROMPT.format(prev=(prev or "-")[:300], text=t)}],
                           max_tokens=4, temperature=0).content.upper()
        except Exception:
            out = ""
        if "PERINTAH" in out:
            return COMMAND
        if "OBROLAN" in out:
            return CHAT
        if "ABAIKAN" in out:
            return IGNORE
    r = classify_rules(t)  # no model (or no clear answer): rules only, and when they can't tell, stay quiet
    return r if r is not None else IGNORE
