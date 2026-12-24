"""A local full-text index (SQLite FTS5) of what Inem may look things up in: Master's Notion pages and the
files of the projects on this Mac. It lives in data/knowledge.db and never leaves this Mac.

Documents are split into chunks of about a paragraph or two, so a hit shows the part that answers. Questions
are turned into prefix terms ("laporannya" -> "laporan"*), so Indonesian suffixes still match.
"""
from __future__ import annotations

import datetime as dt
import re
import sqlite3
import threading
from dataclasses import dataclass
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS docs (
    id         TEXT PRIMARY KEY,      -- notion:<page id> | file:<path> | project:<name>
    source     TEXT NOT NULL,         -- notion | project
    title      TEXT NOT NULL,
    location   TEXT NOT NULL,         -- URL or file path
    project    TEXT NOT NULL DEFAULT '',  -- Notion database name, or project folder
    stamp      TEXT NOT NULL,         -- last edit / mtime: unchanged = not read again
    indexed_at TEXT NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS chunks USING fts5(doc_id UNINDEXED, title, body,
    tokenize = "unicode61 remove_diacritics 2");
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"""
CHUNK = 1100

STOP = set("""
apa apakah siapa kapan dimana mana bagaimana gimana berapa kenapa mengapa yang dan atau dari ke di untuk dengan
sama pada dalam itu ini ada adalah aku saya gue gw kamu anda master inem mbak tolong coba dong ya sih nih deh kah
lah tentang soal info informasi cari carikan carikan tahu tau bisa minta mau ingin lagi sudah belum akan sedang
punya jadi juga saja aja kalau kalo kok bagaimanakah berapakah seperti biar agar oleh pernah masih harus cek
lihat liat baca bacakan jelaskan ceritakan rangkum ringkas sebutkan kasih beri berikan tolongin isinya isi
project projek proyek sampai gimanakah begitu bagian pakai pake menggunakan
the a an of to in on for is are what who when where how my me i do does about please tell show
""".split())
_SUFFIX = re.compile(r"(?:nya|ku|mu|lah|kah)$")


def terms(text: str, limit: int = 8) -> list[str]:
    """The content words of a question, longest first, suffix -nya/-ku/-mu removed."""
    out: list[str] = []
    for w in re.findall(r"[0-9a-zà-ÿ]+", (text or "").lower()):
        if len(w) > 5:
            w = _SUFFIX.sub("", w)
        if w in STOP or (len(w) < 3 and not w.isdigit()) or w in out:
            continue
        out.append(w)
    return sorted(out, key=len, reverse=True)[:limit]


def fts_query(words: list[str], column: str | None = None) -> str:
    q = " OR ".join(f'"{w}"*' for w in words)
    return f"{{{column}}} : ({q})" if column else q


def chunks_of(text: str, size: int = CHUNK) -> list[str]:
    paras = [p.strip() for p in re.split(r"\n\s*\n", text or "") if p.strip()]
    out, cur = [], ""
    for p in paras:
        while len(p) > size:  # one huge paragraph (minified code, a long table)
            cut = p.rfind("\n", 0, size)
            cut = cut if cut > size // 3 else size
            if cur:
                out.append(cur)
                cur = ""
            out.append(p[:cut])
            p = p[cut:].strip()
        new_section = p.startswith("#") and len(cur) > size // 3
        if cur and (len(cur) + len(p) + 2 > size or new_section):
            out.append(cur)
            cur = p
        else:
            cur = f"{cur}\n\n{p}" if cur else p
    if cur:
        out.append(cur)
    return out or ([text.strip()] if (text or "").strip() else [])


@dataclass
class Hit:
    doc_id: str
    source: str
    title: str
    location: str
    project: str
    body: str
    score: float


class Index:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()  # the sync thread writes, the agent thread searches
        self.db = sqlite3.connect(str(self.path), check_same_thread=False)
        self.db.executescript(SCHEMA)
        self.db.commit()

    def stamp(self, doc_id: str) -> str | None:
        with self._lock:
            r = self.db.execute("SELECT stamp FROM docs WHERE id=?", (doc_id,)).fetchone()
        return r[0] if r else None

    def ids(self, source: str) -> set[str]:
        with self._lock:
            return {r[0] for r in self.db.execute("SELECT id FROM docs WHERE source=?", (source,))}

    def put(self, doc_id: str, source: str, title: str, location: str, project: str, stamp: str, text: str):
        parts = chunks_of(text) or [""]
        now = dt.datetime.now().isoformat(timespec="seconds")
        with self._lock:
            self.db.execute("DELETE FROM chunks WHERE doc_id=?", (doc_id,))
            self.db.execute("INSERT OR REPLACE INTO docs VALUES (?,?,?,?,?,?,?)",
                            (doc_id, source, title, location, project, stamp, now))
            self.db.executemany("INSERT INTO chunks(doc_id, title, body) VALUES (?,?,?)",
                                [(doc_id, title, p) for p in parts])
            self.db.commit()

    def remove(self, doc_ids):
        with self._lock:
            for d in doc_ids:
                self.db.execute("DELETE FROM chunks WHERE doc_id=?", (d,))
                self.db.execute("DELETE FROM docs WHERE id=?", (d,))
            self.db.commit()

    def search(self, words: list[str], source: str | None = None, limit: int = 8, column: str | None = None,
               project: str | None = None) -> list[Hit]:
        if not words:
            return []
        sql = ("SELECT chunks.doc_id, d.source, d.title, d.location, d.project, chunks.body, "
               "bm25(chunks, 0, 5.0, 1.0) AS score FROM chunks JOIN docs d ON d.id = chunks.doc_id "
               "WHERE chunks MATCH ?")
        args: list = [fts_query(words, column)]
        if source:
            sql += " AND d.source = ?"
            args.append(source)
        if project:
            sql += " AND d.project = ?"
            args.append(project)
        sql += " ORDER BY score LIMIT ?"
        args.append(limit * 4)
        with self._lock:
            try:
                rows = self.db.execute(sql, args).fetchall()
            except sqlite3.OperationalError:
                return []
        out, seen = [], set()
        for r in rows:  # best chunk per document
            if r[0] in seen:
                continue
            seen.add(r[0])
            out.append(Hit(*r))
            if len(out) >= limit:
                break
        return out

    def doc(self, doc_id: str) -> tuple[str, str, str, str] | None:
        with self._lock:
            r = self.db.execute("SELECT title, location, project, source FROM docs WHERE id=?", (doc_id,)).fetchone()
        return tuple(r) if r else None

    def text(self, doc_id: str) -> str:
        with self._lock:
            rows = self.db.execute("SELECT body FROM chunks WHERE doc_id=? ORDER BY rowid", (doc_id,)).fetchall()
        return "\n\n".join(r[0] for r in rows)

    def titles(self, source: str) -> list[tuple[str, str]]:
        with self._lock:
            return list(self.db.execute("SELECT id, title FROM docs WHERE source=? ORDER BY title", (source,)))

    def listing(self, source: str) -> list[tuple[str, str, str, str, str]]:
        """(id, title, location, project, stamp) of every document from one source."""
        with self._lock:
            return list(self.db.execute("SELECT id, title, location, project, stamp FROM docs WHERE source=?", (source,)))

    CODE_EXT = ("py", "ts", "tsx", "js", "jsx", "mjs", "cjs", "gs", "swift", "go", "rs", "php", "java", "kt", "rb")

    def docs_mentioning(self, phrase: str, source: str = "project") -> dict[str, tuple[int, int]]:
        """{project (or Notion database): (documents containing this word or phrase, of which source code
        outside tests)}."""
        q = '"' + phrase.replace('"', " ") + '"'
        code = " OR ".join(f"d.location LIKE '%.{e}'" for e in self.CODE_EXT)
        with self._lock:
            try:
                rows = self.db.execute(
                    "SELECT d.project, COUNT(DISTINCT chunks.doc_id), COUNT(DISTINCT CASE WHEN (" + code + ") AND "
                    "d.location NOT LIKE '%/test%' AND d.location NOT LIKE '%.test.%' AND d.location NOT LIKE '%.spec.%' "
                    "THEN chunks.doc_id END) FROM chunks JOIN docs d ON d.id = chunks.doc_id "
                    "WHERE chunks MATCH ? AND d.source = ? GROUP BY d.project", (q, source)).fetchall()
            except sqlite3.OperationalError:
                return {}
        return {r[0]: (r[1], r[2]) for r in rows}

    def code_mentioning(self, word: str) -> list[tuple[str, str, str]]:
        """(project, file, chunk) of non-test source files whose text contains this word (to check imports)."""
        q = '"' + word.replace('"', " ") + '"'
        code = " OR ".join(f"d.location LIKE '%.{e}'" for e in self.CODE_EXT)
        with self._lock:
            try:
                return self.db.execute(
                    "SELECT d.project, d.location, chunks.body FROM chunks JOIN docs d ON d.id = chunks.doc_id "
                    "WHERE chunks MATCH ? AND d.source = 'project' AND (" + code + ") AND d.location NOT LIKE "
                    "'%/test%' AND d.location NOT LIKE '%.test.%' AND d.location NOT LIKE '%.spec.%' AND "
                    "d.location NOT LIKE '%/node_modules/%'", (q,)).fetchall()
            except sqlite3.OperationalError:
                return []

    def count(self, source: str) -> int:
        with self._lock:
            return self.db.execute("SELECT COUNT(*) FROM docs WHERE source=?", (source,)).fetchone()[0]

    def set_meta(self, key: str, value: str):
        with self._lock:
            self.db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (key, value))
            self.db.commit()

    def meta(self, key: str) -> str | None:
        with self._lock:
            r = self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return r[0] if r else None


def excerpt(body: str, words: list[str], size: int = 700) -> str:
    """The part of a chunk around its first matching word."""
    body = re.sub(r"[ \t]+", " ", body).strip()
    if len(body) <= size:
        return body
    low = body.lower()
    pos = min((p for p in (low.find(w) for w in words) if p >= 0), default=0)
    start = max(0, min(pos - size // 3, len(body) - size))
    return ("… " if start else "") + body[start:start + size].strip() + (" …" if start + size < len(body) else "")
