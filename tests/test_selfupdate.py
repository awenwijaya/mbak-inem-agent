"""Inem improving herself: self-update jobs, the code check, restart guard and rollback. Never touches Inem's real
code (cfg.self_update.root is a temp repo) and never runs the real Claude Code."""
import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from inem.agent.core import ACTIVE, Agent
from inem.engine import Engine
from inem.selfupdate import GUARD_SRC, SELF_SYSTEM, rollback
from inem.tools import build_registry
from conftest import FakeLLM

FAKE_CLAUDE = r'''#!/usr/bin/env python3
import json, sys, pathlib
pathlib.Path(".argv.json").write_text(json.dumps(sys.argv[1:]))
app = pathlib.Path("app.py")
app.write_text(app.read_text().replace("VERSION = 1", "VERSION = 2"))
pathlib.Path("inem_new_feature.py").write_text("X = 1\n")
pathlib.Path("notes.txt").write_text("changed by claude\n")
pathlib.Path("config.yaml").write_text("weakened: true\n")
print(json.dumps({"type": "result", "is_error": False, "session_id": "s-1",
                  "result": "Selesai.\nRINGKASAN: Inem sekarang bisa mode fokus."}))
'''


def git(cwd, *a):
    return subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True, text=True).stdout


def make_repo(p: Path, app: str = "VERSION = 1\n") -> Path:
    p.mkdir(parents=True)
    git(p, "init", "-q")
    git(p, "config", "user.email", "t@t")
    git(p, "config", "user.name", "t")
    (p / "app.py").write_text(app)
    (p / "config.yaml").write_text("safe: true\n")
    git(p, "add", ".")
    git(p, "commit", "-qm", "init")
    (p / "notes.txt").write_text("Master's untracked notes\n")
    (p / ".git/info/exclude").write_text(".argv.json\n")
    return p


class Done:
    def __init__(self, rc=0, out="5 passed in 0.1s"):
        self.returncode, self.stdout, self.stderr = rc, out, ""


@pytest.fixture
def me(cfg, tmp_path):
    """A fake 'Inem' repo as her own project + a registry whose Claude Code is a fake script."""
    root = make_repo(Path(cfg.self_update.root))
    fake = tmp_path / "claude"
    fake.write_text(FAKE_CLAUDE.replace("#!/usr/bin/env python3", f"#!{sys.executable}"))
    fake.chmod(0o755)
    cfg.code.claude_binary = str(fake)
    reg = build_registry(cfg)
    su = reg.selfupdate
    su.checks = []
    su.check_rc = 0

    def fake_check_run(cmd, **kw):  # the import + pytest check, without running a real test suite
        su.checks.append(cmd)
        return Done(su.check_rc, "5 passed in 0.1s" if su.check_rc == 0 else "FAILED test_x - boom")
    su.run = fake_check_run
    su.execs = []
    su.execv = lambda exe, argv: su.execs.append((exe, argv))
    return reg, su, root


def wait_job(ws, n=1):
    for _ in range(200):
        if len(ws.jobs) >= n and ws.jobs[n - 1].status != "running":
            return ws.jobs[n - 1]
        time.sleep(0.05)
    raise AssertionError("job did not finish")


# ---- the self-update job ----------------------------------------------------------------------------
def test_tools_registered_only_with_claude_enabled(cfg, me):
    reg, su, root = me
    assert {"improve_self", "restart_self", "rollback_self"} <= set(reg.tools)
    cfg.code.claude_enabled = False
    assert "improve_self" not in build_registry(cfg).tools


def test_improve_self_confirms_then_runs_claude_with_extra_rules_and_checks(me):
    reg, su, root = me
    args = {"task": "kalau aku bilang mode fokus, pause Spotify"}
    plan = reg.plan("improve_self", args)
    assert plan.kind == "confirm" and "Anthropic" in plan.text and "restart" in plan.text
    assert reg.execute("improve_self", args).startswith("OK: tugas #1")
    j = wait_job(su.ws)
    argv = json.loads((root / ".argv.json").read_text())
    assert argv[1] == "kalau aku bilang mode fokus, pause Spotify"
    assert SELF_SYSTEM in argv[argv.index("--append-system-prompt") + 1]
    assert j.self_update and j.status == "done" and j.check_ok is True
    assert [c[1] for c in su.checks] == ["-c", "-m"]  # import every module, then pytest
    said, details = su.ws.announcement(j)
    assert "semua test lulus" in said and "restart sekarang" in said and "ya, lanjut" in said
    assert "config.yaml" in said  # a safety-relevant file changed: named out loud
    assert "git diff refs/inem/job-1" in details and "lulus" in details
    assert su.unapplied() == [j]


def test_failed_check_is_reported_and_no_restart_offered(me):
    reg, su, root = me
    su.check_rc = 1
    reg.execute("improve_self", {"task": "fitur x"})
    j = wait_job(su.ws)
    assert j.check_ok is False and "FAILED" in j.check_out
    said, details = su.ws.announcement(j)
    assert "pemeriksaannya gagal" in said and "restart" not in said and "GAGAL" in details


def test_other_projects_are_not_self_updates(cfg, me, tmp_path):
    reg, su, root = me
    other = make_repo(Path(cfg.code.project_roots[0]) / "web-app")
    reg.execute("delegate_to_claude", {"project": "web-app", "task": "x"})
    j = wait_job(su.ws)
    assert not j.self_update and j.check_ok is None and su.checks == [] and su.unapplied() == []
    assert SELF_SYSTEM not in json.loads((other / ".argv.json").read_text())[-1]


# ---- restart ----------------------------------------------------------------------------------------
def test_restart_checks_first_and_refuses_broken_code(me):
    reg, su, root = me
    su.check_rc = 1
    out = reg.execute("restart_self", {})
    assert out.startswith("OK: ") is False and "tidak lolos" in out and su.requested is None
    su.check_rc = 0
    assert reg.execute("restart_self", {}).startswith("OK: pemeriksaan lulus") and su.requested


def test_exec_restart_hands_the_guard_the_old_version_to_return_to(me, monkeypatch):
    reg, su, root = me
    monkeypatch.setattr(sys, "orig_argv", ["/x/python", "-m", "inem", "--menubar"])
    reg.execute("improve_self", {"task": "fitur x"})
    j = wait_job(su.ws)
    su.request_restart("fitur x")
    su.exec_restart()
    exe, argv = su.execs[0]
    assert exe == sys.executable and argv[1] == "-c" and argv[2] == GUARD_SRC
    a = json.loads(argv[3])
    assert a["cmd"] == [sys.executable, "-m", "inem", "--menubar"]  # started the same way again
    assert a["rollback"]["snapshot"] == j.snapshot and a["rollback"]["untracked_before"] == ["notes.txt"]
    assert json.loads((su.state_dir / "previous.json").read_text())["snapshot"] == j.snapshot
    assert su.requested is None


def test_restart_waits_for_a_running_job(me):
    reg, su, root = me
    su.ws.jobs.append(type("J", (), {"status": "running"})())
    assert reg.plan("restart_self", {}).kind == "error"


def test_agent_restart_phrase_is_handled_in_code_and_confirmed(cfg, me):
    reg, su, root = me
    llm = FakeLLM(["(model tidak boleh dipanggil)"])
    a = Agent(cfg, llm, "persona", tools=reg)
    a.mode = ACTIVE
    out = list(a.handle("restart dirimu dulu"))
    assert out[-1].kind == "confirm" and a.pending and su.requested is None and llm.calls == []
    out = list(a.handle("ya, lanjut", "voice"))
    assert out[-1].text.startswith("Yes, Master. pemeriksaan lulus") and su.requested


# ---- rollback + the guard (real processes) -------------------------------------------------------------
def snapshot(root: Path, backup: Path) -> dict:
    snap = git(root, "stash", "create").strip() or git(root, "rev-parse", "HEAD").strip()
    untracked = [x for x in git(root, "ls-files", "--others", "--exclude-standard", "-z").split("\0") if x]
    for rel in untracked:
        (backup / "untracked" / rel).parent.mkdir(parents=True, exist_ok=True)
        (backup / "untracked" / rel).write_bytes((root / rel).read_bytes())
    return {"project": str(root), "snapshot": snap, "untracked_before": untracked, "backup_dir": str(backup)}


def test_rollback_restores_everything_and_keeps_the_replaced_version(tmp_path):
    root = make_repo(tmp_path / "inem")
    info = snapshot(root, tmp_path / "bk")
    (root / "app.py").write_text("VERSION = 2\n")
    (root / "new.py").write_text("X = 1\n")
    (root / "notes.txt").write_text("changed\n")
    assert rollback(info) == ""
    assert (root / "app.py").read_text() == "VERSION = 1\n"
    assert not (root / "new.py").exists()
    assert (root / "notes.txt").read_text() == "Master's untracked notes\n"
    kept = next((tmp_path / "bk").glob("replaced-*"))
    assert (kept / "new.py").read_text() == "X = 1\n" and (kept / "notes.txt").read_text() == "changed\n"
    ref = git(root, "for-each-ref", "--format=%(refname)", "refs/inem/").split()
    assert ref and "VERSION = 2" in git(root, "show", f"{ref[0]}:app.py")


OLD_APP = """import os, sys
open(sys.argv[1], 'w').write('old version ran')
"""
NEW_OK = """import os, sys, time
open(os.environ['INEM_HEALTH_FILE'], 'w').write('up')
open(sys.argv[1], 'w').write('new version ran')
"""
NEW_CRASH = "import sys\nsys.exit(3)\n"
NEW_HANG = "import time\ntime.sleep(60)\n"


def run_guard(tmp_path, new_app: str, timeout_s=20):
    root = make_repo(tmp_path / "inem", OLD_APP)
    info = snapshot(root, tmp_path / "bk")
    (root / "app.py").write_text(new_app)  # what Claude Code made
    (root / "added.py").write_text("X = 1\n")
    marker = tmp_path / "ran.txt"
    args = {"cmd": [sys.executable, str(root / "app.py"), str(marker)], "health": str(tmp_path / "st" / "healthy-x"),
            "result": str(tmp_path / "st" / "result.json"), "timeout": timeout_s, "rollback": info, "label": "fitur x"}
    env = {k: v for k, v in os.environ.items() if k != "INEM_HEALTH_FILE"}
    p = subprocess.run([sys.executable, "-c", GUARD_SRC, json.dumps(args)], env=env, timeout=90,
                       capture_output=True, text=True)
    result = json.loads(Path(args["result"]).read_text())
    return p, result, marker.read_text() if marker.exists() else "", root


def test_guard_keeps_a_new_version_that_comes_up(tmp_path):
    p, result, ran, root = run_guard(tmp_path, NEW_OK)
    assert p.returncode == 0 and result["status"] == "ok" and ran == "new version ran"
    assert (root / "added.py").exists() and not (tmp_path / "st" / "healthy-x").exists()


def test_guard_rolls_back_and_starts_the_old_version_when_the_new_one_crashes(tmp_path):
    p, result, ran, root = run_guard(tmp_path, NEW_CRASH)
    assert result["status"] == "rolled_back" and "kode 3" in result["why"]
    assert ran == "old version ran" and p.returncode == 0
    assert (root / "app.py").read_text() == OLD_APP and not (root / "added.py").exists()


def test_guard_rolls_back_a_new_version_that_hangs(tmp_path):
    p, result, ran, root = run_guard(tmp_path, NEW_HANG, timeout_s=2)
    assert result["status"] == "rolled_back" and "2 detik" in result["why"] and ran == "old version ran"


# ---- after a restart (engine) -----------------------------------------------------------------------------
def test_result_messages(me):
    reg, su, root = me
    assert "versi baru" in su.result_message({"status": "ok"})
    assert "kembali ke versi sebelumnya" in su.result_message({"status": "rolled_back", "why": "berhenti dengan kode 1"})
    su.state_dir.mkdir(parents=True)
    (su.state_dir / "result.json").write_text(json.dumps({"status": "ok"}))
    assert su.pop_result() == {"status": "ok"} and su.pop_result() is None


def test_mark_healthy_writes_the_file_the_guard_waits_for(tmp_path, monkeypatch):
    from inem.selfupdate import SelfUpdater
    f = tmp_path / "healthy"
    monkeypatch.setenv("INEM_HEALTH_FILE", str(f))
    SelfUpdater.mark_healthy()
    assert f.exists() and "INEM_HEALTH_FILE" not in os.environ


def test_rollback_self_after_restart(me):
    reg, su, root = me
    info = snapshot(root, Path(su.ws.data_dir) / "bk")
    info["label"] = "mode fokus"
    su.state_dir.mkdir(parents=True)
    (su.state_dir / "previous.json").write_text(json.dumps(info))
    (root / "app.py").write_text("VERSION = 2\n")  # the update now in use
    assert "mode fokus" in reg.plan("rollback_self", {}).text
    assert reg.execute("rollback_self", {}).startswith("OK: kode Inem sudah dikembalikan")
    assert (root / "app.py").read_text() == "VERSION = 1\n" and su.requested
    assert reg.execute("rollback_self", {}).startswith("ERROR: belum ada pembaruan")


def test_engine_offers_restart_after_update_and_restarts_on_yes(cfg, me, tmp_path):
    reg, su, root = me
    cfg.memory.db_path = str(tmp_path / "m.db")
    cfg.history.save = False
    eng = Engine(cfg, mode="text", tts=False, llm=FakeLLM(["(model tidak boleh dipanggil)"]))
    eng.tools, eng.code, eng.selfupdate = reg, reg.code, su
    eng.agent.tools = reg

    async def run():
        eng.loop = asyncio.get_running_loop()
        reg.execute("improve_self", {"task": "mode fokus"})
        j = wait_job(su.ws)
        await eng.deliver_job(j)
        assert eng.agent.pending and eng.agent.mode == ACTIVE
        await eng.process("ya, lanjut", "voice")
        assert su.requested == "mode fokus"
        await eng.restart_self()
        assert su.execs and su.execs[0][1][2] == GUARD_SRC and eng._shut

    asyncio.run(run())
