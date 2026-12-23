"""macOS Calendar through the helper app: the helper's requests (a fake EventKit store), Inem's side (a fake helper),
which days a question means, what she says, the model's tools, and "jadwalku hari ini" without the model."""
import datetime as dt

import pytest

from conftest import FakeLLM
from inem.agent.core import Agent
from inem.tools.base import ToolRegistry
from inem.tools.mac_calendar import (NO_ACCESS, CalendarError, Event, HelperCalendar, days_of, event_args,
                                     make_calendar_tools, match, say_events, serve)

NOW = dt.datetime(2026, 12, 23, 8, 0)  # Wednesday
TODAY = NOW.date()


def ev(title, day, h, m=0, mins=60, all_day=False, loc=""):
    start = dt.datetime.combine(day, dt.time(h, m))
    return Event(title, start, start + dt.timedelta(minutes=mins), all_day, loc, "Kantor", f"id-{title}")


class FakeStore:
    """What the helper does with EventKit."""
    def __init__(self, st="full", grant=True, events=()):
        self.st, self.grant, self.evs, self.added, self.removed = st, grant, list(events), [], []

    def status(self):
        return self.st

    def ensure(self):
        if self.st == "notyet":
            self.st = "full" if self.grant else "denied"
        return self.st == "full"

    def events(self, start, end):
        return [e for e in self.evs if start <= e.start < end]

    def add(self, title, start, end, all_day=False, location="", calendar=""):
        e = Event(title, start, end, all_day, location, calendar or "Kantor", "new-1")
        self.added.append(e)
        return e

    def remove(self, event_id):
        self.removed.append(event_id)
        return True


class Helper:
    """Inem's side, the helper app replaced by serve() on a fake store."""
    def __init__(self, store):
        self.store, self.reqs = store, []

    def __call__(self, req):
        self.reqs.append(req)
        return serve(req, self.store)


EVENTS = [ev("Libur Natal", TODAY + dt.timedelta(days=2), 0, mins=1440, all_day=True),
          ev("Rapat PPIC", TODAY, 9, loc="Ruang Meeting 2"), ev("Kunjungan supplier", TODAY, 14, mins=90),
          ev("Review produksi", TODAY + dt.timedelta(days=1), 10)]


def cal_with(store):
    return HelperCalendar(call=Helper(store))


# ---- helper requests ----------------------------------------------------------------------------------------------
def test_events_round_trip():
    cal = cal_with(FakeStore(events=EVENTS))
    day0 = dt.datetime.combine(TODAY, dt.time())
    got = cal.events(day0, day0 + dt.timedelta(days=1))
    assert [e.title for e in got] == ["Rapat PPIC", "Kunjungan supplier"]
    assert got[0].location == "Ruang Meeting 2" and got[0].start == dt.datetime(2026, 12, 23, 9)


def test_first_use_asks_macos_once():
    store = FakeStore(st="notyet")
    cal = cal_with(store)
    assert cal.needs_permission()
    cal.events(NOW, NOW + dt.timedelta(hours=1))  # the helper shows macOS's prompt; Master allows
    assert not cal.needs_permission()
    n = len(cal._call.reqs)
    assert not cal.needs_permission() and len(cal._call.reqs) == n  # remembered: no more status requests


def test_denied_says_where_to_turn_it_on():
    cal = cal_with(FakeStore(st="notyet", grant=False))
    with pytest.raises(CalendarError) as e:
        cal.events(NOW, NOW + dt.timedelta(hours=1))
    assert str(e.value) == NO_ACCESS
    with pytest.raises(CalendarError):
        cal.needs_permission()


def test_no_helper_installed():
    with pytest.raises(CalendarError, match="belum dipasang"):
        HelperCalendar(app=None).events(NOW, NOW)


def test_helper_error_is_reported():
    class Boom(FakeStore):
        def events(self, s, e):
            raise RuntimeError("EventKit fell over")
    with pytest.raises(CalendarError, match="EventKit fell over"):
        cal_with(Boom()).events(NOW, NOW)


# ---- what she says ------------------------------------------------------------------------------------------------
def test_one_day():
    evs = [e for e in EVENTS if e.start.date() == TODAY]
    assert say_events(evs, TODAY, TODAY, NOW) == ("Jadwal hari ini: jam 09.00 Rapat PPIC di Ruang Meeting 2 dan jam "
                                                  "14.00 Kunjungan supplier.")
    assert say_events(evs, TODAY, TODAY, NOW.replace(hour=14, minute=30)).endswith(
        "Kunjungan supplier, sedang berlangsung sampai jam 15.30.")
    assert say_events([], TODAY + dt.timedelta(days=1), TODAY + dt.timedelta(days=1), NOW) == \
        "Tidak ada jadwal di kalender besok."


def test_a_week():
    sunday = TODAY + dt.timedelta(days=4)
    evs = sorted(EVENTS, key=lambda e: (e.start.date(), not e.all_day, e.start))
    assert say_events(evs, TODAY, sunday, NOW) == (
        "Jadwal minggu ini. Hari ini: jam 09.00 Rapat PPIC di Ruang Meeting 2 dan jam 14.00 Kunjungan supplier. "
        "Besok: jam 10.00 Review produksi. Lusa: Libur Natal sepanjang hari.")


@pytest.mark.parametrize("text,first,last", [
    ("jadwalku hari ini apa?", 0, 0), ("agenda besok", 1, 1), ("jadwal lusa", 2, 2),
    ("ada rapat apa hari Jumat?", 2, 2), ("jadwal hari rabu", 0, 0), ("jadwal rabu depan", 7, 7),
    ("jadwal minggu ini", 0, 4), ("jadwalku minggu depan apa saja", 5, 11), ("jadwal hari minggu", 4, 4),
])
def test_which_days(text, first, last):
    a, b = days_of(text, TODAY)
    assert ((a - TODAY).days, (b - TODAY).days) == (first, last)


@pytest.mark.parametrize("text,yes", [
    ("Inem, jadwalku hari ini apa?", True), ("jadwal hari ini", True), ("agenda besok apa saja", True),
    ("ada rapat apa besok?", True), ("besok ada acara apa", True), ("cek kalender", True), ("apa jadwalku?", True),
    ("jadwal minggu depan dong", True), ("lihat agenda hari jumat", True),
    ("buatkan jadwal rapat besok jam 2", False), ("jadwal kereta ke Bandung", False), ("jadwal sholat hari ini", False),
    ("putar lagu", False),
])
def test_calendar_questions(text, yes):
    assert match(text) is yes


# ---- tools for the model ------------------------------------------------------------------------------------------
def test_event_args():
    assert event_args({"title": "Rapat", "date": "2026-12-24", "start": "14:00"}, NOW)[1:] == (
        dt.datetime(2026, 12, 24, 14), dt.datetime(2026, 12, 24, 15), False)
    assert event_args({"title": "Rapat", "date": "2026-12-24", "start": "14.00", "end": "15:30"}, NOW)[2] == \
        dt.datetime(2026, 12, 24, 15, 30)
    assert event_args({"title": "Cuti", "date": "2026-12-28"}, NOW)[1:] == (
        dt.datetime(2026, 12, 28), dt.datetime(2026, 12, 29), True)
    with pytest.raises(ValueError, match="sudah lewat"):
        event_args({"title": "Rapat", "date": "2026-12-22", "start": "09:00"}, NOW)
    with pytest.raises(ValueError, match="judul"):
        event_args({"date": "2026-12-24"}, NOW)


def tools_for(store):
    cal = cal_with(store)
    return cal, {t.name: t for t in make_calendar_tools(cal, clock=lambda: NOW)}


def test_add_and_list_tools():
    store = FakeStore(events=EVENTS)
    cal, tools = tools_for(store)
    out = tools["calendar_add"].run({"title": "Rapat vendor", "date": "2026-12-24", "start": "13:00",
                                     "duration_minutes": 30, "location": "Kantor"})
    assert out == "OK: acara 'Rapat vendor' sudah masuk ke kalender Kantor besok jam 13.00 sampai 13.30."
    assert store.added[0].location == "Kantor" and cal.last_added.id == "new-1"
    assert tools["calendar_events"].run({"days": 2}).startswith("OK: Jadwal hari ini sampai besok. Hari ini:")
    assert not tools["calendar_events"].action and tools["calendar_add"].action


def test_delete_tool_asks_first_and_needs_one_match():
    store = FakeStore(events=EVENTS)
    _cal, tools = tools_for(store)
    t = tools["calendar_delete"]
    assert t.confirm({"title": "rapat ppic", "date": "2026-12-23"}) == \
        "Hapus acara 'rapat ppic' (2026-12-23) dari kalender Master?"
    assert t.run({"title": "rapat ppic", "date": "2026-12-23"}) == \
        "OK: acara 'Rapat PPIC' hari ini dihapus dari kalender."
    assert store.removed == ["id-Rapat PPIC"]
    assert t.run({"title": "rapat", "date": "2026-12-25"}).startswith("ERROR: tidak ada acara")


# ---- with the agent -----------------------------------------------------------------------------------------------
def test_schedule_question_without_the_model(cfg, clock, monkeypatch):
    import inem.agent.core as core

    class Fixed(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW
    monkeypatch.setattr(core.dt, "datetime", Fixed)
    store = FakeStore(st="notyet", events=EVENTS)
    reg = ToolRegistry()
    reg.calendar = cal_with(store)
    agent = Agent(cfg, FakeLLM(["(model tidak boleh dipanggil)"]), "persona", clock=clock, tools=reg)
    first = list(agent.handle("Inem, jadwalku hari ini apa?", "voice"))
    assert first[0].text.startswith("Inem perlu izin membuka Kalender dulu")
    assert first[-1].text == "Jadwal hari ini: jam 09.00 Rapat PPIC di Ruang Meeting 2 dan jam 14.00 Kunjungan supplier."
    assert list(agent.handle("Inem, agenda besok", "voice"))[-1].text == "Jadwal besok: jam 10.00 Review produksi."
    assert agent.llm.calls == []
