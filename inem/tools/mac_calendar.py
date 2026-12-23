"""Master's macOS Calendar (iCloud, Google, Exchange... whatever is in the Calendar app): read today's / a day's events
and add new ones.

Access goes through a tiny helper app, "Mbak Inem Kalender.app" (scripts/build_app.py --calendar), with its own
Calendar permission. Why not Mbak Inem itself: macOS only shows the Calendar prompt to an app that says why in its
Info.plist, and rebuilding Mbak Inem.app (signed ad hoc) would make macOS forget its Accessibility, microphone and
screen permissions. The helper is started with `open -W` for each request (about a second), does one thing with
EventKit and writes the answer to a file Inem reads. Nothing leaves the Mac.

    python -m inem.tools.mac_calendar <request.json> <answer.json>     (what the helper app runs)
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable

from .base import Tool

HELPER_NAME = "Mbak Inem Kalender.app"
HARI = ["Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"]
BULAN = ["Januari", "Februari", "Maret", "April", "Mei", "Juni", "Juli", "Agustus", "September", "Oktober",
         "November", "Desember"]
NO_ACCESS = ("Inem belum diizinkan membuka Kalender. Buka System Settings > Privacy & Security > Calendars, lalu "
             "nyalakan \"Mbak Inem Kalender\" (Full Access).")


@dataclass
class Event:
    title: str
    start: dt.datetime
    end: dt.datetime
    all_day: bool = False
    location: str = ""
    calendar: str = ""
    id: str = ""

    def to_json(self) -> dict:
        d = asdict(self)
        d["start"], d["end"] = self.start.isoformat(), self.end.isoformat()
        return d

    @classmethod
    def from_json(cls, d: dict) -> "Event":
        return cls(d.get("title") or "(tanpa judul)", dt.datetime.fromisoformat(d["start"]),
                   dt.datetime.fromisoformat(d["end"]), bool(d.get("all_day")), d.get("location") or "",
                   d.get("calendar") or "", d.get("id") or "")


# ---- inside the helper app: EventKit ------------------------------------------------------------------------------
class EventKitStore:
    def __init__(self):
        import EventKit
        self.ek = EventKit
        self.store = EventKit.EKEventStore.alloc().init()

    def status(self) -> str:
        s = int(self.ek.EKEventStore.authorizationStatusForEntityType_(self.ek.EKEntityTypeEvent))
        return {0: "notyet", 1: "restricted", 2: "denied", 3: "full", 4: "writeonly"}.get(s, "unknown")

    def ensure(self, wait_s: float = 120) -> bool:
        st = self.status()
        if st == "full":
            return True
        if st not in ("notyet", "writeonly"):
            return False
        done, out = threading.Event(), {}

        def handler(granted, error):
            out["ok"] = bool(granted)
            done.set()
        self.store.requestFullAccessToEventsWithCompletion_(handler)  # macOS shows its prompt once
        done.wait(wait_s)
        if out.get("ok"):
            self.store = self.ek.EKEventStore.alloc().init()  # a fresh store sees the calendars
        return bool(out.get("ok"))

    @staticmethod
    def _ns(t: dt.datetime):
        from Foundation import NSDate
        return NSDate.dateWithTimeIntervalSince1970_(t.timestamp())

    @staticmethod
    def _py(d) -> dt.datetime:
        return dt.datetime.fromtimestamp(d.timeIntervalSince1970()).replace(microsecond=0)

    def events(self, start: dt.datetime, end: dt.datetime) -> list[Event]:
        pred = self.store.predicateForEventsWithStartDate_endDate_calendars_(self._ns(start), self._ns(end), None)
        out = []
        for e in self.store.eventsMatchingPredicate_(pred) or []:
            if self._declined(e):
                continue
            cal = e.calendar()
            out.append(Event(str(e.title() or "(tanpa judul)"), self._py(e.startDate()), self._py(e.endDate()),
                             bool(e.isAllDay()), str(e.location() or ""), str(cal.title() if cal else ""),
                             str(e.eventIdentifier() or "")))
        out.sort(key=lambda e: (not e.all_day, e.start, e.title.lower()))
        return out

    def _declined(self, e) -> bool:
        try:
            for a in e.attendees() or []:
                if a.isCurrentUser() and int(a.participantStatus()) == 3:  # EKParticipantStatusDeclined
                    return True
        except Exception:
            pass
        return False

    def calendars(self) -> list:
        return [c for c in self.store.calendarsForEntityType_(self.ek.EKEntityTypeEvent) or []
                if c.allowsContentModifications()]

    def add(self, title: str, start: dt.datetime, end: dt.datetime, all_day: bool = False, location: str = "",
            calendar: str = "") -> Event:
        ev = self.ek.EKEvent.eventWithEventStore_(self.store)
        ev.setTitle_(title)
        ev.setStartDate_(self._ns(start))
        ev.setEndDate_(self._ns(end))
        ev.setAllDay_(all_day)
        if location:
            ev.setLocation_(location)
        cal = None
        if calendar:
            want = calendar.strip().lower()
            cal = next((c for c in self.calendars() if str(c.title()).strip().lower() == want), None)
        ev.setCalendar_(cal or self.store.defaultCalendarForNewEvents())
        ok, err = self.store.saveEvent_span_commit_error_(ev, self.ek.EKSpanThisEvent, True, None)
        if not ok:
            raise RuntimeError(str(err.localizedDescription()) if err else "Kalender menolak menyimpan acaranya")
        return Event(title, start, end, all_day, location, str(ev.calendar().title()), str(ev.eventIdentifier()))

    def remove(self, event_id: str) -> bool:
        ev = self.store.eventWithIdentifier_(event_id)
        if ev is None:
            return False
        ok, _err = self.store.removeEvent_span_commit_error_(ev, self.ek.EKSpanThisEvent, True, None)
        return bool(ok)


def serve(req: dict, store=None) -> dict:
    """One request inside the helper: {"op": "events"|"add"|"remove"|"status", ...} -> answer."""
    try:
        store = store or EventKitStore()
        op = req.get("op")
        if op == "status":
            return {"ok": True, "status": store.status()}
        if not store.ensure():
            return {"ok": False, "error": "no_access", "status": store.status()}
        if op == "events":
            evs = store.events(dt.datetime.fromisoformat(req["start"]), dt.datetime.fromisoformat(req["end"]))
            return {"ok": True, "events": [e.to_json() for e in evs]}
        if op == "add":
            e = store.add(req["title"], dt.datetime.fromisoformat(req["start"]), dt.datetime.fromisoformat(req["end"]),
                          bool(req.get("all_day")), req.get("location") or "", req.get("calendar") or "")
            return {"ok": True, "event": e.to_json()}
        if op == "remove":
            return {"ok": store.remove(req["id"])}
        return {"ok": False, "error": f"unknown op {op!r}"}
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


def helper_main(argv: list[str]) -> int:
    req_path, out_path = argv[0], argv[1]
    req = json.loads(Path(req_path).read_text())
    ans = serve(req)
    Path(out_path).write_text(json.dumps(ans))
    print("calendar helper:", req.get("op"), "->", "ok" if ans.get("ok") else ans.get("error"))
    return 0


# ---- inside Inem: ask the helper ----------------------------------------------------------------------------------
def find_helper(path: str | None = None) -> Path | None:
    for p in ([Path(os.path.expanduser(path))] if path else []) + [
            Path.home() / "Applications" / HELPER_NAME, Path("/Applications") / HELPER_NAME,
            Path(__file__).resolve().parents[2] / "dist" / HELPER_NAME]:
        if p.exists():
            return p
    return None


class CalendarError(RuntimeError):
    pass


class HelperCalendar:
    """`call(request) -> answer` is injectable for tests; by default it runs the helper app."""

    def __init__(self, app: Path | None = None, call: Callable[[dict], dict] | None = None, timeout_s: float = 150):
        self.app, self.timeout_s = app, timeout_s
        self._call = call or self._run
        self.last_added: Event | None = None
        self._allowed = False

    def _run(self, req: dict) -> dict:
        if self.app is None or not Path(self.app).exists():
            raise CalendarError("App \"Mbak Inem Kalender\" belum dipasang (scripts/build_app.py --calendar --install)")
        with tempfile.TemporaryDirectory(prefix="inem-cal-") as d:
            rq, ans = Path(d) / "req.json", Path(d) / "ans.json"
            rq.write_text(json.dumps(req))
            # -W: wait until it is done; -n: a new run each time; -g: never comes to the front
            subprocess.run(["open", "-W", "-n", "-g", "-a", str(self.app), "--args", str(rq), str(ans)],
                           capture_output=True, timeout=self.timeout_s)
            if not ans.exists():
                raise CalendarError("Kalender tidak menjawab")
            return json.loads(ans.read_text())

    def needs_permission(self) -> bool:
        """True while macOS has not asked Master yet (the next request shows the prompt). Denied: CalendarError."""
        if self._allowed:
            return False
        st = self._call({"op": "status"}).get("status")
        if st in ("denied", "restricted"):
            raise CalendarError(NO_ACCESS)
        self._allowed = st == "full"
        return st != "full"

    def call(self, req: dict) -> dict:
        ans = self._call(req)
        if not ans.get("ok"):
            if ans.get("error") == "no_access":
                raise CalendarError(NO_ACCESS)
            raise CalendarError(f"Kalender gagal: {ans.get('error')}")
        return ans

    def events(self, start: dt.datetime, end: dt.datetime) -> list[Event]:
        ans = self.call({"op": "events", "start": start.isoformat(), "end": end.isoformat()})
        return [Event.from_json(d) for d in ans.get("events") or []]

    def add(self, title: str, start: dt.datetime, end: dt.datetime, all_day: bool = False, location: str = "",
            calendar: str = "") -> Event:
        ans = self.call({"op": "add", "title": title, "start": start.isoformat(), "end": end.isoformat(),
                         "all_day": all_day, "location": location, "calendar": calendar})
        self.last_added = Event.from_json(ans["event"])
        return self.last_added

    def remove(self, event_id: str) -> bool:
        return bool(self._call({"op": "remove", "id": event_id}).get("ok"))


# ---- what Inem says -----------------------------------------------------------------------------------------------
def day_name(d: dt.date, today: dt.date) -> str:
    n = (d - today).days
    return {0: "hari ini", 1: "besok", 2: "lusa", -1: "kemarin"}.get(n) or f"{HARI[d.weekday()]} {d.day} {BULAN[d.month - 1]}"


def _hhmm(t: dt.datetime) -> str:
    return f"{t:%H.%M}"


def say_event(e: Event, now: dt.datetime | None = None) -> str:
    if e.all_day:
        s = f"{e.title} sepanjang hari"
    elif now is not None and e.start <= now < e.end:
        s = f"{e.title}, sedang berlangsung sampai jam {_hhmm(e.end)}"
    else:
        s = f"jam {_hhmm(e.start)} {e.title}"
    return s + (f" di {e.location.splitlines()[0]}" if e.location and len(e.location) <= 60 else "")


def _join(items: list[str]) -> str:
    if len(items) <= 2:
        return " dan ".join(items)
    return ", ".join(items[:-1]) + ", dan " + items[-1]


def say_events(events: list[Event], first: dt.date, last: dt.date, now: dt.datetime, max_items: int = 10) -> str:
    """'Jadwal hari ini: jam 09.00 Rapat PPIC dan jam 14.00 Kunjungan supplier.' / several days grouped by day."""
    today = now.date()
    span = day_name(first, today) if first == last else \
        "minggu ini" if first == today and (last - first).days <= 6 and last.weekday() == 6 else \
        f"{day_name(first, today)} sampai {day_name(last, today)}"
    if not events:
        return f"Tidak ada jadwal di kalender {span}."
    shown = events[:max_items]
    more = f" Masih ada {len(events) - max_items} jadwal lainnya." if len(events) > max_items else ""
    if first == last:
        return f"Jadwal {span}: " + _join([say_event(e, now) for e in shown]) + "." + more
    days: dict[dt.date, list[str]] = {}
    for e in shown:
        days.setdefault(e.start.date(), []).append(say_event(e, now))
    parts = [f"{day_name(d, today)}: {_join(v)}" for d, v in sorted(days.items())]
    return f"Jadwal {span}. " + ". ".join(p[0].upper() + p[1:] for p in parts) + "." + more


# ---- which days: "jadwalku hari ini", "agenda besok", "ada rapat apa hari Jumat", "jadwal minggu depan" -----------
_WEEKDAYS = {"senin": 0, "selasa": 1, "rabu": 2, "kamis": 3, "jumat": 4, "jum'at": 4, "sabtu": 5, "minggu": 6,
             "ahad": 6}
_WHEN = r"(hari\s+ini|nanti|besok|lusa|minggu\s+ini|pekan\s+ini|minggu\s+depan|pekan\s+depan|" \
        r"(?:hari\s+)?(?:senin|selasa|rabu|kamis|jum'?at|sabtu|minggu|ahad)(?:\s+(?:ini|depan))?)"
_ASK = re.compile(
    r"^(?:apa\s+(?:saja\s+|aja\s+)?)?(?:jadwal|agenda|acara|kalender|rapat|meeting)(?:ku|\s+saya|\s+aku|\s+master)?"
    r"(?:\s+(?:apa|apa\s+saja|apa\s+aja))?(?:\s+(?:untuk|buat))?\s+" + _WHEN +
    r"(?:\s+(?:apa|apa\s+saja|apa\s+aja|gimana|bagaimana|dong|ya))*$"
    r"|^(?:ada\s+)?(?:jadwal|agenda|acara|rapat|meeting)\s+apa\s+(?:saja\s+|aja\s+)?" + _WHEN + r"(?:\s+(?:dong|ya))*$"
    r"|^" + _WHEN + r"\s+(?:ada\s+)?(?:jadwal|agenda|acara|rapat|meeting)\s+apa(?:\s+(?:saja|aja))?$"
    r"|^(?:apa\s+)?(?:jadwal|agenda)(?:ku|\s+saya|\s+aku)?(?:\s+(?:apa|apa\s+saja|apa\s+aja))?$"
    r"|^(?:bacakan|lihat|cek|buka)\s+(?:jadwal|agenda|kalender)(?:ku|\s+saya|\s+aku)?(?:\s+" + _WHEN + r")?$", re.I)


def _clean(text: str) -> str:
    t = re.sub(r"[.,!?]+", " ", (text or "").lower())
    t = re.sub(r"\s+", " ", t).strip()
    t = re.sub(r"^(?:tolong\s+|coba\s+)?(?:(?:mbak|mba)\s+)?inem\s*", "", t)
    t = re.sub(r"\s+(?:(?:mbak|mba)\s+)?inem$", "", t)
    return re.sub(r"^(?:tolong|coba)\s+", "", t).strip()


def days_of(text: str, today: dt.date) -> tuple[dt.date, dt.date]:
    t = _clean(text)
    if re.search(r"\b(?:minggu|pekan)\s+depan\b", t):
        mon = today + dt.timedelta(days=7 - today.weekday())
        return mon, mon + dt.timedelta(days=6)
    if re.search(r"\b(?:minggu|pekan)\s+ini\b", t):
        return today, today + dt.timedelta(days=6 - today.weekday())
    if re.search(r"\blusa\b", t):
        return (d := today + dt.timedelta(days=2)), d
    if re.search(r"\bbesok\b", t):
        return (d := today + dt.timedelta(days=1)), d
    m = re.search(r"\b(senin|selasa|rabu|kamis|jum'?at|sabtu|minggu|ahad)(\s+depan)?\b", t)
    if m:
        wd = _WEEKDAYS[m.group(1).replace("'", "") if m.group(1).startswith("jum") else m.group(1)]
        ahead = (wd - today.weekday()) % 7
        if m.group(2):
            ahead = ahead + 7 if ahead else 7
        return (d := today + dt.timedelta(days=ahead)), d
    return today, today


def match(text: str) -> bool:
    return bool(_ASK.match(_clean(text)))


# ---- tools for the model ------------------------------------------------------------------------------------------
def _parse_day(s: str, today: dt.date) -> dt.date:
    s = (s or "").strip().lower()
    if not s or s in ("today", "hari ini"):
        return today
    if s in ("tomorrow", "besok"):
        return today + dt.timedelta(days=1)
    try:
        return dt.date.fromisoformat(s[:10])
    except ValueError:
        raise ValueError(f"tanggal '{s}' harus format YYYY-MM-DD")


def _parse_hm(s: str) -> dt.time:
    m = re.fullmatch(r"(\d{1,2})(?:[:.](\d{2}))?", (s or "").strip())
    if not m or not (0 <= int(m.group(1)) <= 23 and 0 <= int(m.group(2) or 0) <= 59):
        raise ValueError(f"jam '{s}' harus format HH:MM (24 jam)")
    return dt.time(int(m.group(1)), int(m.group(2) or 0))


def event_args(a: dict, now: dt.datetime) -> tuple[str, dt.datetime, dt.datetime, bool]:
    title = str(a.get("title") or "").strip().rstrip(".")
    if not title:
        raise ValueError("isi judul acaranya (title)")
    day = _parse_day(str(a.get("date") or ""), now.date())
    start_s = str(a.get("start") or "").strip()
    if not start_s:  # no time: an all-day event
        start = dt.datetime.combine(day, dt.time())
        return title, start, start + dt.timedelta(days=1), True
    start = dt.datetime.combine(day, _parse_hm(start_s))
    end_s = str(a.get("end") or "").strip()
    if end_s:
        end = dt.datetime.combine(day, _parse_hm(end_s))
        if end <= start:
            end += dt.timedelta(days=1)
    else:
        try:
            mins = float(a.get("duration_minutes") or 60)
        except (TypeError, ValueError):
            raise ValueError("duration_minutes harus angka")
        end = start + dt.timedelta(minutes=max(5.0, mins))
    if start < now - dt.timedelta(minutes=5):
        raise ValueError(f"waktu {start:%d-%m-%Y %H.%M} sudah lewat")
    return title, start, end, False


def make_calendar_tools(cal: HelperCalendar, clock: Callable[[], dt.datetime] = dt.datetime.now) -> list[Tool]:
    def events(a):
        now = clock()
        first = _parse_day(str(a.get("date") or ""), now.date())
        try:
            n = max(1, min(31, int(a.get("days") or 1)))
        except (TypeError, ValueError):
            n = 1
        last = first + dt.timedelta(days=n - 1)
        try:
            evs = cal.events(dt.datetime.combine(first, dt.time()), dt.datetime.combine(last, dt.time()) +
                             dt.timedelta(days=1))
        except CalendarError as e:
            return f"ERROR: {e}"
        return "OK: " + say_events(evs, first, last, now, max_items=25)

    def add(a):
        now = clock()
        title, start, end, all_day = event_args(a, now)
        try:
            e = cal.add(title, start, end, all_day, str(a.get("location") or "").strip(),
                        str(a.get("calendar") or "").strip())
        except CalendarError as e:
            return f"ERROR: {e}"
        when = f"{day_name(e.start.date(), now.date())}" + ("" if e.all_day else
                                                             f" jam {_hhmm(e.start)} sampai {_hhmm(e.end)}")
        return f"OK: acara '{e.title}' sudah masuk ke kalender {e.calendar} {when}."

    def v_add(a):
        event_args(a, clock())

    def remove(a):
        q = str(a.get("title") or "").strip().lower()
        now = clock()
        first = _parse_day(str(a.get("date") or ""), now.date())
        try:
            evs = cal.events(dt.datetime.combine(first, dt.time()), dt.datetime.combine(first, dt.time()) +
                             dt.timedelta(days=1))
        except CalendarError as e:
            return f"ERROR: {e}"
        hits = [e for e in evs if q and q in e.title.lower()]
        if len(hits) != 1:
            return (f"ERROR: tidak ada acara '{q}' {day_name(first, now.date())}" if not hits else
                    f"ERROR: ada {len(hits)} acara yang cocok: " + "; ".join(say_event(e) for e in hits))
        return (f"OK: acara '{hits[0].title}' {day_name(first, now.date())} dihapus dari kalender."
                if cal.remove(hits[0].id) else "ERROR: Kalender tidak mau menghapusnya")

    def confirm_remove(a):
        return f"Hapus acara '{a.get('title')}' ({a.get('date') or 'hari ini'}) dari kalender Master?"

    return [
        Tool("calendar_events",
             "Lihat jadwal/acara di Kalender macOS Master (iCloud/Google/Exchange yang ada di app Calendar). "
             "date: YYYY-MM-DD (kosong = hari ini); days: berapa hari mulai dari date (1-31).",
             {"type": "object", "properties": {"date": {"type": "string"}, "days": {"type": "integer"}}},
             events, action=False),
        Tool("calendar_add",
             "Tambahkan acara ke Kalender macOS Master (rapat, janji, kunjungan) atas perintah Master. title: judul "
             "singkat; date: YYYY-MM-DD; start/end: HH:MM 24 jam (tanpa start = acara sepanjang hari); "
             "duration_minutes jika end tidak disebut (default 60); location opsional; calendar: nama kalender "
             "opsional. Untuk 'ingatkan saya ...' pakai set_reminder, bukan ini.",
             {"type": "object", "properties": {
                 "title": {"type": "string"}, "date": {"type": "string"}, "start": {"type": "string"},
                 "end": {"type": "string"}, "duration_minutes": {"type": "number"}, "location": {"type": "string"},
                 "calendar": {"type": "string"}}, "required": ["title", "date"]},
             add, validate=v_add),
        Tool("calendar_delete",
             "Hapus SATU acara dari Kalender Master, dicari dari judulnya pada tanggal itu. title: sebagian "
             "judulnya; date: YYYY-MM-DD.",
             {"type": "object", "properties": {"title": {"type": "string"}, "date": {"type": "string"}},
              "required": ["title"]},
             remove, confirm=confirm_remove),
    ]


if __name__ == "__main__":
    sys.exit(helper_main(sys.argv[1:]))
