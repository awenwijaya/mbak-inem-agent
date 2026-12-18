"""Inem improves herself, on Master's instructions.

1. "Inem, perbarui dirimu: ..." → improve_self: a normal Claude Code job (always confirmed, git snapshot first) on
   Inem's own project, with extra rules for working on herself.
2. When the job ends, Inem checks the new code in code (every module imports + the pytest suite) and only then
   offers to restart. Nothing new runs before Master says "ya, lanjut".
3. Restart: Inem shuts down cleanly and replaces her process (same PID, so the menu bar launcher, the terminal and
   macOS mic permission stay the same) with a small guard. The guard is source text held by the OLD code, so the
   changed files can't break it. It starts the new version and waits for it to report that it came up. If it
   crashes or hangs instead, the guard puts the old code back (nothing deleted: the broken version is kept in a git
   ref and a backup folder) and starts the old version, which tells Master what happened.
4. "Kembalikan Inem ke versi sebelumnya" → rollback_self: the same rollback, later, then a restart.
"""
from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
import time
from pathlib import Path

from .config import ROOT

# Files whose change can weaken Inem's safety rules: named out loud when a self-update touches them.
SENSITIVE = ("config.yaml", "inem/tools/policy.py", "inem/tools/base.py", "inem/tools/code.py", "inem/selfupdate.py",
             "inem/agent/commands.py", "inem/agent/responder.py", "inem/web/server.py", "inem/instance.py")

SELF_SYSTEM = (
    "PENTING: project ini adalah kode Mbak Inem sendiri, asisten yang sedang berjalan dan memanggilmu. Setelah kamu "
    "selesai, Inem menjalankan test lalu (jika Master setuju) restart memakai kode barumu. Aturan tambahan: "
    "(1) Jalankan `.venv/bin/python -m pytest -q` sebelum selesai dan pastikan semuanya lulus; tambahkan test untuk "
    "perubahanmu. (2) Jangan melemahkan aturan keamanan (folder cloud dan file rahasia di inem/tools/policy.py, "
    "konfirmasi 'ya, lanjut', web UI hanya localhost, larangan commit/push) kecuali Master memintanya dengan jelas "
    "di tugas ini. (3) Jangan mengubah folder data/, logs/, .venv/ atau assets/avatar/original/. (4) Jangan "
    "menjalankan Inem (python -m inem) atau llama-server. (5) Perbarui README.md jika perilaku Inem berubah.")

# Self-contained (stdlib only): run inside the guard, which must not import anything from the changed project.
ROLLBACK_SRC = r'''
import json, os, shutil, subprocess, time

def rollback(r):
    """Put r["project"] back to git snapshot r["snapshot"] + its untracked files then. Returns "" or an error.
    Nothing is lost: the current tracked state goes to a git ref, every current untracked file is copied aside."""
    proj = r["project"]
    def git(*a):
        return subprocess.run(["git", *a], cwd=proj, capture_output=True, text=True, timeout=60)
    stamp = "%d" % time.time()
    keep = os.path.join(r["backup_dir"], "replaced-" + stamp)
    cur = git("stash", "create").stdout.strip()
    if cur:
        git("update-ref", "refs/inem/replaced-" + stamp, cur)
    now = [x for x in git("ls-files", "--others", "--exclude-standard", "-z").stdout.split("\0") if x]
    for rel in now:
        src = os.path.join(proj, rel)
        if os.path.isfile(src):
            dst = os.path.join(keep, rel)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(src, dst)
    res = git("restore", "--source=" + r["snapshot"], "--worktree", "--", ".")
    if res.returncode != 0:
        return "git restore gagal: " + (res.stderr or "").strip()[:200]
    before = set(r["untracked_before"])
    for rel in now:
        if rel not in before and os.path.isfile(os.path.join(proj, rel)):
            os.remove(os.path.join(proj, rel))  # new since the snapshot; its copy is in `keep`
    bk = os.path.join(r["backup_dir"], "untracked")
    for dp, _dn, fn in os.walk(bk):
        for f in fn:
            src = os.path.join(dp, f)
            dst = os.path.join(proj, os.path.relpath(src, bk))
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(src, dst)
    return ""
'''

GUARD_SRC = ROLLBACK_SRC + r'''
import signal, sys
a = json.loads(sys.argv[1])

def note(**kw):
    os.makedirs(os.path.dirname(a["result"]), exist_ok=True)
    with open(a["result"], "w") as f:
        json.dump(dict(kw, label=a["label"], at=time.time()), f)

os.makedirs(os.path.dirname(a["health"]), exist_ok=True)
try:
    os.unlink(a["health"])
except OSError:
    pass
p = subprocess.Popen(a["cmd"], env=dict(os.environ, INEM_HEALTH_FILE=a["health"]))
for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
    signal.signal(s, lambda n, f: p.poll() is None and p.send_signal(n))
t0 = time.time()
while p.poll() is None and not os.path.exists(a["health"]) and time.time() - t0 < a["timeout"]:
    time.sleep(0.5)
if os.path.exists(a["health"]):
    os.unlink(a["health"])
    note(status="ok")
    rc = p.wait()
    sys.exit(rc if rc >= 0 else 1)
code = p.poll()
if code is None:
    p.terminate()
    try:
        p.wait(15)
    except subprocess.TimeoutExpired:
        p.kill()
        p.wait()
why = ("tidak selesai menyala dalam %d detik" % a["timeout"]) if code is None else ("berhenti dengan kode %s" % code)
if a.get("rollback"):
    err = rollback(a["rollback"])
    note(status="rolled_back" if not err else "rollback_failed", why=why, error=err)
    if not err:
        os.execv(a["cmd"][0], a["cmd"])  # the old version again, without a guard
else:
    note(status="failed", why=why)
sys.exit(1)
'''

_ns: dict = {}
exec(ROLLBACK_SRC, _ns)
rollback = _ns["rollback"]

SMOKE = ("import importlib, pkgutil, inem\n"
         "for m in pkgutil.walk_packages(inem.__path__, 'inem.'):\n"
         "    importlib.import_module(m.name)\n")


class SelfUpdater:
    def __init__(self, ws, cfg=None):
        from .config import expand
        sc = getattr(cfg, "self_update", None) if cfg is not None else None
        self.ws = ws  # CodeWorkspace
        self.root = (expand(getattr(sc, "root", "") or "") or ROOT).resolve()  # tests point this elsewhere
        self.state_dir = expand(getattr(sc, "state_dir", "") or "") or self.root / "data" / "self_update"
        self.health_timeout_s = float(getattr(sc, "health_timeout_s", 300))
        self.test_timeout_s = float(getattr(sc, "test_timeout_s", 600))
        self.python = sys.executable
        self.requested: str | None = None  # label of a restart Master approved: the engine does it after the reply
        self.run = subprocess.run  # tests swap these
        self.execv = os.execv
        ws.self_root = self.root
        ws.self_system = SELF_SYSTEM
        ws.checker = self.check
        self._tty = None
        try:  # the terminal as it is now (before prompt_toolkit's raw mode), to hand it back clean on restart
            import termios
            if sys.stdin.isatty():
                self._tty = termios.tcgetattr(sys.stdin.fileno())
        except Exception:
            pass

    # ---- jobs on Inem's own code ------------------------------------------------------------------
    def is_self(self, project: Path) -> bool:
        return Path(project).resolve() == self.root

    def unapplied(self) -> list:
        """Finished, not undone self-update jobs whose code isn't running yet (oldest first)."""
        return [c.job for c in self.ws.changes if c.kind == "job" and not c.undone and c.job
                and c.job.status == "done" and self.is_self(c.job.project)]

    def running_job(self) -> bool:
        return any(j.status == "running" for j in self.ws.jobs)

    def check(self) -> tuple[bool, str]:
        """Does the code on disk work? Every module imports, then the whole pytest suite."""
        steps = [("import", [self.python, "-c", SMOKE], 120),
                 ("test", [self.python, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider"], self.test_timeout_s)]
        for name, cmd, timeout in steps:
            try:
                r = self.run(cmd, cwd=str(self.root), capture_output=True, text=True, timeout=timeout,
                             stdin=subprocess.DEVNULL)
            except subprocess.TimeoutExpired:
                return False, f"{name}: waktunya habis ({int(timeout)} detik)"
            if r.returncode != 0:
                tail = "\n".join(((r.stdout or "") + (r.stderr or "")).strip().splitlines()[-15:])
                return False, f"{name} gagal:\n{tail}"
        out = (r.stdout or "").strip().splitlines()
        return True, (out[-1] if out else "test lulus")

    @staticmethod
    def sensitive(files: list[str]) -> list[str]:
        return [f for f in files if f in SENSITIVE]

    def _rollback_info(self, jobs: list) -> dict | None:
        if not jobs:
            return None
        j = jobs[0]  # the snapshot before the first unapplied job = the code that is running now
        return {"project": str(j.project), "snapshot": j.snapshot, "untracked_before": list(j.untracked_before),
                "backup_dir": str(j.backup_dir), "label": "; ".join(x.task[:120] for x in jobs), "at": time.time()}

    # ---- restart ----------------------------------------------------------------------------------
    def request_restart(self, label: str):
        self.requested = label or "restart"

    def exec_restart(self):
        """Replace this process with the guard (never returns unless execv is swapped in tests)."""
        jobs = self.unapplied()
        rb = self._rollback_info(jobs)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        if rb:
            (self.state_dir / "previous.json").write_text(json.dumps(rb, indent=1))
        args = {"cmd": [self.python, *self._argv()], "health": str(self.state_dir / f"healthy-{secrets.token_hex(6)}"),
                "result": str(self.state_dir / "result.json"), "timeout": self.health_timeout_s,
                "rollback": rb, "label": self.requested or "restart"}
        self.requested = None
        self._restore_tty()
        sys.stdout.flush()
        sys.stderr.flush()
        self.execv(self.python, [self.python, "-c", GUARD_SRC, json.dumps(args)])

    @staticmethod
    def _argv() -> list[str]:
        orig = list(getattr(sys, "orig_argv", []) or [])
        if len(orig) >= 3 and orig[1] == "-m":
            return orig[1:]
        return ["-m", "inem", *sys.argv[1:]]

    def _restore_tty(self):
        if self._tty is None:
            return
        try:
            import termios
            termios.tcsetattr(sys.stdin.fileno(), termios.TCSANOW, self._tty)
        except Exception:
            pass

    # ---- after a restart ----------------------------------------------------------------------------
    @staticmethod
    def mark_healthy():
        """Called once Inem is fully up: tells the guard the new version works."""
        p = os.environ.pop("INEM_HEALTH_FILE", "")
        if p:
            try:
                Path(p).write_text(str(os.getpid()))
            except OSError:
                pass

    def pop_result(self) -> dict | None:
        p = self.state_dir / "result.json"
        try:
            data = json.loads(p.read_text())
        except (OSError, ValueError):
            return None
        p.unlink(missing_ok=True)
        return data

    @staticmethod
    def result_message(res: dict) -> str:
        st = res.get("status")
        if st == "ok":
            return "Inem sudah memakai versi baru, Master."
        if st == "rolled_back":
            return (f"Maaf, Master, versi baru Inem {res.get('why', 'gagal')}, jadi Inem otomatis kembali ke versi "
                    "sebelumnya. Kode yang gagal tetap disimpan, tidak ada yang hilang.")
        if st == "rollback_failed":
            return (f"Maaf, Master, versi baru Inem {res.get('why', 'gagal')} dan Inem tidak bisa kembali ke versi lama "
                    f"otomatis: {res.get('error', '')}. Tolong cek project mbak-inem.")
        return f"Maaf, Master, Inem gagal restart: {res.get('why', '')}."

    def previous(self) -> dict | None:
        try:
            return json.loads((self.state_dir / "previous.json").read_text())
        except (OSError, ValueError):
            return None

    def rollback_previous(self) -> str:
        info = self.previous()
        if not info:
            return "ERROR: belum ada pembaruan diri yang sudah dipakai, jadi tidak ada versi sebelumnya untuk dikembalikan"
        err = rollback(info)
        if err:
            return f"ERROR: {err}"
        (self.state_dir / "previous.json").unlink(missing_ok=True)
        self.request_restart("kembali ke versi sebelumnya")
        return ("OK: kode Inem sudah dikembalikan ke versi sebelum pembaruan \"" + info.get("label", "")[:120] +
                "\". Inem restart sekarang supaya versi itu dipakai.")


def make_self_tools(su: SelfUpdater):
    from .tools.base import Tool, params, s

    def confirm_improve(a):
        return (f"Inem akan memperbarui diri sendiri lewat Claude Code: \"{a['task'][:160]}\". Kode Inem dikirim ke "
                "Anthropic dan memakai kuota Claude Master. Setelah selesai Inem tes dulu, lalu minta izin restart; "
                "versi lama tetap bisa dikembalikan. Lanjut?")

    def v_improve(a):
        su.ws.validate_delegate({"project": str(su.root), "task": a.get("task", "")})

    def improve(a):
        return su.ws.delegate({"project": str(su.root), "task": a["task"]})

    def v_restart(a):
        if su.running_job():
            raise ValueError("Claude Code masih bekerja; tunggu selesai dulu sebelum Inem restart")

    def confirm_restart(a):
        jobs = su.unapplied()
        if not jobs:
            return "Inem akan restart (otak Inem dimuat ulang, kira-kira setengah menit). Lanjut?"
        return (f"Inem akan restart untuk memakai versi baru ({len(jobs)} pembaruan). Test dijalankan dulu; kalau versi "
                "baru gagal menyala, Inem otomatis kembali ke versi lama. Lanjut?")

    def restart(a):
        ok, out = su.check()
        if not ok:
            return (f"ERROR: kode Inem yang sekarang tidak lolos pemeriksaan, jadi Inem tidak restart ({out.splitlines()[0]}). "
                    "Bilang 'batalkan perubahan terakhir' atau minta Inem memperbaikinya")
        jobs = su.unapplied()
        su.request_restart("; ".join(j.task[:80] for j in jobs) or "restart")
        return f"OK: pemeriksaan lulus ({out}). Inem restart sekarang, kira-kira setengah menit."

    def confirm_rollback(a):
        info = su.previous()
        if not info:
            return None  # run() reports there is nothing to roll back
        return (f"Inem akan kembali ke versi sebelum pembaruan \"{info.get('label', '')[:120]}\" lalu restart. "
                "Versi sekarang tetap disimpan. Lanjut?")

    return [
        Tool("improve_self",
             "Perbarui diri Inem SENDIRI sesuai arahan Master: tambah kemampuan, ubah perilaku, atau perbaiki bug Inem. "
             "Kode Mbak Inem dikerjakan Claude Code di latar belakang; setelah selesai Inem tes lalu minta izin restart.",
             params(["task"], task=s("arahan Master selengkap dan sepersis mungkin")),
             improve, confirm=confirm_improve, validate=v_improve),
        Tool("restart_self", "Restart Inem supaya kode barunya dipakai (setelah memperbarui diri), atau jika Master "
             "minta Inem restart.", params(), restart, confirm=confirm_restart, validate=v_restart),
        Tool("rollback_self", "Kembalikan Inem ke versi sebelum pembaruan diri terakhir yang SUDAH dipakai (setelah "
             "restart), lalu restart. Untuk pembaruan yang belum dipakai, pakai undo_code_change.",
             params(), lambda a: su.rollback_previous(), confirm=confirm_rollback, validate=v_restart),
    ]
