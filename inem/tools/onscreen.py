"""Acting inside ANY app by what its window shows: the WhatsApp flow ("buka WhatsApp" -> "buka chat X"), for the rest.

"Inem, buka Notes" -> "buka catatan Belanja"; "buka System Settings" -> "buka Wi-Fi"; "buka Finder" -> "buka folder
Downloads"; in Notion "buka halaman Roadmap"; in Chrome "buka tab YouTube"; "klik tombol Simpan"; "cari laporan di
Notes"; "scroll ke bawah"; "yang kedua". The app is the one named ("... di Notes"), else the one in front.

How (100% local, the same Accessibility reading as screen.py):
1. the window is read and the spoken name is matched loosely ("wifi" ~ "Wi-Fi") against what can be pressed there:
   buttons, rows, links, tabs, sidebar items;
2. not there: the name is typed into the app's own search box, only after checking the keyboard focus really is in
   that box (never in a text or message field), then the results are matched the same way;
3. the item is pressed (AXPress, else a click). When nothing changes and it is a list row, it is opened the way
   Master would (AXOpen, else a double click). What she says comes from re-reading the window.
Finder goes through Finder's own scripting (the folder shown and its items, checked by the file policy: never a cloud
folder); a browser tab through the browser recipes. WhatsApp keeps its own flow (screen.py).
Buttons that send, delete, buy, close, install... and switches are only pressed after Master says "ya, lanjut".
A bare "buka X" (no "folder"/"catatan"/"tombol"...) counts only right after Inem opened or used that app, and only
when X clearly is on screen: anything else goes to the model as before.
"""
from __future__ import annotations

import os
import re
import time
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .base import Tool, params, s
from .macapps import BROWSERS, CATALOG, DANGER_MENU_RE, KEYS, TERMINALS, TYPE, installed_app, installed_apps, \
    resolve_app
from .policy import ToolDenied
from .screen import (BARE_MIN, BUTTON_ROLES, FIELD_ROLES, FIND_MIN, OPEN_MIN, ORDINALS, WA_BID, Chat, Item, _first_part,
                     decide, fold, normalize, say_name, score_chats)

INEM_BID = "local.mbakinem"
FINDER_BID = "com.apple.finder"
SETTINGS_BID = "com.apple.systempreferences"
PRESS_ROLES = BUTTON_ROLES | {"AXLink", "AXCell", "AXRow", "AXStaticText", "AXRadioButton", "AXTab", "AXCheckBox",
                              "AXSwitch", "AXPopUpButton", "AXMenuItem", "AXImage", "AXDisclosureTriangle", "ocr"}
STRONG_ROLES = BUTTON_ROLES | {"AXLink", "AXRadioButton", "AXTab", "AXCell", "AXRow", "AXMenuItem", "AXPopUpButton"}
TOGGLE_ROLES = {"AXCheckBox", "AXSwitch"}
LIST_ROLES = {"AXStaticText", "AXCell", "AXRow", "AXImage", "AXGroup", "ocr"}  # opened by a double click if need be
DANGER_RE = re.compile(DANGER_MENU_RE.pattern + r"|\b(?:submit|kirimkan|bayar|pay|payment|beli|buy|checkout|order|"
                       r"pesan\s+sekarang|transfer|publish|terbitkan|posting|post|share|bagikan|install|instal|"
                       r"langganan|subscribe|unsubscribe|setuju|agree|accept|terima|allow|izinkan|approve|setujui|"
                       r"konfirmasi|confirm|blokir|block|report|laporkan|archive|arsipkan|leave|tinggalkan|download|"
                       r"unduh|update\s+now|perbarui\s+sekarang)\b", re.I)
SEARCH_WORD = re.compile(r"\b(?:search|cari|telusuri|find|filter|saring)", re.I)
CLOUD_RE = re.compile(r"icloud|google\s*drive|onedrive|dropbox|box\s*drive|cloudstorage", re.I)
PLACES = {"downloads": "~/Downloads", "unduhan": "~/Downloads", "documents": "~/Documents", "dokumen": "~/Documents",
          "desktop": "~/Desktop", "applications": "/Applications", "aplikasi": "/Applications", "home": "~",
          "rumah": "~", "pictures": "~/Pictures", "gambar": "~/Pictures", "movies": "~/Movies", "music": "~/Music",
          "musik": "~/Music"}

FINDER_DIR = """
on run argv
    tell application "Finder"
        if (count of Finder windows) is 0 then return ""
        try
            return POSIX path of (target of front Finder window as alias)
        on error
            return ""
        end try
    end tell
end run
"""
FINDER_GO = """
on run argv
    tell application "Finder"
        if (count of Finder windows) is 0 then
            make new Finder window to (POSIX file (item 1 of argv) as alias)
        else
            set target of front Finder window to (POSIX file (item 1 of argv) as alias)
        end if
        activate
    end tell
    return "OK"
end run
"""

# ---- what Master said -----------------------------------------------------------------------------------------
_OPEN_V = r"(?:buka|bukak|bukain|bukakan|open|masuk(?:\s+ke)?|pindah\s+ke|balik\s+ke|kembali\s+ke|lihat|liat|tampilkan)"
_PRESS_V = r"(?:klik|klick|click|kilik|tekan|pencet|pencetin|pilih|pilihkan|select|tap|ketuk|centang)"
_LOOK_V = {"lihat", "liat", "tampilkan"}  # "lihat X" only with a kind word: "lihat cuaca" is a question
WHAT = (r"(?:folder|map|file|berkas|dokumen|document|catatan|note|notes|halaman|page|tab|menu|bagian|pengaturan|setelan|"
        r"settings?|opsi|pilihan|tombol|button|link|tautan|playlist|album|channel|kanal|email|e-mail|surel|percakapan|"
        r"project|proyek|projek|foto|gambar|video|item|ikon|icon|daftar|kategori|label|tag|board|database|workspace|"
        r"repo|kontak|contact|workbook|presentasi|slide|sheet|lembar|panel|tampilan)")
FILE_WHAT = {"folder", "map", "file", "berkas", "dokumen", "document"}
SETTINGS_WHAT = {"pengaturan", "setelan", "setting", "settings"}
_APP_TAIL = r"(?:\s+(?:di|pada|dalam|pakai|pake|lewat)\s+(?:aplikasi\s+|app\s+)?(?P<app>[a-z0-9][a-z0-9 .+&-]{1,30}))?"
_CMD = re.compile(rf"^(?P<v>{_OPEN_V}|{_PRESS_V})\s+(?:yang\s+)?(?:(?P<what>{WHAT})(?:nya)?\s+)?(?P<n>.+?){_APP_TAIL}$")
_SEARCH = re.compile(rf"^(?:cari|cariin|carikan|search|telusuri)\s+(?:(?P<what>{WHAT})(?:nya)?\s+)?(?P<n>.+?)\s+"
                     rf"(?:di|pada|dalam|pakai|pake|lewat)\s+(?:aplikasi\s+|app\s+)?(?P<app>[a-z0-9][a-z0-9 .+&-]{{1,30}})$")
_SCROLL = re.compile(r"^(?P<v>scroll|skrol|gulir(?:kan)?|geser(?:kan)?|turun(?:kan)?|naik(?:kan)?)"
                     r"(?:\s+(?:layar|halaman|daftar|list|jendela)(?:nya)?)?(?:\s+(?:ke\s*)?(?P<d>bawah|atas|down|up))?"
                     r"(?:\s+(?:lagi|sedikit|dikit|sedikit\s+lagi))?$")
_ORD = r"(?P<i>pertama|kedua|ketiga|keempat|kelima|terakhir|satu|dua|tiga|empat|lima|[1-5])"
_PICK = re.compile(rf"^(?:(?P<v>{_OPEN_V}|{_PRESS_V})\s+)?(?:(?P<y>yang)\s+)?(?:(?P<no>nomor|no)\s+)?{_ORD}$")
_NOT_A_NAME = re.compile(rf"^(?:{WHAT}|baru|ini|itu|tadi|lagi|lain|semua|sini|situ|sana|aja|saja|dong|"
                         r"layar|layarnya|screen|yang\s+\w+|terbaru|terakhir)$")
_KEY_NAME = re.compile(r"^(?:enter|return|esc|escape|spasi|space|delete|backspace|tab|shift|cmd|command)$")
_URL_LIKE = re.compile(r"[a-z0-9]\.[a-z]{2,}")
ROW_ROLES = {"AXLink", "AXRow", "AXCell", "AXButton"}


def _is_browser(app: str) -> bool:
    canon = resolve_app(app)
    return bool(canon) and canon in CATALOG and CATALOG[canon][0] in BROWSERS


def _rows(its: list[Item]) -> tuple[dict[int, str], set[int]]:
    """List rows of web apps (Telegram Web, Gmail...): one link/button whose label is the whole row ("Galih Saputra
    14:13 aku sempat..."), holding the name as its first line and detail lines under it (the last message, its sender
    "Galih:", a badge). Such a row is named by its first line only; the lines under it are never taken for an
    item's name (live 2026-12-23: "buka Galih" opened the group whose last message was from Galih).
    -> ({id(row item): its name}, ids of the items inside rows that are not candidates themselves)"""
    import bisect
    texts = sorted((i for i in its if i.w and i.h and i.label), key=lambda i: i.y)
    ys = [i.y for i in texts]
    names: dict[int, str] = {}
    inner: set[int] = set()
    for r in its:
        if r.role not in ROW_ROLES or not (r.w and r.h) or r.h > 160 or r.w < 120 or not fold(r.label):
            continue
        rl = fold(r.label)
        lo, hi = bisect.bisect_left(ys, r.y - r.h), bisect.bisect_right(ys, r.y + r.h)
        kids = [i for i in texts[lo:hi] if i is not r and i.w * i.h < r.w * r.h
                and r.x - 1 <= i.center[0] <= r.x + r.w + 1 and r.y - 1 <= i.center[1] <= r.y + r.h + 1]
        heads = [k for k in kids if k.role not in FIELD_ROLES and len(fold(k.label)) >= 2
                 and (rl == fold(k.label) or rl.startswith(fold(k.label) + " "))]
        if not heads:
            continue
        top = min(k.y for k in heads)
        title = max(heads, key=lambda k: (len(fold(k.label)), -k.y))
        below = [k for k in kids if k not in heads and k.y >= top + 0.6 * title.h]
        if not below:
            continue  # a button with its own text inside is not a list row
        names[id(r)] = _first_part(title.label).strip()
        inner.update(id(k) for k in heads)
        inner.update(id(k) for k in below if k.role == "AXStaticText")
    return names, inner


# Chromium browsers: the web page's own tree needs the screen-reader flag (MacBackend.enable_web)
CHROMIUM_BIDS = {"com.google.Chrome", "com.google.Chrome.beta", "com.google.Chrome.canary", "com.microsoft.edgemac",
                 "com.brave.Browser", "company.thebrowser.Browser", "com.vivaldi.Vivaldi", "com.operasoftware.Opera",
                 "org.chromium.Chromium"}


def _page_missing(its, chromium: bool) -> bool:
    """The web page has not built its Accessibility tree: a web area with nothing inside it, or (Chromium browsers)
    no web area at all, only the toolbar."""
    areas = [i for i in its if i.role == "AXWebArea" and i.w > 200 and i.h > 200]
    if not areas:
        return chromium
    return any(sum(1 for i in its if i is not w and w.x <= i.center[0] <= w.x + w.w
                   and w.y <= i.center[1] <= w.y + w.h) < 3 for w in areas)


NO_SEARCH_APPS = {"notion", "whatsapp", "spotify", "google chrome", "chrome", "safari"}  # their own paths are better


@dataclass
class Plan:
    kind: str                 # press | search | scroll | pick | tab | finder
    name: str = ""
    app: str = ""             # the app Master named, "" = the one in front
    verb: str = "open"        # open | press
    what: str = ""            # the kind word: folder, catatan, tombol, tab...
    weak: bool = False        # only when it clearly is on screen (bare "buka X", a file outside Finder)
    index: int = 0
    down: bool = True
    target: tuple | None = None           # (name, bid, pid) once known
    seen: tuple | None = field(default=None, repr=False)  # (items, box, hits) read while planning


@dataclass
class Confirm:
    question: str
    run: Callable[[], str]


def _clean(n: str) -> str:
    return re.sub(r"^(?:yang\s+|bagian\s+|si\s+)", "", n.strip(" .,'\"")).strip()


def match(text: str, recent_hits: int = 0) -> Plan | None:
    """Syntax only (no screen): what kind of in-app command this is, or None."""
    t = normalize(text)
    if not t or len(t) > 100:
        return None
    m = _PICK.match(t)
    if m and recent_hits and (m["v"] or m["y"] or m["no"] or len(m["i"]) > 4):
        return Plan("pick", index=ORDINALS[m["i"]])
    m = _SCROLL.match(t)
    if m:
        v, d = m["v"], m["d"] or ""
        if v.startswith("geser") and not d:
            return None  # "geser" alone: unclear
        if not d:
            d = "atas" if v.startswith("naik") else "bawah"
        return Plan("scroll", down=d in ("bawah", "down"))
    m = _SEARCH.match(t)
    if m:
        n = _clean(m["n"])
        if n and not _NOT_A_NAME.match(n) and len(n) <= 50:
            return Plan("search", name=n, app=m["app"].strip(), what=m["what"] or "")
        return None
    m = _CMD.match(t)
    if not m:
        return None
    v, what = m["v"], (m["what"] or "")
    n, app = _clean(m["n"]), (m["app"] or "").strip()
    if app and not _app_name(app):  # "buka folder foto di desktop": "desktop" is no app, it's part of the name
        n, app = f"{n} di {app}", ""
    if not n or len(n) > 50 or len(n.split()) > 7 or _NOT_A_NAME.match(n):
        return None
    if _KEY_NAME.match(n) and what not in ("tombol", "button"):
        return None  # "tekan enter": a key, app_shortcut's job
    press = bool(re.match(_PRESS_V + "$", v))
    if v in _LOOK_V and not what:
        return None
    if _URL_LIKE.search((text or "").lower()) and what not in FILE_WHAT:
        return None  # "buka youtube.com": a website, the browser recipes' job
    weak = not press and not what and not app
    return Plan("press", name=n, app=app, verb="press" if press else "open", what=what, weak=weak)


def _app_name(name: str) -> str | None:
    """A spoken app name -> the installed app's name ("notes" -> "Notes", "chrome" -> "Google Chrome")."""
    return installed_app(name)


# ---- acting ---------------------------------------------------------------------------------------------------
class AppScreen:
    def __init__(self, sr, acts=None, policy=None, scfg=None, sleep=None, clock=None):
        self.sr = sr                      # ScreenReader: backend, permissions, blocked apps, debug
        self.acts = acts                  # AppActions: browser tabs, menus (may be None)
        self.policy = policy
        self.run_osa = sr.run
        self.sleep = sleep or sr.sleep
        self.clock = clock or sr.clock
        self.fast = bool(getattr(scfg, "apps_fast_path", True))
        self.context_s = float(getattr(scfg, "apps_context_s", 300))
        self.wait = float(getattr(scfg, "apps_wait_s", 0.8))
        self.search_wait = float(getattr(scfg, "apps_search_wait_s", 1.0))
        self.used: tuple[str, float] | None = None   # (folded app name, when): Inem opened or used it
        self.last_hits: list[tuple[str, tuple, Chat]] = []  # (verb, target, hit) she named, for "yang kedua"
        self.last_hits_at = 0.0
        self._web_tried: dict[int, float] = {}  # pid -> when the page tree was last asked for

    @property
    def backend(self):
        return self.sr.backend

    # -- context --
    def note_app(self, name: str):
        """Inem just opened (or acted in) this app: a bare "buka X" right after means X in there."""
        if name:
            self.used = (fold(name), self.clock())

    def _recent(self, app_name: str) -> bool:
        if not self.used or self.clock() - self.used[1] > self.context_s:
            return False
        a, b = self.used[0], fold(app_name)
        return bool(a and b) and (a == b or a in b or b in a)

    def recent_hits(self) -> int:
        return len(self.last_hits) if self.last_hits and self.clock() - self.last_hits_at < 180 else 0

    def _running(self, name: str) -> tuple | None:
        want = fold(name)
        for exact in (True, False):
            for n, bid, pid in self.backend.running():
                f = fold(n)
                if (f == want) if exact else (want and (want in f or f in want)):
                    return n, bid, pid
        return None

    def _bid_of(self, app: str) -> str | None:
        p = installed_apps().get(app.lower())
        if p is None:
            return None
        try:
            import plistlib
            with open(p / "Contents" / "Info.plist", "rb") as f:
                return plistlib.load(f).get("CFBundleIdentifier")
        except (OSError, ValueError):
            return None

    def _bring(self, app: str) -> tuple:
        """The app Master named, in front (opened first if it isn't running)."""
        got = self._running(app)
        bid = got[1] if got else self._bid_of(_app_name(app) or app)
        if bid is None:
            raise RuntimeError(f"aplikasi {app} tidak ada di Mac ini")
        fa = self.backend.front_app()
        if got and fa and fa[1] == bid:
            return got
        self.backend.activate(bid)
        for _ in range(34):  # up to ~10 s for a cold start
            pid = self.backend.pid_of(bid)
            if pid is not None and self.backend.window_box(pid) is not None:
                self.sleep(0.3)
                return (got[0] if got else (_app_name(app) or app)), bid, pid
            self.sleep(0.3)
        raise RuntimeError(f"{app} tidak terbuka")

    def _front(self) -> tuple | None:
        fa = self.backend.front_app()
        if fa and fa[1] not in (INEM_BID, ""):
            return fa
        if self.used:  # Inem's own window in front: the app she used last
            got = self._running(self.used[0])
            if got and self.clock() - self.used[1] <= self.context_s:
                return got
        return None

    # -- planning: syntax + which app + (for weak commands) is it on screen --
    def plan(self, text: str) -> Plan | None:
        p = match(text, self.recent_hits())
        if p is None or p.kind == "pick":
            return p
        if p.kind == "search":
            app = _app_name(p.app)
            if not app or fold(app) in NO_SEARCH_APPS or fold(p.app) in NO_SEARCH_APPS:
                return None
            p.app = app
            return p
        if p.what in SETTINGS_WHAT and not p.app:
            fa = self.backend.front_app()
            if not fa or fa[1] != SETTINGS_BID:
                p.app, p.weak = "System Settings", False
        if p.app:
            if fold(p.app) in ("whatsapp", "wa"):
                return None
            return p
        tgt = self._front()
        if tgt is None or tgt[1] == WA_BID:
            return None
        p.target = tgt
        if p.kind == "scroll":
            return p
        if p.what == "tab" and not _is_browser(tgt[0]):
            # "buka tab Telegram" while another app is in front: the browser Inem used last, else one that runs
            names = {fold(n): n for n, _b, _p in self.backend.running()}
            used = self.used[0] if self.used and self.clock() - self.used[1] <= self.context_s else ""
            order = [used] if _is_browser(used) else []
            order += [b for b in ("google chrome", "safari") if b != used]
            browser = next((names[b] for b in order if b in names), None)
            if browser:
                p.app, p.target, p.kind = browser, None, "tab"
                return p
        if p.what == "tab" and _is_browser(tgt[0]):
            p.kind = "tab"
            return p
        if tgt[1] == FINDER_BID and p.verb == "open":
            p.kind = "finder"
            if p.weak:  # bare "buka Downloads" in Finder: only an item that is really there
                try:
                    hits = self._finder_hits(p.name, BARE_MIN)
                except (ToolDenied, RuntimeError, PermissionError, OSError):
                    return None
                return p if decide(hits[0], p.name)[0] == "one" else None
            return p
        if p.what in FILE_WHAT:
            p.weak = True  # a file outside Finder: only when it is shown right there, else the file tools
        if p.weak:
            if not p.what and not self._recent(tgt[0]):
                return None
            try:
                its, box = self._read(tgt)
            except (PermissionError, RuntimeError, ToolDenied):
                return None
            kind, got = decide(self._score(its, box, p, BARE_MIN if not p.what else OPEN_MIN), p.name)
            if kind != "one":
                return None
            p.seen = (its, box, got)
        return p

    # -- reading --
    def _check(self, tgt: tuple):
        name, bid, _pid = tgt
        self.sr._check_blocked(name, bid)
        if bid == FINDER_BID:
            cur = self._finder_dir()
            if cur and (CLOUD_RE.search(cur) or (self.policy and self.policy.is_cloud(cur))):
                raise ToolDenied("folder Finder yang terbuka ada di cloud; Master melarang Inem menyentuh file cloud")

    def _read(self, tgt: tuple) -> tuple[list[Item], object]:
        self._check(tgt)
        _name, _bid, pid = tgt
        enable = getattr(self.backend, "enable_ax", None)
        if enable and enable(pid):  # Chromium/Electron apps (Notion, VS Code) build their tree only when asked
            self.sleep(0.5)
        its, how = self.sr.items(pid)
        box = self.backend.window_box(pid)
        web = getattr(self.backend, "enable_web", None)
        chromium = _bid in CHROMIUM_BIDS
        if how == "Accessibility" and web and its and _page_missing(its, chromium) \
                and self.clock() - self._web_tried.get(pid, -1e9) > 120:
            # Chrome: the page itself (web.telegram.org, Gmail...) is only in the tree once a screen reader asks
            self._web_tried[pid] = self.clock()
            web(pid)
            n0, t0 = len(its), time.monotonic()
            for _ in range(10):
                self.sleep(0.3)
                its, how = self.sr.items(pid)
                if not _page_missing(its, chromium):
                    break
            self.sr._dbg(f"page tree of {tgt[0]}: {n0} -> {len(its)} items in {time.monotonic() - t0:.1f}s")
        self.sr._dbg(f"read {tgt[0]} by {how}: {len(its)} items, window {box}", its, box)
        return its, box

    @staticmethod
    def targets(its: list[Item], box) -> list[Chat]:
        out = []
        rows, inner = _rows(its)
        for i in its:
            if i.role in FIELD_ROLES or i.role not in PRESS_ROLES or id(i) in inner:
                continue
            lab = rows.get(id(i)) or \
                (_first_part(i.label) if i.role in BUTTON_ROLES | {"AXCell", "AXRow"} else i.label).strip()
            if not lab or len(lab) > 80 or lab.startswith("["):
                continue
            if box and i.w and not (box[0] - 2 <= i.center[0] <= box[0] + box[2] + 2
                                    and box[1] - 2 <= i.center[1] <= box[1] + box[3] + 2):
                continue  # scrolled out of sight
            if i.w and i.h and min(i.w, i.h) < 4:
                continue  # folded away (web pages keep rows that are scrolled out of the list as 1-px lines)
            out.append(Chat(lab, i, i.role in STRONG_ROLES))
        return out

    def _score(self, its, box, p: Plan, min_score: float) -> list:
        cands = self.targets(its, box)
        want = {"tombol": BUTTON_ROLES, "button": BUTTON_ROLES, "tab": {"AXTab", "AXRadioButton"},
                "link": {"AXLink"}, "tautan": {"AXLink"}}.get(p.what)
        if want:
            cands = [c for c in cands if c.item.role in want] or cands
        # the same name as a sidebar item and as a switch (System Settings: "Wi-Fi"): the item, never the switch
        plain = {fold(c.name) for c in cands if c.item.role not in TOGGLE_ROLES}
        if p.what not in ("tombol", "button", "opsi", "pilihan"):
            cands = [c for c in cands if c.item.role not in TOGGLE_ROLES or fold(c.name) not in plain]
        scored = score_chats(cands, p.name, min_score)
        rows, _inner = _rows(its)
        if not want and any(id(c.item) in rows for _s, c in scored):
            # a list row fits the name: loose texts elsewhere (a message saying "Galih") are not what to open
            scored = [(sc, c) for sc, c in scored if id(c.item) in rows or c.item.role != "AXStaticText"]
        return self._one_per_row(scored)

    @staticmethod
    def _one_per_row(scored: list) -> list:
        """A list row shows a title with a preview line under it ("Rapat Klien" / "isi rapat..."): both open the
        same row, so only the top line counts (and a preview is never read out as a choice)."""
        kept: list = []
        for sc, c in sorted(scored, key=lambda x: (x[1].item.y, x[1].item.x)):
            i = c.item
            if any(abs(i.x - k.item.x) <= 12 and 0 < i.y - k.item.y <= max(45.0, 2.5 * k.item.h) for _s, k in kept):
                continue
            kept.append((sc, c))
        return sorted(kept, key=lambda x: -x[0])

    def _search_box(self, its: list[Item]) -> Item | None:
        boxes = [i for i in its if i.role in FIELD_ROLES and (i.role == "AXSearchField" or SEARCH_WORD.search(i.text))]
        return min(boxes, key=lambda i: (i.y, i.x)) if boxes else None

    def _snap(self, tgt) -> tuple:
        pid = tgt[2]
        try:
            its, _how = self.sr.items(pid)
        except PermissionError:
            return ("", frozenset())
        return (self.backend.window_title(pid), frozenset(i.text for i in its[:200]))

    @staticmethod
    def _changed(a, b) -> bool:
        return a[0] != b[0] or len(a[1] ^ b[1]) >= 2

    # -- running a plan --
    def run(self, p: Plan, allow_risky: bool = False) -> "str | Confirm":
        try:
            if p.kind == "pick":
                return self._pick(p.index)
            tgt = p.target or (self._bring(p.app) if p.app else self._front())
            if tgt is None:
                return "ERROR: tidak ada aplikasi yang terbuka di layar"
            if tgt[1] == WA_BID:
                return "ERROR: untuk WhatsApp pakai whatsapp_open_chat"
            if p.kind == "scroll":
                return self._scroll(tgt, p.down)
            if p.kind == "tab":
                return self._tab(tgt, p.name)
            if tgt[1] == FINDER_BID and p.verb == "open":
                return self._finder(p.name, p.what)
            if p.kind == "search":
                return self._search(tgt, p)
            return self._press_named(tgt, p, allow_risky)
        except (PermissionError, RuntimeError, ToolDenied, ValueError) as e:
            return f"ERROR: {e}"

    def _press_named(self, tgt, p: Plan, allow_risky: bool):
        if p.seen and p.target is tgt:
            its, box, got = p.seen
            kind = "one"
        else:
            its, box = self._read(tgt)
            kind, got = decide(self._score(its, box, p, OPEN_MIN), p.name)
        if kind == "none" and not p.weak:
            sb = self._search_box(its)
            if sb is not None and fold(tgt[0]) not in NO_SEARCH_APPS and not self._is_terminal(tgt):
                found = self._type_search(tgt, sb, p.name)
                if isinstance(found, str):
                    return found
                its, box = found
                kind, got = decide(self._score(its, box, p, FIND_MIN), p.name)
        if kind == "none" and p.verb == "press" and self.acts is not None:
            menu = self._menu(tgt, p.name, allow_risky)
            if menu is not None:
                return menu
        if kind == "none":
            return f"ERROR: Inem tidak menemukan {say_name(p.name)} di layar {tgt[0]}"
        if kind == "many":
            return self._ask_which(p.verb, tgt, got, p.name)
        return self.press(tgt, got[0], p.verb, allow_risky)

    def risk(self, tgt, hit: Chat) -> str | None:
        if DANGER_RE.search(hit.name):
            return "Tombol itu bisa mengirim, menghapus, membeli, atau menutup sesuatu"
        if hit.item.role in TOGGLE_ROLES:
            return "Itu sakelar/pilihan, jadi menekannya mengubah pengaturan"
        return None

    def press(self, tgt, hit: Chat, verb: str = "open", allow_risky: bool = False) -> "str | Confirm":
        app, lab = tgt[0], hit.name
        why = None if allow_risky else self.risk(tgt, hit)
        if why:
            return Confirm(f"Inem akan menekan '{lab}' di {app}. {why}. Lanjut?",
                           lambda: self.press(tgt, hit, verb, True))
        before = self._snap(tgt)
        how = self.backend.press(hit.item)
        self.sr._dbg(f"pressed {lab!r} by {how or 'nothing'} at {hit.item.center}")
        if not how:
            return f"ERROR: Inem tidak bisa menekan {lab} di {app}"
        self.note_app(app)
        self.last_hits = []
        self.sleep(self.wait)
        if self._changed(before, self._snap(tgt)):
            return f"OK: {lab} sudah Inem {'buka' if verb == 'open' else 'klik'} di {app}."
        opener = getattr(self.backend, "open_item", None)
        if verb == "open" and hit.item.role in LIST_ROLES and opener and opener(hit.item):
            self.sleep(self.wait)
            if self._changed(before, self._snap(tgt)):
                return f"OK: {lab} sudah Inem buka di {app}."
        return f"OK: {lab} sudah Inem tekan di {app}, tapi tampilannya belum terlihat berubah."

    def _ask_which(self, verb, tgt, got: list[Chat], name: str) -> str:
        self.last_hits, self.last_hits_at = [(verb, tgt, c) for c in got], self.clock()
        listed = "; ".join(f"{i}. {c.name}" for i, c in enumerate(got, 1))
        return f"OK: ada {len(got)} yang mirip {say_name(name)} di {tgt[0]}: {listed}. Yang mana, Master?"

    def _pick(self, index: int) -> "str | Confirm":
        if not self.recent_hits():
            return "ERROR: belum ada pilihan yang Inem sebutkan"
        hits = self.last_hits
        if index > len(hits) or index < -1:
            return f"ERROR: pilihannya cuma ada {len(hits)}"
        verb, tgt, hit = hits[index - 1] if index > 0 else hits[-1]
        if isinstance(hit.item.ref, str) and hit.item.ref.startswith("finder:"):
            return self._finder_open(hit.item.ref[7:], hit.name)
        return self.press(tgt, hit, verb)

    @staticmethod
    def _is_terminal(tgt) -> bool:
        return fold(tgt[0]) in TERMINALS or "terminal" in fold(tgt[0])

    # -- the app's own search box --
    def _focus_ok(self, pid: int, sb: Item) -> bool:
        f = self.backend.focused(pid)
        ok = f is not None and f.role in FIELD_ROLES and abs(f.center[0] - sb.center[0]) <= 40 \
            and abs(f.center[1] - sb.center[1]) <= 30
        self.sr._dbg(f"search box focus: {f.role if f else None} at {f.center if f else None}, typing allowed: {ok}")
        return ok

    def _type_search(self, tgt, sb: Item, q: str) -> "tuple | str":
        """Type q into the app's search box: only with the keyboard focus surely in that box. (items, box) or ERROR."""
        name, bid, pid = tgt
        if not self.backend.ax_trusted():
            self.backend.ask_ax()
            raise PermissionError("macOS belum memberi Inem izin mengontrol aplikasi (System & App Protection "
                                  "Override / Accessibility)")
        if not (self.backend.focus(sb) and (self.sleep(0.25) or self._focus_ok(pid, sb))):
            if not (sb.w and self.backend.click(*sb.center) and (self.sleep(0.3) or self._focus_ok(pid, sb))):
                return f"ERROR: Inem tidak bisa menaruh kursor di kolom pencarian {name}"
        setv = getattr(self.backend, "set_value", None)
        if sb.raw and not (setv and setv(sb, "")):
            self.run_osa(KEYS, bid, "a", "cmd")  # typing then replaces the selected text
        self.run_osa(TYPE, bid, q)
        self.sleep(self.search_wait)
        its, box = self._read(tgt)
        now = self._search_box(its)
        if now is not None and fold(now.raw) != fold(q):
            if not (setv and setv(now, q)):
                return f"ERROR: kolom pencarian {name} tidak mau diisi dengan benar"
            self.sleep(self.search_wait)
            its, box = self._read(tgt)
        self.note_app(name)
        rect = now or sb
        its = [i for i in its if not (rect.x <= i.center[0] <= rect.x + rect.w and rect.y <= i.center[1] <= rect.y + rect.h)]
        return its, box

    def _search(self, tgt, p: Plan) -> str:
        its, box = self._read(tgt)
        sb = self._search_box(its)
        if sb is None or self._is_terminal(tgt):
            return f"ERROR: Inem tidak menemukan kolom pencarian di {tgt[0]}"
        found = self._type_search(tgt, sb, p.name)
        if isinstance(found, str):
            return found
        its, box = found
        scored = self._score(its, box, p, FIND_MIN)
        if not scored:
            return f"OK: Inem sudah mencari '{p.name}' di {tgt[0]}; hasilnya tampil di layar."
        got = sorted((c for _s, c in scored[:5]), key=lambda c: (c.item.y, c.item.x))
        self.last_hits, self.last_hits_at = [("open", tgt, c) for c in got], self.clock()
        listed = "; ".join(f"{i}. {c.name}" for i, c in enumerate(got, 1))
        return f"OK: hasil pencarian '{p.name}' di {tgt[0]}: {listed}. Mau Inem buka yang mana?"

    # -- menus, scrolling, tabs --
    def _menu(self, tgt, name: str, allow_risky: bool):
        try:
            r = self.acts.resolve_menu(tgt[0], name)
        except Exception:
            return None
        if isinstance(r, str):
            return None
        path, enabled = r
        if not enabled:
            return f"ERROR: menu {' > '.join(path)} sedang nonaktif"
        label = " > ".join(path)
        if not allow_risky and DANGER_RE.search(label):
            return Confirm(f"Inem akan memilih menu {label} di {tgt[0]}. Ini bisa menutup atau menghapus sesuatu. "
                           "Lanjut?", lambda: self.acts.click_menu(tgt[0], label))
        return self.acts.click_menu(tgt[0], label)

    def _scroll(self, tgt, down: bool) -> str:
        self._check(tgt)
        box = self.backend.window_box(tgt[2])
        if not box or not self.backend.ax_trusted():
            raise PermissionError("macOS belum memberi Inem izin mengontrol aplikasi (System & App Protection "
                                  "Override / Accessibility)")
        x, y = box[0] + box[2] / 2, box[1] + box[3] * 0.55
        if not self.backend.scroll(x, y, -10 if down else 10):
            return f"ERROR: Inem tidak bisa menggulir {tgt[0]}"
        self.note_app(tgt[0])
        return f"OK: {tgt[0]} sudah Inem gulir ke {'bawah' if down else 'atas'}."

    def _tab(self, tgt, name: str) -> str:
        canon = resolve_app(tgt[0])
        try:
            tabs = self.acts.tabs(canon) if self.acts is not None else []
        except (RuntimeError, PermissionError) as e:
            self.sr._dbg(f"tab list of {canon} failed: {e}")
            tabs = []
        self.sr._dbg(f"tab list of {canon}: {len(tabs)} tabs")
        cands = [Chat(title or url, Item("tab", title or url, 0, 100 * k, ref=(w, t)), True)
                 for k, (w, t, title, url) in enumerate(tabs)]
        kind, got = decide(score_chats(cands, name, FIND_MIN), name)
        if kind == "none":
            want = fold(name)
            got = [c for c in cands if want and want in fold(c.name)][:1]
            kind = "one" if got else "none"
        if kind == "none":
            return self._tab_strip(tgt, canon, name) or f"ERROR: tidak ada tab {say_name(name)} di {canon}"
        hit = got[0]
        self.acts.switch_to(canon, *hit.item.ref)
        self.note_app(tgt[0])
        return f"OK: pindah ke tab {hit.name} di {canon}."

    def _tab_strip(self, tgt, canon: str, name: str) -> str | None:
        """The tabs as the window shows them (Chrome: radio buttons such as "Telegram - Pinned"), for when the
        browser's scripting lists no such tab (live 2026-12-23: a pinned Telegram tab)."""
        its, box = self._read(tgt)
        cands = [c for c in self.targets(its, box) if c.item.role in ("AXTab", "AXRadioButton")]
        kind, got = decide(score_chats(cands, name, FIND_MIN), name)
        if kind != "one" or not self.backend.press(got[0].item):
            return None
        self.note_app(tgt[0])
        return f"OK: pindah ke tab {got[0].name.split(' - ')[0]} di {canon}."

    # -- Finder, by its own scripting --
    def _finder_dir(self) -> str:
        try:
            return self.run_osa(FINDER_DIR).strip()
        except (RuntimeError, PermissionError):
            return ""

    def _finder_hits(self, name: str, min_score: float) -> tuple[list, str]:
        cur = self._finder_dir()
        cands, k = [], 0
        if cur:
            if self.policy is not None:
                self.policy.check_read(cur)
            for n in sorted(os.listdir(cur))[:3000]:
                if not n.startswith("."):
                    cands.append(Chat(n, Item("finder", n, 0, 100 * k, ref="finder:" + os.path.join(cur, n)), True))
                    k += 1
        for n, path in PLACES.items():
            cands.append(Chat(n.title(), Item("finder", n, 0, 100 * (10000 + k), ref="finder:" +
                                              os.path.expanduser(path)), False))
            k += 1
        scored = score_chats(cands, name, min_score)
        best: dict[str, tuple] = {}
        for sc, c in scored:  # a place and the same folder shown: one
            best.setdefault(os.path.realpath(c.item.ref[7:]), (sc, c))
        return sorted(best.values(), key=lambda x: -x[0]), cur

    def _finder(self, name: str, what: str = "") -> str:
        hits, cur = self._finder_hits(name, OPEN_MIN)
        kind, got = decide(hits, name)
        where = os.path.basename(cur.rstrip("/")) if cur else "Finder"
        if kind == "none":
            return f"ERROR: tidak ada {what or 'folder atau file'} bernama {say_name(name)} di {where}"
        if kind == "many":
            tgt = ("Finder", FINDER_BID, 0)
            self.last_hits, self.last_hits_at = [("open", tgt, c) for c in got], self.clock()
            listed = "; ".join(f"{i}. {c.name}" for i, c in enumerate(got, 1))
            return f"OK: ada {len(got)} yang mirip {say_name(name)} di {where}: {listed}. Yang mana, Master?"
        return self._finder_open(got[0].item.ref[7:], got[0].name)

    def _finder_open(self, path: str, label: str) -> str:
        real = Path(self.policy.check_read(path)) if self.policy is not None else Path(path)
        if CLOUD_RE.search(str(real)):
            raise ToolDenied(f"{label} ada di cloud; Master melarang Inem menyentuh file cloud")
        self.note_app("Finder")
        self.last_hits = []
        if real.is_dir() and real.suffix != ".app":
            self.run_osa(FINDER_GO, str(real))
            return f"OK: folder {label} sudah Inem buka di Finder."
        subprocess.run(["open", str(real)], check=True, timeout=20, capture_output=True)
        return f"OK: {label} sudah Inem buka."


# ---- tools for the model --------------------------------------------------------------------------------------
def make_onscreen_tools(ui: AppScreen) -> list[Tool]:
    def plan_of(a, verb: str) -> Plan:
        return Plan("press", name=str(a.get("name") or "").strip(), app=str(a.get("app") or "").strip(),
                    verb="open" if verb == "open" else "press")

    def v_name(a):
        if not str(a.get("name") or "").strip():
            raise ValueError("nama yang mau ditekan kosong")

    def c_press(a):
        """Read the screen first: a risky button or a switch is only pressed after Master's OK."""
        p = plan_of(a, "open" if a.get("open", True) else "press")
        try:
            tgt = ui._bring(p.app) if p.app else ui._front()
            if tgt is None or tgt[1] in (WA_BID, FINDER_BID):
                return None
            its, box = ui._read(tgt)
            kind, got = decide(ui._score(its, box, p, OPEN_MIN), p.name)
        except Exception:
            return None
        why = ui.risk(tgt, got[0]) if kind == "one" else None
        return f"Inem akan menekan '{got[0].name}' di {tgt[0]}. {why}. Lanjut?" if why else None

    def press(a):
        r = ui.run(plan_of(a, "open" if a.get("open", True) else "press"), allow_risky=True)
        return r.run() if isinstance(r, Confirm) else r

    def v_query(a):
        if not str(a.get("query") or "").strip():
            raise ValueError("kata kunci kosong")

    def search(a):
        r = ui.run(Plan("search", name=str(a.get("query") or "").strip(), app=str(a.get("app") or "").strip()))
        return r if isinstance(r, str) else r.run()

    return [
        Tool("screen_press",
             "Tekan/buka sesuatu yang TAMPIL di jendela aplikasi Mac (tombol, item daftar, catatan, folder, halaman, "
             "tab, menu samping, link) berdasarkan teksnya; ejaan tidak harus persis. Jika tidak tampil, Inem "
             "mencarinya lewat kolom pencarian aplikasi itu. Pakai untuk 'buka X' / 'klik X' di aplikasi yang sedang "
             "terbuka (untuk chat WhatsApp pakai whatsapp_open_chat).",
             params(["name"], name=s("teks/nama item yang ditekan, tanpa kata 'tombol'/'folder'"),
                    app=s("nama aplikasi (kosong = aplikasi paling depan)"),
                    open={"type": "boolean", "description": "true = buka (default), false = cukup klik sekali"}),
             press, validate=v_name, confirm=c_press),
        Tool("app_search",
             "Ketik kata kunci di kolom pencarian sebuah aplikasi Mac (mis. Notes, Mail, Music, System Settings) lalu "
             "laporkan hasil yang tampil. Bukan untuk mencari di internet.",
             params(["query", "app"], query=s("kata yang dicari"), app=s("nama aplikasi")),
             search, validate=v_query),
        Tool("screen_scroll", "Gulir (scroll) jendela aplikasi yang sedang terbuka ke bawah atau ke atas.",
             params(["direction"], direction={"type": "string", "enum": ["bawah", "atas"]},
                    app=s("nama aplikasi (kosong = paling depan)")),
             lambda a: ui.run(Plan("scroll", app=str(a.get("app") or ""), down=a.get("direction") != "atas"))),
    ]
