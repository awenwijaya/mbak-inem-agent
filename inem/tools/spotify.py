"""Spotify tools for the model (the same SpotifyService also powers the no-model fast path)."""
from __future__ import annotations

from .base import Tool, params, s

ACTIONS = ["pause", "resume", "next", "previous", "restart", "volume", "louder", "softer", "shuffle_on",
           "shuffle_off", "repeat_on", "repeat_off", "like"]


def make_spotify_tools(svc) -> list[Tool]:
    def v_play(a):
        kind = (a.get("kind") or "lagu").lower()
        if kind not in ("lagu", "artis", "album", "playlist", "playlist_saya", "liked"):
            raise ValueError(f"kind '{kind}' tidak dikenal")

    def v_control(a):
        if a.get("action") not in ACTIONS:
            raise ValueError(f"action harus salah satu dari {', '.join(ACTIONS)}")
        if a.get("value") is not None:
            int(a["value"])

    return [
        Tool("spotify_play",
             "Putar musik di Spotify Master: cari lalu putar lagu, artis, album, atau playlist; putar Liked Songs; "
             "atau tambahkan lagu ke antrean (queue=true). Tanpa query = lanjutkan musik.",
             params([], query=s("judul lagu (boleh + nama penyanyi), nama artis, album, atau playlist"),
                    kind={"type": "string", "enum": ["lagu", "artis", "album", "playlist", "playlist_saya", "liked"],
                          "description": "lagu (default); artis = lagu-lagu penyanyi itu; playlist_saya = playlist "
                                         "milik Master; liked = Liked Songs / lagu yang Master sukai"},
                    queue={"type": "boolean", "description": "true = masukkan ke antrean, bukan diputar sekarang"}),
             lambda a: svc.play(a.get("query"), a.get("kind"), bool(a.get("queue"))), validate=v_play),
        Tool("spotify_control",
             "Kontrol Spotify: pause, resume, next, previous, restart (ulang lagu), volume (value 0-100), "
             "louder/softer (value = langkah, opsional), shuffle_on/off, repeat_on/off, like (simpan lagu yang "
             "sedang diputar ke Liked Songs).",
             params(["action"], action={"type": "string", "enum": ACTIONS},
                    value={"type": "integer", "description": "angka volume 0-100, atau besar langkah louder/softer"}),
             lambda a: svc.control(a["action"], int(a["value"]) if a.get("value") is not None else None),
             validate=v_control),
        Tool("spotify_now_playing", "Lagu apa yang sedang diputar di Spotify (judul, penyanyi, album, volume).",
             params(), lambda a: svc.now_playing(), action=False),
        Tool("spotify_playlists", "Daftar playlist Spotify milik Master.", params(), lambda a: svc.playlists(),
             action=False),
    ]
