"""Inem's own reminders: she says them out loud at the right time ("Inem, ingatkan aku jam 12 untuk makan siang").

Stored in a local SQLite file so they survive restarts. Times are resolved here in code (not by the model):
"12:00" means the next 12:00 from now. The Engine polls `due()` and delivers them.
"""
from __future__ import annotations

import datetime as dt
import re
import sqlite3
import threading
from dataclasses import dataclass
from pathlib import Path

from .base import Tool, params, s

SCHEMA = """
CREATE TABLE IF NOT EXISTS reminders (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    text        TEXT NOT NULL,
    due_at      TEXT NOT NULL,                       -- local time, YYYY-MM-DDTHH:MM:SS
    repeat      TEXT NOT NULL DEFAULT 'none',        -- none | daily
    status      TEXT NOT NULL DEFAULT 'pending',     -- pending | done | missed | cancelled
    created_at  TEXT NOT NULL,
    done_at     TEXT
);
"""

_DAYS = ["Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"]


@dataclass
class Reminder:
    id: int
    text: str
    due: dt.datetime
    repeat: str = "none"
    status: str = "pending"
    notion_id: str | None = None  # the Notion row this reminder is (Master's task database)
    origin: str = "inem"          # inem = Master asked Inem; notion = a timed task Master wrote in Notion


def hhmm(t: dt.datetime) -> str:
    return f"{t:%H.%M}"


def describe_when(due: dt.datetime, now: dt.datetime) -> str:
    days = (due.date() - now.date()).days
    day = {0: "hari ini", 1: "besok", 2: "lusa"}.get(days) or f"{_DAYS[due.weekday()]} {due:%d-%m-%Y}"
    return f"{day} jam {hhmm(due)}"


def resolve_due(args: dict, now: dt.datetime) -> dt.datetime:
    """Turn the tool arguments into a concrete future time. Raises ValueError with an Indonesian message."""
    mins = args.get("in_minutes")
    if mins not in (None, "", 0, "0"):
        try:
            m = float(mins)
        except (TypeError, ValueError):
            raise ValueError("in_minutes harus angka")
        if m <= 0:
            raise ValueError("in_minutes harus lebih dari 0")
        return (now + dt.timedelta(minutes=m)).replace(microsecond=0)
    raw = str(args.get("time") or "").strip()
    if not raw:
        raise ValueError("isi 'time' (HH:MM) atau 'in_minutes'")
    if "T" in raw or re.match(r"^\d{4}-\d{2}-\d{2}", raw):  # model sent a full date-time anyway
        try:
            due = dt.datetime.fromisoformat(raw.replace(" ", "T", 1))
        except ValueError:
            raise ValueError(f"waktu '{raw}' tidak bisa dibaca, pakai HH:MM")
        if due.tzinfo:
            due = due.astimezone().replace(tzinfo=None)
        args = {**args, "date": f"{due:%Y-%m-%d}"}
        h, mi = due.hour, due.minute
    else:
        m = re.fullmatch(r"(\d{1,2})(?:[:.](\d{2}))?", raw)
        if not m:
            raise ValueError(f"jam '{raw}' harus format HH:MM (24 jam)")
        h, mi = int(m.group(1)), int(m.group(2) or 0)
        if h == 24:
            h = 0
        if not (0 <= h <= 23 and 0 <= mi <= 59):
            raise ValueError(f"jam '{raw}' tidak valid")
    date = str(args.get("date") or "").strip()
    if date:
        try:
            d = dt.date.fromisoformat(date)
        except ValueError:
            raise ValueError(f"tanggal '{date}' harus format YYYY-MM-DD")
        due = dt.datetime.combine(d, dt.time(h, mi))
        if due <= now:
            raise ValueError(f"waktu {due:%d-%m-%Y %H.%M} sudah lewat")
        return due
    due = now.replace(hour=h, minute=mi, second=0, microsecond=0)
    if due <= now:  # "jam 12" said at 13.00 = tomorrow 12.00
        due += dt.timedelta(days=1)
    return due


class ReminderStore:
    def __init__(self, path: str | Path, clock=dt.datetime.now):
        self.path = Path(path)
        self.clock = clock
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()  # used from the agent thread (tools) and the event loop (delivery)
        self.db = sqlite3.connect(str(self.path), check_same_thread=False)
        self.db.executescript(SCHEMA)
        cols = {r[1] for r in self.db.execute("PRAGMA table_info(reminders)")}
        if "notion_id" not in cols:
            self.db.execute("ALTER TABLE reminders ADD COLUMN notion_id TEXT")
        if "origin" not in cols:
            self.db.execute("ALTER TABLE reminders ADD COLUMN origin TEXT NOT NULL DEFAULT 'inem'")
        self.db.commit()

    def now(self) -> dt.datetime:
        return self.clock().replace(microsecond=0)

    @staticmethod
    def _row(r) -> Reminder:
        return Reminder(r[0], r[1], dt.datetime.fromisoformat(r[2]), r[3], r[4], r[5], r[6] or "inem")

    COLS = "id, text, due_at, repeat, status, notion_id, origin"

    def add(self, text: str, due: dt.datetime, repeat: str = "none", notion_id: str | None = None,
            origin: str = "inem") -> Reminder:
        with self._lock:
            cur = self.db.execute("INSERT INTO reminders(text, due_at, repeat, created_at, notion_id, origin) "
                                  "VALUES (?,?,?,?,?,?)", (text, due.isoformat(timespec="seconds"), repeat,
                                                           self.now().isoformat(), notion_id, origin))
            self.db.commit()
            return Reminder(cur.lastrowid, text, due, repeat, "pending", notion_id, origin)

    def pending(self) -> list[Reminder]:
        with self._lock:
            rows = self.db.execute(f"SELECT {self.COLS} FROM reminders WHERE status='pending' "
                                   "ORDER BY due_at, id").fetchall()
        return [self._row(r) for r in rows]

    def get(self, rid: int) -> Reminder | None:
        with self._lock:
            r = self.db.execute(f"SELECT {self.COLS} FROM reminders WHERE id=?", (rid,)).fetchone()
        return self._row(r) if r else None

    def linked(self) -> dict[str, list[Reminder]]:
        """Every reminder tied to a Notion row (any status), by row id."""
        with self._lock:
            rows = self.db.execute(f"SELECT {self.COLS} FROM reminders WHERE notion_id IS NOT NULL "
                                   "ORDER BY id").fetchall()
        out: dict[str, list[Reminder]] = {}
        for r in rows:
            rem = self._row(r)
            out.setdefault(rem.notion_id, []).append(rem)
        return out

    def set_due(self, rid: int, due: dt.datetime, text: str | None = None):
        with self._lock:
            self.db.execute("UPDATE reminders SET due_at=?, text=COALESCE(?, text) WHERE id=?",
                            (due.isoformat(timespec="seconds"), text, rid))
            self.db.commit()

    def link(self, rid: int, notion_id: str):
        with self._lock:
            self.db.execute("UPDATE reminders SET notion_id=? WHERE id=?", (notion_id, rid))
            self.db.commit()

    def due(self, now: dt.datetime | None = None) -> list[Reminder]:
        now = now or self.now()
        return [r for r in self.pending() if r.due <= now]

    def _set(self, rid: int, status: str):
        with self._lock:
            self.db.execute("UPDATE reminders SET status=?, done_at=? WHERE id=?", (status, self.now().isoformat(), rid))
            self.db.commit()

    def mark_delivered(self, r: Reminder, now: dt.datetime | None = None):
        """Done, or for a daily reminder: move it to its next time in the future."""
        now = now or self.now()
        if r.repeat == "daily":
            nxt = r.due
            while nxt <= now:
                nxt += dt.timedelta(days=1)
            with self._lock:
                self.db.execute("UPDATE reminders SET due_at=? WHERE id=?", (nxt.isoformat(timespec="seconds"), r.id))
                self.db.commit()
        else:
            self._set(r.id, "done")

    def mark_missed(self, r: Reminder, now: dt.datetime | None = None):
        if r.repeat == "daily":
            self.mark_delivered(r, now)
        else:
            self._set(r.id, "missed")

    def cancel(self, rid: int) -> bool:
        r = self.get(rid)
        if not r or r.status != "pending":
            return False
        self._set(rid, "cancelled")
        return True

    def find(self, q: str) -> list[Reminder]:
        words = [w for w in re.findall(r"\w+", q.lower()) if len(w) > 2]
        return [r for r in self.pending() if words and all(w in r.text.lower() for w in words)] or \
            [r for r in self.pending() if words and any(w in r.text.lower() for w in words)]


def reminder_message(r: Reminder, now: dt.datetime, late: bool = False) -> str:
    if late:
        return f"Maaf, Master, Inem telat mengingatkan. Tadi jam {hhmm(r.due)}: {r.text}."
    return f"Permisi, Master, sudah jam {hhmm(r.due)}. Inem mengingatkan: {r.text}."


def make_reminder_tools(store: ReminderStore) -> list[Tool]:
    def set_reminder(a):
        text = (a.get("text") or "").strip().rstrip(".")
        if not text:
            return "ERROR: isi pengingatnya kosong"
        now = store.now()
        due = resolve_due(a, now)
        repeat = "daily" if str(a.get("repeat") or "").lower() in ("daily", "harian", "setiap hari") else "none"
        r = store.add(text, due, repeat)
        every = " (diulang setiap hari)" if repeat == "daily" else ""
        return (f"OK: pengingat #{r.id} '{text}' dijadwalkan {describe_when(due, now)}{every}. Inem sendiri yang akan "
                f"mengingatkan Master dengan suara saat waktunya tiba (selama Inem menyala).")

    def v_set(a):
        if not (a.get("text") or "").strip():
            raise ValueError("isi pengingat (text) kosong")
        resolve_due(a, store.now())

    def list_reminders(a):
        rs = store.pending()
        if not rs:
            return "OK: tidak ada pengingat yang menunggu."
        now = store.now()
        return "OK: pengingat yang menunggu:\n" + "\n".join(
            f"#{r.id} {describe_when(r.due, now)}: {r.text}" + (" (setiap hari)" if r.repeat == "daily" else "")
            for r in rs)

    def cancel_reminder(a):
        rid, q = a.get("id"), (a.get("query") or "").strip()
        if rid not in (None, ""):
            try:
                rid = int(str(rid).lstrip("#"))
            except ValueError:
                return f"ERROR: nomor pengingat '{rid}' tidak valid"
            r = store.get(rid)
            if not r or r.status != "pending":
                return f"ERROR: tidak ada pengingat aktif nomor {rid}"
            hits = [r]
        elif q:
            hits = store.find(q)
            if not hits:
                return f"ERROR: tidak ada pengingat aktif tentang '{q}'"
            if len(hits) > 1:
                return "ERROR: ada beberapa yang cocok, sebut nomornya: " + "; ".join(
                    f"#{r.id} jam {hhmm(r.due)}: {r.text}" for r in hits)
        else:
            return "ERROR: sebut nomor (id) atau isi pengingat yang mau dibatalkan"
        store.cancel(hits[0].id)
        return f"OK: pengingat #{hits[0].id} '{hits[0].text}' dibatalkan."

    return [
        Tool("set_reminder",
             "Inem sendiri mengingatkan Master DENGAN SUARA pada jam tertentu (pakai ini untuk 'ingatkan aku ...', "
             "'ingetin aku ...', 'remind me ...'). Isi 'time' (jam berikutnya, 24 jam) ATAU 'in_minutes'.",
             params(["text"],
                    text=s("apa yang diingatkan, singkat, mis. 'makan siang', 'minum obat'"),
                    time=s("jam format HH:MM 24 jam, mis. 'jam 12 siang' = 12:00, 'jam 3 sore' = 15:00, "
                           "'jam 7 malam' = 19:00; program memilih jam itu yang berikutnya"),
                    date=s("tanggal YYYY-MM-DD, HANYA jika Master menyebut hari/tanggal (mis. 'besok', 'Jumat')"),
                    in_minutes={"type": "number", "description": "untuk 'X menit lagi' / 'X jam lagi' (dalam menit)"},
                    repeat={"type": "string", "enum": ["none", "daily"],
                            "description": "'daily' hanya jika Master bilang 'setiap hari'"}),
             set_reminder, validate=v_set),
        Tool("list_reminders", "Lihat daftar pengingat suara Inem yang masih menunggu.", params(), list_reminders,
             action=False),
        Tool("cancel_reminder", "Batalkan pengingat suara Inem, berdasarkan nomor atau isinya.",
             params([], id={"type": "integer", "description": "nomor pengingat"}, query=s("isi pengingat, mis. 'makan siang'")),
             cancel_reminder),
    ]
