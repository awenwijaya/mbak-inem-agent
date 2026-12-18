"""Fast path: clear music commands are recognised in code and run at once, without the model.

"pause lagunya", "lagu berikutnya", "kecilkan volume", "lagu apa ini?", "putar lagu Dan Sheila on 7".
Anything vague ("putar lagu yang enak buat kerja") returns None and goes to the model as usual.
Returns (method, kwargs) for SpotifyService.
"""
from __future__ import annotations

import re

M = r"(?:lagu|lagunya|musik|musiknya|music|spotify|spotifynya)"
_LEAD = re.compile(r"^(?:(?:tolong|coba|mohon|please|pls|mbak|mba|inem|dong|ya|yuk|ayo|bisa|bisakah|minta)\s+)+")
_TAIL = re.compile(r"(?:\s+(?:dong|ya|yah|deh|sih|nih|please|pls|inem|mbak inem|master|sekarang|aja|saja|dulu))+$")

_PAUSE = [rf"^(?:pause|jeda|jedain|stop|setop|hentikan|berhentikan|matikan|matiin)(?:kan)?\s+(?:dulu\s+)?{M}(?:\s+ini)?$",
          rf"^{M}\s+(?:di)?(?:pause|jeda|stop|setop|matikan|matiin|hentikan)(?:kan)?$",
          r"^(?:pause|jeda)$"]
_RESUME = [rf"^(?:lanjut|lanjutkan|lanjutin|resume|play|putar|puter|puterin|putarkan|nyalakan|nyalain|mainkan|setel)"
           rf"\s+(?:lagi\s+)?{M}(?:\s+lagi)?$",
           rf"^{M}\s+(?:di)?(?:lanjut|lanjutkan|lanjutin|play|putar|nyalakan)(?:\s+lagi)?$",
           r"^(?:resume|lanjutkan musiknya|play lagi)$"]
_NEXT = [rf"^(?:{M}\s+)?(?:next|skip|selanjutnya|berikutnya)(?:\s+{M})?$",
         rf"^(?:ganti|lewati|lewatin|skip|next)\s+{M}(?:\s+(?:ini|berikutnya|selanjutnya|lain|yang lain))?$",
         rf"^(?:putar|puterin|putarkan|mainkan|setel)\s+{M}\s+(?:berikutnya|selanjutnya)$"]
_PREV = [rf"^(?:{M}\s+)?(?:previous|sebelumnya)$",
         rf"^(?:putar|puterin|putarkan|mainkan|setel|kembali\s+ke|balik\s+ke)\s+{M}\s+(?:sebelumnya|yang\s+tadi)$"]
_RESTART = [rf"^(?:ulangi|ulang|ulangin|putar\s+ulang|puter\s+ulang)\s+{M}(?:\s+(?:ini|dari\s+awal))?$",
            rf"^{M}\s+(?:ini\s+)?(?:diulang|ulang\s+dari\s+awal)$"]
_NOW = [r"^(?:ini\s+)?(?:lagu|judul\s+lagu)\s+(?:apa|apaan)(?:\s+(?:ini|nih|sih|yang\s+lagi\s+diputar))?$",
        r"^(?:lagu\s+)?apa\s+(?:judul\s+)?(?:lagu|lagunya)(?:\s+ini)?$",
        r"^judul(?:\s+lagu)?nya\s+apa$",
        r"^siapa\s+(?:penyanyinya|yang\s+(?:nyanyi|menyanyi|menyanyikan))(?:\s+lagu\s+ini)?$",
        r"^lagu\s+apa\s+yang\s+(?:sedang\s+|lagi\s+)?(?:diputar|main|bunyi)$",
        r"^(?:what\s+song\s+is\s+this|what's\s+playing)$"]
_LIKE = [rf"^(?:like|sukai|simpan|tambahkan|masukkan)\s+(?:{M}|lagu\s+ini)(?:\s+ini)?"
         r"(?:\s+ke\s+(?:liked\s+songs|lagu\s+(?:yang\s+)?(?:disukai|favorit)|favorit))?$"]
_SHUF_ON = [r"^(?:nyalakan|nyalain|aktifkan|hidupkan|pakai)\s+shuffle$", r"^shuffle(?:\s+(?:on|nyala))?$",
            rf"^(?:acak|acakin)\s+{M}$"]
_SHUF_OFF = [r"^(?:matikan|matiin|nonaktifkan)\s+shuffle$", r"^shuffle\s+(?:off|mati)$"]
_REP_ON = [r"^(?:nyalakan|nyalain|aktifkan)\s+repeat$", r"^repeat(?:\s+on)?$"]
_REP_OFF = [r"^(?:matikan|matiin)\s+repeat$", r"^repeat\s+off$"]

_TARGET = rf"(?:volume(?:nya)?(?:\s+{M})?|suara\s+{M}|{M})"
_LOUD = re.compile(rf"^(?:besarkan|besarin|gedein|gedhein|keraskan|kerasin|naikkan|naikin|kencengin|kencangkan)"
                   rf"\s+{_TARGET}(?:\s+(?:sedikit|dikit|lagi))*(?:\s+(?P<n>\d{{1,3}}))?$")
_SOFT = re.compile(rf"^(?:kecilkan|kecilin|pelankan|pelanin|turunkan|turunin|lirihkan)"
                   rf"\s+{_TARGET}(?:\s+(?:sedikit|dikit|lagi))*(?:\s+(?P<n>\d{{1,3}}))?$")
_VOL_SET = re.compile(rf"^(?:(?:atur|set|ubah|ganti|jadikan|bikin)\s+)?volume(?:nya)?(?:\s+{M})?"
                      r"\s+(?:jadi\s+|ke\s+|menjadi\s+)?(?P<n>\d{1,3})(?:\s*(?:persen|%))?$")

_VAGUE = re.compile(r"\b(?:yang|tadi|kemarin|biasa|cocok|enak|santai|sedih|semangat|random|acak|apa\s+saja|apa\s+aja|"
                    r"bebas|terserah|sesuatu|buat|untuk|kayak|seperti|mirip|mood|bagus|populer|hits|terbaru)\b")
_PLAY = re.compile(r"^(?:putar|puterin|putarin|putarkan|setel|setelin|mainkan|play)\s+(?P<rest>.+)$")
_QUEUE = re.compile(r"^(?:tambahkan|tambahin|masukkan|masukin)\s+(?:lagu\s+)?(?P<q>.+?)\s+ke\s+(?:antrean|antrian|queue)$"
                    r"|^(?:antrikan|antriin)\s+(?:lagu\s+)?(?P<q2>.+)$")
_LIKED = re.compile(r"^(?:liked\s+songs|lagu(?:-lagu)?\s+(?:yang\s+)?(?:aku|saya|gue|master)\s+(?:suka|sukai)|"
                    r"lagu(?:-lagu)?\s+(?:favorit|kesukaan)(?:ku|\s+(?:aku|saya|master))?)$")
_SPOTIFY_SUFFIX = re.compile(r"\s+(?:di|pakai|pake|lewat|dari)\s+spotify$")
_GENERIC = re.compile(r"^(?:lagu|lagunya|lagu-lagu|lagu2|musik|musiknya|music|spotify|sesuatu)$")
_BY = re.compile(r"\s+(?:dari|oleh|by|punya|nya)\s+")


def normalize(text: str) -> str:
    t = re.sub(r"[.,!?¿\"“”]+", " ", (text or "").lower())
    t = re.sub(r"\s+", " ", t).strip()
    prev = None
    while prev != t:
        prev, t = t, _TAIL.sub("", _LEAD.sub("", t)).strip()
    return t


def _any(pats, t) -> bool:
    return any(re.match(p, t) for p in pats)


def _play_args(rest: str) -> tuple[str, dict] | None:
    spotify = bool(_SPOTIFY_SUFFIX.search(rest))
    rest = _SPOTIFY_SUFFIX.sub("", rest).strip()
    if _GENERIC.match(rest):  # "putar lagu di spotify", "setel musik": just play, no title to search
        return "control", {"action": "resume"}
    if _LIKED.match(rest):
        return "play", {"kind": "liked"}
    m = re.match(r"^(?P<k>lagu-lagu|lagu2|lagunya|lagu|album|playlist(?:ku|\s+(?:aku|saya|master))?|musik)\s+(?P<q>.+)$",
                 rest)
    if m:
        k, q = m["k"], m["q"].strip()
    elif spotify:
        k, q = "lagu", rest
    else:
        return None  # "putar video ..." etc: not clearly music
    if not q or _VAGUE.search(q) or q in ("ini", "itu", "lagi", "berikutnya", "sebelumnya", "selanjutnya"):
        return None
    if k in ("lagu-lagu", "lagu2", "lagunya"):
        kind = "artis"
    elif k.startswith("playlist"):
        kind = "playlist_saya" if k != "playlist" else "playlist"
        q = re.sub(r"^(?:ku|aku|saya|master)\s+", "", q)
    elif k == "album":
        kind = "album"
    else:
        kind = "lagu"
    q = _BY.sub(" ", f" {q} ").strip()
    return ("play", {"query": q, "kind": kind}) if q else None


def match(text: str) -> tuple[str, dict] | None:
    t = normalize(text)
    if not t or len(t) > 120:
        return None
    for pats, action in ((_PAUSE, "pause"), (_NEXT, "next"), (_PREV, "previous"), (_RESTART, "restart"),
                         (_RESUME, "resume"), (_SHUF_ON, "shuffle_on"), (_SHUF_OFF, "shuffle_off"),
                         (_REP_ON, "repeat_on"), (_REP_OFF, "repeat_off"), (_LIKE, "like")):
        if _any(pats, t):
            return "control", {"action": action}
    if _any(_NOW, t):
        return "now_playing", {}
    for rx, action in ((_LOUD, "louder"), (_SOFT, "softer"), (_VOL_SET, "volume")):
        m = rx.match(t)
        if m:
            n = m.group("n")
            return "control", {"action": action, "value": int(n) if n else None}
    m = _QUEUE.match(t)
    if m:
        q = _BY.sub(" ", f" {(m['q'] or m['q2']).strip()} ").strip()
        if q and not _VAGUE.search(q):
            return "play", {"query": q, "kind": "lagu", "queue": True}
        return None
    m = _PLAY.match(t)
    if m:
        return _play_args(m["rest"])
    return None
