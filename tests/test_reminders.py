import asyncio
import datetime as dt

import pytest

from inem.agent.core import ACTIVE, STANDBY, Agent
from inem.engine import Engine
from inem.tools import ToolRegistry, build_registry
from inem.tools.reminders import ReminderStore, make_reminder_tools, reminder_message, resolve_due
from conftest import FakeLLM
from test_tools import call

NOW = dt.datetime(2026, 12, 16, 9, 30)


class FakeNow:
    def __init__(self, t=NOW):
        self.t = t
    def __call__(self):
        return self.t


@pytest.fixture
def now():
    return FakeNow()


@pytest.fixture
def store(tmp_path, now):
    return ReminderStore(tmp_path / "r.db", clock=now)


def test_resolve_next_occurrence():
    assert resolve_due({"time": "12:00"}, NOW) == dt.datetime(2026, 12, 16, 12, 0)
    assert resolve_due({"time": "12"}, NOW) == dt.datetime(2026, 12, 16, 12, 0)
    assert resolve_due({"time": "12.30"}, NOW) == dt.datetime(2026, 12, 16, 12, 30)
    assert resolve_due({"time": "08:00"}, NOW) == dt.datetime(2026, 12, 17, 8, 0)  # already past today -> tomorrow
    assert resolve_due({"in_minutes": 10}, NOW) == dt.datetime(2026, 12, 16, 9, 40)
    assert resolve_due({"time": "07:00", "date": "2026-12-18"}, NOW) == dt.datetime(2026, 12, 18, 7, 0)
    assert resolve_due({"time": "2026-12-16T12:00"}, NOW) == dt.datetime(2026, 12, 16, 12, 0)
    for bad in [{"time": "25:00"}, {"time": "siang"}, {}, {"time": "07:00", "date": "2026-12-15"},
                {"in_minutes": -5}, {"time": "2026-12-16T08:00"}]:
        with pytest.raises(ValueError):
            resolve_due(bad, NOW)


def test_store_survives_restart_and_daily_repeat(tmp_path, now):
    s = ReminderStore(tmp_path / "r.db", clock=now)
    r = s.add("makan siang", dt.datetime(2026, 12, 16, 12, 0))
    d = s.add("minum obat", dt.datetime(2026, 12, 16, 9, 0), "daily")
    s2 = ReminderStore(tmp_path / "r.db", clock=now)  # restart
    assert [x.id for x in s2.pending()] == [d.id, r.id]
    assert [x.text for x in s2.due()] == ["minum obat"]
    s2.mark_delivered(s2.due()[0])
    assert s2.due() == [] and s2.get(d.id).due == dt.datetime(2026, 12, 17, 9, 0)  # moved to tomorrow
    now.t = dt.datetime(2026, 12, 16, 12, 0)
    s2.mark_delivered(s2.due()[0])
    assert s2.get(r.id).status == "done" and [x.text for x in s2.pending()] == ["minum obat"]


def test_tools_set_list_cancel(store):
    reg = ToolRegistry()
    reg.add(*make_reminder_tools(store))
    out = reg.execute("set_reminder", {"text": "makan siang", "time": "12:00"})
    assert out.startswith("OK: pengingat #1 'makan siang' dijadwalkan hari ini jam 12.00")
    assert "besok jam 08.00" in reg.execute("set_reminder", {"text": "rapat", "time": "08:00"})
    assert reg.plan("set_reminder", {"text": "x", "time": "jam dua"}).kind == "error"
    assert "#1 hari ini jam 12.00: makan siang" in reg.execute("list_reminders", {})
    assert reg.execute("cancel_reminder", {"query": "makan siang"}) == "OK: pengingat #1 'makan siang' dibatalkan."
    assert reg.execute("cancel_reminder", {"id": 1}).startswith("ERROR")
    assert [r.text for r in store.pending()] == ["rapat"]


def test_registry_includes_reminder_tools_only_with_store(cfg, store):
    assert "set_reminder" not in build_registry(cfg).tools
    names = build_registry(cfg, reminders=store).tools
    assert {"set_reminder", "list_reminders", "cancel_reminder", "create_reminder"} <= set(names)


def test_agent_sets_reminder_from_voice_command(cfg, store):
    reg = ToolRegistry()
    reg.add(*make_reminder_tools(store))
    llm = FakeLLM([call("set_reminder", {"text": "makan siang", "time": "12:00"}),
                   "Nggih, nanti jam 12.00 Inem ingatkan makan siang, Master."])
    a = Agent(cfg, llm, "persona", tools=reg)
    out = [(r.kind, r.text) for r in a.handle("Inem, ingatkan aku jam 12 untuk makan siang", "voice")]
    assert out[0] == ("ack", "Yes, Master.") and out[1][0] == "result"
    [r] = store.pending()
    assert (r.text, r.due) == ("makan siang", dt.datetime(2026, 12, 16, 12, 0))


def test_reminded_wakes_agent_and_keeps_context(cfg):
    a = Agent(cfg, FakeLLM(), "persona")
    assert a.mode == STANDBY
    a.reminded("Permisi, Master, sudah jam 12.00. Inem mengingatkan: makan siang.")
    assert a.mode == ACTIVE and a.history[-1]["content"].endswith("makan siang.")


def test_engine_delivers_due_reminder(cfg):
    eng = Engine(cfg, mode="text", tts=False, llm=FakeLLM())
    cfg.history.save = False
    events = []
    eng.subscribe(events.append)
    st = eng.reminders
    st.add("makan siang", st.now() - dt.timedelta(seconds=1))
    st.add("rapat lama", st.now() - dt.timedelta(hours=20))  # Inem was off far too long
    st.add("nanti", st.now() + dt.timedelta(hours=1))

    async def go():
        eng.loop = asyncio.get_running_loop()
        for r in st.due():
            await eng.deliver_reminder(r)
    asyncio.run(go())
    eng.shutdown()
    replies = [e for e in events if e["type"] == "reply"]
    assert [e["kind"] for e in replies] == ["reminder"]
    assert "Inem mengingatkan: makan siang" in replies[0]["text"]
    assert any("terlewat" in e.get("text", "") and "rapat lama" in e["text"] for e in events if e["type"] == "info")
    assert [r.text for r in st.pending()] == ["nanti"] and st.due() == []
    assert eng.agent.mode == ACTIVE


def test_late_message():
    from inem.tools.reminders import Reminder
    r = Reminder(1, "makan siang", dt.datetime(2026, 12, 16, 12, 0))
    assert reminder_message(r, NOW, late=True) == "Maaf, Master, Inem telat mengingatkan. Tadi jam 12.00: makan siang."
