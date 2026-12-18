"""python -m inem.spotify login [--client-id ID] | status | logout | devices"""
from __future__ import annotations

import argparse
import sys

from ..config import expand, load_config
from .api import NotLoggedIn, SpotifyAPI, SpotifyError, login


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m inem.spotify", description="Hubungkan Spotify ke Mbak Inem")
    sub = ap.add_subparsers(dest="cmd", required=True)
    lp = sub.add_parser("login", help="login sekali lewat browser (PKCE, tanpa client secret)")
    lp.add_argument("--client-id", help="Client ID dari developer.spotify.com (kalau spotify.client_id masih kosong)")
    lp.add_argument("--port", type=int, help="port redirect 127.0.0.1 (default spotify.redirect_port)")
    sub.add_parser("status", help="cek apakah Spotify sudah terhubung")
    sub.add_parser("logout", help="hapus token Spotify dari Mac ini")
    sub.add_parser("devices", help="perangkat Spotify Connect yang terlihat")
    a = ap.parse_args(argv)

    cfg = load_config()
    scfg = cfg.spotify
    api = SpotifyAPI(getattr(a, "client_id", None) or scfg.client_id or "", expand(scfg.token_file))
    try:
        if a.cmd == "login":
            port = a.port or int(scfg.redirect_port)
            print(f"Redirect URI yang harus terdaftar di app Spotify: http://127.0.0.1:{port}/callback")
            print("Browser akan terbuka. Login Spotify lalu klik 'Agree'. Menunggu (maks. 5 menit)...")
            me = login(api, port, on_url=lambda u: print(f"Kalau browser tidak terbuka, buka link ini:\n{u}\n"))
            print(f"Berhasil. Terhubung sebagai: {me.get('display_name') or me.get('id')}")
            print(f"Token disimpan di {expand(scfg.token_file)} (hanya bisa dibaca akun Mac ini).")
        elif a.cmd == "status":
            if not api.logged_in:
                print("Belum terhubung. Jalankan: .venv/bin/python -m inem.spotify login --client-id <ID>")
                return 1
            me = api.me()
            print(f"Terhubung sebagai: {me.get('display_name') or me.get('id')}")
        elif a.cmd == "logout":
            api.tokens.clear()
            print("Token Spotify dihapus dari Mac ini. (Cabut akses juga di spotify.com/account/apps kalau perlu.)")
        elif a.cmd == "devices":
            for d in api.devices():
                print(f"{'*' if d.get('is_active') else ' '} {d.get('name')} ({d.get('type')}) vol={d.get('volume_percent')}")
    except (NotLoggedIn, SpotifyError) as e:
        print(f"Gagal: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
