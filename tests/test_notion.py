"""Tasks and reminders in Master's Notion (fake API, no network)."""
import datetime as dt

import pytest

from inem.notion.api import NotionAPI, NotionError
from inem.notion.reminders import NotionReminderSync
from inem.notion.tasks import NotionTasks, iso_local, read_schema
from inem.tools.notion import make_notion_tools
from inem.tools.reminders import ReminderStore
from notion_fake import FakeNotion

NOW = dt.datetime(2026, 12, 23, 10, 0)  # a Wednesday


class Clock:
    def __init__(self, t=NOW):
        self.t = t

    def __call__(self):
        return self.t


@pytest.fixture
def world(tmp_path):
    fake = FakeNotion()
    sid = fake.task_db()
    fake.add_source("Meeting Notes", {"Judul": {"type": "title", "title": {}}, "Tanggal": {"type": "date", "date": {}}})
    api = NotionAPI(tmp_path / "notion_token.json", http=fake.client, sleep=lambda s: None, min_interval=0)
    api.tokens.update(token="ntn_test")
    clock = Clock()
    tasks = NotionTasks(api, None, clock=clock)
    store = ReminderStore(tmp_path / "reminders.db", clock=clock)
    tools = {t.name: t for t in make_notion_tools(tasks, store)}
    return fake, sid, api, tasks, store, tools, clock


def run(tools, name, **a):
    t = tools[name]
    t.validate(a)
    return t.run(a)


# ---- which database, which columns ------------------------------------------------------------------------
def test_task_database_and_its_columns_are_found(world):
    fake, sid, api, tasks, *_ = world
    sc = tasks.schema()
    assert (sc.ds_id, sc.name, sc.title, sc.status, sc.done, sc.done_set, sc.date) == \
        (sid, "Tugas Kantor", "Nama", "Status", ("Done",), "Done", "Tenggat")


def test_checkbox_database_works_too():
    ds = {"id": "x", "title": [{"plain_text": "To-do"}], "properties": {
        "Task": {"type": "title", "title": {}}, "Selesai": {"type": "checkbox", "checkbox": {}},
        "Created": {"type": "date", "date": {}}, "Deadline": {"type": "date", "date": {}}}}
    sc = read_schema(ds)
    assert (sc.status, sc.checkbox, sc.date) == (None, "Selesai", "Deadline")


def test_two_task_databases_ask_master_to_choose(world):
    fake, sid, api, tasks, *_ = world
    other = fake.task_db("Tugas Rumah")
    with pytest.raises(ValueError, match="beberapa database tugas.*inem.notion use"):
        tasks.schema(fresh=True)
    api.tokens.update(tasks_data_source=other)  # `python -m inem.notion use "Tugas Rumah"`
    assert tasks.schema(fresh=True).name == "Tugas Rumah"


def test_named_database_in_config_wins(world):
    fake, sid, api, _, *_ = world
    fake.task_db("Tugas Rumah")
    t = NotionTasks(api, type("C", (), {"tasks_database": "tugas kantor"})(), clock=Clock())
    assert t.schema().ds_id == sid


# ---- reading ------------------------------------------------------------------------------------------------
def test_pending_work_comes_from_notion(world):
    fake, sid, api, tasks, store, tools, _ = world
    fake.task(sid, "Kirim laporan produksi", due="2026-12-22")
    fake.task(sid, "Rapat dengan Pak Budi", "In progress", due="2026-12-23T15:00:00.000+07:00")
    fake.task(sid, "Cek stok kain", due="2026-12-24")
    fake.task(sid, "Sudah beres", "Done", due="2026-12-23")
    gone = fake.task(sid, "Terhapus")
    fake.pages[gone]["in_trash"] = True
    fake.task(sid, "Belajar Notion API")
    out = run(tools, "list_tasks")
    local = iso_local(dt.datetime(2026, 12, 23, 15, 0))
    assert out.startswith("OK: 4 tugas belum selesai di Notion (database Tugas Kantor):")
    assert "TERLAMBAT:\n- Kirim laporan produksi [kemarin] (Not started)" in out
    at = dt.datetime.fromisoformat("2026-12-23T15:00:00+07:00").astimezone().replace(tzinfo=None)
    assert f"Rapat dengan Pak Budi [{'hari ini' if at.date() == NOW.date() else ''}" in out and f"jam {at:%H.%M}" in out
    assert "Cek stok kain [besok]" in out and "TANPA TANGGAL:\n- Belajar Notion API" in out
    assert "Sudah beres" not in out and "Terhapus" not in out
    q = [b for m, p, b in fake.requests if p.endswith("/query")][-1]
    assert q["filter"] == {"and": [{"property": "Status", "status": {"does_not_equal": "Done"}}]}
    assert local  # (time zone of this Mac is used for times)


def test_list_results_ask_for_the_columns_they_need(world):
    fake, sid, api, tasks, *_ = world
    fake.task(sid, "A", due="2026-12-24")
    tasks.open_tasks()
    assert tasks.open_tasks()[0].due == dt.date(2026, 12, 24)  # 2026-12-01 returns only the title without filter_properties


# ---- writing ------------------------------------------------------------------------------------------------
def test_new_task_with_a_time_is_a_notion_row_and_a_spoken_reminder(world):
    fake, sid, api, tasks, store, tools, _ = world
    out = run(tools, "add_task", text="kirim invoice ke Pak Budi", date="2026-12-24", time="15:00")
    when = dt.datetime(2026, 12, 24, 15, 0)
    assert out == ("OK: tugas 'kirim invoice ke Pak Budi' (tenggat besok jam 15.00) ditulis di Notion, database "
                   "Tugas Kantor. Inem juga akan mengingatkan dengan suara besok jam 15.00.")
    body = [b for m, p, b in fake.requests if m == "POST" and p == "/pages"][0]
    assert body["parent"] == {"type": "data_source_id", "data_source_id": sid}
    assert body["properties"]["Nama"]["title"][0]["text"]["content"] == "kirim invoice ke Pak Budi"
    assert body["properties"]["Tenggat"] == {"date": {"start": iso_local(when)}}
    (r,) = store.pending()
    assert (r.text, r.due, r.origin) == ("kirim invoice ke Pak Budi", when, "inem") and r.notion_id in fake.pages


def test_same_task_is_not_written_twice(world):
    fake, sid, api, tasks, store, tools, _ = world
    run(tools, "add_task", text="Cek stok kain", date="2026-12-24")
    out = run(tools, "add_task", text="cek stok kain", date="2026-12-24")
    assert "sudah ada di Notion" in out and sum(1 for m, p, b in fake.requests if m == "POST" and p == "/pages") == 1


def test_remind_me_goes_to_notion_and_is_said_out_loud(world):
    fake, sid, api, tasks, store, tools, _ = world
    out = run(tools, "set_reminder", text="minum obat", time="13:00")
    assert out.startswith("OK: pengingat 'minum obat' hari ini jam 13.00 ditulis di Notion (database Tugas Kantor).")
    page = next(p for p in fake.pages.values() if p["properties"]["Nama"]["title"][0]["text"]["content"] == "minum obat")
    assert page["properties"]["Tenggat"]["date"]["start"] == iso_local(dt.datetime(2026, 12, 23, 13, 0))
    (r,) = store.pending()
    assert r.notion_id == page["id"] and r.due == dt.datetime(2026, 12, 23, 13, 0)


def test_remind_me_on_a_day(world):
    fake, sid, api, tasks, store, tools, _ = world
    out = run(tools, "set_reminder", text="bayar listrik", time="09:00", date="2026-12-28")
    assert "Senin 28-12-2026 jam 09.00 ditulis di Notion" in out


def test_notion_not_connected_still_reminds_and_says_why(world, tmp_path):
    fake, sid, api, tasks, store, tools, _ = world
    api.tokens.clear()
    out = run(tools, "set_reminder", text="minum obat", time="13:00")
    assert "Inem akan mengingatkan dengan suara. TAPI belum tersimpan di Notion: Notion belum dihubungkan" in out
    assert [r.text for r in store.pending()] == ["minum obat"] and store.pending()[0].notion_id is None
    assert run(tools, "list_tasks").startswith("ERROR: Notion belum dihubungkan ke Inem. Di Terminal jalankan")


def test_done_task_is_ticked_in_notion_and_its_reminder_stops(world):
    fake, sid, api, tasks, store, tools, _ = world
    run(tools, "add_task", text="kirim laporan", time="15:00")
    out = run(tools, "complete_task", query="laporan")
    assert out == "OK: tugas 'kirim laporan' ditandai selesai di Notion (database Tugas Kantor)."
    page = next(iter(fake.pages.values()))
    assert page["properties"]["Status"]["status"]["name"] == "Done" and store.pending() == []


def test_cancel_a_reminder_inem_wrote_trashes_its_row(world):
    fake, sid, api, tasks, store, tools, _ = world
    run(tools, "set_reminder", text="minum obat", time="13:00")
    out = run(tools, "cancel_reminder", query="obat")
    assert out == "OK: pengingat 'minum obat' dibatalkan dan barisnya di Notion dipindah ke Trash."
    assert next(iter(fake.pages.values()))["in_trash"] is True


def test_cancel_the_voice_reminder_of_masters_own_task_keeps_the_task(world):
    fake, sid, api, tasks, store, tools, clock = world
    pid = fake.task(sid, "Rapat tim", due=iso_local(dt.datetime(2026, 12, 23, 14, 0)))
    sync = NotionReminderSync(tasks, store)
    sync.sync()
    out = run(tools, "cancel_reminder", query="rapat")
    assert out == "OK: pengingat suara 'Rapat tim' dibatalkan. Tugasnya di Notion tetap ada."
    assert fake.pages[pid]["in_trash"] is False
    tasks._open = None
    assert sync.sync() == 0 and store.pending() == []  # not brought back by the next sync


# ---- spoken reminders from Notion --------------------------------------------------------------------------
def test_timed_tasks_in_notion_become_spoken_reminders(world):
    fake, sid, api, tasks, store, tools, clock = world
    a = fake.task(sid, "Telepon supplier", due=iso_local(dt.datetime(2026, 12, 23, 14, 0)))
    fake.task(sid, "Tanpa jam", due="2026-12-23")
    fake.task(sid, "Lama sekali", due=iso_local(dt.datetime(2026, 12, 22, 9, 0)))
    sync = NotionReminderSync(tasks, store)
    assert sync.sync() == 1
    (r,) = store.pending()
    assert (r.text, r.due, r.notion_id, r.origin) == ("Telepon supplier", dt.datetime(2026, 12, 23, 14, 0), a, "notion")
    # Master moves it in Notion
    fake.pages[a]["properties"]["Tenggat"]["date"]["start"] = iso_local(dt.datetime(2026, 12, 23, 16, 30))
    tasks._open = None
    assert sync.sync() == 1 and store.pending()[0].due == dt.datetime(2026, 12, 23, 16, 30)
    # ...and ticks it off
    fake.pages[a]["properties"]["Status"]["status"]["name"] = "Done"
    tasks._open = None
    assert sync.sync() == 1 and store.pending() == []


def test_a_reminder_already_said_is_not_said_again(world):
    fake, sid, api, tasks, store, tools, clock = world
    fake.task(sid, "Telepon supplier", due=iso_local(dt.datetime(2026, 12, 23, 10, 5)))
    sync = NotionReminderSync(tasks, store)
    sync.sync()
    clock.t = dt.datetime(2026, 12, 23, 10, 6)
    (r,) = store.due()
    store.mark_delivered(r)
    tasks._open = None
    assert sync.sync() == 0 and store.pending() == []


def test_notion_down_cancels_nothing(world):
    fake, sid, api, tasks, store, tools, clock = world
    fake.task(sid, "Telepon supplier", due=iso_local(dt.datetime(2026, 12, 23, 14, 0)))
    sync = NotionReminderSync(tasks, store)
    sync.sync()
    tasks._open = None
    fake.fail = [(500, "internal_server_error")]
    assert sync.safe_sync() == 0 and len(store.pending()) == 1 and "500" in sync.last_error


def test_daily_reminder_moves_its_notion_date(world):
    fake, sid, api, tasks, store, tools, clock = world
    run(tools, "set_reminder", text="minum vitamin", time="10:30", repeat="daily")
    sync = NotionReminderSync(tasks, store)
    clock.t = dt.datetime(2026, 12, 23, 10, 31)
    (r,) = store.due()
    store.mark_delivered(r)
    sync.delivered(r)
    page = next(iter(fake.pages.values()))
    assert page["properties"]["Tenggat"]["date"]["start"] == iso_local(dt.datetime(2026, 12, 24, 10, 30))
    tasks._open = None
    assert sync.sync() == 0 and store.pending()[0].due == dt.datetime(2026, 12, 24, 10, 30)


# ---- the API itself -----------------------------------------------------------------------------------------
def test_rate_limit_is_waited_out(world):
    fake, sid, api, tasks, *_ = world
    waits = []
    api.sleep = waits.append
    fake.retry_after = "2"
    fake.fail = [(429, "rate_limited")]
    assert tasks.schema().name == "Tugas Kantor" and 2.0 in waits


def test_not_shared_page_has_a_clear_message(world):
    fake, sid, api, *_ = world
    with pytest.raises(NotionError) as e:
        api.markdown("missing")
    assert "belum dihubungkan ke koneksi Inem" in e.value.human()


def test_token_file_is_private(world):
    api = world[2]
    assert oct(api.tokens.path.stat().st_mode & 0o777) == "0o600"


def test_registry_uses_notion_instead_of_obsidian(cfg, tmp_path, world):
    from inem.tools import build_registry
    fake, sid, api, tasks, store, *_ = world
    (tmp_path / "vault").mkdir()
    cfg.obsidian.enabled = True
    reg = build_registry(cfg, reminders=store, notion=(api, tasks))
    assert reg.vault is None and reg.notion_tasks is tasks
    assert "Notion" in reg.tools["list_tasks"].description and "Notion" in reg.tools["set_reminder"].description


def test_pending_work_question_is_answered_from_notion(cfg, world):
    from conftest import FakeLLM
    from inem.agent.core import ACTIVE, Agent
    from inem.tools import build_registry
    fake, sid, api, tasks, store, *_ = world
    fake.task(sid, "Kirim laporan produksi", due="2026-12-22")
    reg = build_registry(cfg, reminders=store, notion=(api, tasks))
    llm = FakeLLM(["Ada satu pekerjaan yang terlambat, Master: kirim laporan produksi."])
    a = Agent(cfg, llm, "persona", tools=reg)
    a.mode = ACTIVE
    list(a.handle("pekerjaan apa saja yang masih pending?"))
    prompt = llm.calls[-1][-1]["content"]
    assert "DATA daftar tugas" in prompt and "di Notion (database Tugas Kantor)" in prompt
    assert "Kirim laporan produksi [kemarin]" in prompt
