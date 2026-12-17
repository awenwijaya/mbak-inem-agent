"""Master's tasks in Obsidian: new tasks are written as checkboxes, "ada tugas apa?" is answered from the vault.

The vault is plain Markdown files on disk, so no plugin or API is needed and Obsidian shows changes live.
Format (compatible with Obsidian checkboxes and the Tasks plugin):  - [ ] Kirim laporan 📅 2026-12-17 ⏰ 15:00
Every *.md in the vault is scanned for open "- [ ]" items, so tasks Master writes by hand count too.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

from .base import Tool, params, read_text_keep, s, write_text_keep
from .policy import PathPolicy, ToolDenied

TASK_RE = re.compile(r"^(?P<indent>\s*[-*+]\s+\[)(?P<mark>[ xX/-])(?P<rest>\]\s+(?P<body>.*))$")
DUE_RE = re.compile(r"[📅🗓]️?\s*(\d{4}-\d{2}-\d{2})")
TIME_RE = re.compile(r"⏰️?\s*(\d{1,2}[:.]\d{2})")
META_RE = re.compile(r"\s*[📅🗓⏰➕✅⏳🛫🔁⏫🔼🔽🔺⏬]")  # Tasks-plugin metadata starts here (end of line)
_DAYS = ["Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"]
MAX_FILES = 3000


@dataclass
class Task:
    text: str
    file: Path
    line: int  # 0-based
    due: dt.date | None = None
    time: str | None = None


def find_vault(cfg_value: str | None) -> Path | None:
    """config path, or 'auto': the open (or only) vault in Obsidian's own settings."""
    if cfg_value and cfg_value != "auto":
        p = Path(os.path.expanduser(cfg_value))
        return p if p.is_dir() else None
    conf = Path.home() / "Library/Application Support/obsidian/obsidian.json"
    try:
        vaults = list(json.loads(conf.read_text())["vaults"].values())
    except (OSError, ValueError, KeyError, AttributeError):
        return None
    vaults.sort(key=lambda v: (not v.get("open"), -v.get("ts", 0)))
    for v in vaults:
        p = Path(v.get("path", ""))
        if p.is_dir():
            return p
    return None


def clean(body: str) -> str:
    return re.sub(r"\s{2,}", " ", META_RE.split(body, 1)[0]).strip()


def _day(d: dt.date, today: dt.date) -> str:
    n = (d - today).days
    return {0: "hari ini", 1: "besok", 2: "lusa", -1: "kemarin"}.get(n) or f"{_DAYS[d.weekday()]} {d:%d-%m-%Y}"


class Vault:
    def __init__(self, root: Path, policy: PathPolicy, tasks_file: str = "Tugas.md", clock=dt.datetime.now):
        self.root = root
        self.policy = policy
        self.tasks_path = root / tasks_file
        self.clock = clock

    def today(self) -> dt.date:
        return self.clock().date()

    def _md_files(self) -> list[Path]:
        out = []
        for dirpath, dirs, files in os.walk(self.root):
            dirs[:] = sorted(d for d in dirs if not d.startswith("."))  # .obsidian, .trash, .git
            for f in sorted(files):
                if f.endswith(".md"):
                    p = Path(dirpath) / f
                    if not self.policy.is_cloud(p) and not self.policy.is_secret(p):
                        out.append(p)
                if len(out) >= MAX_FILES:
                    return out
        return out

    def open_tasks(self) -> list[Task]:
        tasks = []
        for f in self._md_files():
            try:
                lines = read_text_keep(f)[0].split("\n")  # the same split complete() uses: line numbers must agree
            except (OSError, UnicodeDecodeError):
                continue
            for i, line in enumerate(lines):
                m = TASK_RE.match(line)
                if not m or m.group("mark") != " ":
                    continue
                body = m.group("body")
                due = DUE_RE.search(body)
                tm = TIME_RE.search(body)
                text = clean(body)
                if not text:
                    continue
                try:
                    d = dt.date.fromisoformat(due.group(1)) if due else None
                except ValueError:
                    d = None
                tasks.append(Task(text, f, i, d, tm.group(1).replace(".", ":") if tm else None))
        far = dt.date.max
        return sorted(tasks, key=lambda t: (t.due or far, t.time or "99:99", str(t.file), t.line))

    def add(self, text: str, due: dt.date | None = None, time: str | None = None) -> str:
        path = self.policy.check_write(self.tasks_path)
        text = " ".join(text.split())  # one line: a newline would break the checkbox
        line = f"- [ ] {text}" + (f" 📅 {due.isoformat()}" if due else "") + (f" ⏰ {time}" if time else "") + \
            f" ➕ {self.today().isoformat()}"
        old, crlf = read_text_keep(path) if path.exists() else ("# Tugas\n\n", False)
        if any(clean(t.split("]", 1)[-1]).lower() == text.lower() for t in old.split("\n") if t.lstrip().startswith("- [ ]")):
            return "SUDAH_ADA"
        write_text_keep(path, old + ("" if old.endswith("\n") or not old else "\n") + line + "\n", crlf)
        return line

    def complete(self, task: Task):
        path = self.policy.check_write(task.file)
        text, crlf = read_text_keep(path)
        lines = text.split("\n")
        m = TASK_RE.match(lines[task.line]) if task.line < len(lines) else None
        if not m or m.group("mark") != " " or clean(m.group("body")) != task.text:
            raise ValueError("catatan itu baru saja berubah, coba lagi")  # never tick a different task
        lines[task.line] = f"{m.group('indent')}x{m.group('rest')} ✅ {self.today().isoformat()}"
        write_text_keep(path, "\n".join(lines), crlf)

    def where(self, t: Task) -> str:
        return "" if t.file == self.tasks_path else f" (catatan {t.file.relative_to(self.root).with_suffix('')})"

    def summary(self, limit: int = 30) -> str:
        tasks = self.open_tasks()
        if not tasks:
            return f"OK: tidak ada tugas yang belum selesai di Obsidian (vault {self.root.name})."
        today = self.today()
        groups = {"TERLAMBAT": [], "HARI INI": [], "NANTI": [], "TANPA TANGGAL": []}
        for t in tasks:
            key = "TANPA TANGGAL" if not t.due else "TERLAMBAT" if t.due < today else \
                "HARI INI" if t.due == today else "NANTI"
            when = (f" [{_day(t.due, today)}" + (f" jam {t.time.replace(':', '.')}" if t.time else "") + "]") if t.due else ""
            groups[key].append(f"- {t.text}{when}{self.where(t)}")
        out = [f"OK: {len(tasks)} tugas belum selesai di Obsidian (vault {self.root.name}):"]
        n = 0
        for k, items in groups.items():
            if items and n < limit:
                out.append(f"{k}:")
                out += items[:limit - n]
                n += len(items[:limit - n])
        if len(tasks) > n:
            out.append(f"... dan {len(tasks) - n} lagi")
        return "\n".join(out)

    def match(self, q: str) -> list[Task]:
        words = [w for w in re.findall(r"\w+", q.lower()) if len(w) > 2]
        tasks = self.open_tasks()
        exact = [t for t in tasks if t.text.lower() == q.lower().strip()]
        return exact or [t for t in tasks if words and all(w in t.text.lower() for w in words)] or \
            [t for t in tasks if words and sum(w in t.text.lower() for w in words) * 2 >= len(words)]


def make_obsidian_tools(vault: Vault, reminders=None) -> list[Tool]:
    from .reminders import describe_when, resolve_due

    def add_task(a):
        text = (a.get("text") or "").strip().rstrip(".")
        if not text:
            return "ERROR: isi tugasnya kosong"
        now = vault.clock().replace(second=0, microsecond=0)
        due_date, time, rem, when = None, None, "", None
        if a.get("date"):
            due_date = dt.date.fromisoformat(str(a["date"]).strip())
        if a.get("time"):
            when = resolve_due({"time": a["time"], "date": a.get("date")}, now)
            due_date, time = when.date(), f"{when:%H:%M}"
        line = vault.add(text, due_date, time)  # first: no reminder for a task that couldn't be written
        if when and reminders is not None:
            r = reminders.add(f"tugas {text}", when)
            rem = f" Pengingat suara #{r.id} juga dipasang {describe_when(when, now)}."
        if line == "SUDAH_ADA":
            return f"OK: tugas '{text}' sudah ada di Obsidian, tidak ditulis dua kali.{rem}"
        when = f" (tenggat {_day(due_date, vault.today())}" + (f" jam {time.replace(':', '.')}" if time else "") + ")" \
            if due_date else ""
        return f"OK: tugas '{text}'{when} ditulis di Obsidian, catatan {vault.tasks_path.stem}.{rem}"

    def v_add(a):
        if not (a.get("text") or "").strip():
            raise ValueError("isi tugas (text) kosong")
        if a.get("date"):
            dt.date.fromisoformat(str(a["date"]).strip())
        if a.get("time"):
            now = vault.clock()
            resolve_due({"time": a["time"], "date": a.get("date")}, now)
        vault.policy.check_write(vault.tasks_path)

    def list_tasks(a):
        return vault.summary()

    def complete_task(a):
        q = (a.get("query") or "").strip()
        hits = vault.match(q) if q else []
        if not hits:
            return f"ERROR: tidak ada tugas belum selesai yang cocok dengan '{q}' di Obsidian"
        if len(hits) > 1:
            return "ERROR: ada beberapa tugas yang cocok, sebut yang mana: " + "; ".join(t.text for t in hits[:6])
        vault.complete(hits[0])
        return f"OK: tugas '{hits[0].text}' dicentang selesai di Obsidian{vault.where(hits[0])}."

    return [
        Tool("add_task",
             "Tulis TUGAS baru Master ke Obsidian (daftar tugas). Pakai untuk 'ada tugas baru ...', 'catat tugas ...', "
             "'ingatkan aku ada tugas ...', 'tambah to-do ...'. Jika Master menyebut jam, isi 'time': Inem juga akan "
             "mengingatkan dengan suara pada jam itu.",
             params(["text"], text=s("isi tugas, singkat dan jelas, mis. 'kirim laporan ke Pak Budi'"),
                    date=s("tenggat YYYY-MM-DD jika Master menyebut hari/tanggal (mis. besok, Jumat)"),
                    time=s("jam HH:MM 24 jam jika Master menyebut jam")),
             add_task, validate=v_add),
        Tool("list_tasks", "Cek daftar tugas Master yang belum selesai di Obsidian (seluruh vault).", params(),
             list_tasks, action=False),
        Tool("complete_task", "Centang tugas di Obsidian sebagai selesai ('tugas X sudah beres').",
             params(["query"], query=s("isi tugas yang sudah selesai")), complete_task),
    ]
