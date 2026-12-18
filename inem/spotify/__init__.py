"""Spotify: local control of the desktop app (AppleScript) + optional Web API for search/playlists/library."""
from __future__ import annotations

from .app import Ducker, PlayerState, SpotifyApp
from .service import SpotifyService


def build_service(cfg) -> SpotifyService | None:
    scfg = getattr(cfg, "spotify", None)
    if not scfg or not getattr(scfg, "enabled", False):
        return None
    from ..config import expand
    from .api import SpotifyAPI
    app = SpotifyApp()
    api = SpotifyAPI(str(getattr(scfg, "client_id", "") or ""), expand(getattr(scfg, "token_file", "data/spotify_token.json")))
    return SpotifyService(app, api, Ducker(app, int(getattr(scfg, "duck_volume", 25) or 0)),
                          volume_step=int(getattr(scfg, "volume_step", 15)))
