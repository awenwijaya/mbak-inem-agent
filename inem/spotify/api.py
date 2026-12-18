"""Spotify Web API (Personal tier, Authorization Code + PKCE: no client secret is stored anywhere).

Used for what AppleScript can't do: search, Master's playlists, Liked Songs, the queue, liking a song.
Tokens live only in `spotify.token_file` (data/, git-ignored, chmod 600, blocked for Inem's file tools).
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import threading
import time
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Callable

import httpx

AUTH_URL = "https://accounts.spotify.com/authorize"
TOKEN_URL = "https://accounts.spotify.com/api/token"
API = "https://api.spotify.com/v1"
SCOPES = ("user-read-playback-state user-modify-playback-state user-read-currently-playing "
          "playlist-read-private playlist-read-collaborative user-library-read user-library-modify")
SEARCH_LIMIT = 10  # Personal tier maximum (Feb 2026)


class NotLoggedIn(Exception):
    pass


class SpotifyError(Exception):
    def __init__(self, msg: str, status: int = 0, reason: str = ""):
        super().__init__(msg)
        self.status, self.reason = status, reason


def _b64url(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def pkce_pair() -> tuple[str, str]:
    verifier = _b64url(secrets.token_bytes(64))  # 86 chars, within 43..128
    return verifier, _b64url(hashlib.sha256(verifier.encode()).digest())


class TokenStore:
    def __init__(self, path: Path):
        self.path = Path(path)

    def load(self) -> dict:
        try:
            return json.loads(self.path.read_text())
        except (OSError, ValueError):
            return {}

    def save(self, data: dict):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(data, f)
        os.replace(tmp, self.path)
        os.chmod(self.path, 0o600)

    def clear(self):
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass


class SpotifyAPI:
    def __init__(self, client_id: str, token_file: Path, http: httpx.Client | None = None,
                 clock: Callable[[], float] = time.time):
        self.tokens = TokenStore(token_file)
        self._client_id = client_id or ""
        self.http = http or httpx.Client(timeout=10)
        self.clock = clock
        self._lock = threading.Lock()

    @property
    def client_id(self) -> str:
        return self._client_id or self.tokens.load().get("client_id", "")

    @property
    def logged_in(self) -> bool:
        return bool(self.tokens.load().get("refresh_token"))

    # ---- tokens ----------------------------------------------------------------------------
    def _store_token(self, res: dict, old: dict | None = None):
        old = old or {}
        self.tokens.save({
            "client_id": self.client_id,
            "access_token": res["access_token"],
            "refresh_token": res.get("refresh_token") or old.get("refresh_token"),  # may or may not rotate
            "expires_at": self.clock() + int(res.get("expires_in", 3600)),
            "scope": res.get("scope", old.get("scope", "")),
        })

    def _refresh(self, tok: dict) -> str:
        if not tok.get("refresh_token") or not self.client_id:
            raise NotLoggedIn("Spotify belum dihubungkan")
        r = self.http.post(TOKEN_URL, data={"grant_type": "refresh_token", "refresh_token": tok["refresh_token"],
                                            "client_id": self.client_id})
        if r.status_code in (400, 401):
            raise NotLoggedIn("izin Spotify sudah kedaluwarsa atau dicabut, perlu login ulang")
        r.raise_for_status()
        self._store_token(r.json(), tok)
        return self.tokens.load()["access_token"]

    def _access(self, force: bool = False) -> str:
        with self._lock:
            tok = self.tokens.load()
            if not tok.get("refresh_token"):
                raise NotLoggedIn("Spotify belum dihubungkan")
            if force or not tok.get("access_token") or tok.get("expires_at", 0) - 60 < self.clock():
                return self._refresh(tok)
            return tok["access_token"]

    def exchange_code(self, code: str, verifier: str, redirect_uri: str):
        r = self.http.post(TOKEN_URL, data={"grant_type": "authorization_code", "code": code,
                                            "redirect_uri": redirect_uri, "client_id": self.client_id,
                                            "code_verifier": verifier})
        if r.status_code != 200:
            raise SpotifyError(f"tukar kode gagal ({r.status_code}): {r.text[:200]}", r.status_code)
        self._store_token(r.json())

    # ---- requests ----------------------------------------------------------------------------
    def request(self, method: str, path: str, params: dict | None = None, body: dict | None = None):
        for attempt in (0, 1):
            headers = {"Authorization": f"Bearer {self._access(force=attempt == 1)}"}
            r = self.http.request(method, API + path, params=params, json=body, headers=headers)
            if r.status_code == 401 and attempt == 0:
                continue
            break
        if r.status_code in (200, 201):
            return r.json() if r.content else None
        if r.status_code in (202, 204):
            return None
        reason, msg = "", r.text[:200]
        try:
            err = r.json().get("error", {})
            reason, msg = err.get("reason", ""), err.get("message", msg)
        except (ValueError, AttributeError):
            pass
        if r.status_code == 429:
            raise SpotifyError("Spotify sedang membatasi permintaan (kuota), coba lagi sebentar lagi", 429, reason)
        if r.status_code == 404 and reason == "NO_ACTIVE_DEVICE":
            raise SpotifyError("tidak ada perangkat Spotify yang aktif", 404, reason)
        if r.status_code == 403 and reason == "PREMIUM_REQUIRED":
            raise SpotifyError("fitur ini butuh Spotify Premium", 403, reason)
        raise SpotifyError(f"Spotify menolak ({r.status_code}): {msg}", r.status_code, reason)

    def me(self) -> dict:
        return self.request("GET", "/me") or {}

    def search(self, q: str, kind: str = "track", limit: int = 5) -> list[dict]:
        data = self.request("GET", "/search", params={"q": q, "type": kind, "limit": min(limit, SEARCH_LIMIT)}) or {}
        return [x for x in (data.get(kind + "s") or {}).get("items", []) if x]  # playlist results may contain nulls

    def my_playlists(self, max_items: int = 200) -> list[dict]:
        out, params = [], {"limit": 50, "offset": 0}
        while len(out) < max_items:
            page = self.request("GET", "/me/playlists", params=params) or {}
            items = [x for x in page.get("items", []) if x]
            out += items
            if not page.get("next") or not items:
                break
            params["offset"] += len(page.get("items", []))
        return out[:max_items]

    def liked_tracks(self, limit: int = 50) -> list[dict]:
        page = self.request("GET", "/me/tracks", params={"limit": min(limit, 50)}) or {}
        return [x["track"] for x in page.get("items", []) if x and x.get("track")]

    def save_to_library(self, uris: list[str]):
        """Like a song (Liked Songs). PUT /me/tracks was replaced by PUT /me/library in Feb 2026."""
        try:
            self.request("PUT", "/me/library", params={"uris": ",".join(uris)})
        except SpotifyError as e:
            if e.status != 400:
                raise
            self.request("PUT", "/me/library", body={"uris": uris})

    def in_library(self, uris: list[str]) -> list[bool]:
        return self.request("GET", "/me/library/contains", params={"uris": ",".join(uris)}) or []

    def devices(self) -> list[dict]:
        return (self.request("GET", "/me/player/devices") or {}).get("devices", [])

    def computer_device(self) -> str | None:
        """This Mac's Spotify app as a Connect device (the active one first)."""
        devs = self.devices()
        for pick in (lambda d: d.get("is_active") and d.get("type") == "Computer",
                     lambda d: d.get("type") == "Computer", lambda d: d.get("is_active")):
            for d in devs:
                if pick(d) and not d.get("is_restricted"):
                    return d.get("id")
        return None

    def play(self, uris: list[str] | None = None, context_uri: str | None = None, device_id: str | None = None):
        body = {"uris": uris} if uris else {"context_uri": context_uri} if context_uri else None
        self.request("PUT", "/me/player/play", params={"device_id": device_id} if device_id else None, body=body)

    def queue(self, uri: str, device_id: str | None = None):
        params = {"uri": uri}
        if device_id:
            params["device_id"] = device_id
        self.request("POST", "/me/player/queue", params=params)


# ---- one-time login (python -m inem.spotify login) ---------------------------------------------
_DONE_PAGE = ("<!doctype html><meta charset=utf-8><title>Mbak Inem</title><body style='font-family:-apple-system;"
              "text-align:center;margin-top:15vh'><h2>{msg}</h2><p>Jendela ini boleh ditutup.</p></body>")


def login(api: SpotifyAPI, port: int = 8898, open_browser: Callable[[str], object] = webbrowser.open,
          timeout_s: int = 300, on_url: Callable[[str], None] | None = None) -> dict:
    """Authorization Code + PKCE with a one-shot server on 127.0.0.1 (Spotify no longer accepts 'localhost')."""
    if not api.client_id:
        raise SpotifyError("client_id kosong: isi spotify.client_id di config.yaml atau pakai --client-id")
    verifier, challenge = pkce_pair()
    state = secrets.token_urlsafe(16)
    redirect = f"http://127.0.0.1:{port}/callback"
    got: dict = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            u = urllib.parse.urlparse(self.path)
            if u.path != "/callback":
                self.send_response(404)
                self.end_headers()
                return
            q = dict(urllib.parse.parse_qsl(u.query))
            ok = q.get("state") == state and "code" in q
            if ok:
                got["code"] = q["code"]
            else:
                got["error"] = q.get("error") or "state tidak cocok"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            msg = "Spotify sudah terhubung ke Mbak Inem." if ok else f"Login Spotify gagal: {got['error']}"
            self.wfile.write(_DONE_PAGE.format(msg=msg).encode())

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", port), Handler)
    srv.timeout = 1
    url = AUTH_URL + "?" + urllib.parse.urlencode({
        "client_id": api.client_id, "response_type": "code", "redirect_uri": redirect, "scope": SCOPES,
        "state": state, "code_challenge_method": "S256", "code_challenge": challenge})
    if on_url:
        on_url(url)
    open_browser(url)
    t0 = time.time()
    try:
        while not got and time.time() - t0 < timeout_s:
            srv.handle_request()
    finally:
        srv.server_close()
    if "code" not in got:
        raise SpotifyError(f"login tidak selesai: {got.get('error', 'waktu habis')}")
    api.exchange_code(got["code"], verifier, redirect)
    return api.me()
