"""What Inem can do with Spotify. Every method returns 'OK: <kalimat>' or 'ERROR: <alasan>' (Indonesian), so the
same text works as a tool result for the model and as a spoken reply on the fast path.

Playback itself goes through the desktop app (AppleScript) so it always plays on this Mac; the Web API is only used
to find things (search, Master's playlists, Liked Songs) and for the queue and liking a song.
"""
from __future__ import annotations

import difflib
import re
import time
import urllib.parse
from typing import Callable

from .api import NotLoggedIn, SpotifyAPI, SpotifyError
from .app import Ducker, PlayerState, SpotifyApp, mmss

KINDS = {"lagu": "track", "track": "track", "song": "track", "artis": "artist", "artist": "artist",
         "penyanyi": "artist", "band": "artist", "album": "album", "playlist": "playlist",
         "playlist_saya": "my_playlist", "my_playlist": "my_playlist", "liked": "liked", "disukai": "liked"}
LOGIN_HINT = ("Spotify belum dihubungkan ke Inem. Sekali saja, jalankan di Terminal: "
              ".venv/bin/python -m inem.spotify login.")


def _artists(item: dict) -> str:
    return ", ".join(a.get("name", "") for a in item.get("artists", []) if a)


def _norm(s: str) -> str:
    return re.sub(r"[^\w]+", " ", (s or "").lower()).strip()


def best_name_match(want: str, items: list[dict]) -> dict | None:
    """Master's playlist by (part of) its name: exact, then contains, then close spelling."""
    w = _norm(want)
    if not w:
        return None
    names = {i: _norm(p.get("name", "")) for i, p in enumerate(items)}
    for test in (lambda n: n == w, lambda n: w in n.split() or n.startswith(w), lambda n: w in n,
                 lambda n: all(x in n for x in w.split())):
        hits = [i for i, n in names.items() if n and test(n)]
        if hits:
            return items[min(hits, key=lambda i: len(names[i]))]
    close = difflib.get_close_matches(w, list(names.values()), n=1, cutoff=0.75)
    if close:
        return items[next(i for i, n in names.items() if n == close[0])]
    return None


class SpotifyService:
    def __init__(self, app: SpotifyApp, api: SpotifyAPI | None, ducker: Ducker | None = None,
                 volume_step: int = 15, sleep: Callable[[float], None] = time.sleep):
        self.app, self.api = app, api
        self.ducker = ducker or Ducker(app, 0)
        self.step = int(volume_step)
        self.sleep = sleep

    # ---- helpers -------------------------------------------------------------------------------
    def _state(self) -> PlayerState | None:
        return self.app.state()

    def _now_text(self, st: PlayerState | None) -> str:
        if not st or not st.name:
            return ""
        return f"'{st.name}' dari {st.artist}"

    def _after_change(self, old_uri: str = "", tries: int = 6) -> PlayerState | None:
        """Wait briefly for the app to switch tracks, then read what is playing."""
        st = None
        for _ in range(tries):
            self.sleep(0.4)
            st = self._state()
            if st and st.uri and st.uri != old_uri:
                break
        self.ducker.hold()  # the new song starts quiet while Inem is still listening/speaking
        return st

    def _ensure_app(self) -> str | None:
        if self.app.running():
            return None
        return None if self.app.launch() else "aplikasi Spotify tidak mau terbuka"

    def _need_api(self):
        if not self.api or not self.api.client_id or not self.api.logged_in:
            raise NotLoggedIn(LOGIN_HINT)

    # ---- tools ---------------------------------------------------------------------------------
    def now_playing(self, short: bool = False) -> str:
        st = self._state()
        if st is None:
            return "OK: Aplikasi Spotify sedang tidak dibuka, jadi tidak ada lagu yang diputar."
        if not st.name or st.state == "stopped":
            return "OK: Spotify terbuka tapi tidak sedang memutar lagu."
        if short:
            return f"OK: {'Ini' if st.playing else 'Yang sedang dijeda'} {self._now_text(st)}, album {st.album}."
        vol = self.ducker.base_volume(st.volume)
        what = "Sedang diputar" if st.playing else "Sedang dijeda"
        extra = f", menit {mmss(st.position_s)} dari {mmss(st.duration_s)}" if st.duration_s else ""
        return (f"OK: {what} {self._now_text(st)} (album {st.album}){extra}. Volume {vol}, "
                f"shuffle {'nyala' if st.shuffle else 'mati'}, repeat {'nyala' if st.repeat else 'mati'}.")

    def control(self, action: str, value: int | None = None) -> str:
        action = (action or "").strip().lower()
        self.ducker.music_command()  # Inem then listens briefly for a follow-up command
        try:
            return self._control(action, value)
        except NotLoggedIn as e:
            return f"ERROR: {e}"
        except SpotifyError as e:
            return f"ERROR: {e}"
        except PermissionError as e:
            return f"ERROR: {e}"
        except Exception as e:
            return f"ERROR: Spotify tidak merespons ({type(e).__name__}: {e})"

    def _control(self, action: str, value: int | None) -> str:
        st = self._state()
        if action in ("resume", "play"):
            err = self._ensure_app()
            if err:
                return f"ERROR: {err}"
            st = self._state()
            if st and st.playing:
                return f"OK: Musik memang sedang diputar: {self._now_text(st)}."
            self.app.play()
            st = self._after_change("__none__", tries=3)
            if st and st.playing:
                return f"OK: Musik dilanjutkan: {self._now_text(st)}."
            return "ERROR: Spotify belum punya lagu untuk dilanjutkan; sebut judul lagu atau playlist yang mau diputar"
        if st is None:
            if action == "pause":
                return "OK: Spotify memang tidak sedang memutar apa-apa."
            return "ERROR: aplikasi Spotify sedang tidak dibuka"
        if action == "pause":
            if not st.playing:
                return "OK: Musik memang sudah berhenti."
            self.app.pause()
            return "OK: Musik dijeda."
        if action in ("next", "previous"):
            if action == "next":
                self.app.next()
            else:
                if st.position_s > 3:  # Spotify's first 'previous' only rewinds the current song
                    self.app.previous()
                    self.sleep(0.3)
                self.app.previous()
            new = self._after_change(st.uri)
            return f"OK: Sekarang diputar {self._now_text(new)}." if new and new.name else "OK: Lagu diganti."
        if action == "restart":
            self.app.restart()
            if not st.playing:
                self.app.play()
            return f"OK: {self._now_text(st)} diputar ulang dari awal."
        if action in ("volume", "louder", "softer"):
            base = self.ducker.base_volume(st.volume)
            step = int(value) if value and action != "volume" else self.step
            if action == "volume":
                if value is None:
                    return f"OK: Volume Spotify sekarang {base}."
                new = int(value)
            else:
                new = base + step if action == "louder" else base - step
            new = max(0, min(100, new))
            self.ducker.set_volume(new)
            return f"OK: Volume Spotify jadi {new}."
        if action in ("shuffle_on", "shuffle_off"):
            self.app.set_shuffle(action == "shuffle_on")
            return f"OK: Shuffle {'dinyalakan' if action == 'shuffle_on' else 'dimatikan'}."
        if action in ("repeat_on", "repeat_off"):
            self.app.set_repeat(action == "repeat_on")
            return f"OK: Repeat {'dinyalakan' if action == 'repeat_on' else 'dimatikan'}."
        if action == "like":
            if not st.uri.startswith("spotify:track:"):
                return "ERROR: tidak ada lagu yang bisa disukai sekarang"
            self._need_api()
            self.api.save_to_library([st.uri])
            return f"OK: {self._now_text(st)} disimpan ke Liked Songs."
        return f"ERROR: aksi '{action}' tidak dikenal"

    def playlists(self) -> str:
        try:
            self._need_api()
            items = self.api.my_playlists()
        except (NotLoggedIn, SpotifyError) as e:
            return f"ERROR: {e}"
        if not items:
            return "OK: Master belum punya playlist di Spotify."
        names = [p.get("name", "?") for p in items]
        more = f" dan {len(names) - 30} lainnya" if len(names) > 30 else ""
        return f"OK: Master punya {len(names)} playlist: " + "; ".join(names[:30]) + more + "."

    def play(self, query: str | None = None, kind: str | None = None, queue: bool = False) -> str:
        self.ducker.music_command()
        try:
            return self._play((query or "").strip(), KINDS.get((kind or "lagu").strip().lower(), "track"), queue)
        except NotLoggedIn as e:
            return f"ERROR: {e}"
        except SpotifyError as e:
            return f"ERROR: {e}"
        except PermissionError as e:
            return f"ERROR: {e}"
        except Exception as e:
            return f"ERROR: Spotify tidak merespons ({type(e).__name__}: {e})"

    def _play(self, q: str, kind: str, queue: bool) -> str:
        if kind == "liked":
            return self._play_liked()
        if not q:
            return self.control("resume")
        if not self.api or not self.api.client_id or not self.api.logged_in:
            err = self._ensure_app()
            if not err:
                self.app.open_uri("spotify:search:" + urllib.parse.quote(q))
            return (f"ERROR: {LOGIN_HINT} Sementara ini Inem hanya bisa membuka halaman pencarian '{q}' di Spotify, "
                    "Master pilih sendiri lagunya")
        if queue:
            if kind != "track":
                return "ERROR: yang bisa ditambahkan ke antrean hanya lagu, bukan artis, album, atau playlist"
            hits = self.api.search(q, "track", 3)
            if not hits:
                return f"ERROR: lagu '{q}' tidak ditemukan di Spotify"
            t = hits[0]
            err = self._ensure_app()
            if err:
                return f"ERROR: {err}"
            try:
                self.api.queue(t["uri"])
            except SpotifyError as e:
                if e.reason != "NO_ACTIVE_DEVICE":
                    raise
                dev = self.api.computer_device()
                if not dev:
                    raise
                self.api.queue(t["uri"], dev)
            return f"OK: '{t['name']}' dari {_artists(t)} ditambahkan ke antrean, diputar setelah lagu ini."

        item, label = None, ""
        if kind in ("playlist", "my_playlist"):
            mine = self.api.my_playlists()
            item = best_name_match(q, mine)
            if item:
                label = f"playlist Master '{item.get('name')}'"
            elif kind == "my_playlist":
                names = "; ".join(p.get("name", "?") for p in mine[:15]) or "belum ada"
                return f"ERROR: tidak ada playlist Master yang bernama '{q}' (playlist Master: {names})"
        if item is None:
            search_kind = "playlist" if kind == "my_playlist" else kind
            hits = self.api.search(q, search_kind, 5)
            if not hits:
                return f"ERROR: {'lagu' if kind == 'track' else kind} '{q}' tidak ditemukan di Spotify"
            item = hits[0]
            if kind == "track":
                label = f"'{item['name']}' dari {_artists(item)}"
            elif kind == "artist":
                label = f"lagu-lagu {item['name']}"
            elif kind == "album":
                label = f"album '{item['name']}' dari {_artists(item)}"
            else:
                label = f"playlist '{item.get('name')}'"
        err = self._ensure_app()
        if err:
            return f"ERROR: {err}"
        st = self._state()
        if kind == "track" and item.get("album", {}).get("uri"):
            self.app.play_uri(item["uri"], item["album"]["uri"])  # keeps playing the album afterwards
        else:
            self.app.play_uri(item["uri"])
        new = self._after_change(st.uri if st else "")
        if not new or not new.playing:
            return f"ERROR: Spotify tidak mau memutar {label}"
        now = "" if kind == "track" else f" Sekarang: {self._now_text(new)}."
        return f"OK: Memutar {label}.{now}"

    def _play_liked(self) -> str:
        self._need_api()
        tracks = self.api.liked_tracks(50)
        if not tracks:
            return "ERROR: Liked Songs Master masih kosong"
        err = self._ensure_app()
        if err:
            return f"ERROR: {err}"
        st = self._state()
        dev = self.api.computer_device()
        self.api.play(uris=[t["uri"] for t in tracks if t.get("uri")], device_id=dev)
        new = self._after_change(st.uri if st else "")
        if not new or not new.playing:
            return "ERROR: Spotify tidak mau memutar Liked Songs"
        return f"OK: Memutar Liked Songs Master ({len(tracks)} lagu terbaru). Sekarang: {self._now_text(new)}."
