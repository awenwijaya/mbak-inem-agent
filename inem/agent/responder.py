"""Code-level enforcement of the fixed phrases and the "Master" address. Never relies on the model alone."""
from __future__ import annotations

import re

YES = "Yes, Master."
WAKE_ACK = "Nggih, Master. Inem siap menerima perintah."
STANDBY_ACK = "Nggih, Master. Inem standby dulu, panggil saja kalau perlu."
FAIL_PREFIX = "Maaf, Inem belum bisa melakukan itu karena"

_YES_RE = re.compile(r"^\s*[\"'“]?\s*(?:yes|yess|iya|ya)\s*[,!.]?\s*(?:master|your\s+highness)\s*[.!,]*\s*", re.I)
_ADDRESS_RE = re.compile(r"\b(?:master|your\s+highness)\b", re.I)
# first words that read fine in lower case after "Master, "
_LOWER_OK = {"iya", "ya", "oke", "ok", "baik", "tentu", "wah", "nah", "hmm", "halo", "hai", "sama-sama", "sip",
             "inem", "ini", "itu", "boleh", "bisa", "sudah", "sekarang", "menurut", "kalau", "maaf", "siap", "nggih"}


# The model claiming it saved/noted something (only the program saves memories).
_SAVE_CLAIM_RE = re.compile(
    r"\b(?:sudah|udah|telah|barusan)\s+(?:inem\s+)?(?:catat|simpan|ingat)|\binem\s+(?:catat|simpan)(?:kan|in)?\b|"
    r"\b(?:akan|bakal)\s+(?:inem\s+)?(?:ingat|catat|simpan)|\b(?:i(?:'ve| have)?|i'll)\s+(?:noted|saved|remember(?:ed)?)\b", re.I)
SAVE_CORRECTION = "Koreksi, Master: tadi sebenarnya belum ada yang tersimpan di ingatan Inem. Kalau perlu, bilang \"ingat ya, ...\"."


def claims_saved(text: str) -> bool:
    return bool(_SAVE_CLAIM_RE.search(text or ""))


def strip_yes(text: str) -> str:
    """Remove any leading 'Yes, Master' the model wrote itself (possibly repeated)."""
    prev = None
    while prev != text:
        prev, text = text, _YES_RE.sub("", text, count=1)
    return text.strip()


def has_address(text: str) -> bool:
    return bool(_ADDRESS_RE.search(text or ""))


def ensure_address(text: str) -> str:
    text = text.strip()
    if has_address(text):
        return text
    if not text:
        return "Nggih, Master."
    first = text.split()[0]
    bare = re.sub(r"\W", "", first).lower()
    if bare in _LOWER_OK or first.lower().rstrip(",.!") in _LOWER_OK:
        text = text[0].lower() + text[1:]
    return f"Master, {text}"


def failure(reason: str) -> str:
    reason = reason.strip().rstrip(".")
    return f"{FAIL_PREFIX} {reason}."


def finalize_command(body: str) -> str:
    """Body that follows the already-spoken 'Yes, Master.' (so it must not repeat it)."""
    body = strip_yes(body)
    return body or "Sudah, Master."


def finalize_chat(body: str) -> str:
    return ensure_address(strip_yes(body))


def full_command_text(body: str) -> str:
    """What the whole command reply reads like: exactly one 'Yes, Master.' at the start."""
    return f"{YES} {finalize_command(body)}"
