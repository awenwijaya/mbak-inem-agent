"""File tools. Everything goes through PathPolicy; changes need Master's confirmation."""
from __future__ import annotations

import datetime as dt
import os
import shutil
import subprocess
from pathlib import Path

from .base import Tool, params, s
from .policy import PathPolicy, ToolDenied

TEXT_EXT = {".txt", ".md", ".markdown", ".csv", ".tsv", ".json", ".yaml", ".yml", ".xml", ".html", ".htm", ".py",
            ".js", ".ts", ".css", ".sh", ".zsh", ".log", ".ini", ".toml", ".cfg", ".conf", ".sql", ".srt", ".tex"}
TEXTUTIL_EXT = {".docx", ".doc", ".rtf", ".rtfd", ".odt", ".webarchive", ".pages"}


def _when(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")


def _size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def _short(p: Path) -> str:
    return str(p).replace(str(Path.home()), "~", 1)


def make_file_tools(policy: PathPolicy, max_chars: int = 6000) -> list[Tool]:
    def p(a, key="path"):
        return a.get(key) or ""

    # ---- read-only ----------------------------------------------------------------
    def list_folder(a):
        d = policy.check_read(p(a) or "~")
        if not d.is_dir():
            return f"ERROR: {_short(d)} bukan folder"
        rows = []
        for e in sorted(d.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower()))[:100]:
            if e.name.startswith(".") and not a.get("show_hidden"):
                continue
            if policy.is_cloud(e):
                rows.append(f"{e.name}  (cloud, diblokir)")
                continue
            try:
                st = e.stat()
                rows.append(f"{e.name}{'/' if e.is_dir() else ''}  {'' if e.is_dir() else _size(st.st_size)}  {_when(st.st_mtime)}")
            except OSError:
                rows.append(e.name)
        return f"Isi {_short(d)} ({len(rows)} item):\n" + "\n".join(rows)

    def search_files(a):
        folder = policy.check_read(a.get("folder") or "~")
        q = a["query"].strip()
        cmd = ["mdfind", "-onlyin", str(folder)] + (["-name", q] if a.get("name_only") else [q])
        try:
            out = subprocess.run(cmd, capture_output=True, text=True, timeout=15).stdout.splitlines()
        except subprocess.TimeoutExpired:
            return "ERROR: pencarian terlalu lama"
        hits = []
        for line in out:
            path = Path(line)
            if policy.is_cloud(path) or policy.is_secret(path):
                continue
            hits.append(path)
        hits.sort(key=lambda x: ("/Library/" in str(x), -(x.stat().st_mtime if x.exists() else 0)))
        limit = int(a.get("limit") or 15)
        lines = [f"{_short(h)}  ({_when(h.stat().st_mtime)})" for h in hits[:limit] if h.exists()]
        return (f"{len(hits)} hasil untuk '{q}' di {_short(folder)}" + (f", {limit} teratas" if len(hits) > limit else "")
                + ":\n" + "\n".join(lines)) if lines else f"Tidak ada file yang cocok dengan '{q}' di {_short(folder)}."

    def read_file(a):
        f = policy.check_read(p(a))
        if not f.is_file():
            return f"ERROR: {_short(f)} bukan file atau tidak ada"
        ext = f.suffix.lower()
        if ext == ".pdf":
            from pypdf import PdfReader
            text = "\n".join((pg.extract_text() or "") for pg in PdfReader(str(f)).pages[:30])
        elif ext in TEXTUTIL_EXT:
            text = subprocess.run(["textutil", "-convert", "txt", "-stdout", str(f)], capture_output=True,
                                  text=True, timeout=20).stdout
        else:
            raw = f.read_bytes()[: max_chars * 4]
            if ext not in TEXT_EXT and b"\x00" in raw[:4096]:
                return f"ERROR: {_short(f)} adalah file biner ({ext or 'tanpa ekstensi'}), tidak bisa dibaca sebagai teks"
            text = raw.decode("utf-8", errors="replace")
        start = int(a.get("offset") or 0)
        chunk = text[start:start + max_chars]
        more = len(text) - (start + len(chunk))
        return (f"Isi {_short(f)} (karakter {start}-{start + len(chunk)} dari {len(text)}):\n{chunk}"
                + (f"\n[... masih ada {more} karakter lagi; panggil read_file dengan offset={start + len(chunk)}]" if more > 0 else ""))

    def file_info(a):
        f = policy.check_read(p(a))
        if not f.exists():
            return f"ERROR: {_short(f)} tidak ada"
        st = f.stat()
        return (f"{_short(f)}: {'folder' if f.is_dir() else 'file'}, {_size(st.st_size)}, "
                f"diubah {_when(st.st_mtime)}, dibuat {_when(st.st_birthtime)}")

    def open_path(a):
        f = policy.check_read(p(a))
        if not f.exists():
            return f"ERROR: {_short(f)} tidak ada"
        subprocess.run(["open", str(f)], check=True, timeout=15)
        return f"OK: {_short(f)} dibuka"

    # ---- changes ------------------------------------------------------------------
    def create_file(a):
        f = policy.check_write(p(a))
        if not f.parent.is_dir():
            return f"ERROR: folder {_short(f.parent)} tidak ada"
        existed = f.exists()
        f.write_text(a.get("content", ""), encoding="utf-8")
        return f"OK: {_short(f)} {'ditimpa' if existed else 'dibuat'} ({len(a.get('content', ''))} karakter)"

    def append_file(a):
        f = policy.check_write(p(a))
        if not f.is_file():
            return f"ERROR: {_short(f)} tidak ada"
        with open(f, "a", encoding="utf-8") as fh:
            fh.write(a.get("content", ""))
        return f"OK: teks ditambahkan ke {_short(f)}"

    def make_folder(a):
        d = policy.check_write(p(a))
        d.mkdir(parents=True, exist_ok=True)
        return f"OK: folder {_short(d)} siap"

    def move_path(a):
        src, dst = policy.check_write(a["source"]), policy.check_write(a["destination"])
        if not src.exists():
            return f"ERROR: {_short(src)} tidak ada"
        if dst.is_dir():
            dst = dst / src.name
        if dst.exists():
            return f"ERROR: {_short(dst)} sudah ada, Inem tidak menimpa file"
        shutil.move(str(src), str(dst))
        return f"OK: {_short(src)} dipindah ke {_short(dst)}"

    def delete_path(a):
        f = policy.check_write(p(a))
        if not f.exists():
            return f"ERROR: {_short(f)} tidak ada"
        trash = Path.home() / ".Trash"
        target = trash / f.name
        n = 1
        while target.exists():
            target = trash / f"{f.stem} {n}{f.suffix}"
            n += 1
        shutil.move(str(f), str(target))
        return f"OK: {_short(f)} dipindah ke Trash (masih bisa dikembalikan dari Trash)"

    # ---- validation / confirmation ---------------------------------------------------
    def v_read(a):
        policy.check_read(p(a) or "~")

    def v_write(a):
        policy.check_write(p(a))

    def v_move(a):
        policy.check_write(a["source"])
        policy.check_write(a["destination"])

    def c_create(a):
        f = Path(os.path.expanduser(p(a)))
        return f"File \"{_short(f)}\" sudah ada dan isinya akan DITIMPA permanen, lanjut?" if f.exists() else None

    path_param = s("path lengkap, boleh pakai ~ untuk folder home")
    return [
        Tool("list_folder", "Lihat isi sebuah folder lokal.", params(["path"], path=path_param), list_folder,
             validate=v_read, action=False),
        Tool("search_files", "Cari file lokal (nama dan isi) dengan Spotlight.",
             params(["query"], query=s("kata kunci"), folder=s("folder tempat mencari, default ~"),
                    name_only={"type": "boolean", "description": "hanya cocokkan nama file"},
                    limit={"type": "integer"}),
             search_files, validate=lambda a: policy.check_read(a.get("folder") or "~"), action=False),
        Tool("read_file", "Baca isi file teks, PDF, atau dokumen Word/RTF lokal.",
             params(["path"], path=path_param, offset={"type": "integer", "description": "mulai dari karakter ke-"}),
             read_file, validate=v_read, action=False),
        Tool("file_info", "Info ukuran dan tanggal sebuah file/folder.", params(["path"], path=path_param), file_info,
             validate=v_read, action=False),
        Tool("open_path", "Buka file atau folder lokal dengan aplikasi bawaannya (folder dibuka di Finder).",
             params(["path"], path=path_param), open_path, validate=v_read),
        Tool("create_file", "Buat file teks baru (minta konfirmasi jika menimpa).",
             params(["path", "content"], path=path_param, content=s("isi file")), create_file,
             validate=v_write, confirm=c_create),
        Tool("append_file", "Tambahkan teks di akhir file yang sudah ada.",
             params(["path", "content"], path=path_param, content=s("teks yang ditambahkan")), append_file,
             validate=v_write, confirm=lambda a: f"File \"{_short(Path(os.path.expanduser(p(a))))}\" akan diubah (teks ditambahkan di akhir), lanjut?"),
        Tool("make_folder", "Buat folder baru.", params(["path"], path=path_param), make_folder, validate=v_write),
        Tool("move_path", "Pindahkan atau ganti nama file/folder.",
             params(["source", "destination"], source=s("path asal"), destination=s("path tujuan atau folder tujuan")),
             move_path, validate=v_move,
             confirm=lambda a: f"\"{_short(Path(os.path.expanduser(a['source'])))}\" akan dipindah/diganti nama menjadi "
                               f"\"{_short(Path(os.path.expanduser(a['destination'])))}\", lanjut?"),
        Tool("delete_path", "Hapus file/folder (dipindah ke Trash).", params(["path"], path=path_param), delete_path,
             validate=v_write,
             confirm=lambda a: f"\"{_short(Path(os.path.expanduser(p(a))))}\" akan dihapus (dipindah ke Trash), lanjut?"),
    ]
