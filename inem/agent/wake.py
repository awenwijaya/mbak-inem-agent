"""Wake word ("Mbak Inem" or "Inem") and stop phrase ("cukup, Inem") detection on transcribed or typed text.

"Mbak Inem" counts anywhere in the sentence. A bare "Inem" counts when it is used to address her: at the start
("Inem, buka Chrome", "Halo Inem ...") or at the end ("buka Chrome, Inem"), not when someone talks *about* her
in the middle of a sentence ("tadi Inem bilang ...").
"""
from __future__ import annotations

import re
from dataclasses import dataclass

# Tolerant to common Whisper spellings: "Mbak Inem", "Mba Inem", "Mbakinem", "Embak Inem", "Mbak Ine'm".
_MBAK = r"(?:e?mba+k?|mbk|mbok|mak)"
_INEM = r"(?:i+ne+m+|inen|inim|inam|enem|ine['’]?m)"
# Not inside a path / file name / identifier: "~/Projects/mbak-inem/x", "mbak-inem.txt", "mbak_inem".
WAKE_RE = re.compile(rf"(?<![\w/.~\-]){_MBAK}[\s,]*{_INEM}(?![\w/\-]|\.\w)", re.IGNORECASE)
STOP_RE = re.compile(rf"^\W*(?:udah\s+|sudah\s+)?cukup\W+(?:{_MBAK}\W*)?{_INEM}\W*(?:\w+\W*){{0,3}}$", re.IGNORECASE)
_FILLERS = r"(?:hai|hei|hey|halo|hallo|oi|eh|ok|oke|nah|tolong dong|ya|yuk)"
_FILLER_RE = re.compile(rf"^\W*(?:{_FILLERS}\b\W*)*", re.IGNORECASE)
_INEM_BARE = r"(?:(?:bu|ibu|yu|dik|dek)\s+)?(?:i+ne+m+|ine['’]?m)"  # strict spelling when said without "Mbak"
_END_WORD = r"(?![\w/\-]|\.\w)"
BARE_START_RE = re.compile(rf"^\W*(?:{_FILLERS}\W+)*{_INEM_BARE}{_END_WORD}", re.IGNORECASE)
BARE_END_RE = re.compile(rf"(?:^|(?<=[\s,]))(?<![/.~\-]){_INEM_BARE}[\s.!?…]*$", re.IGNORECASE)
# Only the call and nothing else ("Inem?"): Whisper often spells a lone call "Innen.", "Inen." or "Inim."
# Those count only as the WHOLE utterance. Never "Enem."/"Enam."/"Ini." (Whisper's usual guesses on noise).
_INEM_LOOSE = r"(?:i+n+e+[mn]+|i+n+[ia]+m+)"
LONE_CALL_RE = re.compile(rf"^\W*(?:{_FILLERS}\W+)*(?:(?:{_MBAK}|bu|ibu|yu|dik|dek)[\s,]*)?{_INEM_LOOSE}\W*$", re.IGNORECASE)


@dataclass
class WakeMatch:
    found: bool
    remainder: str = ""  # the text with the call removed (a command or question), may be ""


def _tidy(s: str) -> str:
    s = re.sub(r"\s+", " ", s).strip()
    s = re.sub(r"^[\s,.;:!?\-–—]+", "", s)
    s = re.sub(r"[\s,;:\-–—]+$", "", s)
    return s.strip()


_LEAD_CALL_RE = re.compile(rf"^\W*(?:{_FILLERS}\W+)*(?:{_MBAK}[\s,]*{_INEM}|{_INEM_BARE}){_END_WORD}\W*", re.IGNORECASE)
_TAIL_CALL_RE = re.compile(rf"[\s,]*(?<![\w/.~\-])(?:{_MBAK}[\s,]*{_INEM}|{_INEM_BARE})[\s.!?…]*$", re.IGNORECASE)


def _strip_repeated_calls(rest: str) -> str:
    """Master called twice (often because loud music hid the first call): the extra calls are not a request."""
    for _ in range(4):
        new = _tidy(_TAIL_CALL_RE.sub("", _LEAD_CALL_RE.sub("", rest)))
        if new == rest:
            break
        rest = new
    return rest


def detect_wake(text: str) -> WakeMatch:
    text = text or ""
    if is_stop(text):
        return WakeMatch(False)  # "cukup, Inem" sends her to standby, it never wakes her
    m = WAKE_RE.search(text) or BARE_START_RE.search(text) or BARE_END_RE.search(text)
    if not m:
        return WakeMatch(bool(LONE_CALL_RE.match(text)))
    before, after = text[: m.start()], text[m.end():]
    before = _FILLER_RE.sub("", before)
    rest = _tidy(f"{_tidy(before)} {after}" if _tidy(before) else after)
    rest = _strip_repeated_calls(rest)  # "Mbak Inem. Mbak Inem." / "Inem, Inem, buka Chrome"
    # a lone punctuation or filler left over means it was only the call
    if not re.search(r"\w", rest) or _FILLER_RE.sub("", rest) == "":
        rest = ""
    return WakeMatch(True, rest)


def is_stop(text: str) -> bool:
    return bool(STOP_RE.match((text or "").strip()))
