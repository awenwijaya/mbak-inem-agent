"""python -m inem.notion login | status | use "Nama Database" | sync | logout"""
from __future__ import annotations

import argparse
import getpass
import sys

from ..config import load_config
from . import build_notion
from .api import NotionError, title_of
from .tasks import looks_like_tasks, read_schema

HOW = """Cara membuat token (sekali saja):
 1. Buka https://www.notion.so/profile/integrations -> "New integration" (internal connection),
    beri nama "Mbak Inem", pilih workspace Master, simpan.
 2. Tab Configuration: Capabilities boleh Read content, Update content, Insert content. Salin token-nya (Show).
 3. Di Notion, buka database tugas Master (dan halaman lain yang boleh dibaca Inem) -> menu ... ->
    Connections -> pilih "Mbak Inem". Sub-halamannya ikut terbuka untuk Inem.
"""


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m inem.notion", description="Hubungkan Notion ke Mbak Inem")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("login", help="simpan token koneksi Notion (diketik, tidak tampil)")
    sub.add_parser("status", help="cek koneksi, database yang terlihat, dan database tugas yang dipakai")
    up = sub.add_parser("use", help="pilih database tugas (untuk tugas dan pengingat)")
    up.add_argument("name", help="nama database di Notion")
    sub.add_parser("sync", help="baca ulang Notion + project ke indeks lokal sekarang")
    sub.add_parser("logout", help="hapus token Notion dari Mac ini")
    a = ap.parse_args(argv)

    cfg = load_config()
    cfg.notion.enabled = True
    api, tasks = build_notion(cfg)
    try:
        if a.cmd == "login":
            print(HOW)
            tok = getpass.getpass("Tempel token Notion (tidak akan tampil), lalu Enter: ").strip()
            if not tok:
                print("Dibatalkan.")
                return 1
            me = api.me(token=tok)
            api.tokens.update(token=tok)
            print(f"Terhubung sebagai koneksi '{me.get('name') or 'Mbak Inem'}'. Token disimpan di {api.tokens.path} "
                  "(hanya bisa dibaca akun Mac ini).")
            a.cmd = "status"
        if a.cmd == "logout":
            api.tokens.clear()
            print("Token Notion dihapus dari Mac ini. (Cabut juga koneksinya di notion.so/profile/integrations "
                  "kalau tidak dipakai lagi.)")
            return 0
        if not api.connected:
            print("Notion belum dihubungkan. Jalankan: .venv/bin/python -m inem.notion login\n\n" + HOW)
            return 1
        if a.cmd == "use":
            ds = tasks.pick(tasks.candidates(), a.name)
            sc = read_schema(ds)
            api.tokens.update(tasks_data_source=ds["id"], tasks_name=sc.name)
            print(f"Database tugas: {sc.name}")
            _describe(sc)
            return 0
        if a.cmd == "status":
            me = api.me()
            print(f"Koneksi: {me.get('name') or '?'} (Notion-Version {api.version})")
            dss = tasks.candidates()
            pages = sum(1 for _ in api.iter_search(kind="page", limit=2000))
            print(f"Terlihat oleh Inem: {len(dss)} database, {pages} halaman/baris.")
            for d in dss[:30]:
                print(f"  - {title_of(d) or '(tanpa judul)'}" + ("  [mirip daftar tugas]" if looks_like_tasks(d) else ""))
            try:
                sc = tasks.schema(fresh=True)
                print(f"Database tugas yang dipakai: {sc.name}")
                _describe(sc)
                print(f"Tugas belum selesai: {len(tasks.open_tasks())}")
            except (ValueError, NotionError) as e:
                print(f"Database tugas: BELUM ADA -> {e.human() if isinstance(e, NotionError) else e}")
            return 0
        if a.cmd == "sync":
            from ..knowledge import Knowledge
            from ..tools.policy import PathPolicy
            kb = Knowledge(cfg.knowledge, PathPolicy(cfg.tools), api, cfg.notion)
            print("Membaca project dan Notion ke indeks lokal (bisa beberapa menit pertama kali)...")
            for k, v in kb.sync("all").items():
                print(f"  {k}: {v}")
            return 0
    except NotionError as e:
        print("Gagal: " + e.human(), file=sys.stderr)
        return 1
    except ValueError as e:
        print("Gagal: " + str(e), file=sys.stderr)
        return 1
    return 0


def _describe(sc):
    print(f"  judul: {sc.title}")
    print(f"  selesai ditandai lewat: " + (f"Status {sc.status} = {', '.join(sc.done)}" if sc.status else
                                         f"checkbox {sc.checkbox}" if sc.checkbox else "TIDAK ADA (tidak bisa centang)"))
    print(f"  tanggal/jam: {sc.date or 'TIDAK ADA (pengingat berjam tidak bisa disimpan)'}")


if __name__ == "__main__":
    sys.exit(main())
