"""Code work, two ways:

* small changes locally: read_code (numbered lines) + edit_file (replace one exact snippet, diff shown, always
  confirmed, backed up first so "batalkan perubahan terakhir" restores it). Nothing leaves the Mac.
* bigger jobs handed to Claude Code (`claude -p`) in a project folder, in the background. Always confirmed (the
  project's code goes to Anthropic and uses Master's Claude quota). A git snapshot is taken first so the whole job
  can be undone; Claude Code may not commit/push or read secret files. Inem announces the result when it's done.
"""
from __future__ import annotations

import datetime as dt
import difflib
import json
import os
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from .base import Tool, params, read_text_keep, s, write_text_keep
from .policy import PathPolicy, ToolDenied

MAX_READ_LINES = 200
MAX_BACKUP_BYTES = 20 * 1024 * 1024
SUMMARY_RE = re.compile(r"^\W*RINGKASAN\W*:?\s*(.+)$", re.I | re.M)

CLAUDE_SYSTEM = (
    "Kamu dipanggil oleh Mbak Inem, asisten suara pemilik Mac ini, untuk mengerjakan permintaan pemiliknya (Master) "
    "di folder project ini. Kerjakan perubahannya langsung. JANGAN git commit, git push, atau git add. Jangan membaca "
    "atau mengirim file rahasia (.env, kunci, kata sandi). Jika permintaannya tidak jelas atau berisiko, jangan "
    "menebak: jelaskan saja apa yang perlu ditanyakan. Akhiri jawabanmu dengan satu baris 'RINGKASAN: ...' berisi "
    "maksimal 2 kalimat bahasa Indonesia tanpa markdown, untuk dibacakan dengan suara.")


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def _git(cwd: Path, *args: str, check=True, timeout=30) -> str:
    r = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, timeout=timeout)
    if check and r.returncode != 0:
        raise RuntimeError(r.stderr.strip() or f"git {args[0]} gagal")
    return r.stdout


def _short(p: Path) -> str:
    home = str(Path.home())
    return "~" + str(p)[len(home):] if str(p).startswith(home) else str(p)


@dataclass
class Change:
    """One undoable change: a local edit (file backup) or a Claude Code job (git snapshot)."""
    kind: str  # edit | job
    label: str
    file: Path | None = None
    before: str | None = None  # file content before the edit (None = file didn't exist)
    after: str | None = None   # ... and right after it: undo refuses if the file changed since
    crlf: bool = False
    job: "Job | None" = None
    undone: bool = False


@dataclass
class Job:
    id: int
    project: Path
    task: str
    started: float
    snapshot: str = ""
    untracked_before: list = field(default_factory=list)
    backup_dir: Path | None = None
    status: str = "running"  # running | done | failed
    summary: str = ""
    result: str = ""
    files_changed: list = field(default_factory=list)
    session_id: str = ""
    announced: bool = False
    ref: str = ""
    state_after: tuple | None = None  # project state when the job ended: undo refuses if it changed since
    self_update: bool = False  # the project is Inem herself
    check_ok: bool | None = None  # self-update: new code passed the import + test check (None = not checked)
    check_out: str = ""


class CodeWorkspace:
    def __init__(self, ccfg, policy: PathPolicy, data_dir: Path, secret_patterns: list[str]):
        self.policy = policy
        self.roots = [Path(os.path.expanduser(r)).resolve() for r in getattr(ccfg, "project_roots", ["~/Documents/Projects"])]
        self.data_dir = data_dir
        self.binary = os.path.expanduser(getattr(ccfg, "claude_binary", "") or shutil.which("claude") or "claude")
        self.model = getattr(ccfg, "claude_model", "") or ""
        self.allowed = list(getattr(ccfg, "claude_allowed_tools", ["Read", "Edit", "Write", "Glob", "Grep"]))
        self.secret_patterns = secret_patterns
        self.timeout_s = float(getattr(ccfg, "claude_timeout_minutes", 20)) * 60
        self.claude_enabled = bool(getattr(ccfg, "claude_enabled", True))
        self.changes: list[Change] = []
        self.jobs: list[Job] = []
        self._lock = threading.Lock()
        self.run = subprocess.run  # tests swap this
        self.self_root: Path | None = None  # Inem's own project (set by SelfUpdater)
        self.self_system = ""  # extra rules for Claude Code when it works on Inem herself
        self.checker = None  # () -> (ok, output): checks Inem's own code after a self-update job

    # ---- projects ------------------------------------------------------------------
    def projects(self) -> list[Path]:
        out = []
        for r in self.roots:
            try:
                out += sorted(p for p in r.iterdir() if p.is_dir() and not p.name.startswith("."))
            except OSError:
                pass
        return out

    def in_roots(self, p: Path) -> bool:
        p = p.resolve()
        return any(p == r or r in p.parents for r in self.roots)

    def find_project(self, name: str) -> Path:
        name = (name or "").strip()
        if not name:
            raise ValueError("sebut nama project-nya")
        if "/" in name or name.startswith("~"):
            p = Path(os.path.expanduser(name)).resolve()
            if not p.is_dir():
                raise ValueError(f"folder {name} tidak ada")
            if p == self.self_root:
                return p
            if not self.in_roots(p) or p in self.roots:
                raise ToolDenied(f"{_short(p)} bukan folder project yang diizinkan ({', '.join(map(_short, self.roots))})")
            return p
        projects = self.projects()
        by = {_norm(p.name): p for p in projects}
        want = _norm(re.sub(r"^(?:project|projek|proyek)\s+", "", name, flags=re.I))
        if want in by:
            return by[want]
        hits = [p for k, p in by.items() if want and (want in k or k in want)]
        if len(hits) == 1:
            return hits[0]
        close = difflib.get_close_matches(want, list(by), n=3, cutoff=0.7)
        if len(close) == 1:
            return by[close[0]]
        names = ", ".join(p.name for p in (hits or [by[c] for c in close]) or projects[:15])
        raise ValueError(f"project '{name}' tidak ketemu pasti. Pilihan: {names}")

    # ---- local edits ---------------------------------------------------------------------
    def read(self, a) -> str:
        f = self.policy.check_read(a["path"])
        if not f.is_file():
            return f"ERROR: {_short(f)} tidak ada"
        raw = f.read_bytes()
        if b"\x00" in raw[:4096]:
            return f"ERROR: {_short(f)} file biner"
        lines = raw.decode("utf-8", errors="replace").replace("\r\n", "\n").split("\n")
        if lines and lines[-1] == "":
            lines.pop()
        start = max(1, int(a.get("start_line") or 1))
        if start > len(lines):
            return f"ERROR: {_short(f)} hanya {len(lines)} baris"
        end = min(len(lines), int(a.get("end_line") or start + MAX_READ_LINES - 1), start + MAX_READ_LINES - 1)
        body = "\n".join(f"{i:>5}| {lines[i - 1]}" for i in range(start, end + 1))
        more = f"\n[... total {len(lines)} baris; baca lanjutan dengan start_line={end + 1}]" if end < len(lines) else ""
        return f"Isi {_short(f)} baris {start}-{end} dari {len(lines)} (nomor baris BUKAN bagian dari isi):\n{body}{more}"

    @staticmethod
    def _strip_numbers(text: str) -> str:
        return "\n".join(re.sub(r"^\s*\d+\| ?", "", l) for l in text.split("\n"))

    def _locate(self, a) -> tuple[Path, str, str, str]:
        f = self.policy.check_write(a["path"])
        if not f.is_file():
            raise ValueError(f"{_short(f)} tidak ada")
        content, _ = read_text_keep(f)
        old, new = a.get("old_text") or "", a.get("new_text") or ""
        if not old:
            raise ValueError("old_text kosong")
        n = content.count(old)
        if n == 0 and re.match(r"^\s*\d+\| ", old):  # copied with line numbers from read_code
            old, new = self._strip_numbers(old), self._strip_numbers(new)
            n = content.count(old)
        if n == 0:
            raise ValueError("old_text tidak ditemukan persis di file; baca ulang dengan read_code lalu salin persis")
        if n > 1:
            raise ValueError(f"old_text muncul {n} kali; tambahkan baris di sekitarnya supaya unik")
        return f, content, old, new

    def preview(self, a) -> str | None:
        try:
            f, content, old, new = self._locate(a)
        except Exception:
            return None
        after = content.replace(old, new, 1)
        diff = difflib.unified_diff(content.splitlines(), after.splitlines(), f.name, f.name + " (baru)", n=1,
                                    lineterm="")
        return "\n".join(list(diff)[:60])

    def confirm_edit(self, a) -> str:
        f, content, old, new = self._locate(a)
        removed, added = len(old.splitlines()) or 1, len(new.splitlines())
        return f"Inem akan mengubah {f.name}: {removed} baris diganti {added} baris. Perbedaannya ada di layar. Lanjut?"

    def edit(self, a) -> str:
        f, content, old, new = self._locate(a)
        _, crlf = read_text_keep(f)
        after = content.replace(old, new, 1)
        with self._lock:
            self.changes.append(Change("edit", f"edit {f.name}", file=f, before=content, after=after, crlf=crlf))
        write_text_keep(f, after, crlf)  # a CRLF file stays CRLF
        line = content[:content.index(old)].count("\n") + 1
        return f"OK: {_short(f)} diubah mulai baris {line} (cadangan disimpan; bisa dibatalkan)"

    # ---- undo ------------------------------------------------------------------------------
    def last_change(self) -> Change | None:
        return next((c for c in reversed(self.changes) if not c.undone and
                     (c.kind == "edit" or (c.job and c.job.status != "running"))), None)

    def undo(self) -> str:
        c = self.last_change()
        if not c:
            return "ERROR: tidak ada perubahan kode dari Inem yang bisa dibatalkan"
        if c.kind == "edit":
            now = read_text_keep(c.file)[0] if c.file.is_file() else None
            if now != c.after:
                return (f"ERROR: {_short(c.file)} sudah berubah lagi sejak Inem mengubahnya, jadi tidak Inem kembalikan "
                        "supaya perubahan Master yang lebih baru tidak hilang")
            if c.before is None:
                c.file.unlink(missing_ok=True)
            else:
                write_text_keep(c.file, c.before, c.crlf)
            c.undone = True
            return f"OK: perubahan pada {_short(c.file)} dibatalkan, isinya kembali seperti sebelumnya"
        j = c.job
        if j.state_after is None or self._state(j.project) != j.state_after:
            return (f"ERROR: project {j.project.name} sudah berubah lagi sejak tugas Claude Code #{j.id} selesai, jadi "
                    f"tidak Inem kembalikan otomatis supaya pekerjaan Master yang lebih baru tidak hilang. Keadaan "
                    f"sebelum tugas tersimpan di git ref {j.ref}")
        _git(j.project, "restore", f"--source={j.snapshot}", "--worktree", "--", ".")
        after = set(_git(j.project, "ls-files", "--others", "--exclude-standard", "-z").split("\0")) - {""}
        removed_dir = j.backup_dir / "removed-new-files"
        moved = 0
        for rel in sorted(after - set(j.untracked_before)):  # new files from the job: moved aside, not deleted
            dst = removed_dir / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(j.project / rel), dst)
            moved += 1
        untracked = j.backup_dir / "untracked"
        if untracked.is_dir():
            for src in untracked.rglob("*"):
                if src.is_file():
                    dst = j.project / src.relative_to(untracked)
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, dst)
        c.undone = True
        extra = f"; {moved} file baru dipindah ke {_short(removed_dir)}" if moved else ""
        return f"OK: semua perubahan Claude Code (tugas #{j.id}) di {j.project.name} dibatalkan{extra}"

    # ---- Claude Code jobs -----------------------------------------------------------------
    def confirm_delegate(self, a) -> str:
        p = self.find_project(a.get("project", ""))
        return (f"Inem akan menyerahkan tugas ini ke Claude Code di project {p.name}: \"{a['task'][:160]}\". Kode project "
                f"akan dikirim ke Anthropic dan memakai kuota Claude Master. Lanjut?")

    def validate_delegate(self, a):
        if not self.claude_enabled:
            raise ToolDenied("penyerahan ke Claude Code dimatikan di config (code.claude_enabled)")
        if not (a.get("task") or "").strip():
            raise ValueError("isi tugasnya kosong")
        p = self.find_project(a.get("project", ""))
        if self.policy.is_cloud(p):
            raise ToolDenied(f"{p.name} tersimpan di cloud")
        if _git(p, "rev-parse", "--is-inside-work-tree", check=False).strip() != "true":
            raise ValueError(f"{p.name} belum memakai git, jadi perubahannya tidak bisa dibatalkan. Jalankan 'git init' "
                             "dan commit dulu, atau minta perubahan kecil yang Inem kerjakan sendiri")
        if not _git(p, "rev-parse", "--verify", "-q", "HEAD", check=False).strip():
            raise ValueError(f"{p.name} belum punya commit; buat satu commit dulu supaya bisa dibatalkan")
        if any(j.status == "running" for j in self.jobs):
            raise ValueError("Claude Code masih mengerjakan tugas lain; tunggu selesai dulu")

    def is_self(self, p: Path) -> bool:
        return self.self_root is not None and Path(p).resolve() == self.self_root

    def command(self, task: str, self_update: bool = False) -> list[str]:
        system = CLAUDE_SYSTEM + (" " + self.self_system if self_update and self.self_system else "")
        cmd = [self.binary, "-p", task, "--output-format", "json", "--permission-mode", "acceptEdits",
               "--append-system-prompt", system, "--allowedTools", *self.allowed,
               "--disallowedTools", "Bash(git commit:*)", "Bash(git push:*)", "Bash(git add:*)", "Bash(rm:*)",
               "WebFetch", "WebSearch",
               *[f"{tool}(**/{pat})" for pat in self.secret_patterns for tool in ("Read", "Edit", "Write")]]
        if self.model:
            cmd += ["--model", self.model]
        return cmd

    def delegate(self, a) -> str:
        p = self.find_project(a["project"])
        task = a["task"].strip()
        j = Job(len(self.jobs) + 1, p, task, time.time(), self_update=self.is_self(p))
        j.backup_dir = self.data_dir / f"job-{dt.datetime.now():%Y%m%d-%H%M%S}-{j.id}"
        j.backup_dir.mkdir(parents=True, exist_ok=True)
        j.snapshot = _git(p, "stash", "create").strip() or _git(p, "rev-parse", "HEAD").strip()
        j.ref = f"refs/inem/job-{j.id}-{int(j.started)}"
        _git(p, "update-ref", j.ref, j.snapshot)  # keep it from git gc
        j.untracked_before = [x for x in _git(p, "ls-files", "--others", "--exclude-standard", "-z").split("\0") if x]
        total = sum((p / x).stat().st_size for x in j.untracked_before if (p / x).is_file())
        if total <= MAX_BACKUP_BYTES:
            for rel in j.untracked_before:
                if (p / rel).is_file():
                    dst = j.backup_dir / "untracked" / rel
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(p / rel, dst)
        with self._lock:
            self.jobs.append(j)
            self.changes.append(Change("job", f"tugas Claude Code #{j.id}", job=j))
        threading.Thread(target=self._run_job, args=(j,), daemon=True, name=f"claude-job-{j.id}").start()
        return (f"OK: tugas #{j.id} diserahkan ke Claude Code di project {p.name} dan sedang dikerjakan di latar "
                f"belakang. Inem akan mengabari Master dengan suara kalau sudah selesai.")

    def _run_job(self, j: Job):
        env = {**os.environ, "PATH": "/opt/homebrew/bin:/usr/local/bin:" + os.environ.get("PATH", "/usr/bin:/bin")}
        try:
            r = self.run(self.command(j.task, j.self_update), cwd=str(j.project), capture_output=True, text=True,
                         timeout=self.timeout_s, env=env, stdin=subprocess.DEVNULL)
            (j.backup_dir / "claude-output.json").write_text(r.stdout + ("\n" + r.stderr if r.stderr else ""))
            try:
                data = json.loads(r.stdout.strip().splitlines()[-1]) if r.stdout.strip() else {}
            except (ValueError, IndexError):
                data = {}
            j.result = (data.get("result") or r.stdout or r.stderr or "").strip()
            j.session_id = data.get("session_id", "")
            failed = r.returncode != 0 or data.get("is_error")
            m = SUMMARY_RE.findall(j.result)
            j.summary = m[-1].strip() if m else re.sub(r"[#*`_>-]+", "", j.result).strip()[:240]
            status = "failed" if failed else "done"
            if failed:
                j.summary = f"gagal: {(j.result or r.stderr or 'tanpa keterangan')[:200]}"
        except subprocess.TimeoutExpired:
            status, j.summary = "failed", f"waktunya habis ({int(self.timeout_s / 60)} menit), dihentikan"
        except Exception as e:
            status, j.summary = "failed", f"gagal dijalankan: {type(e).__name__}: {e}"
        try:
            diff = _git(j.project, "diff", "--name-only", j.snapshot, "--", ".", check=False).splitlines()
            after = set(_git(j.project, "ls-files", "--others", "--exclude-standard", "-z", check=False).split("\0")) - {""}
            bk = j.backup_dir / "untracked"
            touched = {rel for rel in j.untracked_before if (bk / rel).is_file() and (
                not (j.project / rel).is_file() or (bk / rel).read_bytes() != (j.project / rel).read_bytes())}
            j.files_changed = sorted(set(diff) | (after - set(j.untracked_before)) | touched)
        except Exception:
            j.files_changed = []
        if j.self_update and status == "done" and j.files_changed and self.checker:
            try:
                j.check_ok, j.check_out = self.checker()
            except Exception as e:
                j.check_ok, j.check_out = False, f"pemeriksaan gagal dijalankan: {type(e).__name__}: {e}"
        try:
            j.state_after = self._state(j.project)
        except Exception:
            j.state_after = None
        j.status = status  # last: the announcement must see the finished file list

    @staticmethod
    def _state(project: Path) -> tuple:
        """HEAD + tracked files (as a tree id) + untracked files and their contents: equal = nothing changed."""
        import hashlib
        head = _git(project, "rev-parse", "HEAD").strip()
        snap = _git(project, "stash", "create").strip() or head
        tree = _git(project, "rev-parse", f"{snap}^{{tree}}").strip()
        h = hashlib.sha256()
        for rel in sorted(x for x in _git(project, "ls-files", "--others", "--exclude-standard", "-z").split("\0") if x):
            h.update(rel.encode() + b"\0")
            try:
                h.update((project / rel).read_bytes())
            except OSError:
                pass
        return head, tree, h.hexdigest()

    def finished(self) -> list[Job]:
        """Jobs that ended and haven't been announced yet (marks them announced)."""
        out = []
        with self._lock:
            for j in self.jobs:
                if j.status != "running" and not j.announced:
                    j.announced = True
                    out.append(j)
        return out

    def announcement(self, j: Job) -> tuple[str, str]:
        """(spoken text, details shown on screen)"""
        n = len(j.files_changed)
        if j.self_update and j.status == "done" and n:
            return self._self_announcement(j)
        if j.status == "done":
            said = (f"Master, Claude Code sudah selesai mengerjakan tugas di project {j.project.name}, "
                    f"{n} file berubah. {j.summary}").strip()
        else:
            said = f"Maaf, Master, tugas Claude Code di project {j.project.name} {j.summary}"
        files = "\n".join(f"  {f}" for f in j.files_changed[:30]) or "  (tidak ada)"
        resume = f"\nLanjutkan sendiri di terminal: cd {_short(j.project)} && claude --resume {j.session_id}" \
            if j.session_id else ""
        details = (f"Claude Code tugas #{j.id} ({j.status}) di {_short(j.project)}\nFile berubah:\n{files}\n"
                   f"Batalkan semua: bilang 'batalkan perubahan terakhir'.{resume}")
        return said, details

    def _self_announcement(self, j: Job) -> tuple[str, str]:
        from ..selfupdate import SelfUpdater
        n = len(j.files_changed)
        risky = SelfUpdater.sensitive(j.files_changed)
        warn = f" Perhatian: file aturan keamanan ikut berubah: {', '.join(Path(f).name for f in risky)}." if risky else ""
        if j.check_ok:
            said = (f"Master, pembaruan diri Inem sudah selesai, {n} file berubah, dan semua test lulus. {j.summary}{warn} "
                    "Mau Inem restart sekarang supaya versi baru dipakai? Jawab 'ya, lanjut'.")
        else:
            said = (f"Master, Claude Code sudah mengubah kode Inem, tapi pemeriksaannya gagal, jadi versi baru belum Inem "
                    f"pakai.{warn} Bilang 'batalkan perubahan terakhir' untuk membatalkan, atau minta Inem "
                    "memperbaikinya lagi.")
        files = "\n".join(f"  {f}" + ("  ⚠ keamanan" if f in risky else "") for f in j.files_changed[:30])
        resume = f"\nLanjutkan sendiri di terminal: cd {_short(j.project)} && claude --resume {j.session_id}" \
            if j.session_id else ""
        details = (f"Pembaruan diri (Claude Code tugas #{j.id}) di {_short(j.project)}\nFile berubah:\n{files}\n"
                   f"Pemeriksaan: {'lulus' if j.check_ok else 'GAGAL'}: {j.check_out}\n"
                   f"Lihat perubahannya: cd {_short(j.project)} && git diff {j.ref}\n"
                   f"Batalkan semua: bilang 'batalkan perubahan terakhir'.{resume}")
        return said.replace("  ", " ").strip(), details

    def status(self, a) -> str:
        if not self.jobs:
            return "OK: belum ada tugas Claude Code."
        out = []
        for j in self.jobs[-5:]:
            mins = int((time.time() - j.started) / 60)
            st = {"running": f"masih dikerjakan ({mins} menit)", "done": "selesai", "failed": "gagal"}[j.status]
            out.append(f"#{j.id} {j.project.name}: {st}. Tugas: {j.task[:100]}"
                       + (f" Hasil: {j.summary}" if j.status != "running" else ""))
        return "OK:\n" + "\n".join(out)


def make_code_tools(ws: CodeWorkspace) -> list[Tool]:
    def projects(a):
        ps = ws.projects()
        return "OK: project di " + ", ".join(map(_short, ws.roots)) + ":\n" + "\n".join(p.name for p in ps) \
            if ps else "OK: belum ada project."

    def v_edit(a):
        ws._locate(a)

    def confirm_undo(a):
        c = ws.last_change()
        if not c:
            return None  # run() reports there is nothing to undo
        what = f"perubahan pada {c.file.name}" if c.kind == "edit" else \
            f"SEMUA perubahan Claude Code tugas #{c.job.id} di project {c.job.project.name}"
        return f"Inem akan membatalkan {what}. Lanjut?"

    tools = [
        Tool("list_projects", "Lihat daftar folder project kode Master.", params(), projects, action=False),
        Tool("read_code", "Baca file kode dengan nomor baris (maks 200 baris sekali baca). Wajib sebelum edit_file.",
             params(["path"], path=s("path file"), start_line={"type": "integer"}, end_line={"type": "integer"}),
             ws.read, action=False),
        Tool("edit_file",
             "Perubahan KECIL di file kode/teks: ganti satu potongan teks yang persis (old_text, harus unik, salin dari "
             "read_code TANPA nomor baris) dengan new_text. Untuk fitur baru, perbaikan bug lintas file, atau "
             "perubahan besar pakai delegate_to_claude.",
             params(["path", "old_text", "new_text"], path=s("path file"), old_text=s("teks lama, persis"),
                    new_text=s("teks pengganti")),
             ws.edit, confirm=ws.confirm_edit, validate=v_edit, preview=ws.preview),
        Tool("undo_code_change", "Batalkan perubahan kode terakhir yang dibuat Inem atau Claude Code.", params(),
             lambda a: ws.undo(), confirm=confirm_undo),
    ]
    if ws.claude_enabled:
        tools += [
            Tool("delegate_to_claude",
                 "Serahkan pekerjaan kode yang BESAR atau rumit (fitur baru, bug lintas file, refactor) ke Claude Code "
                 "di sebuah project; berjalan di latar belakang, hasilnya Inem kabarkan nanti. Juga pakai jika Master "
                 "bilang 'pakai Claude Code'.",
                 params(["project", "task"], project=s("nama folder project, mis. 'mbak-inem'"),
                        task=s("permintaan Master selengkap dan sepersis mungkin")),
                 ws.delegate, confirm=ws.confirm_delegate, validate=ws.validate_delegate),
            Tool("code_job_status", "Cek apakah tugas Claude Code sudah selesai dan hasilnya.", params(), ws.status,
                 action=False),
        ]
    return tools
