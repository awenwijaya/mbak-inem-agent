"""Code-level enforcement of the fixed phrases and the "Master" address. Never relies on the model alone."""
from __future__ import annotations

import re

YES = "Yes, Master."
WAKE_ACK = "Yes Master, ada yang bisa Inem bantu?"
WAKE_AGAIN = "Nggih, Master?"  # called again right after the wake reply (often over it): short, then listen
MODEL_WAIT = "Sebentar ya, Master, otak Inem masih bersiap."
PROCESSING = "Permintaan Master sedang Inem proses, mohon tunggu sebentar."  # the work takes a while  # the model is still loading (just opened / woke up)
STANDBY_ACK = "Nggih, Master. Inem standby dulu, panggil saja kalau perlu."
FAIL_PREFIX = "Maaf, Inem belum bisa melakukan itu karena"
CONFUSED = "Maaf Master, Inem tidak mengerti maksud Master apa."  # fixed wording for odd / nonsensical requests
CONFUSED_TAG = "[TIDAK_MENGERTI]"  # what the model writes instead; code swaps in the fixed wording

_TAG_RE = re.compile(r"\[\s*TIDAK[_ ]MENGERTI\s*\]", re.I)
_CONFUSED_RE = re.compile(r"^\W*maaf\W+(?:master\W+)?(?:inem|saya|aku)\s+(?:tidak|nggak|gak|kurang|belum)\s+"
                          r"(?:mengerti|paham|menangkap)\b[^?]*$", re.I | re.S)
_CONSONANT_RUN = re.compile(r"[bcdfghjklmnpqrstvwxz]{6,}", re.I)
_SAME_CHAR = re.compile(r"(\w)\1{4,}")

_YES_RE = re.compile(r"^\s*[\"'“]?\s*(?:yes|yess|iya|ya)\s*[,!.]?\s*(?:master|your\s+highness)\s*[.!,]*\s*", re.I)
_ADDRESS_RE = re.compile(r"\b(?:master|your\s+highness)\b", re.I)
# first words that read fine in lower case after "Master, "
_LOWER_OK = {"iya", "ya", "oke", "ok", "baik", "tentu", "wah", "nah", "hmm", "halo", "hai", "sama-sama", "sip",
             "ini", "itu", "boleh", "bisa", "sudah", "sekarang", "menurut", "kalau", "maaf", "siap", "nggih",
             "ada", "ternyata", "semua", "isinya", "hasilnya", "totalnya", "jumlahnya", "hari", "besok", "tadi",
             "mungkin", "sepertinya", "tidak", "belum", "terima", "selamat", "berikut", "di", "dari", "untuk",
             "yang", "saat", "jadi", "silakan", "monggo", "coba", "cuma", "hanya", "file", "folder"}


# The model claiming it saved/noted something (only the program saves memories).
_SAVE_CLAIM_RE = re.compile(
    r"\b(?:sudah|udah|telah|barusan)\s+(?:inem\s+)?(?:catat|simpan|ingat)|\binem\s+(?:catat|simpan)(?:kan|in)?\b|"
    r"\b(?:akan|bakal)\s+(?:inem\s+)?(?:ingat|catat|simpan)|\b(?:i(?:'ve| have)?|i'll)\s+(?:noted|saved|remember(?:ed)?)\b", re.I)
SAVE_CORRECTION = "Koreksi, Master: tadi sebenarnya belum ada yang tersimpan di ingatan Inem. Kalau perlu, bilang \"ingat ya, ...\"."


# The model claiming an action is done (only believable if a tool really ran).
_DONE_RE = re.compile(
    r"\b(?:sudah|udah|telah|berhasil|sukses)\s+(?:inem\s+|saya\s+|aku\s+)?(?:di|ter)?"
    r"(?:buka|bukakan|bukain|tutup|buat|bikin|hapus|pindah|simpan|catat|jalankan|jalanin|kirim|ganti|ubah|tulis|setel|atur|putar|puter|jeda|pause|lanjutkan)\w*"
    r"|\b(?:sedang|sekarang|kini)\s+(?:inem\s+)?(?:memutar|diputar|menjeda|dijeda)\b"
    r"|\b(?:opened|created|deleted|moved|saved|launched|have done|it's done)\b", re.I)
# User requests that need a real tool to be done.
ACTION_RE = re.compile(
    r"\b(?:buka\w*|open|tutup\w*|close|quit|catat\w*|notes?|reminders?|pengingat|ingetin|ingatkan|ingatin|remind|"
    r"hapus\w*|delete|remove|pindah\w*|move|rename|ganti\s+nama|jalankan|jalanin|run|simpan\w*|save|putar\w*|puter\w*|spotify|pause|jeda\w*|play|skip|volume|playlist|"
    r"(?:buat|bikin)\w*\s+(?:file|folder|catatan|pengingat|reminder|dokumen|document|workbook|presentasi|draf|email)|"
    r"tab\s+baru|jendela\s+baru|incognito|cari\w*\s+file|search\s+(?:for\s+)?files?)\b", re.I)


def claims_done(text: str) -> bool:
    return bool(_DONE_RE.search(text or ""))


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


_LOOSE_FAIL_RE = re.compile(r"^\s*maaf\W+(?:master\W+)?(?:inem|saya|aku)\s+(?:tidak|belum|nggak|gak|ga|enggak)\s+bisa\b"
                            r"[^.!?]*?\bkarena\s+(?P<why>.+)$", re.I | re.S)


def normalize_failure(body: str) -> str:
    """'Maaf, Inem tidak bisa X karena Y' -> the fixed wording 'Maaf, Inem belum bisa melakukan itu karena Y'."""
    if body.startswith(FAIL_PREFIX):
        return body
    m = _LOOSE_FAIL_RE.match(body)
    return f"{FAIL_PREFIX} {m.group('why').strip()}" if m else body


def is_confused(body: str) -> bool:
    """The model gave up on understanding: the tag, or a one-sentence 'Maaf, Inem tidak mengerti ...' (no question)."""
    body = (body or "").strip()
    if _TAG_RE.search(body):
        return True
    return bool(_CONFUSED_RE.match(body)) and len(re.findall(r"[.!]\s+\S", body)) == 0


def looks_nonsense(text: str) -> bool:
    """Keyboard mash or noise caught in code, no model needed: '???', 'asdfghjkl', 'aaaaaaa'."""
    t = (text or "").strip()
    if not t:
        return False
    if not re.search(r"[^\W_]", t):  # only punctuation / symbols
        return True
    words = re.findall(r"[^\W\d_]+", t)
    if not words:
        return False  # just numbers: may be an answer ("12")
    odd = [w for w in words if _CONSONANT_RUN.search(w) or _SAME_CHAR.search(w)]
    return len(odd) * 2 >= len(words)


def declines(body: str) -> bool:
    """A command's answer that is not 'done': didn't understand, can't do it, or asks back. No 'Yes, Master.' first."""
    b = (body or "").strip()
    return b == CONFUSED or b.startswith(FAIL_PREFIX) or bool(re.match(r"^\W*maaf\b", b, re.I)) or "?" in b


def finalize_command(body: str) -> str:
    """Body that follows the already-spoken 'Yes, Master.' (so it must not repeat it)."""
    if is_confused(body):
        return CONFUSED
    body = normalize_failure(strip_yes(body))
    return body or "Sudah, Master."


def finalize_chat(body: str) -> str:
    if is_confused(body):
        return CONFUSED
    return ensure_address(strip_yes(body))


def full_command_text(body: str) -> str:
    """What the whole command reply reads like: exactly one 'Yes, Master.' at the start."""
    return f"{YES} {finalize_command(body)}"
