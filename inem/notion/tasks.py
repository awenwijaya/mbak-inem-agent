"""Master's task database in Notion: "ada tugas apa?" is read from it, new tasks and reminders become rows.

The database's columns are found from its schema, so any task database works: the title column, a Status column
(done = the options in its "Complete" group) or else a checkbox, and a date column (with a time = a spoken
reminder). Times are written with this Mac's UTC offset, e.g. 2026-12-23T15:00:00+07:00.
"""
from __future__ import annotations

import datetime as dt
import re
import time
from dataclasses import dataclass

from .api import NotionAPI, NotionError, plain, title_of

_DAYS = ["Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"]
TASK_DB_WORDS = re.compile(r"\b(?:tasks?|tugas|to-?dos?|todo|kerjaan|pekerjaan|pending|reminders?|pengingat|"
                           r"jobs?|backlog|aktivitas|kegiatan|agenda)\b", re.I)
DATE_WORDS = ["due", "deadline", "tenggat", "tanggal", "date", "jadwal", "waktu", "reminder", "pengingat", "when",
              "jatuh tempo", "target", "do date"]
DONE_GROUP = re.compile(r"^(?:complete[d]?|done|selesai|finished|closed|beres)$", re.I)
DONE_NAME = re.compile(r"^(?:done|complete[d]?|selesai|finished|beres|closed|sudah)\b", re.I)
CHECK_WORDS = re.compile(r"\b(?:done|selesai|complete[d]?|beres|finished|sudah)\b", re.I)


def day_word(d: dt.date, today: dt.date) -> str:
    n = (d - today).days
    return {0: "hari ini", 1: "besok", 2: "lusa", -1: "kemarin"}.get(n) or f"{_DAYS[d.weekday()]} {d:%d-%m-%Y}"


def parse_start(s: str | None) -> tuple[dt.date | None, dt.datetime | None]:
    """Notion date start -> (date, local datetime if it has a time)."""
    if not s:
        return None, None
    try:
        if "T" not in s:
            return dt.date.fromisoformat(s[:10]), None
        t = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
        if t.tzinfo:
            t = t.astimezone().replace(tzinfo=None)
        return t.date(), t.replace(second=0, microsecond=0)
    except ValueError:
        return None, None


def iso_local(t: dt.datetime) -> str:
    return t.replace(second=0, microsecond=0).astimezone().isoformat()


@dataclass
class NTask:
    id: str
    title: str
    due: dt.date | None = None
    at: dt.datetime | None = None  # due with a time of day
    status: str = ""
    url: str = ""

    @property
    def time(self) -> str | None:
        return f"{self.at:%H:%M}" if self.at else None


@dataclass
class Schema:
    ds_id: str
    name: str
    title: str
    status: str | None = None
    done: tuple[str, ...] = ()   # option names that mean done
    done_set: str | None = None  # the option to set when Master says it's finished
    checkbox: str | None = None
    date: str | None = None

    @property
    def props(self) -> list[str]:
        return [p for p in (self.title, self.status, self.checkbox, self.date) if p]


def read_schema(ds: dict) -> Schema:
    props = ds.get("properties") or {}
    title = next((n for n, p in props.items() if p.get("type") == "title"), None)
    if not title:
        raise ValueError("database itu tidak punya kolom judul")
    status, done, done_set = None, (), None
    for n, p in props.items():
        if p.get("type") != "status":
            continue
        st = p.get("status") or {}
        opts = {o.get("id"): o.get("name") for o in st.get("options") or []}
        group = next((g for g in st.get("groups") or [] if DONE_GROUP.match(str(g.get("name") or "").strip())), None)
        names = [opts[i] for i in (group or {}).get("option_ids") or [] if i in opts] or \
            [v for v in opts.values() if DONE_NAME.match(str(v))]
        if names:
            status, done = n, tuple(names)
            done_set = next((x for x in names if DONE_NAME.match(x)), names[0])
            break
    checkbox = None
    if not status:
        boxes = [n for n, p in props.items() if p.get("type") == "checkbox"]
        checkbox = next((b for b in boxes if CHECK_WORDS.search(b)), boxes[0] if boxes else None)
    dates = [n for n, p in props.items() if p.get("type") == "date"]
    date = next((d for w in DATE_WORDS for d in dates if w in d.lower()), dates[0] if dates else None)
    return Schema(ds.get("id", ""), title_of(ds) or "Tugas", title, status, done, done_set, checkbox, date)


def looks_like_tasks(ds: dict) -> int:
    """How much a data source looks like a task list (0 = not at all)."""
    try:
        sc = read_schema(ds)
    except ValueError:
        return 0
    score = (2 if sc.status else 1 if sc.checkbox else 0) + (1 if sc.date else 0)
    if not score:
        return 0
    return score + (3 if TASK_DB_WORDS.search(title_of(ds)) else 0)


class NotionTasks:
    def __init__(self, api: NotionAPI, ncfg=None, clock=dt.datetime.now):
        self.api = api
        self.wanted = str(getattr(ncfg, "tasks_database", "") or "").strip()
        self.clock = clock
        self._schema: tuple[float, Schema] | None = None
        self._open: tuple[float, list[NTask]] | None = None

    def today(self) -> dt.date:
        return self.clock().date()

    # ---- which database --------------------------------------------------------------------------------------
    def candidates(self) -> list[dict]:
        return list(self.api.iter_search(kind="data_source", limit=200))

    def schema(self, fresh: bool = False) -> Schema:
        if self._schema and not fresh and time.monotonic() - self._schema[0] < 600:
            return self._schema[1]
        saved = self.api.tokens.load()
        ds = None
        if not self.wanted and saved.get("tasks_data_source"):
            try:
                ds = self.api.data_source(saved["tasks_data_source"])
            except NotionError as e:
                if e.status not in (404, 400):
                    raise
        if ds is None:
            ds = self.pick(self.candidates(), self.wanted)
        sc = read_schema(ds)
        self._schema = (time.monotonic(), sc)
        return sc

    @staticmethod
    def pick(sources: list[dict], wanted: str = "") -> dict:
        if not sources:
            raise ValueError("belum ada database Notion yang dihubungkan ke koneksi Inem (buka database tugasnya "
                             "di Notion, menu ... > Connections > pilih koneksi Inem)")
        if wanted:
            w = wanted.lower()
            hit = [d for d in sources if d.get("id", "").replace("-", "") == w.replace("-", "")] or \
                [d for d in sources if title_of(d).lower() == w] or [d for d in sources if w in title_of(d).lower()]
            if not hit:
                raise ValueError(f"database Notion '{wanted}' tidak ketemu di antara yang dihubungkan ke Inem: "
                                 + ", ".join(title_of(d) or "(tanpa judul)" for d in sources[:10]))
            return hit[0]
        scored = sorted(((looks_like_tasks(d), i, d) for i, d in enumerate(sources)), key=lambda x: (-x[0], x[1]))
        if not scored or scored[0][0] == 0:
            raise ValueError("tidak ada database Notion yang terlihat seperti daftar tugas (butuh kolom Status atau "
                             "checkbox). Pilih dengan: python -m inem.notion use \"Nama Database\"")
        if len(scored) > 1 and scored[1][0] == scored[0][0]:
            names = ", ".join(title_of(d) for s, _, d in scored if s == scored[0][0])
            raise ValueError(f"ada beberapa database tugas di Notion ({names}). Pilih satu dengan: "
                             f"python -m inem.notion use \"Nama Database\"")
        return scored[0][2]

    # ---- reading ---------------------------------------------------------------------------------------------
    def _task(self, sc: Schema, page: dict) -> NTask:
        props = page.get("properties") or {}
        due, at = parse_start(((props.get(sc.date) or {}).get("date") or {}).get("start")) if sc.date else (None, None)
        st = ((props.get(sc.status) or {}).get("status") or {}).get("name", "") if sc.status else ""
        title = plain((props.get(sc.title) or {}).get("title")).strip()
        return NTask(page.get("id", ""), " ".join(title.split()), due, at, st or "", page.get("url", ""))

    def open_tasks(self, cache_s: float = 0) -> list[NTask]:
        if cache_s and self._open and time.monotonic() - self._open[0] < cache_s:
            return self._open[1]
        sc = self.schema()
        if sc.status:
            filt = {"and": [{"property": sc.status, "status": {"does_not_equal": d}} for d in sc.done]}
        elif sc.checkbox:
            filt = {"property": sc.checkbox, "checkbox": {"equals": False}}
        else:
            filt = None
        sorts = [{"property": sc.date, "direction": "ascending"}] if sc.date else None
        tasks = [t for t in (self._task(sc, p) for p in self.api.query(sc.ds_id, filt, sorts, sc.props)) if t.title]
        far = dt.date.max
        tasks.sort(key=lambda t: (t.due or far, t.time or "99:99", t.title.lower()))
        self._open = (time.monotonic(), tasks)
        return tasks

    def summary(self, limit: int = 30) -> str:
        sc = self.schema()
        tasks = self.open_tasks()
        if not tasks:
            return f"OK: tidak ada tugas yang belum selesai di Notion (database {sc.name})."
        today = self.today()
        groups: dict[str, list[str]] = {"TERLAMBAT": [], "HARI INI": [], "NANTI": [], "TANPA TANGGAL": []}
        for t in tasks:
            key = "TANPA TANGGAL" if not t.due else "TERLAMBAT" if t.due < today else \
                "HARI INI" if t.due == today else "NANTI"
            when = (f" [{day_word(t.due, today)}" + (f" jam {t.at:%H.%M}" if t.at else "") + "]") if t.due else ""
            st = f" ({t.status})" if t.status and sc.status else ""
            groups[key].append(f"- {t.title}{when}{st}")
        out = [f"OK: {len(tasks)} tugas belum selesai di Notion (database {sc.name}):"]
        n = 0
        for k, items in groups.items():
            if items and n < limit:
                out.append(f"{k}:")
                out += items[:limit - n]
                n += len(items[:limit - n])
        if len(tasks) > n:
            out.append(f"... dan {len(tasks) - n} lagi")
        return "\n".join(out)

    def match(self, q: str) -> list[NTask]:
        q = " ".join((q or "").lower().split())
        words = [w for w in re.findall(r"\w+", q) if len(w) > 2]
        tasks = self.open_tasks()
        exact = [t for t in tasks if t.title.lower() == q]
        return exact or [t for t in tasks if words and all(w in t.title.lower() for w in words)] or \
            [t for t in tasks if words and sum(w in t.title.lower() for w in words) * 2 >= len(words)]

    # ---- writing ---------------------------------------------------------------------------------------------
    def _date_value(self, due: dt.date | None, at: dt.datetime | None) -> dict:
        start = iso_local(at) if at else due.isoformat() if due else None
        return {"date": {"start": start}} if start else {"date": None}

    def add(self, text: str, due: dt.date | None = None, at: dt.datetime | None = None) -> tuple[NTask, bool]:
        """(task, created). An open task with the same title and time is not written twice."""
        sc = self.schema()
        text = " ".join(text.split())[:2000]
        if (due or at) and not sc.date:
            raise ValueError(f"database {sc.name} tidak punya kolom tanggal, jadi waktunya tidak bisa disimpan")
        day = at.date() if at else due
        for t in self.open_tasks():
            if t.title.lower() == text.lower() and t.due == day and (t.at == at if at else True):
                return t, False
        props: dict = {sc.title: {"title": [{"text": {"content": text}}]}}
        if sc.date and (due or at):
            props[sc.date] = self._date_value(due, at)
        page = self.api.create_page(sc.ds_id, props)
        self._open = None
        return NTask(page.get("id", ""), text, day, at, "", page.get("url", "")), True

    def complete(self, t: NTask):
        sc = self.schema()
        if sc.status:
            props = {sc.status: {"status": {"name": sc.done_set}}}
        elif sc.checkbox:
            props = {sc.checkbox: {"checkbox": True}}
        else:
            raise ValueError(f"database {sc.name} tidak punya kolom Status atau checkbox untuk menandai selesai")
        self.api.update_page(t.id, props)
        self._open = None

    def move(self, page_id: str, at: dt.datetime):
        sc = self.schema()
        if sc.date:
            self.api.update_page(page_id, {sc.date: self._date_value(None, at)})
            self._open = None

    def trash(self, page_id: str):
        self.api.update_page(page_id, in_trash=True)
        self._open = None
