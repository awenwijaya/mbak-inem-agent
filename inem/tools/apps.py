"""Apps, Apple Notes / Reminders (local "On My Mac" account only), and shell commands."""
from __future__ import annotations

import datetime as dt
import difflib
import html
import subprocess
from pathlib import Path

from .base import Tool, params, s
from .policy import PathPolicy, ToolDenied

APP_DIRS = ["/Applications", "/System/Applications", "/System/Applications/Utilities", str(Path.home() / "Applications"),
            "/Applications/Utilities"]


def osascript(script: str, *args: str, timeout: int = 20) -> str:
    """Run AppleScript with arguments passed via argv (never string-interpolated)."""
    r = subprocess.run(["osascript", "-", *args], input=script, capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        err = r.stderr.strip()
        if "-1743" in err or "Not authorized" in err:
            raise PermissionError("macOS belum mengizinkan terminal ini mengontrol aplikasi itu. Buka System Settings > "
                                  "Privacy & Security > Automation dan izinkan")
        raise RuntimeError(err or "AppleScript gagal")
    return r.stdout.strip()


def find_app(name: str, policy: PathPolicy | None = None) -> Path | None:
    want = name.lower().removesuffix(".app").strip()
    apps: list[Path] = []
    for d in APP_DIRS:
        try:
            apps += [p for p in Path(d).iterdir() if p.suffix == ".app"]
        except OSError:
            pass
    try:
        out = subprocess.run(["mdfind", "kMDItemContentType == 'com.apple.application-bundle'"], capture_output=True,
                             text=True, timeout=10).stdout.splitlines()
        apps += [Path(x) for x in out if x.endswith(".app")]
    except Exception:
        pass
    if policy:
        apps = [a for a in apps if not policy.is_cloud(a)]
    by_name = {}
    for a in apps:
        by_name.setdefault(a.stem.lower(), a)
    if want in by_name:
        return by_name[want]
    starts = [n for n in by_name if n.startswith(want) or want in n.split()]
    if starts:
        return by_name[sorted(starts, key=len)[0]]
    close = difflib.get_close_matches(want, list(by_name), n=1, cutoff=0.75)
    return by_name[close[0]] if close else None


NOTE_SCRIPT = """
on run argv
    set theTitle to item 1 of argv
    set theBody to item 2 of argv
    set allowed to items 3 thru -1 of argv
    tell application "Notes"
        set names to {}
        repeat with a in accounts
            set end of names to (name of a as text)
            if (name of a as text) is in allowed then
                make new note at (default folder of a) with properties {body:theBody}
                return "OK:" & (name of a as text)
            end if
        end repeat
        set AppleScript's text item delimiters to ", "
        return "NO_LOCAL:" & (names as text)
    end tell
end run
"""

REMINDER_SCRIPT = """
on run argv
    set theTitle to item 1 of argv
    set theNotes to item 2 of argv
    set hasDue to item 3 of argv
    set allowed to items 9 thru -1 of argv
    tell application "Reminders"
        set names to {}
        repeat with a in accounts
            set end of names to (name of a as text)
            if (name of a as text) is in allowed then
                if (count of lists of a) is 0 then return "NO_LIST:" & (name of a as text)
                set L to list 1 of a
                set r to make new reminder at end of reminders of L with properties {name:theTitle, body:theNotes}
                if hasDue is "1" then
                    set d to current date
                    set day of d to 1
                    set year of d to (item 4 of argv) as integer
                    set month of d to (item 5 of argv) as integer
                    set day of d to (item 6 of argv) as integer
                    set hours of d to (item 7 of argv) as integer
                    set minutes of d to (item 8 of argv) as integer
                    set seconds of d to 0
                    set due date of r to d
                    set remind me date of r to d
                end if
                return "OK:" & (name of a as text) & "/" & (name of L as text)
            end if
        end repeat
        set AppleScript's text item delimiters to ", "
        return "NO_LOCAL:" & (names as text)
    end tell
end run
"""


def parse_due(value: str | None) -> dt.datetime | None:
    if not value:
        return None
    v = value.strip().replace(" ", "T", 1)
    try:
        return dt.datetime.fromisoformat(v)
    except ValueError:
        raise ValueError(f"waktu '{value}' harus format YYYY-MM-DDTHH:MM")


def make_app_tools(policy: PathPolicy, tcfg) -> list[Tool]:
    notes_accts = list(getattr(tcfg, "notes_account_names", ["On My Mac"]))
    rem_accts = list(getattr(tcfg, "reminders_account_names", ["On My Mac"]))
    shell_cfg = getattr(tcfg, "shell", None)

    def open_app(a):
        app = find_app(a["name"], policy)
        if not app:
            return f"ERROR: aplikasi '{a['name']}' tidak ditemukan di Mac ini"
        subprocess.run(["open", "-a", str(app)], check=True, timeout=20)
        return f"OK: aplikasi {app.stem} dibuka"

    def quit_app(a):
        app = find_app(a["name"], policy)
        if not app:
            return f"ERROR: aplikasi '{a['name']}' tidak ditemukan"
        osascript('on run argv\ntell application (item 1 of argv) to quit\nend run', app.stem)
        return f"OK: aplikasi {app.stem} ditutup"

    def create_note(a):
        title, body = a["title"].strip(), (a.get("body") or "").strip()
        html_body = f"<h1>{html.escape(title)}</h1>" + "".join(f"<div>{html.escape(l) or '<br>'}</div>" for l in body.splitlines())
        out = osascript(NOTE_SCRIPT, title, html_body, *notes_accts)
        if out.startswith("NO_LOCAL:"):
            return ("ERROR: Apple Notes tidak punya akun lokal 'On My Mac' (akun yang ada: " + out[9:] + "). Master "
                    "melarang menyimpan ke cloud, jadi catatan TIDAK dibuat. Aktifkan di Notes > Settings > "
                    "'Enable the On My Mac account'.")
        return f"OK: catatan '{title}' dibuat di Notes ({out[3:]})"

    def create_reminder(a):
        due = parse_due(a.get("due"))
        args = [a["title"].strip(), (a.get("notes") or "").strip(), "1" if due else "0"]
        args += [str(x) for x in ((due.year, due.month, due.day, due.hour, due.minute) if due else (0, 0, 0, 0, 0))]
        out = osascript(REMINDER_SCRIPT, *args, *rem_accts)
        if out.startswith("NO_LOCAL:"):
            return ("ERROR: Reminders tidak punya akun lokal 'On My Mac' (akun yang ada: " + out[9:] + "). Master "
                    "melarang menyimpan ke cloud, jadi pengingat TIDAK dibuat.")
        if out.startswith("NO_LIST:"):
            return "ERROR: akun 'On My Mac' di Reminders belum punya daftar. Buat satu daftar di sana dulu."
        when = f" untuk {due:%d-%m-%Y %H.%M}" if due else ""
        return f"OK: pengingat '{a['title']}'{when} dibuat di Reminders ({out[3:]})"

    def run_shell(a):
        r = subprocess.run(["/bin/zsh", "-c", a["command"]], capture_output=True, text=True, cwd=str(Path.home()),
                           timeout=int(getattr(shell_cfg, "timeout_s", 30)))
        out = (r.stdout + ("\n[stderr]\n" + r.stderr if r.stderr.strip() else "")).strip()
        return f"exit code {r.returncode}\n{out[:3000]}" + ("\n[... dipotong]" if len(out) > 3000 else "")

    def v_shell(a):
        reason = policy.mentions_blocked(a["command"])
        if reason:
            raise ToolDenied(reason)

    def v_reminder(a):
        parse_due(a.get("due"))

    tools = [
        Tool("open_app", "Buka aplikasi yang terpasang di Mac ini.", params(["name"], name=s("nama aplikasi, mis. Safari")),
             open_app),
        Tool("quit_app", "Tutup (quit) aplikasi yang sedang berjalan.", params(["name"], name=s("nama aplikasi")), quit_app,
             confirm=lambda a: f"Aplikasi {a['name']} akan ditutup; pekerjaan yang belum disimpan bisa hilang, lanjut?"),
        Tool("create_note", "Buat catatan baru di Apple Notes (akun lokal On My Mac).",
             params(["title"], title=s("judul catatan"), body=s("isi catatan")), create_note),
        Tool("create_reminder", "Buat pengingat di APLIKASI Apple Reminders (akun lokal On My Mac). Pakai HANYA jika "
                                "Master menyebut aplikasi Reminders; untuk 'ingatkan aku ...' pakai set_reminder.",
             params(["title"], title=s("isi pengingat"),
                    due=s("waktu pengingat format YYYY-MM-DDTHH:MM (waktu lokal), kosongkan jika tidak ada"),
                    notes=s("catatan tambahan")),
             create_reminder, validate=v_reminder),
    ]
    if shell_cfg is None or getattr(shell_cfg, "enabled", True):
        tools.append(Tool("run_shell", "Jalankan perintah shell (zsh) di Mac ini. SELALU butuh konfirmasi Master. "
                                       "Pakai hanya jika tool lain tidak cukup.",
                          params(["command"], command=s("perintah zsh lengkap")), run_shell, validate=v_shell,
                          confirm=lambda a: f"Inem akan menjalankan perintah shell: {a['command']} . Lanjut?"))
    return tools
