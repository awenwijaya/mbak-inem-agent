import datetime as dt

import pytest

from inem.tools.base import ToolRegistry
from inem.tools.ledger import LedgerStore, ledger_view, make_ledger_tools, parse_rupiah, person_key, resolve_date
from inem.tools.reminders import ReminderStore

NOW = dt.datetime(2026, 12, 24, 10, 0)  # a Thursday


@pytest.mark.parametrize("text,want", [
    ("50 ribu", 50_000), ("50rb", 50_000), ("50k", 50_000), ("Rp50.000", 50_000), ("Rp 50.000,-", 50_000),
    ("1,5 juta", 1_500_000), ("1.5jt", 1_500_000), ("2 juta 500 ribu", 2_500_000), ("1.250.000", 1_250_000),
    ("dua ratus lima puluh ribu", 250_000), ("seratus ribu", 100_000), ("seratus lima puluh ribu", 150_000),
    ("seribu", 1_000), ("sejuta lima ratus ribu", 1_500_000), ("setengah juta", 500_000),
    ("satu setengah juta", 1_500_000), ("lima belas ribu", 15_000), ("sebelas ribu", 11_000),
    ("tiga puluh lima ribu rupiah", 35_000), (75000, 75_000), ("150000", 150_000),
    ("lunas", None), ("", None), (None, None), (0, None),
])
def test_parse_rupiah(text, want):
    assert parse_rupiah(text) == want


def test_person_key_ignores_titles_and_case():
    assert person_key("Pak Budi") == person_key("budi") == person_key("  BUDI ") == "budi"
    assert person_key("Mbak Sari Dewi") == "sari dewi"


def test_resolve_date():
    today = NOW.date()
    assert resolve_date("besok", today) == dt.date(2026, 12, 25)
    assert resolve_date("Jumat", today) == dt.date(2026, 12, 25)
    assert resolve_date("Kamis", today) == dt.date(2026, 12, 31)  # today is Thursday: next week's
    assert resolve_date("tanggal 5", today) == dt.date(2027, 1, 5)
    assert resolve_date("2027-01-10", today) == dt.date(2027, 1, 10)
    assert resolve_date("", today) is None
    with pytest.raises(ValueError):
        resolve_date("kapan-kapan", today)


@pytest.fixture
def setup(tmp_path):
    clock = lambda: NOW
    store = LedgerStore(tmp_path / "ledger.db", clock=clock)
    rem = ReminderStore(tmp_path / "rem.db", clock=clock)
    reg = ToolRegistry()
    reg.add(*make_ledger_tools(store, rem))
    return store, rem, reg


def test_record_pay_and_reminders(setup):
    store, rem, reg = setup
    out = reg.execute("debt_record", {"person": "budi", "who_owes": "orang_itu", "amount": "50 ribu",
                                      "note": "makan siang", "due": "besok"})
    assert out.startswith("OK: dicatat #1: Budi berhutang ke Master Rp50.000 untuk makan siang, jatuh tempo besok")
    assert "mengingatkan Master besok jam 09.00" in out
    [r] = rem.pending()
    assert r.due == dt.datetime(2026, 12, 25, 9, 0) and "tagih Budi Rp50.000" in r.text and r.origin == "hutang"
    out = reg.execute("debt_record", {"person": "Pak Budi", "who_owes": "orang_itu", "amount": "Rp100.000"})
    assert "Sekarang Budi berhutang ke Master Rp150.000" in out
    # 60 ribu pays off the oldest loan (50 ribu, due tomorrow) and 10 ribu of the next: that reminder goes
    out = reg.execute("debt_payment", {"person": "budi", "amount": "60 ribu"})
    assert "Budi membayar Master Rp60.000" in out and "Budi berhutang ke Master Rp90.000" in out
    assert rem.pending() == []
    p = store.person("budi")
    assert [(o.entry.id, o.left) for o in p.open] == [(2, 90_000)]


def test_master_owes_and_lunas(setup):
    store, rem, reg = setup
    reg.execute("debt_record", {"person": "Andi", "who_owes": "master", "amount": "1,5 juta", "due": "2026-12-31"})
    assert "bayar hutang ke Andi Rp1.500.000" in rem.pending()[0].text
    out = reg.execute("debt_payment", {"person": "andi", "amount": "lunas"})
    assert "Master membayar Andi Rp1.500.000" in out and "sudah lunas" in out
    assert rem.pending() == []
    assert "tidak ada yang perlu dibayar" in reg.execute("debt_payment", {"person": "Andi", "amount": "lunas"})


def test_overpayment_turns_the_balance_around(setup):
    _store, _rem, reg = setup
    reg.execute("debt_record", {"person": "Sari", "who_owes": "orang_itu", "amount": "20 ribu"})
    out = reg.execute("debt_payment", {"person": "sari", "amount": "25 ribu"})
    assert "Kelebihan bayar Rp5.000" in out and "Master berhutang ke Sari Rp5.000" in out


def test_list_and_history(setup):
    _store, _rem, reg = setup
    assert reg.execute("debt_list", {}) == "OK: tidak ada hutang piutang yang belum lunas."
    reg.execute("debt_record", {"person": "Budi", "who_owes": "orang_itu", "amount": "50rb", "due": "2026-12-20"})
    reg.execute("debt_record", {"person": "Andi", "who_owes": "master", "amount": "200 ribu"})
    out = reg.execute("debt_list", {})
    assert "total orang berhutang ke Master Rp50.000; total Master berhutang Rp200.000" in out
    assert "Budi berhutang ke Master Rp50.000, jatuh tempo Minggu 20-12-2026 (TERLAMBAT)" in out
    hist = reg.execute("debt_list", {"person": "pak budi"})
    assert "#1 2026-12-24 Master meminjamkan Rp50.000" in hist and "TERLAMBAT" in hist
    assert "tidak ada catatan" in reg.execute("debt_list", {"person": "Joko"})


def test_bad_input_is_reported(setup):
    _store, _rem, reg = setup
    assert reg.plan("debt_record", {"person": "Budi", "who_owes": "orang_itu", "amount": "banyak"}).kind == "error"
    assert reg.plan("debt_record", {"person": "", "who_owes": "orang_itu", "amount": "5 ribu"}).kind == "error"
    assert "who_owes" in reg.execute("debt_record", {"person": "Budi", "who_owes": "x", "amount": "5 ribu"})
    assert "belum ada catatan" in reg.execute("debt_payment", {"person": "Budi", "amount": "5 ribu"})


def test_similar_names(setup):
    _store, _rem, reg = setup
    reg.execute("debt_record", {"person": "Budi Santoso", "who_owes": "orang_itu", "amount": "10 ribu"})
    out = reg.execute("debt_payment", {"person": "Budi", "amount": "10 ribu"})  # only one Budi: that one
    assert "Budi Santoso membayar" in out
    reg.execute("debt_record", {"person": "Budi Hartono", "who_owes": "orang_itu", "amount": "10 ribu"})
    assert "Budi Hartono" in reg.execute("debt_list", {})  # a different full name = a different person
    assert "beberapa nama yang mirip" in reg.execute("debt_payment", {"person": "Budi", "amount": "5 ribu"})
    reg.execute("debt_record", {"person": "Rismawan", "who_owes": "master", "amount": "5 ribu"})
    assert "Rismawan" in reg.execute("debt_payment", {"person": "Rismawa", "amount": "5 ribu"})  # misheard


def test_delete_needs_confirmation_and_cancels_its_reminder(setup):
    store, rem, reg = setup
    reg.execute("debt_record", {"person": "Budi", "who_owes": "orang_itu", "amount": "50 ribu", "due": "besok"})
    plan = reg.plan("debt_delete", {"id": 1})
    assert plan.kind == "confirm" and "Hapus catatan #1" in plan.text and "Budi Rp50.000" in plan.text
    assert "dihapus" in reg.execute("debt_delete", {"id": 1})
    assert store.entries() == [] and rem.pending() == []
    assert "tidak ada catatan" in reg.execute("debt_delete", {"id": 9})


def test_view_for_the_panel(setup):
    store, _rem, reg = setup
    reg.execute("debt_record", {"person": "Budi", "who_owes": "orang_itu", "amount": "50 ribu", "due": "besok"})
    reg.execute("debt_record", {"person": "Andi", "who_owes": "master", "amount": "20 ribu"})
    v = ledger_view(store)
    assert v["owed_text"] == "Rp50.000" and v["owe_text"] == "Rp20.000"
    budi = next(p for p in v["people"] if p["name"] == "Budi")
    assert budi["balance"] == 50_000 and budi["when"] == "besok" and budi["entries"][0]["what"] == "Master meminjamkan"


def test_engine_has_ledger_tools_and_view(cfg):
    from conftest import FakeLLM
    from inem.engine import Engine
    cfg.history.save = False
    eng = Engine(cfg, mode="text", tts=False, llm=FakeLLM())
    try:
        assert {"debt_record", "debt_payment", "debt_list", "debt_delete", "knowledge_graph"} <= set(eng.tools.tools)
        eng.tools.execute("debt_record", {"person": "Budi", "who_owes": "orang_itu", "amount": "5 ribu"})
        assert eng.knowledge()["ledger"]["people"][0]["amount"] == "Rp5.000"
    finally:
        eng.shutdown()


def test_true_catat_claim_after_debt_tool_is_not_corrected(cfg, tmp_path):
    """'Sudah Inem catat' after debt_record really ran must not get the memory 'Koreksi' line."""
    import json
    from conftest import FakeLLM
    from inem.agent.core import ACTIVE, Agent
    from inem.llm.base import LLMResult
    from inem.memory.manager import MemoryManager
    from inem.memory.store import MemoryStore
    store = LedgerStore(tmp_path / "l.db")
    reg = ToolRegistry()
    reg.add(*make_ledger_tools(store))
    call = LLMResult("", tool_calls=[{"id": "c1", "type": "function", "function": {
        "name": "debt_record", "arguments": json.dumps({"person": "Budi", "who_owes": "orang_itu", "amount": "50 ribu"})}}])
    llm = FakeLLM([call, "Sudah Inem catat, Master: Budi berhutang 50 ribu."],
                  router=lambda c: json.dumps({"facts": []}) if c.startswith("Tugasmu") else None)
    a = Agent(cfg, llm, "persona", memory=MemoryManager(cfg, llm, store=MemoryStore(tmp_path / "m.db")), tools=reg)
    a.mode = ACTIVE
    replies = list(a.handle("catat Budi hutang 50 ribu ke aku", "text"))
    a.post_turn()
    assert store.person("budi").balance == 50_000
    assert a.correction is None, [r.text for r in replies]
