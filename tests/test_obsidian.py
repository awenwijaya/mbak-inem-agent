import datetime as dt
import json
from pathlib import Path

import pytest

from inem.agent.core import ACTIVE, Agent, asks_about_tasks
from inem.tools import build_registry
from inem.tools.obsidian import find_vault
from inem.tools.reminders import ReminderStore
from conftest import FakeLLM
from test_tools import call

NOW = dt.datetime(2026, 12, 16, 9, 30)


@pytest.fixture
def vault(cfg, tmp_path):
    v = Path(cfg.obsidian.vault)
    (v / ".obsidian").mkdir(parents=True)
    (v / ".obsidian/x.md").write_text("- [ ] bukan tugas (config Obsidian)\n")
    (v / "Proyek").mkdir()
    (v / "Proyek/Website.md").write_text("# Website\n- [ ] perbaiki halaman login 📅 2026-12-15\n- [x] beli domain\n"
                                         "  - [ ] tulis artikel blog\n- [ ] deploy ke server 📅 2026-12-16 ⏰ 14:00\n")
    (v / "Catatan.md").write_text("Bukan tugas.\n- belanja: susu\n")
    return v


@pytest.fixture
def reg(cfg, vault, tmp_path):
    return build_registry(cfg, reminders=ReminderStore(tmp_path / "r.db", clock=lambda: NOW), vault_clock=lambda: NOW)


def test_tools_only_when_vault_exists(cfg):
    assert "add_task" not in build_registry(cfg).tools  # conftest vault folder doesn't exist


def test_find_vault_auto_from_obsidian_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "V1").mkdir()
    conf = tmp_path / "Library/Application Support/obsidian"
    conf.mkdir(parents=True)
    (conf / "obsidian.json").write_text(json.dumps({"vaults": {"a": {"path": str(tmp_path / "gone"), "open": True},
                                                              "b": {"path": str(tmp_path / "V1"), "ts": 1}}}))
    assert find_vault("auto") == tmp_path / "V1"
    assert find_vault(str(tmp_path / "nope")) is None


def test_list_tasks_scans_whole_vault_sorted(reg):
    out = reg.execute("list_tasks", {})
    assert out.startswith("OK: 3 tugas belum selesai")
    assert out.index("TERLAMBAT:\n- perbaiki halaman login [kemarin] (catatan Proyek/Website)") < \
        out.index("HARI INI:\n- deploy ke server [hari ini jam 14.00]") < out.index("TANPA TANGGAL:\n- tulis artikel blog")
    assert "beli domain" not in out and "bukan tugas" not in out and "susu" not in out


def test_add_task_writes_checkbox_and_voice_reminder(reg, vault):
    out = reg.execute("add_task", {"text": "kirim laporan ke Pak Budi", "date": "2026-12-17"})
    assert out == "OK: tugas 'kirim laporan ke Pak Budi' (tenggat besok) ditulis di Obsidian, catatan Tugas."
    out = reg.execute("add_task", {"text": "telepon klien", "time": "15:00"})
    assert "hari ini jam 15.00" in out and "Pengingat suara #1 juga dipasang hari ini jam 15.00" in out
    assert (vault / "Tugas.md").read_text() == ("# Tugas\n\n- [ ] kirim laporan ke Pak Budi 📅 2026-12-17 ➕ 2026-12-16\n"
                                                "- [ ] telepon klien 📅 2026-12-16 ⏰ 15:00 ➕ 2026-12-16\n")
    assert "sudah ada" in reg.execute("add_task", {"text": "Kirim laporan ke Pak Budi"})
    assert (vault / "Tugas.md").read_text().count("kirim laporan") == 1
    assert "kirim laporan ke Pak Budi [besok]" in reg.execute("list_tasks", {})
    assert reg.plan("add_task", {"text": "x", "date": "besok"}).kind == "error"


def test_complete_task(reg, vault):
    assert reg.execute("complete_task", {"query": "halaman login"}) == \
        "OK: tugas 'perbaiki halaman login' dicentang selesai di Obsidian (catatan Proyek/Website)."
    assert "- [x] perbaiki halaman login 📅 2026-12-15 ✅ 2026-12-16" in (vault / "Proyek/Website.md").read_text()
    assert reg.execute("complete_task", {"query": "rapat"}).startswith("ERROR")
    assert "2 tugas" in reg.execute("list_tasks", {})


def test_vault_in_cloud_is_refused(cfg, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    v = tmp_path / "Library/Mobile Documents/iCloud~md~obsidian/Documents/V"
    v.mkdir(parents=True)
    cfg.obsidian.vault = str(v)
    reg = build_registry(cfg)
    assert reg.vault is None and "list_tasks" not in reg.tools


def test_task_question_detection():
    for q in ["apakah aku ada task yang perlu dikerjakan?", "tugas aku hari ini apa aja", "ada kerjaan apa ya?",
              "to-do ku apa?"]:
        assert asks_about_tasks(q), q
    for q in ["ingatkan aku ada tugas baru kirim laporan", "catat tugas beli tinta", "tugas login sudah selesai",
              "buka Safari", "jam berapa sekarang?", "Claude Code masih ngerjain tugasnya?"]:
        assert not asks_about_tasks(q), q


def test_question_answered_from_obsidian(cfg, reg):
    llm = FakeLLM(["Ada 3 tugas, Master. Yang terlambat: perbaiki halaman login."])
    a = Agent(cfg, llm, "persona", tools=reg)
    a.mode = ACTIVE
    events = []
    a.on_event = events.append
    out = [(r.kind, r.text) for r in a.handle("apakah aku ada task yang perlu dikerjakan?")]
    assert out[-1][0] == "chat"
    prompt = llm.calls[-1][-1]["content"]
    assert "DATA dari Obsidian" in prompt and "perbaiki halaman login [kemarin]" in prompt
    assert events and events[0].startswith("🔧 list_tasks()")
    assert "DATA dari Obsidian" not in json.dumps(a.history)  # history keeps the clean text


def test_new_task_command_goes_to_obsidian(cfg, reg, vault):
    llm = FakeLLM([call("add_task", {"text": "kirim laporan ke Pak Budi"}), "Sudah Inem tulis di Obsidian, Master."])
    a = Agent(cfg, llm, "persona", tools=reg)
    out = [(r.kind, r.text) for r in a.handle("Inem, ingatkan aku ada tugas baru kirim laporan ke Pak Budi", "voice")]
    assert out[0] == ("ack", "Yes, Master.")
    assert "- [ ] kirim laporan ke Pak Budi" in (vault / "Tugas.md").read_text()
    assert "DATA dari Obsidian" not in llm.calls[0][-1]["content"]  # adding: no task list pre-fetch
