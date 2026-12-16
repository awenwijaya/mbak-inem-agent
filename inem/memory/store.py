"""Long-term memory: a local SQLite file with full-text search. Nothing leaves the Mac."""
from __future__ import annotations

import datetime as dt
import difflib
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS memories (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    content     TEXT NOT NULL,
    source      TEXT NOT NULL DEFAULT 'explicit',   -- explicit | auto | manual
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    last_used_at TEXT
);
CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
    content, content='memories', content_rowid='id', tokenize='unicode61 remove_diacritics 2');
CREATE TRIGGER IF NOT EXISTS memories_ai AFTER INSERT ON memories BEGIN
    INSERT INTO memories_fts(rowid, content) VALUES (new.id, new.content); END;
CREATE TRIGGER IF NOT EXISTS memories_ad AFTER DELETE ON memories BEGIN
    INSERT INTO memories_fts(memories_fts, rowid, content) VALUES ('delete', old.id, old.content); END;
CREATE TRIGGER IF NOT EXISTS memories_au AFTER UPDATE OF content ON memories BEGIN
    INSERT INTO memories_fts(memories_fts, rowid, content) VALUES ('delete', old.id, old.content);
    INSERT INTO memories_fts(rowid, content) VALUES (new.id, new.content); END;
"""

_STOP = set("""yang dan di ke dari ini itu aku saya gue gua kamu inem mbak master ya dong deh sih nih kok untuk
dengan atau juga ada apa siapa kapan mana gimana bagaimana tentang soal bahwa kalau kalo sudah udah belum akan
tidak nggak gak ga bisa mau lagi aja saja the a an of to in on is are was were my me i you your that this what
about do does did have has and or for with""".split())

_SENSITIVE = re.compile(
    r"(password|passcode|kata\s*sandi|sandi|\bpin\b|\bcvv\b|\botp\b|nomor\s+kartu|card\s+number|\bnik\b|"
    r"seed\s*phrase|private\s*key|\b\d[\d\s-]{11,}\d\b)", re.I)


@dataclass
class Memory:
    id: int
    content: str
    source: str
    created_at: str
    updated_at: str


def _now() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


def _norm(s: str) -> str:
    return re.sub(r"\W+", " ", s.lower()).strip()


_FILLER = _STOP | set("memiliki punya mempunyai adalah bernama namanya nama sangat sekali banget".split())


def content_words(text: str) -> set[str]:
    return {w for w in re.findall(r"\w+", (text or "").lower()) if len(w) >= 3 and w not in _FILLER}


def looks_sensitive(text: str) -> bool:
    return bool(_SENSITIVE.search(text or ""))


class MemoryStore:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        if str(path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    # ---- write ---------------------------------------------------------------
    def add(self, content: str, source: str = "explicit") -> tuple[Memory, bool]:
        """Store a fact. Returns (memory, created). Near-duplicates update the existing row instead."""
        content = re.sub(r"\s+", " ", content).strip()
        if not content:
            raise ValueError("ingatan kosong")
        dup = self.find_duplicate(content)
        if dup:
            if len(content) > len(dup.content):  # keep the more informative wording
                self.db.execute("UPDATE memories SET content=?, updated_at=? WHERE id=?", (content, _now(), dup.id))
            else:
                self.db.execute("UPDATE memories SET updated_at=? WHERE id=?", (_now(), dup.id))
            self.db.commit()
            return self.get(dup.id), False
        now = _now()
        cur = self.db.execute("INSERT INTO memories(content, source, created_at, updated_at) VALUES (?,?,?,?)",
                              (content, source, now, now))
        self.db.commit()
        return self.get(cur.lastrowid), True

    def delete(self, ids) -> int:
        ids = [int(i) for i in ([ids] if isinstance(ids, int) else ids)]
        if not ids:
            return 0
        n = self.db.execute(f"DELETE FROM memories WHERE id IN ({','.join('?' * len(ids))})", ids).rowcount
        self.db.commit()
        return n

    def clear(self) -> int:
        n = self.db.execute("DELETE FROM memories").rowcount
        self.db.commit()
        self.db.execute("VACUUM")  # really remove the data from the file
        return n

    def mark_used(self, ids):
        if ids:
            self.db.execute(f"UPDATE memories SET last_used_at=? WHERE id IN ({','.join('?' * len(ids))})",
                            [_now(), *ids])
            self.db.commit()

    # ---- read ----------------------------------------------------------------
    def get(self, mid: int) -> Memory | None:
        r = self.db.execute("SELECT id, content, source, created_at, updated_at FROM memories WHERE id=?",
                            (mid,)).fetchone()
        return Memory(**r) if r else None

    def all(self) -> list[Memory]:
        return [Memory(**r) for r in self.db.execute(
            "SELECT id, content, source, created_at, updated_at FROM memories ORDER BY id")]

    def count(self) -> int:
        return self.db.execute("SELECT COUNT(*) FROM memories").fetchone()[0]

    def recent(self, n: int) -> list[Memory]:
        return [Memory(**r) for r in self.db.execute(
            "SELECT id, content, source, created_at, updated_at FROM memories "
            "ORDER BY COALESCE(last_used_at, updated_at) DESC, id DESC LIMIT ?", (n,))]

    def search(self, query: str, k: int = 8) -> list[Memory]:
        words = [w for w in re.findall(r"\w+", (query or "").lower()) if len(w) >= 3 and w not in _STOP]
        if not words:
            return []
        q = " OR ".join(f'"{w}"*' for w in dict.fromkeys(words))
        rows = self.db.execute(
            "SELECT m.id, m.content, m.source, m.created_at, m.updated_at FROM memories_fts f "
            "JOIN memories m ON m.id = f.rowid WHERE memories_fts MATCH ? ORDER BY bm25(memories_fts) LIMIT ?",
            (q, k)).fetchall()
        return [Memory(**r) for r in rows]

    def find_duplicate(self, content: str, threshold: float = 0.85) -> Memory | None:
        n, words = _norm(content), content_words(content)
        for m in self.search(content, k=10):
            if difflib.SequenceMatcher(None, n, _norm(m.content)).ratio() >= threshold:
                return m
            other = content_words(m.content)
            if words and other and len(words & other) / min(len(words), len(other)) >= 0.85:
                return m  # one is a rewording / subset of the other
        return None
