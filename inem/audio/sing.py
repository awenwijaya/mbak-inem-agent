"""Inem sings: her own voice (macOS `say`, Damayanti) set to a melody, 100% local, nothing downloaded.

How a song is made:
1. the lyrics are cut into syllables (Indonesian rules: ba-ngun, ma-ta-ha-ri, pan-tai);
2. ONE `say` call speaks every syllable at roughly its note (embedded [[pbas]] pitch commands, [[pmod 0]] = no
   speech melody), with silences between them, and that recording is cut at the silences;
3. each syllable is set exactly on its note and stretched to its length by TD-PSOLA (pitch-synchronous
   overlap-add: the vowel is held like a sung note, the voice's own sound is kept), with a light vibrato;
4. a soft music-box tone doubles the melody, so the tune is easy to follow.
The result is cached as a .wav (data/songs), so a song she knows plays at once the next time.

Songs: melodies that are free to use (public domain) with lyrics written for Inem, a birthday song with any name,
and songs Inem writes herself (the model writes the words, the melody is made here). Other people's songs (still
under copyright) are not sung: Spotify can play them.
"""
from __future__ import annotations

import hashlib
import math
import random
import re
import subprocess
import tempfile
import wave
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

SR = 22050
VERSION = "1"  # part of the cache key: bump when the sound changes
NOTE_RE = re.compile(r"^([A-G])([#b]?)(-?\d)$")
_SEMI = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
# [[pbas N]] -> Hz for Damayanti (measured 2026-12-23 with [[pmod 0]]); between points: interpolated
PBAS_HZ = ((38, 150.0), (40, 163.0), (45, 225.0), (50, 277.0), (55, 337.0), (62, 400.0))
LOW_HZ, HIGH_HZ = 150.0, 410.0  # what her voice reaches well


def midi_of(note: str) -> int:
    m = NOTE_RE.match(note)
    if not m:
        raise ValueError(f"not a note: {note}")
    return 12 * (int(m[3]) + 1) + _SEMI[m[1]] + {"#": 1, "b": -1, "": 0}[m[2]]


def hz(midi: float) -> float:
    return 440.0 * 2 ** ((midi - 69) / 12)


def pbas_for(f: float) -> int:
    xs, ys = [p for p, _ in PBAS_HZ], [h for _, h in PBAS_HZ]
    return int(round(float(np.interp(f, ys, xs))))


@dataclass
class Note:
    syl: str          # "" = rest
    midi: int | None  # None = rest
    beats: float


@dataclass
class Song:
    title: str
    bpm: float
    notes: list[Note]
    lyrics: str = ""
    shift: int = field(default=0)  # semitones, set by fit()

    @property
    def seconds(self) -> float:
        return sum(n.beats for n in self.notes) * 60.0 / self.bpm

    def key(self, voice: str) -> str:
        spec = f"{VERSION}|{voice}|{self.bpm}|{self.shift}|" + " ".join(f"{n.syl}/{n.midi}/{n.beats}" for n in self.notes)
        return hashlib.sha1(spec.encode()).hexdigest()[:16]


def parse(title: str, spec: str, bpm: float) -> Song:
    """'Se/G4/.75 la/G4/.25 ...' one line of lyrics per text line; '-/R/1' is a rest."""
    notes, lines = [], []
    for line in spec.strip().splitlines():
        words = []
        for tok in line.split():
            syl, note, beats = tok.split("/")
            notes.append(Note("" if note == "R" else syl, None if note == "R" else midi_of(note), float(beats)))
            if note != "R":
                words.append(syl)
        lines.append(_join(words))
    return Song(title, bpm, notes, "\n".join(lines))


def _join(syls: list[str]) -> str:
    """Syllables back to words: a syllable written '+la' belongs to the word before it."""
    out = ""
    for s_ in syls:
        if s_.startswith("+"):
            out += s_[1:]
        else:
            out += (" " if out else "") + s_
    return out


# ---- songs Inem knows (melodies in the public domain, lyrics written for Inem) ------------------------------------
# "+" glues a syllable to the one before it: "Se +la +mat" = "Selamat"
_BIRTHDAY = """Se/G4/.75 +la/G4/.25 +mat/A4/1 u/G4/.5 +lang/G4/.5 ta/C5/1 +hun/B4/2
Se/G4/.75 +la/G4/.25 +mat/A4/1 u/G4/.5 +lang/G4/.5 ta/D5/1 +hun/C5/2
Se/G4/.75 +la/G4/.25 +mat/G5/1 u/E5/.5 +lang/E5/.5 ta/C5/1 +hun/B4/1 {NAME}
Se/F5/.75 +la/F5/.25 +mat/E5/1 u/C5/.5 +lang/C5/.5 ta/D5/1 +hun/C5/2"""
# Twinkle Twinkle Little Star's melody (18th century), Indonesian words by Inem
_BINTANG = """Bin/C4/1 +tang/C4/1 ke/G4/1 +lip/G4/1 di/A4/1 la/A4/1 +ngit/G4/2
Te/F4/1 +rang/F4/1 ma/E4/1 +lam/E4/1 yang/D4/1 se/D4/1 +pi/C4/2
Ting/G4/1 +gi/G4/1 ting/F4/1 +gi/F4/1 di/E4/1 a/E4/1 +tas/D4/2
Ba/G4/1 +gai/G4/1 in/F4/1 +tan/F4/1 ber/E4/1 +ki/E4/1 +lau/D4/2
Bin/C4/1 +tang/C4/1 ke/G4/1 +lip/G4/1 di/A4/1 la/A4/1 +ngit/G4/2
Te/F4/1 +rang/F4/1 ma/E4/1 +lam/E4/1 yang/D4/1 se/D4/1 +pi/C4/2"""
# Frere Jacques' melody (18th century), Indonesian words by Inem
_YAKUB = """Ba/C4/1 +pak/D4/1 Ya/E4/1 +kub/C4/1 Ba/C4/1 +pak/D4/1 Ya/E4/1 +kub/C4/1
Ma/E4/1 +sih/F4/1 ti/G4/1 +dur/G4/1 Ma/E4/1 +sih/F4/1 ti/G4/1 +dur/G4/1
A/G4/.5 +yo/A4/.5 ba/G4/.5 +ngun/F4/.5 pa/E4/1 +gi/C4/1 Ma/G4/.5 +ta/A4/.5 +ha/G4/.5 +ri/F4/.5 ter/E4/1 +bit/C4/1
Ding/C4/1 dang/G3/1 dong/C4/2 Ding/C4/1 dang/G3/1 dong/C4/2"""

SONGS = {
    "selamat ulang tahun": ("Selamat Ulang Tahun", _BIRTHDAY, 100.0,
                            ("ulang tahun", "ultah", "happy birthday", "birthday", "selamat ulang tahun")),
    "bintang kelip": ("Bintang Kelip", _BINTANG, 96.0, ("bintang kelip", "bintang", "twinkle", "twinkle twinkle")),
    "bapak yakub": ("Bapak Yakub", _YAKUB, 104.0, ("bapak yakub", "pak yakub", "yakub", "frere jacques",
                                                   "frère jacques", "brother john")),
}


def find_song(name: str) -> str | None:
    n = re.sub(r"\s+", " ", (name or "").lower()).strip(" .!?")
    n = re.sub(r"^(?:lagu|lagunya)\s+", "", n)
    if not n:
        return None
    for key, (_t, _s, _b, aliases) in SONGS.items():
        if n == key or any(a == n or re.search(rf"\b{re.escape(a)}\b", n) for a in aliases):
            return key
    return None


def known_song(key: str, name: str = "") -> Song:
    title, spec, bpm, _ = SONGS[key]
    if "{NAME}" in spec:
        spec = spec.replace("{NAME}", _name_notes(name or "Master"))
        if name:
            title = f"{title}, {name}"
    return fit(parse(title, spec, bpm))


def _name_notes(name: str) -> str:
    """The birthday name on the last two beats of line 3 (A4): its syllables share them."""
    syls = [s_ for w in name.split()[:3] for s_ in _glued(w)] or ["Mas", "+ter"]
    syls = syls[:6]
    each = round(2.0 / len(syls), 3)
    return " ".join(f"{s_}/A4/{each}" for s_ in syls)


def _glued(word: str) -> list[str]:
    parts = syllables(word)
    return [parts[0][:1].upper() + parts[0][1:]] + ["+" + p for p in parts[1:]] if parts else []


def fit(song: Song) -> Song:
    """Move the whole song up or down (whole semitones) into what her voice reaches well."""
    ms = [n.midi for n in song.notes if n.midi is not None]
    if not ms:
        return song
    lo, hi = min(ms), max(ms)
    best = None
    for shift in range(-24, 13):
        a, b = hz(lo + shift), hz(hi + shift)
        miss = max(0.0, 12 * math.log2(LOW_HZ / a)) + max(0.0, 12 * math.log2(b / HIGH_HZ))
        mid = abs(12 * math.log2(math.sqrt(a * b) / 235.0))  # around her speaking voice
        cand = (miss, mid, shift)
        if best is None or cand < best:
            best = cand
    song.shift = best[2]
    return song


# ---- Indonesian syllables -------------------------------------------------------------------------------------
_V = "aiueo"
_DIGRAPH = ("ng", "ny", "sy", "kh")


def _units(word: str) -> list[str]:
    out, i = [], 0
    while i < len(word):
        two = word[i:i + 2]
        if two in _DIGRAPH and not (two == "ng" and i + 2 < len(word) and word[i + 2] == "g"):
            out.append(two)
            i += 2
        else:
            out.append(word[i])
            i += 1
    return out


def syllables(word: str) -> list[str]:
    """'bangun' -> ['ba', 'ngun'], 'matahari' -> ['ma', 'ta', 'ha', 'ri'], 'pantai' -> ['pan', 'tai']."""
    w = re.sub(r"[^a-z]", "", (word or "").lower().replace("é", "e"))
    if not w:
        return []
    u = _units(w)
    vow = [i for i, x in enumerate(u) if x in _V]
    if not vow:
        return [w]
    # diphthongs at the end of a word count as one vowel: pan-tai, pu-lau, ka-lau
    if len(vow) >= 2 and vow[-1] == len(u) - 1 and vow[-2] == vow[-1] - 1 and u[vow[-2]] + u[vow[-1]] in (
            "ai", "au", "oi", "ei"):
        vow = vow[:-1]
    cuts = []
    for a, b in zip(vow, vow[1:]):
        gap = b - a - 1  # consonants between two vowels
        cuts.append(a + 1 if gap <= 1 else a + 1 + (gap - 1))  # V-CV, VC-CV, VCC-CV
    out, start = [], 0
    for c in cuts:
        out.append("".join(u[start:c]))
        start = c
    out.append("".join(u[start:]))
    return [x for x in out if x]


# ---- songs Inem writes herself (the words come from the model) --------------------------------------------------
SCALE = [0, 2, 4, 5, 7, 9, 11]


def compose(title: str, lyrics: str, seed: str | None = None) -> Song:
    """A simple, singable melody for any lyrics: stepwise in C major, each line ending on a resting note."""
    lines = [re.sub(r"\s+", " ", l).strip(" ,.") for l in re.split(r"[\n/]+", lyrics or "") if l.strip(" ,.")][:8]
    if not lines:
        raise ValueError("liriknya kosong")
    sung_lines = []
    rnd = random.Random(seed or (title + lyrics))
    endings = [4, 0, 2, 0, 4, 1, 2, 0]  # scale degrees: G, C, E, C, G, D, E, C (C4 = degree 0)
    starts = [2, 4, 5, 2, 2, 4, 5, 4]
    spec = []
    for li, line in enumerate(lines):
        syls = [s_ if k == 0 else "+" + s_ for w in line.split() for k, s_ in enumerate(syllables(w))][:14]
        syls = [x for x in syls if x.strip("+")]
        if not syls:
            continue
        end = endings[li % len(endings)]
        deg = starts[li % len(starts)]
        toks = []
        n = len(syls)
        for k, syl in enumerate(syls):
            if k == n - 1:
                deg = end
            elif k == n - 2:
                deg = end + (1 if deg > end else -1) if abs(deg - end) > 1 else deg
            elif k:
                deg = max(0, min(9, deg + rnd.choice((-1, -1, 1, 1, 2, -2, 0))))
            octv, idx = divmod(deg, 7)
            midi = 60 + 12 * octv + SCALE[idx]
            beats = 1.5 if k == n - 1 else (1.0 if k == n - 2 and n > 4 else 0.5)
            toks.append(f"{syl}/{_note_name(midi)}/{beats}")
        toks.append("-/R/.5")
        spec.append(" ".join(toks))
        sung_lines.append(line)
    song = fit(parse(title or "Lagu Inem", "\n".join(spec), 104.0))
    song.lyrics = "\n".join(sung_lines)  # as written (the syllables are lower case)
    return song


def _note_name(midi: int) -> str:
    names = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
    return f"{names[midi % 12]}{midi // 12 - 1}"


# ---- sound ------------------------------------------------------------------------------------------------------
def _read_wav(path: Path) -> np.ndarray:
    with wave.open(str(path)) as w:
        x = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768.0
        if w.getnchannels() > 1:
            x = x.reshape(-1, w.getnchannels()).mean(axis=1)
    return x


def _write_wav(path: Path, x: np.ndarray):
    y = np.clip(x, -1, 1)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes((y * 32767).astype(np.int16).tobytes())


def segments(x: np.ndarray, thr: float = 0.012, min_gap: float = 0.12) -> list[tuple[int, int]]:
    """Where the syllables are in one recording: stretches of sound between silences."""
    h = int(0.01 * SR)
    n = len(x) // h
    e = np.sqrt(np.mean(x[:n * h].reshape(n, h) ** 2, axis=1)) if n else np.zeros(0)
    segs, start, gap = [], None, 0
    for k, on in enumerate(e > thr):
        if on:
            start = k if start is None else start
            gap = 0
        elif start is not None:
            gap += 1
            if gap * 0.01 >= min_gap:
                segs.append((start * h, (k - gap + 1) * h))
                start, gap = None, 0
    if start is not None:
        segs.append((start * h, len(x)))
    return [(a, b) for a, b in segs if b - a >= int(0.04 * SR)]


def _period(x: np.ndarray, center: int, guess: float) -> float | None:
    """The voice's period (samples) around `center`, looked for near `guess` (no octave mistakes)."""
    n = int(guess * 2.5)
    a = max(0, center - n)
    s_ = x[a:a + 2 * n]
    if len(s_) < 2 * n or np.sqrt(np.mean(s_ ** 2)) < 0.01:
        return None
    s_ = s_ - s_.mean()
    lo, hi = int(guess * 0.7), int(guess * 1.35) + 1
    m = len(s_) - hi
    if m <= 0:
        return None
    ac = np.array([np.dot(s_[:m], s_[t:t + m]) for t in range(lo, hi)])
    k = int(np.argmax(ac))
    norm = math.sqrt(np.dot(s_[:m], s_[:m]) * np.dot(s_[lo + k:lo + k + m], s_[lo + k:lo + k + m])) or 1.0
    if ac[k] / norm < 0.5:
        return None
    if 0 < k < len(ac) - 1:  # parabolic peak: sub-sample period
        y0, y1, y2 = ac[k - 1], ac[k], ac[k + 1]
        d = (y0 - y2) / (2 * (y0 - 2 * y1 + y2)) if (y0 - 2 * y1 + y2) else 0.0
        return lo + k + float(np.clip(d, -1, 1))
    return float(lo + k)


def _marks(x: np.ndarray, f_guess: float) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Pitch marks over a syllable: (positions, periods, voiced?). Unvoiced parts get marks every 5 ms."""
    guess = SR / f_guess
    pos, per, voi = [], [], []
    t = 0.0
    while t < len(x):
        p = _period(x, int(t), guess)
        if p is not None:
            a, b = int(t), int(min(len(x), t + p))
            if b > a:  # snap to the period's peak, so grains line up
                t = a + int(np.argmax(x[a:b])) if not pos or not voi[-1] else t
            pos.append(int(t))
            per.append(p)
            voi.append(True)
            t += p
        else:
            pos.append(int(t))
            per.append(0.005 * SR)
            voi.append(False)
            t += 0.005 * SR
    return np.array(pos), np.array(per), np.array(voi)


def psola(x: np.ndarray, f_in: float, f_out: float, length: int, vibrato: bool = True) -> np.ndarray:
    """The syllable sung on pitch f_out for `length` samples: the voiced part (the vowel) is held, the consonants
    keep their own length."""
    pos, per, voi = _marks(x, f_in)
    if not voi.any():
        y = np.zeros(length, np.float32)
        y[:min(length, len(x))] = x[:length]
        return y
    v_idx = np.where(voi)[0]
    a, b = int(pos[v_idx[0]]), int(pos[v_idx[-1]] + per[v_idx[-1]])
    head, tail = a, max(0, len(x) - b)
    room = length - head - tail
    if room < (b - a) * 0.25:  # a short note: everything shrinks alike
        head, tail = int(head * length / len(x)), int(tail * length / len(x))
        room = max(1, length - head - tail)
    out = np.zeros(length + int(2 * SR / 60), np.float32)
    t_out = 0.0
    while t_out < length:
        if t_out < head:
            t_in = t_out * a / max(1, head) if head else 0.0
        elif t_out < head + room:
            t_in = a + (t_out - head) * (b - a) / room
        else:
            t_in = b + (t_out - head - room) * tail / max(1, length - head - room) if tail else b
        k = int(np.argmin(np.abs(pos - t_in)))
        p_in = per[k]
        if voi[k]:
            vib = 1.0 + (0.012 * math.sin(2 * math.pi * 5.5 * t_out / SR) if vibrato and t_out > 0.25 * SR else 0.0)
            step = SR / (f_out * vib)
        else:
            step = p_in
        half = int(p_in)
        c = int(pos[k])
        g0, g1 = max(0, c - half), min(len(x), c + half)
        grain = x[g0:g1] * np.hanning(2 * half)[half - (c - g0):half + (g1 - c)]
        if voi[k]:
            grain = grain * min(1.0, step / p_in)  # more overlap (higher note) must not get louder
        o = int(t_out) - (c - g0)
        if o >= 0:
            out[o:o + len(grain)] += grain[:max(0, len(out) - o)]
        t_out += step
    y = out[:length]
    fade_in, fade_out = min(len(y), int(0.008 * SR)), min(len(y), int(0.04 * SR))
    if fade_in:
        y[:fade_in] *= np.linspace(0, 1, fade_in)
    if fade_out:
        y[-fade_out:] *= np.linspace(1, 0, fade_out)
    return y


def music_box(f: float, length: int) -> np.ndarray:
    t = np.arange(length) / SR
    tone = np.sin(2 * np.pi * f * t) + 0.3 * np.sin(4 * np.pi * f * t) + 0.08 * np.sin(6 * np.pi * f * t)
    return (tone * np.exp(-t * 3.0) * np.minimum(1.0, t / 0.005)).astype(np.float32)


class Singer:
    def __init__(self, voice: str = "Damayanti", cache_dir: str | Path = "data/songs", runner=None,
                 accompany: bool = True):
        self.voice = voice
        self.cache = Path(cache_dir)
        self.accompany = accompany
        self._run = runner or (lambda args: subprocess.run(args, check=True, capture_output=True, timeout=60))
        self.last: tuple[str, str, str] | None = None  # (wav, title, lyrics) of the song just made, to be played

    def _say(self, text: str, path: Path):
        self._run(["say", "-v", self.voice, "-r", "105", "-o", str(path), "--file-format=WAVE",
                   f"--data-format=LEI16@{SR}", text])

    def _syllable_sounds(self, items: list[tuple[str, int]], d: Path) -> list[np.ndarray]:
        """One `say` call for every (syllable, pbas), cut at the silences; one call each if that cut goes wrong."""
        text = "[[pmod 0]] " + " ".join(f"[[pbas {pb}]] {syl} [[slnc 260]]" for syl, pb in items)
        path = d / "all.wav"
        self._say(text, path)
        x = _read_wav(path)
        segs = segments(x)
        if len(segs) == len(items):
            return [x[a:b] for a, b in segs]
        out = []
        for k, (syl, pb) in enumerate(items):
            p = d / f"s{k}.wav"
            self._say(f"[[pmod 0]] [[pbas {pb}]] {syl}", p)
            y = _read_wav(p)
            sg = segments(y)
            out.append(y[sg[0][0]:sg[-1][1]] if sg else y)
        return out

    def render(self, song: Song) -> Path:
        self.cache.mkdir(parents=True, exist_ok=True)
        dest = self.cache / f"{song.key(self.voice)}.wav"
        if dest.exists():
            return dest
        sung = [n for n in song.notes if n.midi is not None and n.syl]
        items = list(dict.fromkeys((self._spoken(n.syl), pbas_for(hz(n.midi + song.shift))) for n in sung))
        with tempfile.TemporaryDirectory(prefix="inem-sing-") as td:
            sounds = dict(zip(items, self._syllable_sounds(items, Path(td))))
        spb = 60.0 / song.bpm
        total = int(song.seconds * SR) + SR
        voice = np.zeros(total, np.float32)
        band = np.zeros(total, np.float32)
        t = 0
        for n in song.notes:
            length = int(n.beats * spb * SR)
            if n.midi is not None and n.syl:
                f = hz(n.midi + song.shift)
                pb = pbas_for(f)
                x = sounds[(self._spoken(n.syl), pb)]
                f_in = float(np.interp(pb, [p for p, _ in PBAS_HZ], [h for _, h in PBAS_HZ]))
                y = psola(x, f_in, f, max(int(0.06 * SR), length - int(0.015 * SR)))
                voice[t:t + len(y)] += y[:max(0, total - t)]
                if self.accompany:
                    tone = music_box(f * 2, min(length + int(0.4 * SR), total - t))
                    band[t:t + len(tone)] += tone
            t += length
        peak = float(np.max(np.abs(voice))) or 1.0
        mix = voice / peak * 0.85 + (band / (float(np.max(np.abs(band))) or 1.0) * 0.12 if self.accompany else 0)
        mix = mix[:t + int(0.5 * SR)]
        tmp = dest.with_suffix(".tmp.wav")
        _write_wav(tmp, mix / max(1.0, float(np.max(np.abs(mix)))) * 0.95)
        tmp.replace(dest)
        return dest

    @staticmethod
    def _spoken(syl: str) -> str:
        return syl.lstrip("+").lower()

    def make(self, song: Song) -> str:
        """Render (or take from the cache) and keep it as the song to play next. Returns the 'OK:' line."""
        path = self.render(song)
        self.last = (str(path), song.title, song.lyrics)
        return f"OK: lagu '{song.title}' siap Inem nyanyikan ({song.seconds:.0f} detik)."

    def take(self) -> tuple[str, str, str] | None:
        got, self.last = self.last, None
        return got


def repertoire() -> str:
    return ", ".join(t for t, _s, _b, _a in SONGS.values())


# ---- "nyanyi dong", "nyanyikan selamat ulang tahun untuk Budi": run in code, no model --------------------------
_SING = re.compile(r"^(?:(?:ayo|yuk|coba|tolong|mbak|inem|bisa|boleh|sekarang)\s+)*"
                   r"(?:nyanyi|nyanyiin|nyanyikan|bernyanyi|menyanyi|menyanyikan|sing|sing\s+a\s+song)"
                   r"(?:\s+(?:dong|ya|deh|sih|lagi|aja|saja|sekarang|sebuah|satu|lagu|buat\s+(?:aku|saya|master)|"
                   r"untuk\s+(?:aku|saya|master)|untukku))*(?:\s+(?P<rest>.+?))?$")
_FOR = re.compile(r"\s+(?:untuk|buat|bagi|ke)\s+(?P<name>[a-z][a-z .'-]{0,40})$")
_FILLER = re.compile(r"\s+(?:dong|ya|deh|sih|aja|saja|lagi)$")
_SELF = {"aku", "saya", "master", "gue", "gw", "ku"}


def match(text: str) -> tuple[str, str] | None:
    """('', '') = any song she knows; (song key, name for a birthday song); None = not this, or a song she has to
    write (lyrics about something) or doesn't know: the model's job."""
    t = re.sub(r"[.,!?¿\"“”]+", " ", (text or "").lower())
    t = re.sub(r"\s+", " ", t).strip()
    m = _SING.match(t)
    if not m:
        return None
    rest = (m["rest"] or "").strip()
    while rest and _FILLER.search(rest):
        rest = _FILLER.sub("", rest).strip()
    if not rest:
        return "", ""
    name = ""
    f = _FOR.search(" " + rest)
    if f:
        name = f["name"].strip()
        rest = (" " + rest)[:f.start()].strip()
        name = "" if name in _SELF else name.title()
    key = find_song(rest) if rest else None
    if key is None:
        return None
    return key, name


class Repertoire:
    """Which song next when Master just says "nyanyi dong" (and "nyanyi lagi" gives another one)."""

    def __init__(self):
        self.n = 0

    def next(self) -> str:
        keys = [k for k in SONGS if k != "selamat ulang tahun"]
        key = keys[self.n % len(keys)]
        self.n += 1
        return key
