"""The song Master is listening to, and its lyrics, for the small always-on-top window of the menu bar app.

- What plays: Spotify and Apple Music announce every start, pause and track change (distributed notifications
  "com.spotify.client.PlaybackStateChanged" / "com.apple.Music.playerInfo"; the menu bar app listens). Spotify's
  position is also read every few seconds while the window shows (AppleScript), so the highlighted line follows a
  seek; in between it is counted on from the last reading.
- The lyrics: LRCLIB (https://lrclib.net), a free lyrics database with time-stamped (LRC) lines, no account. Only
  the song's title, artist, album and length are sent. Kept in memory only, never written to disk.
"""
from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass, field
from typing import Callable

LRCLIB = "https://lrclib.net/api"
UA = "MbakInem/1.0 (local personal assistant)"
_STAMP = re.compile(r"\[(\d+):(\d+(?:[.:]\d+)?)\]")


# ---- lyrics -------------------------------------------------------------------------------------------------------
@dataclass
class Lyrics:
    lines: list[tuple[float | None, str]]  # (seconds, text); seconds None when the lyrics have no time stamps
    synced: bool
    instrumental: bool = False


def parse_lrc(text: str) -> list[tuple[float, str]]:
    """'[01:02.50] some words' -> [(62.5, 'some words')]; a line may carry several stamps; tags like [ar:] skipped."""
    out = []
    for raw in (text or "").splitlines():
        stamps = _STAMP.findall(raw)
        if not stamps:
            continue
        words = _STAMP.sub("", raw).strip()
        for m, s in stamps:
            out.append((int(m) * 60 + float(s.replace(":", ".")), words))
    return sorted(out, key=lambda x: x[0])


def _clean_title(title: str) -> str:
    """'Song - Remastered 2011' / 'Song (feat. X)' -> 'Song': how lyrics databases name it."""
    t = re.sub(r"\s+-\s+.*(remaster|version|live|edit|mix|mono|stereo|deluxe|bonus).*$", "", title, flags=re.I)
    t = re.sub(r"\s*[(\[](feat\.?|ft\.?|with|from|remaster)[^)\]]*[)\]]", "", t, flags=re.I)
    return t.strip() or title


class LrcLib:
    """Lyrics from lrclib.net. `get` is injectable for tests: get(url, params) -> (status, json)."""

    def __init__(self, get: Callable[[str, dict], tuple[int, object]] | None = None, timeout: float = 8.0):
        self._get = get or self._http
        self.timeout = timeout

    def _http(self, url: str, params: dict) -> tuple[int, object]:
        import httpx
        r = httpx.get(url, params=params, headers={"User-Agent": UA}, timeout=self.timeout)
        return r.status_code, (r.json() if r.status_code == 200 else None)

    def find(self, title: str, artist: str, album: str = "", duration: float = 0) -> Lyrics | None:
        """None: not in the database. Raises OSError-like errors (httpx) when the internet cannot be reached."""
        first_artist = re.split(r",\s+|\s+&\s+|\s+feat\.?\s+", artist or "")[0].strip()
        params = {"track_name": title, "artist_name": first_artist or artist}
        if album:
            params["album_name"] = album
        if duration:
            params["duration"] = int(round(duration))
        status, data = self._get(f"{LRCLIB}/get", params)
        if status == 200 and isinstance(data, dict):
            got = self._lyrics(data)
            if got is not None:
                return got
        status, data = self._get(f"{LRCLIB}/search", {"track_name": _clean_title(title),
                                                      "artist_name": first_artist or artist})
        if status != 200 or not isinstance(data, list):
            return None
        near = [d for d in data if isinstance(d, dict) and (not duration or abs(float(d.get("duration") or 0)
                                                                                  - duration) <= 5)]
        near.sort(key=lambda d: (not d.get("syncedLyrics"), abs(float(d.get("duration") or 0) - duration)))
        for d in near:
            got = self._lyrics(d)
            if got is not None:
                return got
        return None

    @staticmethod
    def _lyrics(d: dict) -> Lyrics | None:
        if d.get("instrumental"):
            return Lyrics([], False, instrumental=True)
        synced = parse_lrc(d.get("syncedLyrics") or "")
        if synced:
            return Lyrics(list(synced), True)
        plain = [ln.strip() for ln in (d.get("plainLyrics") or "").splitlines()]
        return Lyrics([(None, ln) for ln in plain], False) if any(plain) else None


# ---- what plays ---------------------------------------------------------------------------------------------------
@dataclass
class Track:
    app: str
    title: str
    artist: str = ""
    album: str = ""
    duration: float = 0.0

    @property
    def key(self) -> tuple[str, str]:
        return self.title.strip().lower(), self.artist.strip().lower()


def from_notification(app: str, info: dict) -> dict | None:
    """The userInfo of Spotify's / Music's playback notification -> NowPlaying.update keywords (None: an ad)."""
    def num(k):
        try:
            return float(str(info.get(k)).replace(",", "."))
        except (TypeError, ValueError):
            return None
    state = str(info.get("Player State") or "").lower()
    if ":ad:" in str(info.get("Track ID") or ""):
        return {"app": app, "state": "stopped"}  # Spotify's ads have no lyrics
    out = {"app": app, "state": state}
    if info.get("Name"):
        dur = num("Duration") if app == "Spotify" else num("Total Time")
        out.update(title=str(info["Name"]), artist=str(info.get("Artist") or ""), album=str(info.get("Album") or ""),
                   duration=(dur or 0) / 1000 if (dur or 0) > 10000 else (dur or 0))
    pos = num("Playback Position")
    if pos is not None:
        out["position"] = pos
    return out


class NowPlaying:
    """Thread-safe: notifications and the position poll write, the window's timer reads `view()`."""

    def __init__(self, source: LrcLib | None = None, clock: Callable[[], float] = time.monotonic,
                 auto_show: bool = True, hide_after_pause_s: float = 8.0, fetch_in_background: bool = True):
        self.source = source if source is not None else LrcLib()
        self.clock = clock
        self.lock = threading.RLock()
        self.track: Track | None = None
        self.state = "stopped"
        self._pos, self._pos_at = 0.0, clock()
        self._paused_at: float | None = None
        self.lyrics: dict[tuple, Lyrics | None | str] = {}  # key -> Lyrics | None (not found) | "pending" | "error"
        self.mode = "auto" if auto_show else "off"
        self.closed_key: tuple | None = None  # Master pressed × for this song
        self.hide_after_pause_s = hide_after_pause_s
        self.background = fetch_in_background
        self.attached = False  # a window shows it (the menu bar app)
        self._poller: threading.Thread | None = None
        self._stop = threading.Event()

    # -- updates --
    def update(self, app: str, state: str, title: str | None = None, artist: str = "", album: str = "",
               duration: float = 0.0, position: float | None = None):
        state = {"playing": "playing", "paused": "paused"}.get((state or "").lower(), "stopped")
        with self.lock:
            now = self.clock()
            if title:
                t = Track(app, title, artist, album, duration)
                if self.track is None or t.key != self.track.key or t.app != self.track.app:
                    self.track, self._pos, self._pos_at = t, 0.0, now
                    self._fetch(t)
                elif duration and not self.track.duration:
                    self.track.duration = duration
            elif self.track is not None and app != self.track.app and state != "playing":
                return  # another player paused: not the song on screen
            if position is not None:
                self._pos, self._pos_at = float(position), now
            elif self.state == "playing" and state != "playing":
                self._pos, self._pos_at = self._position(now), now  # freeze where it stopped
            elif self.state != "playing" and state == "playing":
                self._pos_at = now
            if state == "playing":
                self._paused_at = None
            elif self.state == "playing":
                self._paused_at = now  # shown a few seconds more; a song found already paused is not shown
            self.state = state
            if state == "stopped" and title is None:
                self.track = None

    def _position(self, now: float) -> float:
        p = self._pos + (now - self._pos_at if self.state == "playing" else 0.0)
        return min(p, self.track.duration) if self.track and self.track.duration else p

    def position(self) -> float:
        with self.lock:
            return self._position(self.clock())

    # -- lyrics --
    def _fetch(self, t: Track):
        if t.key in self.lyrics and self.lyrics[t.key] not in ("error",):
            return
        self.lyrics[t.key] = "pending"

        def work():
            try:
                got = self.source.find(t.title, t.artist, t.album, t.duration)
            except Exception as e:  # no internet, timeout, a changed API: say so in the window, never crash
                print("lyrics: lookup failed:", type(e).__name__, e)
                got = "error"
            if got != "error":
                print("lyrics:", t.app, "-",
                      "not found" if got is None else "instrumental" if got.instrumental else
                      f"{len(got.lines)} lines, {'synced' if got.synced else 'no time stamps'}")
            with self.lock:
                self.lyrics[t.key] = got
                if len(self.lyrics) > 200:
                    self.lyrics.pop(next(iter(self.lyrics)))
        if self.background:
            threading.Thread(target=work, name="inem-lyrics", daemon=True).start()
        else:
            work()

    # -- showing --
    def show(self):
        with self.lock:
            self.mode, self.closed_key = "auto", None
            if self.track is not None and self.lyrics.get(self.track.key) == "error":
                self._fetch(self.track)  # the internet may be back

    def hide(self):
        with self.lock:
            self.mode = "off"

    def close_current(self):
        """× on the window: gone for this song, back for the next one."""
        with self.lock:
            self.closed_key = self.track.key if self.track else None

    def visible(self) -> bool:
        with self.lock:
            if self.mode != "auto" or self.track is None or self.track.key == self.closed_key:
                return False
            if self.state == "playing":
                return True
            return self.state == "paused" and self._paused_at is not None \
                and self.clock() - self._paused_at < self.hide_after_pause_s

    def view(self, before: int = 1, after: int = 3) -> dict | None:
        """What the window shows now: title, artist and the lines around the one being sung
        ([(text, 'past' | 'now' | 'next')]), or None when it should not show."""
        if not self.visible():
            return None
        with self.lock:
            t = self.track
            got = self.lyrics.get(t.key)
            pos = self._position(self.clock())
            v = {"title": t.title, "artist": t.artist, "app": t.app, "lines": [], "note": "",
                 "paused": self.state != "playing"}
            if got == "pending":
                v["note"] = "Mencari lirik…"
            elif got == "error":
                v["note"] = "Lirik tidak bisa diambil (internet?)"
            elif got is None:
                v["note"] = "Lirik lagu ini tidak ditemukan"
            elif got.instrumental:
                v["note"] = "Instrumental: tanpa lirik ♪"
            else:
                v["lines"] = _around(got, pos, t.duration, before, after)
                v["note"] = "" if got.synced else "Lirik tanpa penanda waktu: barisnya perkiraan"
            return v

    # -- Spotify's position, read every few seconds while the window shows --
    def start(self, read_spotify: Callable[[], object | None], every_s: float = 3.0, idle_s: float = 15.0):
        """read_spotify() -> spotify.app.PlayerState | None. Runs in a background thread (AppleScript is slow)."""
        if self._poller is not None:
            return
        self.attached = True

        def loop():
            first = True  # once at start: a song already playing before Inem started
            while not self._stop.is_set():
                busy = self.visible() and self.track is not None and self.track.app == "Spotify"
                try:
                    st = read_spotify() if (busy or first) else None
                except Exception:
                    st = None
                if first and st is not None:
                    print("now playing at start:", getattr(st, "state", "?"), "(Spotify)")
                first = False
                if st is not None and getattr(st, "name", ""):
                    self.update("Spotify", st.state, st.name, st.artist, st.album, st.duration_s, st.position_s)
                self._stop.wait(every_s if busy else idle_s)
        self._poller = threading.Thread(target=loop, name="inem-now-playing", daemon=True)
        self._poller.start()

    def stop(self):
        self._stop.set()


def _around(ly: Lyrics, pos: float, duration: float, before: int, after: int) -> list[tuple[str, str]]:
    lines = ly.lines
    if not lines:
        return []
    if ly.synced:
        idx = -1
        for k, (at, _txt) in enumerate(lines):
            if at is not None and at <= pos + 0.25:  # a quarter second early: the line is there as it is sung
                idx = k
            else:
                break
    else:
        idx = min(len(lines) - 1, int(len(lines) * pos / duration)) if duration else 0
    lo, hi = max(0, idx - before), min(len(lines), max(idx, 0) + after + 1)
    out = []
    if idx < 0:
        out.append(("♪", "now"))
        lo, hi = 0, min(len(lines), after)
    for k in range(lo, hi):
        txt = lines[k][1] or "♪"
        out.append((txt, "now" if k == idx else "past" if k < idx else "next"))
    return out


# ---- "tampilkan lirik" / "sembunyikan lirik" ----------------------------------------------------------------------
_SHOW = re.compile(r"^(?:tolong\s+|coba\s+)?(?:tampil(?:kan|in)|munculkan|munculin|lihat(?:in|kan)?|buka(?:kan|in)?|"
                   r"kasih\s+(?:lihat|liat)|liat(?:in)?)\s+(?:jendela\s+)?lirik(?:nya)?(?:\s+(?:lagu(?:nya)?|lagu\s+ini))?"
                   r"(?:\s+(?:dong|ya|lagi|sekarang|aja|saja))*$|^lirik(?:nya)?\s+(?:lagu\s+ini\s+)?(?:dong|mana)$", re.I)
_HIDE = re.compile(r"^(?:tolong\s+|coba\s+)?(?:sembunyikan|sembunyiin|tutup(?:in)?|matikan|matiin|hilangkan|"
                   r"hilangin|singkirkan)\s+(?:jendela\s+)?lirik(?:nya)?(?:\s+lagu(?:nya)?)?"
                   r"(?:\s+(?:dong|ya|dulu|sekarang|aja|saja))*$", re.I)


def match(text: str) -> str | None:
    """'show' | 'hide' | None."""
    t = re.sub(r"^(?:mbak\s+)?inem\s*,?\s*", "", re.sub(r"[.,!?]+", " ", (text or "").lower())).strip()
    t = re.sub(r"\s+", " ", t)
    if _SHOW.match(t):
        return "show"
    if _HIDE.match(t):
        return "hide"
    return None
