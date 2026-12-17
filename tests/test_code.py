import asyncio
import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

from inem.agent.core import ACTIVE, Agent
from inem.engine import Engine
from inem.tools import build_registry
from conftest import FakeLLM
from test_tools import call

FAKE_CLAUDE = r'''#!/usr/bin/env python3
import json, sys, pathlib
argv = sys.argv[1:]
pathlib.Path(".argv.json").write_text(json.dumps(argv))  # untracked, ignored via .git/info/exclude
assert argv[0] == "-p" and "--permission-mode" in argv and "acceptEdits" in argv
app = pathlib.Path("app.py")
app.write_text(app.read_text().replace("return 1", "return 2"))
pathlib.Path("new_module.py").write_text("X = 1\n")
pathlib.Path("notes.txt").write_text("changed by claude\n")
print(json.dumps({"type": "result", "is_error": False, "session_id": "sess-123",
                  "result": "Saya ubah app.py.\n\nRINGKASAN: Fungsi f sekarang mengembalikan 2 dan modul baru dibuat."}))
'''


def git(cwd, *a):
    return subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True, text=True).stdout


@pytest.fixture
def project(cfg):
    p = Path(cfg.code.project_roots[0]) / "mbak-inem"
    p.mkdir(parents=True)
    git(p, "init", "-q")
    git(p, "config", "user.email", "t@t")
    git(p, "config", "user.name", "t")
    (p / "app.py").write_text("def f():\n    return 1\n\n\ndef g():\n    return 1\n")
    git(p, "add", ".")
    git(p, "commit", "-qm", "init")
    (p / "app.py").write_text("def f():\n    return 1\n\n\ndef g():\n    return 1\n# uncommitted work\n")
    (p / "notes.txt").write_text("Master's untracked notes\n")
    (p / ".git/info/exclude").write_text(".argv.json\n")
    (Path(cfg.code.project_roots[0]) / "web-apps").mkdir()
    return p


@pytest.fixture
def reg(cfg, project, tmp_path):
    fake = tmp_path / "claude"
    fake.write_text(FAKE_CLAUDE.replace("#!/usr/bin/env python3", f"#!{sys.executable}"))
    fake.chmod(0o755)
    cfg.code.claude_binary = str(fake)
    return build_registry(cfg)


def wait_job(ws, n=1):
    for _ in range(200):
        if len(ws.jobs) >= n and ws.jobs[n - 1].status != "running":
            return ws.jobs[n - 1]
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def test_find_project_fuzzy(reg, project):
    ws = reg.code
    assert ws.find_project("mbak inem") == project == ws.find_project("project Mbak Inem")
    assert ws.find_project(str(project)) == project
    with pytest.raises(ValueError, match="Pilihan"):
        ws.find_project("zzz")
    with pytest.raises(Exception, match="bukan folder project"):
        ws.find_project("/tmp")


def test_read_code_numbered(reg, project):
    out = reg.execute("read_code", {"path": str(project / "app.py"), "start_line": 2, "end_line": 3})
    assert "baris 2-3 dari 7" in out and "    2|     return 1" in out


def test_edit_requires_unique_match_confirms_with_diff_and_undo(reg, project):
    f = str(project / "app.py")
    assert "muncul 2 kali" in reg.plan("edit_file", {"path": f, "old_text": "return 1", "new_text": "return 3"}).text
    assert reg.plan("edit_file", {"path": f, "old_text": "nope", "new_text": "x"}).kind == "error"
    args = {"path": f, "old_text": "def g():\n    return 1", "new_text": "def g():\n    return 3"}
    plan = reg.plan("edit_file", args)
    assert plan.kind == "confirm" and "2 baris diganti 2 baris" in plan.text
    diff = reg.tools["edit_file"].preview(args)
    assert "-    return 1" in diff and "+    return 3" in diff
    before = Path(f).read_text()
    assert reg.execute("edit_file", args).startswith("OK:")
    assert "def g():\n    return 3" in Path(f).read_text()
    assert reg.plan("undo_code_change", {}).kind == "confirm"
    assert reg.execute("undo_code_change", {}).startswith("OK: perubahan pada")
    assert Path(f).read_text() == before
    assert reg.execute("undo_code_change", {}).startswith("ERROR")


def test_edit_tolerates_copied_line_numbers(reg, project):
    f = str(project / "app.py")
    out = reg.execute("edit_file", {"path": f, "old_text": "    5| def g():\n    6|     return 1",
                                    "new_text": "    5| def g():\n    6|     return 5"})
    assert out.startswith("OK") and "def g():\n    return 5" in Path(f).read_text()


def test_delegate_confirms_runs_in_background_and_undo_restores_everything(reg, project):
    ws = reg.code
    args = {"project": "mbak inem", "task": "ubah f supaya return 2"}
    plan = reg.plan("delegate_to_claude", args)
    assert plan.kind == "confirm" and "dikirim ke Anthropic" in plan.text and "mbak-inem" in plan.text
    app_before, notes_before = (project / "app.py").read_text(), (project / "notes.txt").read_text()
    assert "sedang dikerjakan di latar belakang" in reg.execute("delegate_to_claude", args)
    j = wait_job(ws)
    assert j.status == "done" and j.session_id == "sess-123"
    assert j.summary == "Fungsi f sekarang mengembalikan 2 dan modul baru dibuat."
    assert set(j.files_changed) == {"app.py", "new_module.py", "notes.txt"}
    argv = json.loads((project / ".argv.json").read_text())
    assert "Bash(git commit:*)" in argv and "Read(**/.env)" in argv and "WebFetch" in argv
    said, details = ws.announcement(j)
    assert said.startswith("Master, Claude Code sudah selesai") and "3 file berubah" in said
    assert "claude --resume sess-123" in details
    assert ws.finished() == [j] and ws.finished() == []
    assert "selesai" in reg.execute("code_job_status", {})

    assert "SEMUA perubahan Claude Code" in reg.plan("undo_code_change", {}).text
    out = reg.execute("undo_code_change", {})
    assert out.startswith("OK: semua perubahan Claude Code") and "1 file baru dipindah" in out
    assert (project / "app.py").read_text() == app_before  # uncommitted work is back too
    assert (project / "notes.txt").read_text() == notes_before  # untracked file restored from backup
    assert not (project / "new_module.py").exists()
    assert git(project, "log", "--oneline").count("\n") == 1  # nothing committed


def test_delegate_refuses_non_git_and_outside_roots(reg, cfg):
    assert "belum memakai git" in reg.plan("delegate_to_claude", {"project": "web-apps", "task": "x"}).text
    assert reg.plan("delegate_to_claude", {"project": "/tmp", "task": "x"}).kind == "deny"


def test_claude_disabled_hides_tool(cfg, project):
    cfg.code.claude_enabled = False
    reg = build_registry(cfg)
    assert "delegate_to_claude" not in reg.tools and "edit_file" in reg.tools


def test_agent_shows_diff_before_confirming(cfg, reg, project):
    f = str(project / "app.py")
    llm = FakeLLM([call("edit_file", {"path": f, "old_text": "def f():\n    return 1", "new_text": "def f():\n    return 9"}),
                   "Sudah Inem ubah, Master."])
    a = Agent(cfg, llm, "persona", tools=reg)
    a.mode = ACTIVE
    shown = []
    a.on_event = shown.append
    out = [(r.kind, r.text) for r in a.handle("ubah fungsi f di app.py supaya return 9")]
    assert out[-1][0] == "confirm" and "+    return 9" in shown[0]
    assert "return 9" not in (project / "app.py").read_text()  # nothing changed before "ya, lanjut"
    out = [(r.kind, r.text) for r in a.handle("ya, lanjut")]
    assert "return 9" in (project / "app.py").read_text()


def test_engine_announces_finished_job(cfg, reg, project):
    eng = Engine(cfg, mode="text", tts=False, llm=FakeLLM())
    events = []
    eng.subscribe(events.append)
    ws = eng.tools.code
    ws.binary = reg.code.binary
    eng.tools.execute("delegate_to_claude", {"project": "mbak-inem", "task": "ubah f"})
    wait_job(ws)

    async def go():
        eng.loop = asyncio.get_running_loop()
        eng.code = ws
        for j in ws.finished():
            await eng.deliver_job(j)
    asyncio.run(go())
    eng.shutdown()
    assert [e["kind"] for e in events if e["type"] == "reply"] == ["code"]
    assert any(e["type"] == "tool" and "File berubah" in e["text"] for e in events)
    assert eng.agent.mode == ACTIVE
