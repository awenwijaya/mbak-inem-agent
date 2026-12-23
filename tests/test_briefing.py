"""Morning briefing: weather (Open-Meteo, faked), calendar, reminders, Notion tasks and who sent messages, put
together in parallel; "selamat pagi" gives it once in the morning, "briefing pagi" any time."""
import datetime as dt
import time

import pytest

from conftest import FakeLLM
from inem.agent.core import Agent
from inem.notion.tasks import NTask
from inem.tools.base import ToolRegistry
from inem.tools.briefing import (Briefing, Weather, calendar_part, daftar, match, messages_part, notion_part,
                                 reminders_part, tanggal)
from inem.tools.mac_calendar import Event
from inem.tools.notifications import Notif
from inem.tools.reminders import Reminder

NOW = dt.datetime(2026, 12, 23, 7, 30)  # a Wednesday


class FakeWeb:
    def __init__(self, places=True):
        self.calls, self.places = [], places

    def __call__(self, url, params):
        self.calls.append((url.split("/")[2], dict(params)))
        if "geocoding" in url:
            return {"results": [{"name": "Bandung", "latitude": -6.9, "longitude": 107.6}]} if self.places else {}
        return {"current": {"temperature_2m": 21.6, "weather_code": 2},
                "daily": {"weather_code": [95], "temperature_2m_min": [18.7], "temperature_2m_max": [28.2],
                          "precipitation_probability_max": [80]}}


class FakeCal:
    def __init__(self, events=(), allowed=True):
        self.evs, self.allowed, self.asked = list(events), allowed, []

    def needs_permission(self):
        return not self.allowed

    def events(self, start, end):
        self.asked.append((start, end))
        return [e for e in self.evs if start <= e.start < end]


class FakeReminders:
    def __init__(self, items):
        self.items = items

    def pending(self):
        return self.items


class FakeNotion:
    def __init__(self, tasks):
        self.tasks = tasks

    def open_tasks(self, cache_s=0):
        return self.tasks


class FakeNotifs:
    def __init__(self, notifs, delay=0.0):
        self.notifs, self.delay = notifs, delay

    def read(self):
        time.sleep(self.delay)
        return self.notifs


def ev(title, h, m=0, mins=60, all_day=False, day=NOW.date()):
    start = dt.datetime.combine(day, dt.time(h, m))
    return Event(title, start, start + dt.timedelta(minutes=mins), all_day)


def rem(i, text, h, m=0, day=NOW.date()):
    return Reminder(i, text, dt.datetime.combine(day, dt.time(h, m)))


MSGS = [Notif("WhatsApp", "Yoga Prasetyo - Karya Abadi", "sudah sampai"), Notif("WhatsApp", "Rina", "oke", "Riset"),
        Notif("WhatsApp", "Budi", "siap", "Riset"), Notif("Messages", "Mama", "jangan lupa makan"),
        Notif("Telegram Web", "Galih", ""), Notif("WhatsApp", "~ Dodi", "halo")]


# ---- the parts --------------------------------------------------------------------------------------------------
def test_weather_today():
    web = FakeWeb()
    w = Weather("Bandung", get=web)
    assert w.today() == ("Cuaca Bandung hari ini hujan disertai petir, 19 sampai 28 derajat, kemungkinan hujan 80 "
                         "persen. Sekarang 22 derajat.")
    w.today()
    assert [c[0] for c in web.calls] == ["geocoding-api.open-meteo.com", "api.open-meteo.com", "api.open-meteo.com"]
    assert web.calls[0][1]["name"] == "Bandung" and web.calls[0][1]["countryCode"] == "ID"  # only the city is sent
    assert Weather("Atlantis", get=FakeWeb(places=False)).today() == "Kota Atlantis tidak ditemukan untuk cuaca."


def test_calendar_part():
    cal = FakeCal([ev("Libur Natal", 0, all_day=True, mins=1440), ev("Rapat PPIC", 9), ev("Stand-up", 7, 15, 30),
                   ev("Kunjungan supplier", 14), ev("Besok", 9, day=NOW.date() + dt.timedelta(days=1))])
    cal.evs.sort(key=lambda e: (not e.all_day, e.start))
    assert calendar_part(cal, NOW) == ("Ada 4 jadwal di kalender hari ini: Libur Natal sepanjang hari, Stand-up yang "
                                       "sedang berlangsung sampai jam 07.45, jam 09.00 Rapat PPIC, dan jam 14.00 "
                                       "Kunjungan supplier.")
    assert calendar_part(FakeCal(), NOW) == "Tidak ada jadwal di kalender hari ini."
    assert "klik Izinkan" in calendar_part(FakeCal(allowed=False), NOW)


def test_reminders_part():
    store = FakeReminders([rem(1, "telepon supplier", 14), rem(2, "minum obat", 8), rem(3, "lewat", 6),
                           rem(4, "besok", 9, day=NOW.date() + dt.timedelta(days=1))])
    assert reminders_part(store, NOW) == "Pengingat hari ini: jam 08.00 minum obat dan jam 14.00 telepon supplier."
    assert reminders_part(FakeReminders([]), NOW) is None


def test_notion_part():
    d = NOW.date()
    tasks = [NTask("1", "Kirim laporan PPIC", d, dt.datetime.combine(d, dt.time(10))), NTask("2", "Cek stok kain", d),
             NTask("3", "Revisi BOM", d - dt.timedelta(days=2)), NTask("4", "Nanti", d + dt.timedelta(days=3)),
             NTask("5", "Tanpa tanggal")]
    assert notion_part(FakeNotion(tasks), NOW) == (
        "Di Notion ada 2 tugas untuk hari ini: Kirim laporan PPIC jam 10.00 dan Cek stok kain; lalu 1 tugas yang "
        "sudah lewat tenggatnya: Revisi BOM.")
    assert notion_part(FakeNotion(tasks[3:]), NOW) == "Di Notion tidak ada tugas untuk hari ini."


def test_messages_part_says_who_only():
    out = messages_part(FakeNotifs(MSGS))
    assert out == ("Ada 6 pesan baru, dari Yoga Prasetyo, grup Riset, Mama, Galih, dan 1 lainnya. Bilang \"baca "
                   "notifikasi\" kalau mau Inem bacakan.")
    assert "sudah sampai" not in out  # what they wrote is read only on "baca notifikasi"
    assert messages_part(FakeNotifs(MSGS[:1])) == "Ada 1 pesan baru, dari Yoga Prasetyo."
    assert messages_part(FakeNotifs([])) == "Belum ada pesan baru."


def test_words():
    assert tanggal(NOW.date()) == "Rabu, 23 Desember 2026"
    assert daftar(["a"]) == "a" and daftar(["a", "b"]) == "a dan b" and daftar(["a", "b", "c"]) == "a, b, dan c"


# ---- the briefing -----------------------------------------------------------------------------------------------
def full(**kw):
    parts = dict(weather=Weather("Bandung", get=FakeWeb()), calendar=FakeCal([ev("Rapat PPIC", 9)]),
                 reminders=FakeReminders([rem(1, "telepon supplier", 14)]),
                 notion=FakeNotion([NTask("1", "Kirim laporan", NOW.date())]), notifs=FakeNotifs(MSGS[:2]))
    parts.update(kw)
    return Briefing(clock=lambda: NOW, log=lambda s: None, **parts)


def test_briefing_in_order():
    out = full().compose()
    assert out.startswith("Selamat pagi, Master. Hari ini Rabu, 23 Desember 2026. Cuaca Bandung hari ini")
    order = [out.index(x) for x in ("Cuaca", "Jadwal" if "Jadwal" in out else "jadwal", "Pengingat", "Notion",
                                    "pesan baru", "Semangat hari ini")]
    assert order == sorted(order)
    assert full().compose(greet=False).startswith("Hari ini Rabu")


def test_a_part_that_fails_or_is_slow_is_left_out():
    class Broken:
        def needs_permission(self):
            return False

        def events(self, s, e):
            raise RuntimeError("no calendar")
    logs = []
    b = full(calendar=Broken(), notifs=FakeNotifs(MSGS, delay=1.0))
    b.timeout_s, b.log = 0.3, logs.append
    t0 = time.monotonic()
    out = b.compose()
    assert time.monotonic() - t0 < 0.9  # the slow part does not hold her up
    assert "jadwal" not in out and "pesan baru" not in out and "Pengingat hari ini" in out
    assert any("kalender left out" in x for x in logs) and any("pesan took too long" in x for x in logs)


def test_nothing_set_up_still_greets():
    assert Briefing(clock=lambda: NOW, log=lambda s: None).compose() == \
        "Selamat pagi, Master. Hari ini Rabu, 23 Desember 2026. Semangat hari ini, Master!"


@pytest.mark.parametrize("text,kind", [
    ("Inem, briefing pagi", "explicit"), ("briefing dong", "explicit"), ("kasih aku briefing hari ini", "explicit"),
    ("ringkasan hari ini", "explicit"), ("rangkuman pagi dong", "explicit"), ("ada apa saja hari ini?", "explicit"),
    ("Mbak Inem, selamat pagi!", "greeting"), ("pagi, Inem", "greeting"), ("selamat pagi juga", "greeting"),
    ("selamat pagi semua, rapat dimulai", None), ("selamat siang", None), ("jadwal hari ini", None),
])
def test_briefing_phrases(text, kind):
    assert match(text) == kind


# ---- with the agent -------------------------------------------------------------------------------------------
def _agent(cfg, clock, b, greet=True):
    reg = ToolRegistry()
    reg.briefing, reg.briefing_greeting = b, greet
    return Agent(cfg, FakeLLM(["Pagi juga, Master!"] * 3), "persona", clock=clock, tools=reg)


def test_first_good_morning_gives_the_briefing(cfg, clock):
    b = full()
    agent = _agent(cfg, clock, b)
    replies = list(agent.handle("Mbak Inem, selamat pagi", "voice"))
    assert replies[0].text == "Selamat pagi, Master! Sebentar, Inem siapkan briefing-nya."
    assert replies[-1].kind == "result" and replies[-1].text.startswith("Hari ini Rabu, 23 Desember 2026.")
    assert agent.llm.calls == []
    again = list(agent.handle("Inem, selamat pagi", "voice"))  # the second time today: just a greeting
    assert "briefing" not in again[-1].text and len(agent.llm.calls) == 1
    assert list(agent.handle("Inem, briefing pagi", "voice"))[-1].text.startswith("Hari ini")  # asked: always


def test_good_morning_in_the_afternoon_is_just_a_greeting(cfg, clock):
    b = full(notifs=None)
    b.clock = lambda: NOW.replace(hour=14)
    agent = _agent(cfg, clock, b)
    list(agent.handle("Inem, selamat pagi", "voice"))
    assert len(agent.llm.calls) == 1
    out = list(agent.handle("Inem, briefing", "voice"))
    assert out[0].text.startswith("Selamat siang, Master!") and "Semangat hari ini" in out[-1].text


def test_greeting_briefing_can_be_turned_off(cfg, clock):
    agent = _agent(cfg, clock, full(), greet=False)
    list(agent.handle("Inem, selamat pagi", "voice"))
    assert len(agent.llm.calls) == 1


def test_her_sebentar_is_the_only_please_wait(cfg):
    from test_sing import _engine, _run
    from inem.agent import responder as R
    eng = _engine(cfg, FakeLLM(["x"]))
    reg = ToolRegistry()
    reg.briefing, reg.briefing_greeting = full(notifs=FakeNotifs(MSGS, delay=0.5)), True
    eng.agent.tools = reg
    eng.agent.mode = "ACTIVE"
    seen, _ = _run(eng, ("Inem, briefing pagi", "text"))
    assert ("wait", R.PROCESSING) not in seen
    assert seen[0][1].endswith("Sebentar, Inem siapkan briefing-nya.") and seen[-1][1].startswith("Hari ini")
