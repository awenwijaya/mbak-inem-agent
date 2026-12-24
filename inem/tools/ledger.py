"""Hutang piutang: who owes Master money and whom Master owes, in a local SQLite file (data/ledger.db).

Amounts are parsed in code ("50 ribu", "1,5 jt", "Rp50.000", "dua ratus lima puluh ribu"), never trusted to the
model's arithmetic. Each person has a running balance: > 0 = that person owes Master (piutang), < 0 = Master owes
that person (hutang). Payments settle the oldest loans first, so a loan's due date (and its spoken reminder) goes
away once that loan is paid off. Nothing leaves this Mac.
"""
from __future__ import annotations

import datetime as dt
import difflib
import re
import sqlite3
import threading
from dataclasses import dataclass, field
from pathlib import Path

from .base import Tool, params, s

SCHEMA = """
CREATE TABLE IF NOT EXISTS ledger (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    person      TEXT NOT NULL,           -- the name as Master said it
    person_key  TEXT NOT NULL,           -- lower case, without "pak/bu/mas/mbak ..."
    kind        TEXT NOT NULL,           -- pinjamkan | pinjam | terima | bayar
    amount      INTEGER NOT NULL,        -- rupiah, > 0
    note        TEXT NOT NULL DEFAULT '',
    due         TEXT,                    -- YYYY-MM-DD, loans only
    reminder_id INTEGER,                 -- the spoken reminder for the due date (data/reminders.db)
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ledger_person ON ledger(person_key);
"""
# + = the person owes Master more; - = Master owes the person more
SIGN = {"pinjamkan": 1, "pinjam": -1, "terima": -1, "bayar": 1}
LOANS = ("pinjamkan", "pinjam")
KIND_TEXT = {"pinjamkan": "Master meminjamkan", "pinjam": "Master meminjam", "terima": "Master menerima bayaran",
             "bayar": "Master membayar"}
_DAYS = ["Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"]

# ---- rupiah ----------------------------------------------------------------------------------------------
_UNITS = {"nol": 0, "kosong": 0, "satu": 1, "dua": 2, "tiga": 3, "empat": 4, "lima": 5, "enam": 6, "tujuh": 7,
          "delapan": 8, "sembilan": 9, "sepuluh": 10, "sebelas": 11}
_SCALES = {"ribu": 1_000, "rb": 1_000, "rbu": 1_000, "k": 1_000, "juta": 1_000_000, "jt": 1_000_000,
           "miliar": 1_000_000_000, "milyar": 1_000_000_000, "m": 1_000_000_000}
_SE = {"seratus": 100, "seribu": 1_000, "sejuta": 1_000_000, "semiliar": 1_000_000_000}
ALL_RE = re.compile(r"\b(lunas|semua(nya)?|semuanya|seluruh(nya)?|full|penuh)\b", re.I)


def _number(tok: str) -> float:
    if re.fullmatch(r"\d{1,3}(?:\.\d{3})+(?:,\d+)?", tok):  # 50.000 / 1.250.000,50
        return float(tok.replace(".", "").replace(",", "."))
    if re.fullmatch(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?", tok):  # 50,000 (English style)
        return float(tok.replace(",", ""))
    return float(tok.replace(",", "."))  # 1,5 / 1.5 / 50000


def parse_rupiah(text) -> int | None:
    """An amount in rupiah from what Master said, or None. 50 ribu, 50rb, 1,5 juta, Rp50.000, seratus ribu ..."""
    if isinstance(text, (int, float)) and not isinstance(text, bool):
        return int(round(text)) if text > 0 else None
    t = str(text or "").lower().replace("-", " ")
    t = re.sub(r"rp\.?\s*|rupiah|idr", " ", t)
    total, cur, last, seen = 0.0, 0.0, 0.0, False
    for tok in re.findall(r"\d+(?:[.,]\d+)*|[a-z]+", t):
        if tok[0].isdigit():
            cur, last, seen = cur + last, _number(tok), True
        elif tok in _UNITS:
            cur, last, seen = cur + last, float(_UNITS[tok]), True
        elif tok == "setengah":
            cur, last, seen = cur + last, 0.5, True
        elif tok == "belas" and seen:
            cur, last = cur + last + 10, 0.0
        elif tok == "puluh" and seen:
            cur, last = cur + last * 10, 0.0
        elif tok == "ratus" and seen:
            cur, last = cur + last * 100, 0.0
        elif tok in _SE:
            v = _SE[tok]
            if v >= 1000:  # seribu / sejuta: a whole group on its own
                total, cur, last = total + cur + last + v, 0.0, 0.0
            else:  # seratus: the hundreds of the group that follows ("seratus lima puluh ribu")
                cur, last = cur + last + v, 0.0
            seen = True
        elif tok in _SCALES and seen:
            total += (cur + last) * _SCALES[tok]
            cur = last = 0.0
    total += cur + last
    n = int(round(total))
    return n if seen and n > 0 else None


def rupiah(n: int | float) -> str:
    return "Rp" + f"{int(round(abs(n))):,}".replace(",", ".")


# ---- people ------------------------------------------------------------------------------------------------
_TITLES = re.compile(r"^(?:pak|bapak|bpk|bu|ibu|mas|mbak|mba|bang|abang|kak|kakak|om|tante|dik|adik|dek|mr|mrs|"
                     r"ms|si|sdr|saudara|saudari|teman|temanku|temen)\s+")


def person_key(name: str) -> str:
    n = " ".join(re.sub(r"[^0-9a-zà-ÿ]+", " ", (name or "").lower()).split())
    prev = None
    while prev != n:
        prev, n = n, _TITLES.sub("", n)
    return n


def display_name(name: str) -> str:
    n = " ".join((name or "").split()).strip(" .,'\"")
    return n.title() if n.islower() else n


# ---- dates ---------------------------------------------------------------------------------------------------
def resolve_date(raw, today: dt.date) -> dt.date | None:
    """A due date: YYYY-MM-DD from the model, or besok / lusa / Jumat / tanggal 5 / minggu depan. Raises ValueError."""
    t = str(raw or "").strip().lower()
    if not t:
        return None
    if re.match(r"^\d{4}-\d{2}-\d{2}", t):
        try:
            return dt.date.fromisoformat(t[:10])
        except ValueError:
            raise ValueError(f"tanggal '{raw}' tidak valid")
    if t in ("hari ini", "sekarang"):
        return today
    if t in ("besok", "besuk"):
        return today + dt.timedelta(days=1)
    if t == "lusa":
        return today + dt.timedelta(days=2)
    if t in ("minggu depan", "pekan depan"):
        return today + dt.timedelta(days=7)
    if t in ("bulan depan",):
        return (today.replace(day=1) + dt.timedelta(days=32)).replace(day=min(today.day, 28))
    for i, d in enumerate(_DAYS):
        if re.fullmatch(rf"(?:hari\s+)?{d.lower()}(?:\s+depan)?", t):
            ahead = (i - today.weekday()) % 7 or 7
            return today + dt.timedelta(days=ahead)
    m = re.fullmatch(r"(?:tanggal|tgl\.?)?\s*(\d{1,2})(?:[-/](\d{1,2})(?:[-/](\d{2,4}))?)?", t)
    if m:
        day, mon, yr = int(m.group(1)), m.group(2), m.group(3)
        try:
            if mon:
                y = int(yr) + (2000 if yr and len(yr) == 2 else 0) if yr else today.year
                d = dt.date(y, int(mon), day)
                return d if yr or d >= today else d.replace(year=today.year + 1)
            d = today.replace(day=day)
            if d < today:  # "tanggal 5" said on the 20th = the 5th of next month
                d = (today.replace(day=1) + dt.timedelta(days=32)).replace(day=day)
            return d
        except ValueError:
            raise ValueError(f"tanggal '{raw}' tidak valid")
    raise ValueError(f"tanggal '{raw}' tidak bisa dibaca, pakai YYYY-MM-DD")


def day_word(d: dt.date, today: dt.date) -> str:
    n = (d - today).days
    return {0: "hari ini", 1: "besok", 2: "lusa", -1: "kemarin"}.get(n) or f"{_DAYS[d.weekday()]} {d:%d-%m-%Y}"


# ---- store ---------------------------------------------------------------------------------------------------
@dataclass
class Entry:
    id: int
    person: str
    person_key: str
    kind: str
    amount: int
    note: str
    due: dt.date | None
    reminder_id: int | None
    created_at: str

    @property
    def signed(self) -> int:
        return SIGN[self.kind] * self.amount


@dataclass
class OpenLoan:
    entry: Entry
    left: int  # rupiah not yet paid back


@dataclass
class Person:
    name: str
    key: str
    balance: int                    # > 0 the person owes Master, < 0 Master owes the person
    entries: list[Entry] = field(default_factory=list)
    open: list[OpenLoan] = field(default_factory=list)

    @property
    def next_due(self) -> dt.date | None:
        return min((o.entry.due for o in self.open if o.entry.due), default=None)

    def sentence(self) -> str:
        if self.balance > 0:
            return f"{self.name} berhutang ke Master {rupiah(self.balance)}"
        if self.balance < 0:
            return f"Master berhutang ke {self.name} {rupiah(self.balance)}"
        return f"hutang piutang dengan {self.name} sudah lunas"


def settle(entries: list[Entry]) -> list[OpenLoan]:
    """What is still open, oldest first: payments (and loans the other way) pay off the oldest loans first."""
    open_: list[OpenLoan] = []
    for e in entries:
        v = e.signed
        while v and open_ and (open_[0].left > 0) != (v > 0):
            o = open_[0]
            take = min(abs(v), abs(o.left))
            o.left += take if o.left < 0 else -take
            v += -take if v > 0 else take
            if o.left == 0:
                open_.pop(0)
        if v:
            open_.append(OpenLoan(e, v))  # a new loan, or an overpayment that turns the balance around
    return open_


class LedgerStore:
    def __init__(self, path: str | Path, clock=dt.datetime.now):
        self.path = Path(path)
        self.clock = clock
        if str(path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.executescript(SCHEMA)
        self.db.commit()

    def today(self) -> dt.date:
        return self.clock().date()

    @staticmethod
    def _row(r) -> Entry:
        return Entry(r[0], r[1], r[2], r[3], r[4], r[5], dt.date.fromisoformat(r[6]) if r[6] else None, r[7], r[8])

    COLS = "id, person, person_key, kind, amount, note, due, reminder_id, created_at"

    def add(self, person: str, kind: str, amount: int, note: str = "", due: dt.date | None = None) -> Entry:
        if kind not in SIGN:
            raise ValueError(f"jenis catatan '{kind}' tidak dikenal")
        if amount <= 0:
            raise ValueError("jumlah harus lebih dari 0")
        key = person_key(person)
        if not key:
            raise ValueError("nama orangnya kosong")
        known = self.people_names().get(key)
        name = known or display_name(person)
        with self._lock:
            cur = self.db.execute(
                "INSERT INTO ledger(person, person_key, kind, amount, note, due, created_at) VALUES (?,?,?,?,?,?,?)",
                (name, key, kind, int(amount), (note or "").strip(), due.isoformat() if due else None,
                 self.clock().isoformat(timespec="seconds")))
            self.db.commit()
            return self.get(cur.lastrowid, locked=True)

    def get(self, eid: int, locked: bool = False) -> Entry | None:
        def q():
            return self.db.execute(f"SELECT {self.COLS} FROM ledger WHERE id=?", (eid,)).fetchone()
        if locked:
            r = q()
        else:
            with self._lock:
                r = q()
        return self._row(r) if r else None

    def set_reminder(self, eid: int, rid: int | None):
        with self._lock:
            self.db.execute("UPDATE ledger SET reminder_id=? WHERE id=?", (rid, eid))
            self.db.commit()

    def delete(self, eid: int) -> bool:
        with self._lock:
            n = self.db.execute("DELETE FROM ledger WHERE id=?", (eid,)).rowcount
            self.db.commit()
        return bool(n)

    def entries(self, key: str | None = None) -> list[Entry]:
        with self._lock:
            if key is None:
                rows = self.db.execute(f"SELECT {self.COLS} FROM ledger ORDER BY id").fetchall()
            else:
                rows = self.db.execute(f"SELECT {self.COLS} FROM ledger WHERE person_key=? ORDER BY id", (key,)).fetchall()
        return [self._row(r) for r in rows]

    def people_names(self) -> dict[str, str]:
        with self._lock:
            return {r[0]: r[1] for r in self.db.execute(  # the name as first said
                "SELECT person_key, person FROM ledger WHERE id IN (SELECT MIN(id) FROM ledger GROUP BY person_key)")}

    def people(self) -> list[Person]:
        by: dict[str, list[Entry]] = {}
        for e in self.entries():
            by.setdefault(e.person_key, []).append(e)
        out = []
        for key, es in by.items():
            out.append(Person(es[0].person, key, sum(e.signed for e in es), es, settle(es)))
        return sorted(out, key=lambda p: (p.balance == 0, -abs(p.balance), p.name.lower()))

    def person(self, key: str) -> Person | None:
        es = self.entries(key)
        return Person(es[0].person, key, sum(e.signed for e in es), es, settle(es)) if es else None

    def find(self, name: str) -> tuple[str | None, list[str]]:
        """(the person's key, other close names). Close spellings count (Whisper: 'Rismawan' / 'Risma wan')."""
        key = person_key(name)
        names = self.people_names()
        if not key:
            return None, []
        if key in names:
            return key, []
        squash = {k.replace(" ", ""): k for k in names}
        if key.replace(" ", "") in squash:
            return squash[key.replace(" ", "")], []
        words = key.split()
        starts = [k for k in names if k.split()[:len(words)] == words]  # "Budi" = "Budi Santoso", not "Budi Hartono"
        close = [k for k in difflib.get_close_matches(key, list(names), n=3, cutoff=0.8)  # Whisper spellings
                 if k.split()[0][:1] == key[:1] and len(k.split()) == len(words)]
        cands = list(dict.fromkeys(close + starts))
        if len(cands) == 1:
            return cands[0], []
        return None, [names[k] for k in cands]

    def totals(self) -> tuple[int, int]:
        """(owed to Master, Master owes)."""
        ps = self.people()
        return sum(p.balance for p in ps if p.balance > 0), -sum(p.balance for p in ps if p.balance < 0)


# ---- tools ---------------------------------------------------------------------------------------------------
def _when(e: Entry) -> str:
    return e.created_at[:10]


def make_ledger_tools(store: LedgerStore, reminders=None, remind_time: str = "09:00") -> list[Tool]:
    def remind_for(e: Entry) -> str:
        """A spoken reminder on the due date (if Inem has reminders). The sentence to add to the reply."""
        if reminders is None or not e.due:
            return ""
        try:
            h, m = (int(x) for x in remind_time.split(":"))
        except ValueError:
            h, m = 9, 0
        at = dt.datetime.combine(e.due, dt.time(h, m))
        now = reminders.now()
        if at <= now:
            return ""
        what = (f"tagih {e.person} {rupiah(e.amount)}" if e.kind == "pinjamkan"
                else f"bayar hutang ke {e.person} {rupiah(e.amount)}") + (f" ({e.note})" if e.note else "")
        r = reminders.add(f"jatuh tempo: {what}", at, origin="hutang")
        store.set_reminder(e.id, r.id)
        return f" Inem akan mengingatkan Master {day_word(e.due, store.today())} jam {at:%H.%M}."

    def cancel_settled(before: list[OpenLoan], after: list[OpenLoan]):
        if reminders is None:
            return
        still = {o.entry.id for o in after}
        for o in before:
            if o.entry.id not in still and o.entry.reminder_id:
                r = reminders.get(o.entry.reminder_id)
                if r and r.status == "pending":
                    reminders.cancel(r.id)

    def who(a, required=True) -> tuple[str | None, str | None]:
        """(key of a known person, error)."""
        name = str(a.get("person") or "").strip()
        if not name:
            return None, "ERROR: sebut nama orangnya" if required else None
        key, others = store.find(name)
        if key:
            return key, None
        if others:
            return None, f"ERROR: ada beberapa nama yang mirip '{name}': {', '.join(others)}. Sebut yang mana."
        return None, f"NEW:{name}"

    def record(a):
        amount = parse_rupiah(a.get("amount"))
        if not amount:
            return f"ERROR: jumlah uang '{a.get('amount')}' tidak bisa dibaca (contoh: '50 ribu', 'Rp150.000', '1,5 juta')"
        owes = str(a.get("who_owes") or "").lower()
        if owes not in ("orang_itu", "master"):
            return "ERROR: who_owes harus 'orang_itu' (orang itu berhutang ke Master) atau 'master' (Master berhutang)"
        key, err = who(a)
        if err and not err.startswith("NEW:"):
            return err
        name = err[4:] if err else store.person(key).name
        due = resolve_date(a.get("due"), store.today())
        before = store.person(person_key(name) if key is None else key)
        e = store.add(name, "pinjamkan" if owes == "orang_itu" else "pinjam", amount, a.get("note") or "", due)
        p = store.person(e.person_key)
        cancel_settled(before.open if before else [], p.open)
        what = (f"{e.person} berhutang ke Master {rupiah(amount)}" if e.kind == "pinjamkan"
                else f"Master berhutang ke {e.person} {rupiah(amount)}")
        extra = f" untuk {e.note}" if e.note else ""
        tempo = f", jatuh tempo {day_word(due, store.today())}" if due else ""
        return f"OK: dicatat #{e.id}: {what}{extra}{tempo}.{remind_for(e)} Sekarang {p.sentence()}."

    def v_record(a):
        if not parse_rupiah(a.get("amount")):
            raise ValueError(f"jumlah uang '{a.get('amount')}' tidak bisa dibaca")
        if not person_key(str(a.get("person") or "")):
            raise ValueError("nama orangnya kosong")
        resolve_date(a.get("due"), store.today())

    def payment(a):
        key, err = who(a)
        if err:
            return err if not err.startswith("NEW:") else f"ERROR: belum ada catatan hutang piutang dengan {err[4:]}"
        p = store.person(key)
        raw = a.get("amount")
        whole = raw in (None, "") or bool(ALL_RE.search(str(raw)))
        amount = abs(p.balance) if whole else parse_rupiah(raw)
        if not amount:
            if whole:
                return f"ERROR: {p.sentence()}, jadi tidak ada yang perlu dibayar"
            return f"ERROR: jumlah uang '{raw}' tidak bisa dibaca"
        paid_by = str(a.get("who_paid") or "").lower()
        if paid_by not in ("orang_itu", "master"):
            if p.balance == 0:
                return f"ERROR: {p.sentence()}. Sebut siapa yang membayar (who_paid)."
            paid_by = "orang_itu" if p.balance > 0 else "master"
        kind = "terima" if paid_by == "orang_itu" else "bayar"
        e = store.add(p.name, kind, amount, a.get("note") or "")
        after = store.person(key)
        cancel_settled(p.open, after.open)
        did = f"{p.name} membayar Master {rupiah(amount)}" if kind == "terima" else f"Master membayar {p.name} {rupiah(amount)}"
        over = ""
        if (p.balance > 0 and after.balance < 0) or (p.balance < 0 and after.balance > 0):
            over = f" Kelebihan bayar {rupiah(after.balance)}."
        return f"OK: dicatat #{e.id}: {did}.{over} Sekarang {after.sentence()}."

    def listing(a):
        today = store.today()
        if str(a.get("person") or "").strip():
            key, err = who(a)
            if err:
                return err if not err.startswith("NEW:") else f"OK: tidak ada catatan hutang piutang dengan {err[4:]}."
            p = store.person(key)
            lines = [f"OK: {p.sentence()}."]
            if p.open and p.balance:
                dues = [f"{rupiah(o.left)} jatuh tempo {day_word(o.entry.due, today)}" + (" (TERLAMBAT)" if o.entry.due < today else "")
                        for o in p.open if o.entry.due]
                if dues:
                    lines.append("Belum dibayar: " + "; ".join(dues) + ".")
            lines.append("Riwayat:")
            for e in p.entries[-15:]:
                lines.append(f"#{e.id} {_when(e)} {KIND_TEXT[e.kind]} {rupiah(e.amount)}" + (f" ({e.note})" if e.note else "")
                             + (f", jatuh tempo {e.due:%d-%m-%Y}" if e.due else ""))
            return "\n".join(lines)
        ps = store.people()
        open_ = [p for p in ps if p.balance]
        if not open_:
            return "OK: tidak ada hutang piutang yang belum lunas." + (f" ({len(ps)} orang sudah lunas)" if ps else "")
        owed, owe = store.totals()
        lines = [f"OK: total orang berhutang ke Master {rupiah(owed)}; total Master berhutang {rupiah(owe)}."]
        for p in open_:
            d = p.next_due
            tempo = f", jatuh tempo {day_word(d, today)}" + (" (TERLAMBAT)" if d < today else "") if d else ""
            lines.append(f"- {p.sentence()}{tempo}")
        return "\n".join(lines)

    def confirm_delete(a):
        e = _entry(a)
        if e is None:
            return None  # run() reports the error
        return f"Hapus catatan #{e.id}: {KIND_TEXT[e.kind].lower()} {e.person} {rupiah(e.amount)}? Ini tidak bisa dibatalkan."

    def _entry(a) -> Entry | None:
        try:
            return store.get(int(str(a.get("id") or "").lstrip("#")))
        except ValueError:
            return None

    def delete(a):
        e = _entry(a)
        if e is None:
            return f"ERROR: tidak ada catatan hutang piutang nomor {a.get('id')}"
        before = store.person(e.person_key)
        store.delete(e.id)
        if reminders is not None and e.reminder_id:
            r = reminders.get(e.reminder_id)
            if r and r.status == "pending":
                reminders.cancel(r.id)
        after = store.person(e.person_key)
        if after:
            cancel_settled(before.open, after.open)
        rest = after.sentence() if after else f"tidak ada catatan lagi dengan {e.person}"
        return f"OK: catatan #{e.id} dihapus. Sekarang {rest}."

    amount_desc = s("jumlah uang persis seperti kata Master, mis. '50 ribu', 'Rp150.000', '1,5 juta'; program yang "
                    "menghitung angkanya")
    return [
        Tool("debt_record",
             "Catat hutang piutang Master (uang dipinjam atau dipinjamkan). who_owes='orang_itu' jika ORANG ITU "
             "berhutang ke Master (mis. 'Budi pinjam uangku 50 ribu', 'Budi hutang ke aku', 'catat piutang Budi'); "
             "who_owes='master' jika MASTER yang berhutang (mis. 'aku pinjam uang Andi 200 ribu', 'aku hutang ke "
             "Andi', 'catat hutangku ke Andi'). Bukan untuk pembayaran (pakai debt_payment).",
             params(["person", "who_owes", "amount"],
                    person=s("nama orangnya, mis. 'Budi', 'Pak Rahmat'"),
                    who_owes={"type": "string", "enum": ["orang_itu", "master"],
                              "description": "siapa yang berhutang: orang_itu (piutang Master) atau master (hutang Master)"},
                    amount=amount_desc,
                    note=s("untuk apa, singkat, mis. 'makan siang', 'bensin' (boleh kosong)"),
                    due=s("jatuh tempo YYYY-MM-DD, HANYA jika Master menyebut kapan harus dibayar")),
             record, validate=v_record),
        Tool("debt_payment",
             "Catat pembayaran hutang piutang: 'Budi sudah bayar 20 ribu', 'aku sudah bayar Andi', 'hutang Budi "
             "lunas'. Program tahu siapa yang membayar dari saldo; isi who_paid hanya jika Master menyebutnya.",
             params(["person"],
                    person=s("nama orangnya"),
                    amount=s("jumlah yang dibayar, mis. '20 ribu'; 'lunas' atau kosong = seluruh sisa"),
                    who_paid={"type": "string", "enum": ["orang_itu", "master"],
                              "description": "orang_itu = orang itu membayar Master; master = Master membayar"},
                    note=s("keterangan singkat (boleh kosong)")),
             payment),
        Tool("debt_list",
             "Lihat hutang piutang Master: siapa saja yang berhutang ke Master, Master berhutang ke siapa, totalnya, "
             "jatuh temponya. Isi person untuk riwayat satu orang ('Budi masih hutang berapa?').",
             params([], person=s("nama orang (boleh kosong = semua)")), listing, action=False),
        Tool("debt_delete", "Hapus satu catatan hutang piutang yang salah, berdasarkan nomornya (lihat debt_list).",
             params(["id"], id={"type": "integer", "description": "nomor catatan"}), delete, confirm=confirm_delete),
    ]


def ledger_view(store: LedgerStore) -> dict:
    """For the "Hutang" tab of the web panel."""
    today = store.today()
    owed, owe = store.totals()
    people = []
    for p in store.people():
        d = p.next_due
        people.append({
            "name": p.name, "key": p.key, "balance": p.balance, "text": p.sentence(), "amount": rupiah(p.balance),
            "due": d.isoformat() if d else None, "when": day_word(d, today) if d else "", "late": bool(d and d < today),
            "entries": [{"id": e.id, "kind": e.kind, "what": KIND_TEXT[e.kind], "amount": rupiah(e.amount),
                         "note": e.note, "date": _when(e), "due": e.due.isoformat() if e.due else None}
                        for e in reversed(p.entries[-20:])]})
    return {"owed": owed, "owe": owe, "owed_text": rupiah(owed), "owe_text": rupiah(owe), "people": people}
