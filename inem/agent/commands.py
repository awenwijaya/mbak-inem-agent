"""Rule-based detection of memory commands and confirmation answers."""
from __future__ import annotations

import re

_LEAD = r"^\W*(?:(?:tolong|coba|mbak|inem|please|pls)\W+)*"

REMEMBER_RE = re.compile(
    _LEAD + r"(?:ingat(?:lah)?|inget|remember|simpan\s+(?:di|ke)\s+(?:ingatan|memori)|catat\s+(?:di|ke)\s+(?:ingatan|memori))\b"
    r"(?:\W+(?:ya|yah|yaa|baik-baik|bahwa|kalau|kalo|that|ini))*\W+"
    r"(?!(?:nggak|ngga|gak|ga|enggak|tidak|ndak|kah|apa|gimana|kapan|ga\b))(?P<fact>\S.*)$", re.I)

FORGET_RE = re.compile(
    _LEAD + r"(?:lupakan|lupain|forget|hapus(?:kan|in)?\s+(?=semua\s+(?:ingatan|memori))|"
    r"hapus(?:kan|in)?\s+(?:ingatan|memori)(?:\s+inem)?)\b"
    r"(?:\W+(?:soal|tentang|bahwa|kalau|kalo|that|about|yang|mengenai))*\W*(?P<q>.*)$", re.I)

ALL_RE = re.compile(r"^\W*(?:semua|seluruh|everything|all)\b", re.I)

# By voice only a clear "ya, lanjut" counts. Typing may also use a short "ya"/"y"/"lanjut".
VOICE_CONFIRM_RE = re.compile(r"^\W*i?ya\W+lanjut(?:kan)?\W*$", re.I)
TEXT_CONFIRM_RE = re.compile(r"^\W*(?:(?:i?ya|yes|y|ok|oke)(?:\W+(?:lanjut(?:kan)?|continue|proceed))?|lanjut(?:kan)?)\W*$", re.I)


def match_remember(text: str) -> str | None:
    m = REMEMBER_RE.match(text or "")
    if not m:
        return None
    fact = m.group("fact").strip()
    return None if fact.endswith("?") else fact


def match_forget(text: str) -> str | None:
    m = FORGET_RE.match(text or "")
    return m.group("q").strip(" .!") if m else None


def is_confirm(text: str, source: str) -> bool:
    if VOICE_CONFIRM_RE.match(text or ""):
        return True
    return source != "voice" and bool(TEXT_CONFIRM_RE.match(text or ""))
