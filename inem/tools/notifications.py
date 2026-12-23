"""Inem reads Master's notifications: only those from messaging apps (WhatsApp, Messages, Telegram...) and Chrome's
notifications from WhatsApp Web / Telegram Web, and only as a short summary ("3 dari Budi, terakhir: ...").

macOS keeps no notification list that an app may read without Full Disk Access, so Inem reads what Notification
Center shows, through Accessibility (the permission she already has): she opens the panel (the clock in the menu
bar), reads the notifications in it, and closes it again. Nothing is stored: the summary is made and spoken."""
from __future__ import annotations

import os
import re
import sys
import time
from dataclasses import dataclass, field

from .base import Tool, params
from .screen import fold

NC_BID = "com.apple.notificationcenterui"
CC_BID = "com.apple.controlcenter"
MENUBAR_BID = "com.apple.MenuBarAgent"  # macOS 27: owns the clock and the other menu extras

# app name as Notification Center shows it (folded) -> how Inem says it
MESSAGING = {
    "whatsapp": "WhatsApp", "messages": "Messages", "pesan": "Messages", "imessage": "Messages",
    "telegram": "Telegram", "telegram desktop": "Telegram", "signal": "Signal", "line": "LINE",
    "messenger": "Messenger", "slack": "Slack", "discord": "Discord", "microsoft teams": "Teams", "teams": "Teams",
    "wechat": "WeChat", "viber": "Viber", "skype": "Skype", "facetime": "FaceTime",
}
BROWSERS = {"google chrome": "Chrome", "chrome": "Chrome"}
# Chrome shows the site a notification comes from: only these count as messaging
WEB_MESSAGING = {"web.whatsapp.com": "WhatsApp Web", "whatsapp.com": "WhatsApp Web",
                 "web.telegram.org": "Telegram Web", "telegram.org": "Telegram Web"}

UI_WORDS = {"clear", "close", "clear all", "options", "show less", "show more", "notification center", "today",
            "yesterday", "now", "edit widgets", "hapus", "tutup", "pilihan", "tampilkan lebih sedikit"}
_MORE = re.compile(r"^(\d+)\s+(?:more\s+)?(?:notifications?|notifikasi)(?:\s+lainnya|\s+more)?$", re.I)
_TIME = re.compile(r"^(now|sekarang|\d{1,2}[:.]\d{2}(\s?[ap]m)?|\d+\s?(m|h|d|w|min|mnt|jam|hari)( ago| lalu)?|"
                   r"yesterday|kemarin|today|hari ini|(mon|tue|wed|thu|fri|sat|sun)\w*)$", re.I)


@dataclass
class Node:
    """One element of Notification Center's Accessibility tree, flattened."""
    depth: int
    role: str
    subrole: str = ""
    desc: str = ""
    title: str = ""
    value: str = ""
    ident: str = ""
    actions: tuple = ()
    x: float = 0.0
    y: float = 0.0
    w: float = 0.0
    h: float = 0.0
    ref: object = field(default=None, repr=False)

    @property
    def text(self) -> str:
        return (self.value or self.title or self.desc).strip()


@dataclass
class Notif:
    app: str          # "WhatsApp", "Telegram Web", ...
    sender: str       # the notification's title: who wrote (WhatsApp: the person, also in a group)
    body: str = ""    # the message as shown ("" when only the site is shown: Chrome)
    group: str = ""   # the subtitle: WhatsApp puts the group's name there
    more: int = 0     # a collapsed stack: how many more under this one (never said out loud)


class MacNotifications:
    """Notification Center through Accessibility. The panel is opened by pressing the clock in the menu bar."""

    def __init__(self, debug: bool | None = None):
        self.debug = bool(os.environ.get("INEM_SCREEN_DEBUG")) if debug is None else debug

    @staticmethod
    def _pid(bid: str) -> int | None:
        from AppKit import NSRunningApplication
        for a in NSRunningApplication.runningApplicationsWithBundleIdentifier_(bid) or []:
            return int(a.processIdentifier())
        return None

    @staticmethod
    def _get(el, name):
        import ApplicationServices as AS
        err, v = AS.AXUIElementCopyAttributeValue(el, name, None)
        return v if err == 0 else None

    def trusted(self) -> bool:
        import ApplicationServices as AS
        return bool(AS.AXIsProcessTrusted())

    def _windows(self) -> list:
        import ApplicationServices as AS
        pid = self._pid(NC_BID)
        if pid is None:
            return []
        app = AS.AXUIElementCreateApplication(pid)
        AS.AXUIElementSetMessagingTimeout(app, 1.5)
        return list(self._get(app, "AXWindows") or [])

    def nodes(self, max_nodes: int = 3000) -> list[Node]:
        from .screen import MacBackend
        out: list[Node] = []
        stack = [(w, 0) for w in reversed(self._windows())]
        while stack and len(out) < max_nodes:
            el, d = stack.pop()
            import ApplicationServices as AS
            err, acts = AS.AXUIElementCopyActionNames(el, None)
            n = Node(d, str(self._get(el, "AXRole") or ""), str(self._get(el, "AXSubrole") or ""),
                     _s(self._get(el, "AXDescription")), _s(self._get(el, "AXTitle")), _s(self._get(el, "AXValue")),
                     _s(self._get(el, "AXIdentifier")), tuple(str(a) for a in (acts or [])) if err == 0 else (),
                     *MacBackend._geom(el), ref=el)
            out.append(n)
            kids = self._get(el, "AXChildren") or []
            stack.extend((k, d + 1) for k in reversed(list(kids)))
        if self.debug:
            print(f"[notif] {len(out)} nodes in {len(self._windows())} windows", file=sys.stderr, flush=True)
            for n in out:
                acts = ",".join(a.split("\n")[0].removeprefix("Name:") for a in n.actions)
                print(f"[notif] {'  ' * n.depth}{n.role} sub={n.subrole} id={n.ident[:24]} acts={acts} "
                      f"y={n.y:.0f} h={n.h:.0f} d={_mask(n.desc)!r} t={_mask(n.title)!r} v={_mask(n.value)!r}",
                      file=sys.stderr, flush=True)
        return out

    def panel_open(self) -> bool:
        """The panel (not a passing banner) is on screen: a Notification Center window as tall as most screens."""
        from .screen import MacBackend
        return any(MacBackend._geom(w)[3] >= 400 for w in self._windows())

    def _clock(self):
        """The clock in the menu bar (pressing it opens Notification Center). macOS 27 moved the menu extras from
        Control Center to MenuBarAgent, so it is found by what sits at the right end of the menu bar."""
        import ApplicationServices as AS
        from AppKit import NSScreen
        sw = AS.AXUIElementCreateSystemWide()
        scr = NSScreen.screens()[0].frame()  # the main display: Accessibility coordinates start at its top-left
        for dx in range(12, 420, 20):
            err, el = AS.AXUIElementCopyElementAtPosition(sw, float(scr.origin.x + scr.size.width - dx), 6.0, None)
            if err == 0 and el is not None and "clock" in _s(self._get(el, "AXIdentifier")).lower():
                return el
        for bid in (MENUBAR_BID, CC_BID):  # older macOS: the extras menu bar of Control Center
            pid = self._pid(bid)
            bar = self._get(AS.AXUIElementCreateApplication(pid), "AXExtrasMenuBar") if pid else None
            for it in list(self._get(bar, "AXChildren") or []) if bar is not None else []:
                if "clock" in _s(self._get(it, "AXIdentifier")).lower():
                    return it
        return None

    def toggle_panel(self) -> bool:
        import ApplicationServices as AS
        clock = self._clock()
        if clock is None:
            if self.debug:
                print("[notif] clock not found in the menu bar", file=sys.stderr, flush=True)
            return False
        return AS.AXUIElementPerformAction(clock, "AXPress") == 0

    def press(self, node: Node, action: str = "AXPress") -> bool:
        import ApplicationServices as AS
        return node.ref is not None and AS.AXUIElementPerformAction(node.ref, action) == 0


def _s(v) -> str:
    return str(v) if v is not None and (isinstance(v, str) or type(v).__name__.endswith("String")) else ""


def _mask(t: str) -> str:
    """For the debug log: app names, UI words and times stay, every other word is masked (message contents)."""
    keep = set(MESSAGING) | set(BROWSERS) | set(WEB_MESSAGING) | UI_WORDS | {
        "more", "notifications", "notification", "google", "chrome", "web", "ago", "stacked", "earlier", "time",
        "sensitive", "lalu", "lainnya", "notifikasi", "web whatsapp com", "web telegram org"}
    return " ".join(w if fold(w) in keep or _TIME.match(w) or not re.search(r"\w", w) else re.sub(r"\w", "x", w)
                    for w in (t or "").split())


# ---- from the tree to notifications ---------------------------------------------------------------------------
# macOS 27 (Dec 2026): every notification is an AXGroup, subrole AXNotificationCenterBanner / ...Alert /
# ...BannerStack (several of one app or chat, folded: only the newest shows), described "App, title, [subtitle,]
# body, [stacked], [time]", with static texts identified title / subtitle / body. Chrome's own: "Google Chrome,
# <sender>, web.whatsapp.com, ...". Older notifications hide behind a button "12 more notifications".
def _app_of(app: str, texts: list[str]) -> str | None:
    """How Inem names the app when the notification is from a messaging app or a messaging site in Chrome."""
    f = fold(app)
    if f in MESSAGING:
        return MESSAGING[f]
    if f in BROWSERS:
        joined = " ".join(texts).lower()
        return next((name for site, name in WEB_MESSAGING.items() if site in joined), None)
    return None


def parse(nodes: list[Node]) -> list[Notif]:
    out: list[Notif] = []
    i = 0
    while i < len(nodes):
        n = nodes[i]
        if not n.subrole.startswith("AXNotificationCenter"):
            i += 1
            continue
        j = i + 1
        while j < len(nodes) and nodes[j].depth > n.depth:
            j += 1
        kids = nodes[i + 1:j]
        part = {k.ident: re.sub(r"\s+", " ", k.text).strip() for k in kids if k.ident in ("title", "subtitle", "body")}
        fields = [re.sub(r"[\u200e\u200f\u202a-\u202e\u2066-\u2069]", "", f).strip() for f in n.desc.split(",")]
        app_name = fields[0] if fields else ""
        if not part and len(fields) >= 3:  # no identified texts: the description alone
            part = {"title": fields[1], "body": fields[2]}
        texts = [v for v in part.values() if v]
        app = _app_of(app_name, texts + fields[1:])
        i = j
        if app is None or not part.get("title"):
            continue
        def own(k):  # Chrome shows the site where the message would be: that is not the message
            v = part.get(k, "")
            return "" if any(site in v.lower() for site in WEB_MESSAGING) else v
        stacked = n.subrole.endswith("Stack") or "stacked" in (f.lower() for f in fields)
        out.append(Notif(app, part["title"], own("body"), own("subtitle"), more=1 if stacked else 0))
    return out


def history_button(nodes: list[Node]) -> Node | None:
    return next((n for n in nodes if n.ident == "AXShowHistoryButton" or _MORE.match(n.desc or "")), None)


_CODE6 = re.compile(r"(?<!\w)(?<!\d[.,])\d(?:[\s-]?\d){5,7}(?!\w)(?![.,]\d)")  # 6-8 digits
_CODE4 = re.compile(r"(?<!\w)(?<!\d[.,])\d(?:[\s-]?\d){3,4}(?!\w)(?![.,]\d)")  # 4-5 digits, next to "kode"
_CODE_WORD = re.compile(r"\b(kode|code|otp|pin|token|verifikasi|verification|passcode|sandi)\b", re.I)


def _no_codes(text: str) -> str:
    """One-time codes (SMS from banks, logins) are never read out loud."""
    text = _CODE6.sub("[kode]", text)
    return _CODE4.sub("[kode]", text) if _CODE_WORD.search(text) else text


ORDINALS_ID = ["pertama", "kedua", "ketiga", "keempat", "kelima", "keenam", "ketujuh", "kedelapan", "kesembilan",
               "kesepuluh", "kesebelas"]
GROUP_APPS = {"WhatsApp", "Telegram", "Messages", "Signal", "LINE", "WeChat", "Viber"}
# what a message that is only a photo, a sticker... is shown as (WhatsApp in English and Indonesian)
MEDIA = [("foto", r"(?:sent an? )?(?:photo|image|foto|gambar)"), ("video", r"(?:sent an? )?video"),
         ("pesan suara", r"(?:sent an? )?(?:voice message|audio|pesan suara)"),
         ("stiker", r"(?:sent an? )?(?:sticker|stiker)"), ("GIF", r"(?:sent an? )?gif"),
         ("dokumen", r"(?:sent an? )?(?:document|dokumen)"), ("lokasi", r"(?:sent an? )?(?:live )?(?:location|lokasi)"),
         ("kontak", r"(?:sent an? )?(?:contact|kontak)")]
MEDIA_EMOJI = {"\U0001f4f7": "foto", "\U0001f5bc": "foto", "\U0001f4f9": "video", "\U0001f3a5": "video",
               "\U0001f3a4": "pesan suara", "\U0001f399": "pesan suara", "\U0001f3b5": "audio", "\U0001f4c4": "dokumen",
               "\U0001f4cd": "lokasi", "\U0001f464": "kontak"}


def ordinal(k: int) -> str:
    return ORDINALS_ID[k - 1] if 1 <= k <= len(ORDINALS_ID) else f"ke-{k}"


def summary(notifs: list[Notif], snippet_words: int = 20, max_items: int = 10) -> str:
    """One sentence per notification, newest first: "Notifikasi pertama dari aplikasi WhatsApp, Yoga mengatakan
    bahwa ...". Folded stacks are not mentioned (only the newest of a stack is shown); one-time codes are never read
    out; past max_items: "Masih ada N notifikasi pesan lainnya"."""
    if not notifs:
        return "Tidak ada notifikasi pesan di Notification Center"
    if len(notifs) == 1:
        return f"Ada 1 notifikasi pesan, dari aplikasi {notifs[0].app}: {_says(notifs[0], snippet_words)}"
    out = [f"Ada {len(notifs)} notifikasi pesan."]
    for k, n in enumerate(notifs[:max_items], 1):
        out.append(_end(f"Notifikasi {ordinal(k)} dari aplikasi {n.app}, {_says(n, snippet_words)}"))
    if len(notifs) > max_items:
        out.append(f"Masih ada {len(notifs) - max_items} notifikasi pesan lainnya.")
    return " ".join(out)


def _says(n: Notif, words: int) -> str:
    who = _who(n.sender)
    group = _plain(n.group)
    if group and fold(group) != fold(who):
        who += f" di grup {group}" if n.app in GROUP_APPS else f" di {group}"
    media, text = _media(_no_codes(n.body))
    text = _snippet(text, words)
    if media and text:
        return _end(f"{who} mengirim {media} dan mengatakan bahwa {text}")
    if media:
        return _end(f"{who} mengirim {media}")
    if text:
        return _end(f"{who} mengatakan bahwa {text}")
    return _end(f"{who} mengirim pesan")


def _media(body: str) -> tuple[str, str]:
    """("foto", caption) for a photo, ("stiker", "") for a sticker, ("", text) for a plain message."""
    kind = next((k for e, k in MEDIA_EMOJI.items() if body.lstrip().startswith(e)), "")
    text = _plain(body)
    for name, pat in MEDIA:
        if re.fullmatch(pat, text.lower().strip(" .")):
            return name, ""
    if kind and kind != "audio" and re.fullmatch(dict(MEDIA).get(kind, "$^"), text.lower().strip(" .") or "x"):
        return kind, ""
    return kind, text


def _end(t: str) -> str:
    t = t.rstrip()
    return t if t.endswith((".", "?", "!", "…", "...")) else t + "."


def _plain(text: str) -> str:
    """As it is spoken: no emoji (macOS would say "camera") and no invisible marks."""
    import unicodedata
    return re.sub(r"\s+", " ", "".join(c for c in (text or "") if unicodedata.category(c) not in ("So", "Sk", "Cf", "Co"))
                  ).strip()


def _snippet(body: str, words: int) -> str:
    w = _plain(body).split()
    return " ".join(w[:words]) + ("..." if len(w) > words else "") if words > 0 else ""


def _who(title: str) -> str:
    """The name as said: without WhatsApp's "~ " (an unsaved number) and without a company after " - "
    ("Yoga Prasetyo - Karya Abadi" -> "Yoga Prasetyo")."""
    name = _plain(re.sub(r"^~\s*", "", title))
    return re.sub(r"\s+-\s+[^-]{2,40}$", "", name).strip() or name or title


class NotificationReader:
    def __init__(self, backend=None, sleep=time.sleep, snippet_words: int = 20, max_items: int = 10):
        self.backend = backend or MacNotifications()
        self.sleep = sleep
        self.snippet_words = snippet_words
        self.max_items = max_items

    def read(self) -> list[Notif]:
        b = self.backend
        if not b.trusted():
            raise PermissionError("Inem belum diizinkan membaca layar (Accessibility / System & App Protection "
                                  "Override untuk Mbak Inem)")
        opened = False
        if not b.panel_open():
            if not b.toggle_panel():
                raise RuntimeError("Notification Center tidak bisa dibuka")
            opened = True
            for _ in range(10):
                self.sleep(0.15)
                if b.panel_open():
                    break
            self.sleep(0.3)  # the list fills in a moment after the panel slides in
        try:
            nodes = b.nodes()
            more = history_button(nodes)
            if more is not None and b.press(more):  # "12 more notifications": the older ones too
                self.sleep(0.5)
                nodes = b.nodes()
            return parse(nodes)
        finally:
            if opened:
                b.toggle_panel()
                if getattr(b, "debug", False):
                    self.sleep(0.4)
                    print(f"[notif] panel closed again: {not b.panel_open()}", file=sys.stderr, flush=True)

    def report(self) -> str:
        return "OK: " + summary(self.read(), self.snippet_words, self.max_items)


def make_notification_tools(reader: NotificationReader) -> list[Tool]:
    def run(a):
        try:
            return reader.report()
        except (PermissionError, RuntimeError) as e:
            return f"ERROR: {e}"

    return [Tool("read_notifications",
                 "Notifikasi PESAN di Mac Master (WhatsApp, Messages, Telegram, Signal, Slack, Teams... dan "
                 "notifikasi Chrome dari WhatsApp Web / Telegram Web), satu per satu: 'Notifikasi pertama dari "
                 "aplikasi WhatsApp, Yoga mengatakan bahwa ...'. Notifikasi aplikasi lain tidak dibaca. Bacakan "
                 "apa adanya, jangan mengarang isi.",
                 params({}), run)]


# ---- "Inem, ada notifikasi apa?" without the model ------------------------------------------------------------
_ASK = re.compile(
    r"^(?:tolong\s+|coba\s+)?(?:(?:baca(?:kan|in)?|cek|lihat(?:in|kan)?|periksa|ringkas(?:kan)?|ada)\s+(?:semua\s+)?"
    r"(?:notif(?:ikasi)?|pemberitahuan)(?:\s+(?:apa|baru|terbaru|masuk|pesan|chat|dong|ya|saja|aja))*"
    r"|(?:ada\s+)?(?:notif(?:ikasi)?|pemberitahuan)\s+(?:apa|baru|terbaru|masuk)(?:\s+(?:saja|aja|dong|ya))*"
    r"|ada\s+(?:pesan|chat|wa|whatsapp|telegram)\s+(?:masuk|baru)(?:\s+(?:nggak|gak|tidak|enggak|dong|ya))*"
    r"|(?:siapa\s+(?:saja\s+|aja\s+)?yang\s+(?:kirim|ngirim|mengirim)\s+(?:pesan|chat|wa)))"
    r"\s*\??$", re.I)


def match(text: str) -> bool:
    from .screen import normalize
    t = re.sub(r"^(?:mbak\s+)?inem\s*,?\s*", "", normalize(text)).strip(" ,.!?")
    return bool(_ASK.match(t + "?") or _ASK.match(t))
