"""Morning briefing: "Inem, selamat pagi" (the first time in the morning) or "Inem, briefing pagi" (any time).

One short spoken overview, collected in parallel (each part on its own; a part that fails or is not set up is left
out): the date, the weather (Open-Meteo, only the city's name / its coordinates are sent), today's calendar events
(macOS Calendar), Inem's reminders for today, Notion tasks due today or late, and who sent messages (Notification
Center, the same reader as "ada notifikasi apa?", names only). No model needed.
"""
from __future__ import annotations

import datetime as dt
import re
import time
from concurrent.futures import ThreadPoolExecutor, wait
from typing import Callable

HARI = ["Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"]
BULAN = ["Januari", "Februari", "Maret", "April", "Mei", "Juni", "Juli", "Agustus", "September", "Oktober",
         "November", "Desember"]
WMO = {0: "cerah", 1: "cerah berawan", 2: "berawan", 3: "mendung", 45: "berkabut", 48: "berkabut",
       51: "gerimis ringan", 53: "gerimis", 55: "gerimis lebat", 56: "gerimis", 57: "gerimis",
       61: "hujan ringan", 63: "hujan sedang", 65: "hujan lebat", 66: "hujan", 67: "hujan lebat",
       71: "bersalju", 73: "bersalju", 75: "bersalju", 77: "bersalju",
       80: "hujan ringan sesekali", 81: "hujan sesekali", 82: "hujan lebat sesekali", 85: "bersalju", 86: "bersalju",
       95: "hujan disertai petir", 96: "hujan petir disertai es", 99: "hujan petir disertai es"}
UA = "MbakInem/1.0 (local personal assistant)"


def salam(now: dt.datetime) -> str:
    h = now.hour
    return "Selamat pagi" if 4 <= h < 11 else "Selamat siang" if h < 15 else "Selamat sore" if h < 18 \
        else "Selamat malam"


def tanggal(d: dt.date) -> str:
    return f"{HARI[d.weekday()]}, {d.day} {BULAN[d.month - 1]} {d.year}"


def daftar(items: list[str]) -> str:
    """['a'] -> 'a'; ['a', 'b'] -> 'a dan b'; ['a', 'b', 'c'] -> 'a, b, dan c'."""
    items = [i for i in items if i]
    if len(items) <= 2:
        return " dan ".join(items)
    return ", ".join(items[:-1]) + ", dan " + items[-1]


# ---- weather --------------------------------------------------------------------------------------------------
class Weather:
    """Today's weather for one city from Open-Meteo (free, no account). `get(url, params) -> json` is injectable."""

    def __init__(self, city: str, country: str = "ID", get: Callable[[str, dict], object] | None = None,
                 timeout: float = 8.0):
        self.city, self.country, self.timeout = city.strip(), (country or "").strip(), timeout
        self._get = get or self._http
        self._place: tuple[str, float, float] | None = None

    def _http(self, url: str, params: dict):
        import httpx
        r = httpx.get(url, params=params, headers={"User-Agent": UA}, timeout=self.timeout)
        r.raise_for_status()
        return r.json()

    def place(self) -> tuple[str, float, float] | None:
        if self._place is None:
            p = {"name": self.city, "count": 1, "language": "id", "format": "json"}
            if self.country:
                p["countryCode"] = self.country
            res = (self._get("https://geocoding-api.open-meteo.com/v1/search", p) or {}).get("results") or []
            if not res:
                return None
            self._place = (res[0].get("name") or self.city, float(res[0]["latitude"]), float(res[0]["longitude"]))
        return self._place

    def today(self) -> str | None:
        pl = self.place()
        if pl is None:
            return f"Kota {self.city} tidak ditemukan untuk cuaca."
        name, lat, lon = pl
        d = self._get("https://api.open-meteo.com/v1/forecast", {
            "latitude": lat, "longitude": lon, "timezone": "auto", "forecast_days": 1,
            "current": "temperature_2m,weather_code",
            "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max"}) or {}
        day = d.get("daily") or {}
        try:
            code, lo, hi = day["weather_code"][0], day["temperature_2m_min"][0], day["temperature_2m_max"][0]
        except (KeyError, IndexError, TypeError):
            return None
        out = f"Cuaca {name} hari ini {WMO.get(int(code), 'berawan')}, {round(lo)} sampai {round(hi)} derajat"
        rain = (day.get("precipitation_probability_max") or [None])[0]
        if rain is not None and rain >= 40:
            out += f", kemungkinan hujan {round(rain)} persen"
        cur = (d.get("current") or {}).get("temperature_2m")
        if cur is not None:
            out += f". Sekarang {round(cur)} derajat"
        return out + "."


# ---- the parts ------------------------------------------------------------------------------------------------
def _hhmm(t: dt.datetime) -> str:
    return f"{t:%H.%M}"


def calendar_part(cal, now: dt.datetime, max_items: int = 6) -> str:
    if getattr(cal, "needs_permission", lambda: False)():
        return "Kalender belum bisa Inem baca: bilang \"jadwalku hari ini\" sekali, lalu klik Izinkan."
    day0 = dt.datetime.combine(now.date(), dt.time())
    events = cal.events(day0, day0 + dt.timedelta(days=1))
    if not events:
        return "Tidak ada jadwal di kalender hari ini."
    said = []
    for e in events[:max_items]:
        if e.all_day:
            said.append(f"{e.title} sepanjang hari")
        elif e.start < now <= e.end:
            said.append(f"{e.title} yang sedang berlangsung sampai jam {_hhmm(e.end)}")
        else:
            said.append(f"jam {_hhmm(e.start)} {e.title}")
    more = f", dan {len(events) - max_items} lainnya" if len(events) > max_items else ""
    n = len(events)
    return f"Ada {n} jadwal di kalender hari ini: " + daftar(said) + more + "."


def reminders_part(store, now: dt.datetime, max_items: int = 5) -> str | None:
    today = [r for r in store.pending() if r.due.date() == now.date() and r.due >= now - dt.timedelta(minutes=1)]
    if not today:
        return None
    today.sort(key=lambda r: r.due)
    said = [f"jam {_hhmm(r.due)} {r.text}" for r in today[:max_items]]
    more = f", dan {len(today) - max_items} lainnya" if len(today) > max_items else ""
    return "Pengingat hari ini: " + daftar(said) + more + "."


def notion_part(tasks, now: dt.datetime, max_items: int = 4) -> str | None:
    open_ = tasks.open_tasks(cache_s=60)
    today = [t for t in open_ if t.due == now.date()]
    late = [t for t in open_ if t.due and t.due < now.date()]
    if not today and not late:
        return "Di Notion tidak ada tugas untuk hari ini."
    out = []
    if today:
        names = [(f"{t.title} jam {t.at:%H.%M}" if t.at else t.title) for t in today[:max_items]]
        more = f", dan {len(today) - max_items} lainnya" if len(today) > max_items else ""
        out.append(f"{len(today)} tugas untuk hari ini: " + daftar(names) + more)
    if late:
        names = [t.title for t in late[:max_items]]
        more = f", dan {len(late) - max_items} lainnya" if len(late) > max_items else ""
        out.append(f"{len(late)} tugas yang sudah lewat tenggatnya: " + daftar(names) + more)
    return "Di Notion ada " + "; lalu ".join(out) + "."


def messages_part(reader, max_names: int = 4) -> str:
    from .notifications import _who
    notifs = reader.read()
    if not notifs:
        return "Belum ada pesan baru."
    names: list[str] = []
    for n in notifs:
        who = f"grup {_who(n.group)}" if n.group else _who(n.sender) or n.app
        if who not in names:
            names.append(who)
    shown = names[:max_names]
    rest = len(names) - len(shown)
    who = daftar(shown + ([f"{rest} lainnya"] if rest else []))
    return (f"Ada {len(notifs)} pesan baru, dari {who}. Bilang \"baca notifikasi\" kalau mau Inem bacakan."
            if len(notifs) > 1 else f"Ada 1 pesan baru, dari {who}.")


# ---- the briefing ---------------------------------------------------------------------------------------------
class Briefing:
    def __init__(self, weather: Weather | None = None, calendar=None, reminders=None, notion=None, notifs=None,
                 clock: Callable[[], dt.datetime] = dt.datetime.now, timeout_s: float = 12.0,
                 log: Callable[[str], None] = print):
        self.weather, self.calendar, self.reminders, self.notion, self.notifs = \
            weather, calendar, reminders, notion, notifs
        self.clock, self.timeout_s, self.log = clock, timeout_s, log

    def parts(self, now: dt.datetime) -> list[tuple[str, Callable[[], str | None]]]:
        out = []
        if self.weather is not None:
            out.append(("cuaca", self.weather.today))
        if self.calendar is not None:
            out.append(("kalender", lambda: calendar_part(self.calendar, now)))
        if self.reminders is not None:
            out.append(("pengingat", lambda: reminders_part(self.reminders, now)))
        if self.notion is not None:
            out.append(("notion", lambda: notion_part(self.notion, now)))
        if self.notifs is not None:
            out.append(("pesan", lambda: messages_part(self.notifs)))
        return out

    def compose(self, greet: bool = True) -> str:
        now = self.clock()
        t0 = time.monotonic()
        parts = self.parts(now)
        said: dict[str, str | None] = {}
        ex = ThreadPoolExecutor(max_workers=max(1, len(parts)), thread_name_prefix="inem-briefing")
        futs = {ex.submit(fn): name for name, fn in parts}
        done, _late = wait(futs, timeout=self.timeout_s)
        ex.shutdown(wait=False)  # a part still busy finishes on its own; she does not wait for it
        for f, name in futs.items():
            if f not in done:
                self.log(f"briefing: {name} took too long, left out")
                continue
            try:
                said[name] = f.result()
            except Exception as e:  # not set up, no permission, no internet: leave that part out
                self.log(f"briefing: {name} left out ({type(e).__name__}: {e})")
        self.log(f"briefing: {', '.join(k for k, v in said.items() if v) or 'nothing'} in "
                 f"{time.monotonic() - t0:.1f}s")
        lines = [f"{salam(now)}, Master." if greet else "", f"Hari ini {tanggal(now.date())}."]
        lines += [said[name] for name, _fn in parts if said.get(name)]
        lines.append("Semangat hari ini, Master!" if now.hour < 15 else "Semangat, Master!")
        return " ".join(x for x in lines if x)


# ---- "selamat pagi" / "briefing pagi" ---------------------------------------------------------------------------
_EXPLICIT = re.compile(
    r"^(?:tolong\s+|coba\s+)?(?:(?:kasih|beri(?:kan)?|minta|bacakan|bacain|mulai|buatkan)\s+)?(?:aku\s+|saya\s+)?"
    r"(?:briefing|brifing|breafing|briefieng|ringkasan\s+(?:pagi|hari\s+ini)|rangkuman\s+(?:pagi|hari\s+ini)|"
    r"laporan\s+pagi)(?:\s+(?:pagi|hari\s+ini|harian|nya|dong|ya|sekarang|aja|saja|lagi))*$"
    r"|^(?:hari\s+ini\s+)?ada\s+apa\s+(?:saja\s+|aja\s+)?(?:untukku\s+|buat\s+aku\s+)?hari\s+ini$", re.I)
_GREETING = re.compile(r"^(?:selamat\s+|met\s+)?pagi(?:\s+(?:juga|semua))?(?:\s+master)?$", re.I)


def _clean(text: str) -> str:
    t = re.sub(r"[.,!?~]+", " ", (text or "").lower())
    t = re.sub(r"\s+", " ", t).strip()
    t = re.sub(r"^(?:halo\s+|hai\s+)?(?:mbak\s+|mba\s+)?inem\s*", "", t)
    t = re.sub(r"\s+(?:mbak\s+|mba\s+)?inem$", "", t)
    return t.strip()


def match(text: str) -> str | None:
    """'explicit' (briefing asked for) | 'greeting' ("selamat pagi": a briefing the first time in the morning)."""
    t = _clean(text)
    if _EXPLICIT.match(t):
        return "explicit"
    if _GREETING.match(t):
        return "greeting"
    return None
