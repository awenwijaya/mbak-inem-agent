"""Remove Inem's own words from a transcript heard while she was talking.

Used for the wake reply ("Yes Master, ada yang bisa Inem bantu?"): the mic stays open so Master can say
the command right away; whatever the mic picked up of her voice is aligned against the text she spoke and
removed, and only Master's words are kept.
"""
from __future__ import annotations

import difflib
import re

_WORD = re.compile(r"[\w'’]+", re.UNICODE)
_CALL_WORDS = {"mbak", "mba", "inem", "master", "nggih", "ya", "iya", "yes"}


def _norm(w: str) -> str:
    return re.sub(r"[^a-z0-9]", "", w.lower())


def _similar(a: str, b: str) -> bool:
    return a == b or (len(a) >= 3 and len(b) >= 3 and difflib.SequenceMatcher(None, a, b).ratio() >= 0.75)


def strip_echo(heard: str, spoken: str) -> str:
    """Return the part of `heard` that is not Inem's own `spoken` text (may be "")."""
    words = [(m.group(0), m.start(), m.end()) for m in _WORD.finditer(heard)]
    if not words:
        return ""
    ref = [_norm(w) for w in _WORD.findall(spoken)]
    # map each heard word onto the reference word it sounds like (Whisper spells echoes a bit differently)
    mapped = []
    for w, _, _ in words:
        n = _norm(w)
        mapped.append(next((r for r in ref if _similar(n, r)), "\x00" + n))
    sm = difflib.SequenceMatcher(None, ref, mapped, autojunk=False)
    blocks = [b for b in sm.get_matching_blocks() if b.size]
    total = sum(b.size for b in blocks)
    drop: set[int] = set()
    for b in blocks:
        edge = b.b == 0 or b.b + b.size == len(words)
        if b.size >= 2 or edge or total >= 3:
            drop.update(range(b.b, b.b + b.size))
    keep = [i for i in range(len(words)) if i not in drop]
    if not keep:
        return ""
    # keep Master's words with their original punctuation between them
    start, end = words[keep[0]][1], words[keep[-1]][2]
    pieces, prev_end = [], None
    for i in keep:
        w, s, e = words[i]
        if prev_end is not None:
            gap = heard[prev_end:s]
            pieces.append(gap if (i - 1) in keep else " ")
        pieces.append(w)
        prev_end = e
    out = "".join(pieces).strip(" ,.;:-")
    if all(_norm(w) in _CALL_WORDS for w in _WORD.findall(out)):
        return ""  # a scrap of her cut-off voice that Whisper heard as "Mbak"/"Inem"/"Master"
    return out if len(re.sub(r"\W", "", out)) >= 2 else ""


class BargeIn:
    """Notice Master talking over Inem's wake reply, so she can stop and listen.

    We know her exact loudness over time (the envelope of the audio she is playing). The first loud frames
    calibrate how strongly her voice leaks from the speakers into the mic; after that, mic level well above
    "her voice × leak" while the VAD hears speech means someone else is talking. With headphones the leak is
    ~0, so any speech counts.
    """

    def __init__(self, env: list[float], frame_s: float, t_play: float, noise: float = 0.003,
                 ratio: float = 1.5, latency: float = 0.08, need_frames: int = 5, calib_frames: int = 8):
        self.env, self.frame_s, self.t_play = env, frame_s, t_play
        self.noise, self.ratio, self.latency = noise, ratio, latency
        self.need, self.calib_frames = need_frames, calib_frames
        self.ratios: list[float] = []
        self.hits = 0
        self.fired = False

    def expected(self, t: float) -> float:
        i = int((t - self.t_play - self.latency) / self.frame_s)
        lo, hi = max(0, i - 3), min(len(self.env), i + 4)
        return max(self.env[lo:hi]) if 0 <= i and lo < hi else 0.0

    def feed(self, rms: float, prob: float, t: float) -> bool:
        """Feed one mic frame; True once (when Master starts talking over her)."""
        if self.fired or t < self.t_play:
            return False
        if (t - self.t_play - self.latency) / self.frame_s >= len(self.env) - 2:
            return False  # her sentence is over: nothing to interrupt
        exp = self.expected(t)
        if len(self.ratios) < self.calib_frames:
            if exp > 0.3:
                self.ratios.append(rms / exp)
            if len(self.ratios) < self.calib_frames:
                return False
        leak = max(self.ratios)  # strongest leak seen: few false stops (tuned with timing jitter)
        if prob >= 0.5 and rms > self.ratio * leak * max(exp, 0.15) + 3 * self.noise + 0.003:
            self.hits += 1
        else:
            self.hits = 0
        if self.hits >= self.need:
            self.fired = True
        return self.fired
