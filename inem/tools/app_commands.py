"""Fast path for clear in-app commands, run in code without the model (like the Spotify fast path).

"buka tab baru di chrome", "bikin dokumen word baru", "buka jendela incognito", "tutup tab ini",
"buka youtube.com di safari", "buat presentasi baru di powerpoint".
Anything else returns None and goes to the model (which has the app_* tools).
Returns (app or None = default browser, action, kwargs) for AppActions.action.
"""
from __future__ import annotations

import re

from .macapps import CATALOG, RECIPES, installed_app, resolve_app

_LEAD = re.compile(r"^(?:(?:tolong|coba|mohon|please|pls|mbak|mba|inem|dong|ya|yuk|ayo|bisa|bisakah|minta)\s+)+")
_TAIL = re.compile(r"(?:\s+(?:dong|ya|yah|deh|sih|nih|please|pls|inem|mbak inem|master|sekarang|aja|saja|dulu|"
                   r"buat aku|buat saya|untukku))+$")

V = r"(?:buka|bukain|bukakan|bikin|bikinin|bikinkan|buat|buatin|buatkan|open|tambah|tambahkan|tambahin)"
AT = r"(?:di|pada|pakai|pake|lewat|dengan|ke)"
_APP = r"(?P<app>[a-z][a-z .]{1,30}?)"
# only real web endings: "buka laporan.docx" is a file, not a website
_TLD = r"(?:com|net|org|io|ai|dev|tv|me|info|xyz|edu|gov|biz|co|us|uk|sg|my|id|co\.id|go\.id|ac\.id|or\.id|web\.id|my\.id)"
_URL = rf"(?P<url>(?:https?://)?(?:[a-z0-9-]+\.)+{_TLD}(?::\d+)?(?:/\S*)?)"
_DOC = r"(?:dokumen|document|dok|file|berkas|workbook|spreadsheet|lembar\s+kerja|presentasi|presentation|slide)"

_NEW_TAB = re.compile(rf"^{V}\s+(?:sebuah\s+|satu\s+)?tab\s+baru(?:\s+{AT}\s+{_APP})?$")
_TAB_URL = re.compile(rf"^{V}\s+(?:tab\s+baru\s+(?:ke|untuk|buka)?\s*)?{_URL}(?:\s+{AT}\s+(?:tab\s+baru\s+)?(?:di\s+)?{_APP})?$")
_NEW_WIN = re.compile(rf"^{V}\s+(?:jendela|window)\s+baru\s+{AT}\s+{_APP}$")
_PRIVATE = re.compile(rf"^{V}\s+(?:jendela|window|tab|mode)\s+(?:incognito|penyamaran|private|pribadi|rahasia)"
                      rf"(?:\s+baru)?(?:\s+{AT}\s+{_APP})?$")
_NEW_DOC = re.compile(rf"^{V}\s+{_DOC}(?:\s+kosong)?\s+baru(?:\s+{AT}\s+{_APP})$")
_NEW_DOC2 = re.compile(rf"^{V}\s+(?:{_DOC}\s+)?{_APP}\s+baru$")
_CLOSE_TAB = re.compile(rf"^tutup(?:kan|in)?\s+tab(?:\s+(?:ini|itu|yang\s+(?:ini|aktif)))?(?:\s+{AT}\s+{_APP})?$")
# "buka google chrome", "tolong bukain spotify", "jalankan aplikasi terminal": open an installed app
_OPEN_APP = re.compile(r"^(?:buka|bukain|bukakan|jalankan|jalanin|nyalakan|nyalain|open|launch)\s+"
                       r"(?:aplikasi\s+|app\s+)?(?P<app>[a-z0-9][a-z0-9 .+&-]{1,30})$")
_RELOAD = re.compile(rf"^(?:reload|refresh|muat\s+ulang|segarkan)(?:\s+(?:halaman|tab|page))?(?:nya)?(?:\s+ini)?"
                     rf"(?:\s+{AT}\s+{_APP})?$")


def normalize(text: str) -> str:
    t = re.sub(r"[,!?¿\"“”]+", " ", (text or "").lower())
    t = re.sub(r"\.(?=\s|$)", " ", t)  # sentence dots, but keep the ones inside youtube.com
    t = re.sub(r"\s+", " ", t).strip()
    prev = None
    while prev != t:
        prev, t = t, _TAIL.sub("", _LEAD.sub("", t)).strip()
    return t


def _app_with(name: str | None, action: str, browser_default: bool) -> tuple[str | None] | None:
    """(canonical app,) when the app supports the action; (None,) = default browser; None = no match."""
    if not name:
        return (None,) if browser_default else None
    canon = resolve_app(name)
    if canon is None or action not in RECIPES[CATALOG[canon][0]]:
        return None
    return (canon,)


def match(text: str) -> tuple[str | None, str, dict] | None:
    t = normalize(text)
    if not t or len(t) > 120:
        return None
    m = _TAB_URL.match(t)  # before _NEW_TAB: "tab baru ke tokopedia.com" names a site, not an app
    if m:
        a = _app_with(m.group("app"), "new_tab", browser_default=True)
        return (a[0], "new_tab", {"url": m.group("url")}) if a else None
    for rx, action in ((_NEW_TAB, "new_tab"), (_PRIVATE, "private_window"), (_NEW_WIN, "new_window"),
                       (_CLOSE_TAB, "close_tab"), (_RELOAD, "reload")):
        m = rx.match(t)
        if m:
            a = _app_with(m.group("app"), action, browser_default=action != "new_window")
            return (a[0], action, {}) if a else None
    for rx in (_NEW_DOC, _NEW_DOC2):
        m = rx.match(t)
        if m:
            a = _app_with(m.group("app"), "new_document", browser_default=False)
            return (a[0], "new_document", {}) if a else None
    m = _OPEN_APP.match(t)
    if m:  # only an app that is clearly installed; anything else ("buka file laporan") goes to the model
        app = installed_app(m.group("app"))
        if not app:
            return None
        # "buka bluetooth" -> "Bluetooth File Exchange" is only a guess: the caller lets an item on screen win
        return (app, "open_app", {} if installed_app(m.group("app"), exact=True) else {"guess": True})
    return None
