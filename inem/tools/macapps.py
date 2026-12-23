"""Actions INSIDE installed Mac apps: a new Chrome tab, a new Word document, a Finder window, a menu item...

Two layers:
- recipes: tested AppleScript for common apps (Chrome, Safari, Word, Excel, PowerPoint, Outlook, TextEdit, Finder,
  Terminal). They use each app's own scripting dictionary: no Accessibility permission needed, only Automation.
- generic fallback for any other app: click a menu item, press a shortcut, type text (System Events). These need
  macOS Accessibility permission for Inem.

Every AppleScript gets its values through argv, never by string interpolation.
"""
from __future__ import annotations

import difflib
import plistlib
import re
import subprocess
import time
import urllib.parse
from pathlib import Path

from .apps import find_app
from .base import Tool, params, s
from .policy import PathPolicy, ToolDenied

# macOS 27.3 renamed Accessibility (for apps that aren't assistive technology) to "System & App Protection Override";
# apps can no longer pop up its prompt, but asking puts them in that list for Master to switch on
AX_HELP = ("macOS belum memberi Inem izin mengontrol aplikasi. Buka System Settings > Privacy & Security > "
           "System & App Protection Override (di macOS lama: Accessibility) lalu nyalakan Mbak Inem (atau Terminal "
           "jika Inem dijalankan dari terminal)")
AUTOMATION_HELP = ("macOS belum mengizinkan Inem mengontrol aplikasi itu. Buka System Settings > Privacy & Security > "
                   "Automation dan izinkan")


def run_osascript(script: str, *args: str, timeout: int = 20) -> str:
    """Like apps.osascript, but tells Automation and Accessibility errors apart."""
    r = subprocess.run(["osascript", "-", *args], input=script, capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        err = r.stderr.strip()
        if "-25211" in err or "-1719" in err or "assistive access" in err.lower():
            raise PermissionError(AX_HELP)
        if "-1743" in err or "Not authorized" in err:
            raise PermissionError(AUTOMATION_HELP)
        raise RuntimeError(err or "AppleScript gagal")
    return r.stdout.strip()


# ---- app catalog --------------------------------------------------------------------------------------------
# canonical bundle name -> (recipe kind, spoken aliases)
CATALOG: dict[str, tuple[str, tuple[str, ...]]] = {
    "Google Chrome": ("chrome", ("chrome", "google chrome", "krom", "crome", "chrom")),
    "Safari": ("safari", ("safari",)),
    "Microsoft Word": ("word", ("word", "ms word", "microsoft word", "wod")),
    "Microsoft Excel": ("excel", ("excel", "ms excel", "microsoft excel", "exel", "eksel")),
    "Microsoft PowerPoint": ("powerpoint", ("powerpoint", "power point", "ppt", "microsoft powerpoint",
                                            "ms powerpoint", "pawerpoin", "powerpoin")),
    "Microsoft Outlook": ("outlook", ("outlook", "microsoft outlook", "ms outlook")),
    "TextEdit": ("textedit", ("textedit", "text edit")),
    "Finder": ("finder", ("finder",)),
    "Terminal": ("terminal", ("terminal",)),
}
ALIASES = {a: name for name, (_, al) in CATALOG.items() for a in (name.lower(), *al)}
BROWSERS = {"chrome", "safari"}

RECIPES: dict[str, tuple[str, ...]] = {
    "chrome": ("new_tab", "new_window", "private_window", "open_url", "close_tab", "reload", "back", "forward",
               "list_tabs", "switch_tab"),
    "safari": ("new_tab", "new_window", "private_window", "open_url", "close_tab", "reload", "back", "forward",
               "list_tabs", "switch_tab"),
    "word": ("new_document",),
    "excel": ("new_document",),
    "powerpoint": ("new_document",),
    "outlook": ("new_email",),
    "textedit": ("new_document",),
    "finder": ("new_window",),
    "terminal": ("new_window",),
}
ALL_ACTIONS = sorted({a for acts in RECIPES.values() for a in acts})
ACTION_ALIASES = {
    "new_workbook": "new_document", "new_spreadsheet": "new_document", "new_presentation": "new_document",
    "new_file": "new_document", "new_doc": "new_document", "incognito": "private_window",
    "incognito_window": "private_window", "open": "open_url", "go_to": "open_url", "refresh": "reload",
    "new_mail": "new_email", "new_message": "new_email", "tabs": "list_tabs", "select_tab": "switch_tab",
}

TERMINALS = {"terminal", "warp", "iterm", "iterm2", "ghostty", "kitty", "alacritty", "wezterm", "hyper"}


def resolve_app(name: str | None) -> str | None:
    """Spoken app name -> canonical catalog name, or None if it has no recipes."""
    n = re.sub(r"\s+", " ", (name or "").lower().removesuffix(".app")).strip(" .")
    n = re.sub(r"^(?:aplikasi|app|apps)\s+", "", n)
    if n in ALIASES:
        return ALIASES[n]
    close = difflib.get_close_matches(n, list(ALIASES), n=1, cutoff=0.85)
    return ALIASES[close[0]] if close else None


_INSTALLED: tuple[float, dict[str, Path]] | None = None


def installed_apps(max_age_s: float = 60.0) -> dict[str, Path]:
    """lower-case name -> .app in the local app folders (no Spotlight: fast enough to call per utterance)."""
    global _INSTALLED
    from .apps import APP_DIRS
    if _INSTALLED is None or time.monotonic() - _INSTALLED[0] > max_age_s:
        found: dict[str, Path] = {}
        finder = Path("/System/Library/CoreServices/Finder.app")  # not in the app folders, but an app all the same
        if finder.exists():
            found["finder"] = finder
        for d in APP_DIRS:
            try:
                for p in Path(d).iterdir():
                    if p.suffix == ".app":
                        found.setdefault(p.stem.lower(), p)
            except OSError:
                pass
        _INSTALLED = (time.monotonic(), found)
    return _INSTALLED[1]


def installed_app(name: str | None, exact: bool = False) -> str | None:
    """A spoken app name -> the installed app's name, only when it is clearly that app ("chrome", "Google Chrome",
    "spotify", "word"). Fuzzy guesses are left to the model (its open_app tool searches more widely).
    exact=True: only the app's own name or a known alias, not one word of a longer name ("bluetooth" is not
    "Bluetooth File Exchange")."""
    n = re.sub(r"\s+", " ", (name or "").lower().removesuffix(".app")).strip(" .")
    n = re.sub(r"^(?:aplikasi|app|apps)\s+", "", n)
    if len(n) < 2:
        return None
    apps = installed_apps()
    if n in apps:
        return apps[n].stem
    canon = resolve_app(n)
    if canon and canon.lower() in apps:
        return apps[canon.lower()].stem
    if exact or len(n) < 4 or " " in n or n in _GENERIC_WORDS:
        return None
    hits = [p for k, p in apps.items() if n in (k.split()[0], k.split()[-1])]  # "chrome" -> "Google Chrome"
    return hits[0].stem if len(hits) == 1 else None


_GENERIC_WORDS = {"file", "files", "folder", "document", "documents", "dokumen", "data", "tool", "tools", "helper",
                  "utility", "player", "viewer", "editor", "exchange", "assistant", "center", "centre", "manager",
                  "studio", "chat", "foto", "photo", "video", "baru", "lagu", "musik"}


def normalize_url(url: str) -> str:
    u = (url or "").strip().strip("<>\"'")
    if not u:
        return ""
    low = u.lower()
    if low.startswith(("javascript:", "data:", "vbscript:")):
        raise ToolDenied("alamat javascript:/data: tidak diizinkan")
    if re.match(r"^[a-z][a-z0-9+.-]*://", low) or low.startswith(("about:", "chrome:")):
        return u
    if " " not in u and re.search(r"\.[a-z]{2,}(?:[/:?#]|$)", low):
        return "https://" + u
    return "https://www.google.com/search?q=" + urllib.parse.quote_plus(u)  # what the address bar would do


# ---- AppleScript recipes ------------------------------------------------------------------------------------
# argv: action, url, text(tab query / window,tab), returns "OK..." or a code
CHROME = """
on run argv
    set act to item 1 of argv
    set u to item 2 of argv
    set extra to item 3 of argv
    set wasRunning to application "Google Chrome" is running
    tell application "Google Chrome"
        if not wasRunning then
            activate
            repeat 30 times
                if (count of windows) > 0 then exit repeat
                delay 0.1
            end repeat
        end if
        if act is "list_tabs" then
            set out to ""
            set wi to 0
            repeat with w in windows
                set wi to wi + 1
                set ti to 0
                repeat with t in tabs of w
                    set ti to ti + 1
                    set out to out & wi & tab & ti & tab & (title of t) & tab & (URL of t) & linefeed
                end repeat
            end repeat
            return out
        end if
        if act is "private_window" then
            set w to make new window with properties {mode:"incognito"}
            if u is not "" then set URL of active tab of w to u
            activate
            return "OK"
        end if
        if act is "new_window" or (count of windows) is 0 then
            if act is "new_window" or act is "new_tab" or act is "open_url" then
                set w to make new window
                if u is not "" then set URL of active tab of w to u
                activate
                return "OK"
            end if
            return "NOWIN"
        end if
        set w to front window
        if act is "new_tab" then
            if not wasRunning and u is not "" then
                set URL of active tab of w to u
            else if u is "" then
                make new tab at end of tabs of w
            else
                make new tab at end of tabs of w with properties {URL:u}
            end if
        else if act is "open_url" then
            set URL of active tab of w to u
        else if act is "close_tab" then
            close active tab of w
        else if act is "reload" then
            reload active tab of w
        else if act is "back" then
            go back active tab of w
        else if act is "forward" then
            go forward active tab of w
        else if act is "switch_tab" then
            set AppleScript's text item delimiters to ","
            set wi to (text item 1 of extra) as integer
            set ti to (text item 2 of extra) as integer
            set active tab index of window wi to ti
            set index of window wi to 1
        end if
        activate
        return "OK"
    end tell
end run
"""

SAFARI = """
on run argv
    set act to item 1 of argv
    set u to item 2 of argv
    set extra to item 3 of argv
    set wasRunning to application "Safari" is running
    tell application "Safari"
        if not wasRunning then
            activate
            repeat 30 times
                if (count of windows) > 0 then exit repeat
                delay 0.1
            end repeat
        end if
        if act is "list_tabs" then
            set out to ""
            set wi to 0
            repeat with w in windows
                set wi to wi + 1
                set ti to 0
                try
                    repeat with t in tabs of w
                        set ti to ti + 1
                        set out to out & wi & tab & ti & tab & (name of t) & tab & (URL of t) & linefeed
                    end repeat
                end try
            end repeat
            return out
        end if
        if act is "new_window" or (count of windows) is 0 then
            if act is "new_window" or act is "new_tab" or act is "open_url" then
                if u is "" then
                    make new document
                else
                    make new document with properties {URL:u}
                end if
                activate
                return "OK"
            end if
            return "NOWIN"
        end if
        set w to front window
        if act is "new_tab" then
            if u is "" then
                set t to make new tab at end of tabs of w
            else
                set t to make new tab at end of tabs of w with properties {URL:u}
            end if
            set current tab of w to t
        else if act is "open_url" then
            set URL of current tab of w to u
        else if act is "close_tab" then
            close current tab of w
        else if act is "reload" then
            set URL of current tab of w to (URL of current tab of w)
        else if act is "switch_tab" then
            set AppleScript's text item delimiters to ","
            set wi to (text item 1 of extra) as integer
            set ti to (text item 2 of extra) as integer
            set current tab of window wi to tab ti of window wi
            set index of window wi to 1
        end if
        activate
        return "OK"
    end tell
end run
"""

WORD = """
on run argv
    set t to item 1 of argv
    tell application "Microsoft Word"
        activate
        set d to make new document
        if t is not "" then set content of text object of d to t
    end tell
    return "OK"
end run
"""

EXCEL = """
on run argv
    tell application "Microsoft Excel"
        activate
        make new workbook
    end tell
    return "OK"
end run
"""

POWERPOINT = """
on run argv
    tell application "Microsoft PowerPoint"
        activate
        make new presentation
    end tell
    return "OK"
end run
"""

OUTLOOK = """
on run argv
    set addr to item 1 of argv
    set subj to item 2 of argv
    set body to item 3 of argv
    tell application "Microsoft Outlook"
        set m to make new outgoing message with properties {subject:subj, plain text content:body}
        if addr is not "" then make new to recipient at m with properties {email address:{address:addr}}
        open m
        activate
    end tell
    return "OK"
end run
"""

TEXTEDIT = """
on run argv
    set t to item 1 of argv
    tell application "TextEdit"
        activate
        make new document with properties {text:t}
    end tell
    return "OK"
end run
"""

FINDER = """
on run argv
    tell application "Finder"
        make new Finder window to (POSIX file (item 1 of argv) as alias)
        activate
    end tell
    return "OK"
end run
"""

TERMINAL = """
on run argv
    tell application "Terminal"
        do script ""
        activate
    end tell
    return "OK"
end run
"""

# ---- generic layer (System Events, needs Accessibility) ------------------------------------------------------
MENUS = """
on run argv
    set bid to item 1 of argv
    set out to ""
    tell application "System Events"
        set p to first application process whose bundle identifier is bid
        set bar to menu bar 1 of p
        set tops to name of every menu bar item of bar
        repeat with i from 2 to count of tops
            set mn to item i of tops
            try
                set m to menu 1 of menu bar item i of bar
                set names to name of every menu item of m
                set ens to enabled of every menu item of m
                repeat with j from 1 to count of names
                    set n to item j of names
                    if n is not missing value then
                        set out to out & mn & tab & n & tab & ((item j of ens) as text) & linefeed
                    end if
                end repeat
            end try
        end repeat
    end tell
    return out
end run
"""

CLICK = """
on run argv
    set bid to item 1 of argv
    tell application "System Events"
        set p to first application process whose bundle identifier is bid
        set frontmost of p to true
        delay 0.2
        set m to menu 1 of menu bar item (item 2 of argv) of menu bar 1 of p
        if (count of argv) is 3 then
            click menu item (item 3 of argv) of m
        else
            set sm to menu 1 of menu item (item 3 of argv) of m
            click menu item (item 4 of argv) of sm
        end if
    end tell
    return "OK"
end run
"""

KEYS = """
on run argv
    set bid to item 1 of argv
    set k to item 2 of argv
    set mods to {}
    if (count of argv) > 2 then set mods to items 3 thru -1 of argv
    tell application "System Events"
        set p to first application process whose bundle identifier is bid
        set frontmost of p to true
        delay 0.25
        set ml to {}
        if mods contains "cmd" then set end of ml to command down
        if mods contains "shift" then set end of ml to shift down
        if mods contains "opt" then set end of ml to option down
        if mods contains "ctrl" then set end of ml to control down
        if k starts with "code:" then
            key code ((text 6 thru -1 of k) as integer) using ml
        else
            keystroke k using ml
        end if
    end tell
    return "OK"
end run
"""

TYPE = """
on run argv
    set bid to item 1 of argv
    tell application "System Events"
        set p to first application process whose bundle identifier is bid
        set frontmost of p to true
        delay 0.25
        keystroke (item 2 of argv)
    end tell
    return "OK"
end run
"""

KEY_CODES = {"return": 36, "enter": 36, "tab": 48, "space": 49, "delete": 51, "backspace": 51, "escape": 53,
             "esc": 53, "forwarddelete": 117, "left": 123, "right": 124, "down": 125, "up": 126, "home": 115,
             "end": 119, "pageup": 116, "pagedown": 121, **{f"f{i}": c for i, c in enumerate(
                 (122, 120, 99, 118, 96, 97, 98, 100, 101, 109, 103, 111), start=1)}}
MOD_NAMES = {"cmd": "cmd", "command": "cmd", "⌘": "cmd", "shift": "shift", "⇧": "shift", "opt": "opt",
             "option": "opt", "alt": "opt", "⌥": "opt", "ctrl": "ctrl", "control": "ctrl", "⌃": "ctrl"}

DANGER_MENU_RE = re.compile(
    r"\b(?:quit|keluar|delete|hapus|remove|erase|empty|kosongkan|close|tutup|send|kirim|log\s*out|sign\s*out|"
    r"restart|shut\s*down|uninstall|reset|clear|bersihkan|revert|discard|buang|trash|sampah|force|paksa|"
    r"replace\s+all|ganti\s+semua|overwrite|timpa|format|lock|kunci)\b", re.I)


def parse_keys(spec: str) -> tuple[str, list[str]]:
    """'cmd+shift+t' -> ('t', ['cmd', 'shift']); 'cmd+return' -> ('code:36', ['cmd'])."""
    parts = [p.strip().lower() for p in re.split(r"\s*\+\s*|\s*-\s*(?=\S)", (spec or "").strip()) if p.strip()]
    if not parts:
        raise ValueError("shortcut kosong")
    *mods, key = parts
    bad = [m for m in mods if m not in MOD_NAMES]
    if bad:
        raise ValueError(f"tombol pengubah '{bad[0]}' tidak dikenal (pakai cmd, shift, opt, ctrl)")
    mods = sorted({MOD_NAMES[m] for m in mods})
    if key in KEY_CODES:
        return f"code:{KEY_CODES[key]}", mods
    if len(key) != 1:
        raise ValueError(f"tombol '{key}' tidak dikenal")
    return key, mods


def dangerous_keys(key: str, mods: list[str]) -> str | None:
    if "cmd" not in mods:
        return None
    if key == "q":
        return "menutup aplikasi atau logout"
    if key in ("code:51", "code:117"):
        return "bisa menghapus sesuatu"
    if key == "code:36":
        return "bisa mengirim pesan atau email"
    if key == "code:53" and "opt" in mods:
        return "membuka Force Quit"
    return None


def _norm_menu(s: str) -> str:
    return re.sub(r"\s+", " ", s.replace("…", "").replace("...", "")).strip().casefold()


class AppActions:
    def __init__(self, policy: PathPolicy, acfg=None, runner=run_osascript, finder=find_app,
                 is_running=None, launch=None):
        self.policy = policy
        self.default_browser = getattr(acfg, "default_browser", "Google Chrome") or "Google Chrome"
        self.fast = bool(getattr(acfg, "fast_commands", True))
        self.osa = runner
        self._find = finder
        self._is_running = is_running or self._pgrep
        self._launch = launch or (lambda app: subprocess.run(["open", "-a", str(app)], check=True, timeout=20))

    # ---- helpers ---------------------------------------------------------------------------------------------
    def find(self, name: str) -> Path | None:
        canon = resolve_app(name)
        return self._find(canon or name, self.policy)

    @staticmethod
    def bundle_id(app: Path) -> str:
        with open(app / "Contents" / "Info.plist", "rb") as f:
            return plistlib.load(f)["CFBundleIdentifier"]

    @staticmethod
    def _pgrep(bid: str) -> bool:
        out = subprocess.run(["osascript", "-e", "on run argv", "-e", "return application id (item 1 of argv) is running",
                              "-e", "end run", bid], capture_output=True, text=True, timeout=5).stdout.strip()
        return out == "true"

    def _ensure_running(self, app: Path) -> str:
        bid = self.bundle_id(app)
        if not self._is_running(bid):
            self._launch(app)
            for _ in range(40):
                if self._is_running(bid):
                    time.sleep(0.8)  # let its menu bar appear
                    break
                time.sleep(0.25)
        return bid

    def _app(self, name: str) -> tuple[Path | None, str]:
        app = self.find(name)
        return app, (f"ERROR: aplikasi '{name}' tidak ditemukan di Mac ini" if app is None else "")

    # ---- recipes ---------------------------------------------------------------------------------------------
    def action(self, app_name: str | None, action: str, url: str = "", text: str = "", path: str = "",
               to: str = "", subject: str = "") -> str:
        action = ACTION_ALIASES.get((action or "").strip().lower(), (action or "").strip().lower())
        canon = resolve_app(app_name) if app_name else (resolve_app(self.default_browser)
                                                         if action in RECIPES["chrome"] else None)
        if canon is None:
            return (f"ERROR: belum ada aksi siap pakai untuk '{app_name}'. Pakai app_menu (klik menu, lihat daftarnya "
                    f"dengan app_menus) atau app_shortcut")
        kind = CATALOG[canon][0]
        if action not in RECIPES[kind]:
            return (f"ERROR: aksi '{action}' tidak tersedia untuk {canon}. Yang tersedia: {', '.join(RECIPES[kind])}. "
                    f"Untuk hal lain pakai app_menu atau app_shortcut")
        if self._find(canon, self.policy) is None:
            return f"ERROR: aplikasi {canon} tidak terpasang di Mac ini"
        return getattr(self, f"_{kind}" if kind not in BROWSERS else "_browser")(canon, kind, action, url=url,
                                                                                  text=text, path=path, to=to,
                                                                                  subject=subject)

    def _browser(self, canon, kind, action, url="", text="", **_):
        u = normalize_url(url) if url else ""
        if action == "open_url" and not u:
            return "ERROR: alamat web (url) belum disebut"
        if u.lower().startswith("file:"):
            self.policy.check_read(urllib.parse.unquote(urllib.parse.urlparse(u).path))
        script = CHROME if kind == "chrome" else SAFARI
        if action == "private_window" and kind == "safari":
            app = self._find(canon, self.policy)
            self.osa(KEYS, self._ensure_running(app), "n", "cmd", "shift")
            if u:
                self.osa(script, "open_url", u, "")
            return "OK: jendela Private baru dibuka di Safari"
        if action in ("back", "forward") and kind == "safari":
            app = self._find(canon, self.policy)
            self.osa(KEYS, self._ensure_running(app), "[" if action == "back" else "]", "cmd")
            return f"OK: Safari {'kembali ke halaman sebelumnya' if action == 'back' else 'maju satu halaman'}"
        if action in ("list_tabs", "switch_tab"):
            tabs = self._tabs(script)
            if action == "list_tabs":
                if not tabs:
                    return f"OK: tidak ada tab terbuka di {canon}"
                lines = [f"{i}. {title or '(tanpa judul)'} — {u}" for i, (_, _, title, u) in enumerate(tabs[:40], 1)]
                more = f"\n... dan {len(tabs) - 40} tab lain" if len(tabs) > 40 else ""
                return f"OK: {len(tabs)} tab terbuka di {canon}:\n" + "\n".join(lines) + more
            want = (text or url or "").strip().casefold()
            if not want:
                return "ERROR: sebutkan tab yang dicari (judul atau alamatnya)"
            hits = [t for t in tabs if want in t[2].casefold() or want in t[3].casefold()]
            if not hits:
                return f"ERROR: tidak ada tab berisi '{text or url}' di {canon}"
            w, t, title, _ = hits[0]
            self.osa(script, "switch_tab", "", f"{w},{t}")
            return f"OK: pindah ke tab '{title}' di {canon}"
        out = self.osa(script, action, u, "")
        if out == "NOWIN":
            return f"ERROR: tidak ada jendela {canon} yang terbuka"
        done = {"new_tab": "tab baru dibuka", "new_window": "jendela baru dibuka", "open_url": "halaman dibuka",
                "private_window": "jendela incognito baru dibuka", "close_tab": "tab ditutup",
                "reload": "halaman dimuat ulang", "back": "kembali ke halaman sebelumnya",
                "forward": "maju satu halaman"}[action]
        where = f" ({u})" if u and action in ("new_tab", "new_window", "open_url", "private_window") else ""
        return f"OK: {done} di {canon}{where}"

    def tabs(self, canon: str) -> list[tuple[int, int, str, str]]:
        """(window, tab, title, url) of every open tab in Chrome or Safari."""
        return self._tabs(CHROME if CATALOG[canon][0] == "chrome" else SAFARI)

    def switch_to(self, canon: str, window: int, tab: int):
        self.osa(CHROME if CATALOG[canon][0] == "chrome" else SAFARI, "switch_tab", "", f"{window},{tab}")

    def _tabs(self, script) -> list[tuple[int, int, str, str]]:
        tabs = []
        for line in self.osa(script, "list_tabs", "", "").splitlines():
            parts = line.split("\t")
            if len(parts) >= 4 and parts[0].isdigit() and parts[1].isdigit():
                tabs.append((int(parts[0]), int(parts[1]), parts[2], "\t".join(parts[3:])))
        return tabs

    def _word(self, canon, kind, action, text="", **_):
        self.osa(WORD, (text or "").strip(), timeout=60)
        return "OK: dokumen baru dibuat di Microsoft Word" + (" dan teksnya sudah ditulis" if text else "")

    def _excel(self, canon, kind, action, **_):
        self.osa(EXCEL, timeout=60)
        return "OK: workbook baru dibuat di Microsoft Excel"

    def _powerpoint(self, canon, kind, action, **_):
        self.osa(POWERPOINT, timeout=60)
        return "OK: presentasi baru dibuat di Microsoft PowerPoint"

    def _outlook(self, canon, kind, action, text="", to="", subject="", **_):
        self.osa(OUTLOOK, (to or "").strip(), (subject or "").strip(), (text or "").strip(), timeout=60)
        return ("OK: draf email baru dibuka di Outlook" + (f" untuk {to}" if to else "") +
                ". Belum dikirim; Master yang menekan Kirim")

    def _textedit(self, canon, kind, action, text="", **_):
        self.osa(TEXTEDIT, text or "")
        return "OK: dokumen baru dibuat di TextEdit" + (" dan teksnya sudah ditulis" if text else "")

    def _finder(self, canon, kind, action, path="", **_):
        p = self.policy.check_read(path or "~")
        if not p.is_dir():
            return f"ERROR: folder {path} tidak ada"
        self.osa(FINDER, str(p))
        return f"OK: jendela Finder baru dibuka di {p}"

    def _terminal(self, canon, kind, action, **_):
        self.osa(TERMINAL)
        return "OK: jendela Terminal baru dibuka"

    # ---- generic layer ---------------------------------------------------------------------------------------
    def menus(self, app_name: str) -> list[tuple[str, str, bool]]:
        app = self.find(app_name)
        if app is None:
            raise LookupError(f"aplikasi '{app_name}' tidak ditemukan di Mac ini")
        out = self.osa(MENUS, self._ensure_running(app), timeout=30)
        rows = []
        for line in out.splitlines():
            parts = line.split("\t")
            if len(parts) == 3 and parts[1].strip():
                rows.append((parts[0], parts[1], parts[2].strip() == "true"))
        return rows

    def list_menus(self, app_name: str, menu: str = "") -> str:
        try:
            rows = self.menus(app_name)
        except LookupError as e:
            return f"ERROR: {e}"
        if menu:
            rows = [r for r in rows if _norm_menu(r[0]) == _norm_menu(menu)] or rows
        by_menu: dict[str, list[str]] = {}
        for m, item, en in rows:
            by_menu.setdefault(m, []).append(item + ("" if en else " (nonaktif)"))
        text = "\n".join(f"{m}: " + "; ".join(items) for m, items in by_menu.items())
        return f"OK: menu {self.find(app_name).stem}:\n{text[:3500]}" if text else "ERROR: menu tidak terbaca"

    def resolve_menu(self, app_name: str, item: str) -> tuple[list[str], bool] | str:
        """'File > New Window' or 'New Window' -> ([menu, item(, subitem)], enabled), or an error string."""
        parts = [p.strip() for p in re.split(r"\s*(?:>|→|/)\s*", item or "") if p.strip()]
        if not parts:
            return "ERROR: sebutkan item menunya"
        try:
            rows = self.menus(app_name)
        except LookupError as e:
            return f"ERROR: {e}"
        if not rows:
            return "ERROR: menu aplikasi itu tidak terbaca"
        menus = {_norm_menu(m): m for m, _, _ in rows}
        if len(parts) == 1:
            want = _norm_menu(parts[0])
            hits = [r for r in rows if _norm_menu(r[1]) == want]
            if not hits:
                close = difflib.get_close_matches(want, list({_norm_menu(r[1]) for r in rows}), n=1, cutoff=0.8)
                hits = [r for r in rows if close and _norm_menu(r[1]) == close[0]]
            if not hits:
                return f"ERROR: item menu '{item}' tidak ada. Lihat daftarnya dengan app_menus"
            if len({h[0] for h in hits}) > 1:
                return ("ERROR: '" + item + "' ada di beberapa menu (" + ", ".join(sorted({h[0] for h in hits})) +
                        "). Sebutkan lengkap, mis. 'File > " + hits[0][1] + "'")
            m, it, en = hits[0]
            return [m, it], en
        mkey = _norm_menu(parts[0])
        if mkey not in menus:
            close = difflib.get_close_matches(mkey, list(menus), n=1, cutoff=0.75)
            if not close:
                return f"ERROR: menu '{parts[0]}' tidak ada. Menu yang ada: {', '.join(menus.values())}"
            mkey = close[0]
        m = menus[mkey]
        items = {_norm_menu(r[1]): r for r in rows if r[0] == m}
        ikey = _norm_menu(parts[1])
        if ikey not in items:
            close = difflib.get_close_matches(ikey, list(items), n=1, cutoff=0.75)
            if not close:
                return f"ERROR: menu {m} tidak punya '{parts[1]}'. Isinya: {'; '.join(r[1] for r in items.values())}"
            ikey = close[0]
        _, it, en = items[ikey]
        return [m, it, *parts[2:3]], en

    def click_menu(self, app_name: str, item: str) -> str:
        r = self.resolve_menu(app_name, item)
        if isinstance(r, str):
            return r
        path, enabled = r
        if not enabled:
            return f"ERROR: menu {' > '.join(path)} sedang nonaktif (tidak bisa dipilih sekarang)"
        app = self.find(app_name)
        self.osa(CLICK, self.bundle_id(app), *path)
        return f"OK: {app.stem} > {' > '.join(path)} dipilih"

    def shortcut(self, app_name: str, keys: str) -> str:
        key, mods = parse_keys(keys)
        app, err = self._app(app_name)
        if err:
            return err
        self.osa(KEYS, self._ensure_running(app), key, *mods)
        return f"OK: shortcut {keys} ditekan di {app.stem}"

    def type_text(self, app_name: str, text: str) -> str:
        app, err = self._app(app_name)
        if err:
            return err
        self.osa(TYPE, self._ensure_running(app), text, timeout=120)
        return f"OK: teks diketik di {app.stem}"

    def is_terminal(self, app_name: str) -> bool:
        n = (app_name or "").lower().removesuffix(".app").strip()
        app = self.find(app_name)
        return n in TERMINALS or (app is not None and app.stem.lower() in TERMINALS) or "terminal" in n


def make_macapp_tools(acts: AppActions) -> list[Tool]:
    def v_action(a):
        act = ACTION_ALIASES.get((a.get("action") or "").lower(), (a.get("action") or "").lower())
        if act not in ALL_ACTIONS:
            raise ValueError(f"action harus salah satu dari {', '.join(ALL_ACTIONS)}")
        if a.get("url"):
            normalize_url(a["url"])
        if a.get("path"):
            acts.policy.check_read(a["path"])

    def v_menu(a):
        if not (a.get("item") or "").strip():
            raise ValueError("item menu kosong")

    def c_menu(a):
        if DANGER_MENU_RE.search(a.get("item") or ""):
            return f"Inem akan memilih menu '{a['item']}' di {a['app']}. Ini bisa menutup atau menghapus sesuatu, lanjut?"
        return None

    def v_keys(a):
        parse_keys(a.get("keys") or "")

    def c_keys(a):
        why = dangerous_keys(*parse_keys(a["keys"]))
        return f"Shortcut {a['keys']} di {a['app']} {why}. Lanjut?" if why else None

    def v_type(a):
        if acts.is_terminal(a.get("app") or ""):
            raise ToolDenied("mengetik ke terminal sama dengan menjalankan perintah; pakai run_shell")
        if not (a.get("text") or ""):
            raise ValueError("teks kosong")
        if len(a["text"]) > 2000:
            raise ValueError("teks terlalu panjang (maks 2000 huruf)")

    def c_type(a):
        return (f"Teks itu berisi Enter, yang bisa mengirim atau menjalankan sesuatu di {a['app']}. Lanjut?"
                if "\n" in a["text"] or "\r" in a["text"] else None)

    catalog = "; ".join(f"{name}: {', '.join(RECIPES[kind])}" for name, (kind, _) in CATALOG.items())
    return [
        Tool("app_action",
             "Lakukan aksi siap pakai DI DALAM aplikasi Mac. Aksi per aplikasi: " + catalog + ". "
             "new_document = dokumen/workbook/presentasi baru. new_email hanya membuka draf (tidak mengirim). "
             "Tanpa app untuk aksi browser = browser default Master. Untuk aplikasi/aksi lain pakai app_menu.",
             params(["action"], app=s("nama aplikasi, mis. Chrome, Word, Excel, Finder"),
                    action={"type": "string", "enum": ALL_ACTIONS},
                    url=s("alamat web untuk new_tab/new_window/open_url/private_window (opsional)"),
                    text=s("isi teks dokumen baru (Word/TextEdit), isi email (new_email), atau judul/alamat tab "
                           "yang dicari (switch_tab)"),
                    path=s("folder untuk Finder new_window, default ~"),
                    to=s("alamat email penerima (new_email)"), subject=s("subjek email (new_email)")),
             lambda a: acts.action(a.get("app"), a["action"], url=a.get("url") or "", text=a.get("text") or "",
                                   path=a.get("path") or "", to=a.get("to") or "", subject=a.get("subject") or ""),
             validate=v_action),
        Tool("app_menus", "Lihat daftar menu (File, Edit, View, ...) dan isinya pada aplikasi Mac mana pun, untuk "
                          "mencari item yang bisa dipilih dengan app_menu.",
             params(["app"], app=s("nama aplikasi"), menu=s("nama satu menu saja, mis. File (opsional)")),
             lambda a: acts.list_menus(a["app"], a.get("menu") or ""), action=False),
        Tool("app_menu", "Pilih (klik) item menu di aplikasi Mac mana pun, mis. 'File > New Window' atau "
                         "'View > Enter Full Screen'. Pakai nama menu persis seperti di aplikasinya (cek app_menus "
                         "kalau ragu). Aplikasi dibuka dulu jika belum jalan.",
             params(["app", "item"], app=s("nama aplikasi"), item=s("'Menu > Item' atau 'Menu > Item > Subitem'")),
             lambda a: acts.click_menu(a["app"], a["item"]), validate=v_menu, confirm=c_menu),
        Tool("app_shortcut", "Tekan shortcut keyboard di aplikasi Mac, mis. cmd+t, cmd+shift+n, cmd+return.",
             params(["app", "keys"], app=s("nama aplikasi"), keys=s("kombinasi tombol, mis. cmd+shift+t")),
             lambda a: acts.shortcut(a["app"], a["keys"]), validate=v_keys, confirm=c_keys),
        Tool("app_type", "Ketik teks ke jendela aplikasi yang sedang aktif (mis. setelah membuat dokumen baru). "
                         "Bukan untuk terminal.",
             params(["app", "text"], app=s("nama aplikasi"), text=s("teks yang diketik")),
             lambda a: acts.type_text(a["app"], a["text"]), validate=v_type, confirm=c_type),
    ]
