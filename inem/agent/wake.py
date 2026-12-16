"""Wake word ("Mbak Inem") and stop phrase ("cukup, Inem") detection on transcribed or typed text."""
from __future__ import annotations

import re
from dataclasses import dataclass

# Tolerant to common Whisper spellings: "Mbak Inem", "Mba Inem", "Mbakinem", "Embak Inem", "Mbak Ine'm".
_MBAK = r"(?:e?mba+k?|mbk|mbok|mak)"
_INEM = r"(?:i+ne+m+|inen|inim|inam|enem|ine['’]?m)"
# Not inside a path / file name / identifier: "~/Projects/mbak-inem/x", "mbak-inem.txt", "mbak_inem".
WAKE_RE = re.compile(rf"(?<![\w/.~\-]){_MBAK}[\s,]*{_INEM}(?![\w/\-]|\.\w)", re.IGNORECASE)
STOP_RE = re.compile(rf"^\W*(?:udah\s+|sudah\s+)?cukup\W+(?:{_MBAK}\W*)?{_INEM}\W*(?:\w+\W*){{0,3}}$", re.IGNORECASE)
_FILLER_RE = re.compile(r"^\W*(?:(?:hai|hei|hey|halo|hallo|oi|eh|ok|oke|nah|tolong dong)\b\W*)*", re.IGNORECASE)


@dataclass
class WakeMatch:
    found: bool
    remainder: str = ""  # the text with the call removed (a command or question), may be ""


def _tidy(s: str) -> str:
    s = re.sub(r"\s+", " ", s).strip()
    s = re.sub(r"^[\s,.;:!?\-–—]+", "", s)
    s = re.sub(r"[\s,;:\-–—]+$", "", s)
    return s.strip()


def detect_wake(text: str) -> WakeMatch:
    m = WAKE_RE.search(text or "")
    if not m:
        return WakeMatch(False)
    before, after = text[: m.start()], text[m.end():]
    before = _FILLER_RE.sub("", before)
    rest = _tidy(f"{_tidy(before)} {after}" if _tidy(before) else after)
    # a lone punctuation or filler left over means it was only the call
    if not re.search(r"\w", rest) or _FILLER_RE.sub("", rest) == "":
        rest = ""
    return WakeMatch(True, rest)


def is_stop(text: str) -> bool:
    return bool(STOP_RE.match((text or "").strip()))
