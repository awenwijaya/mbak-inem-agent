"""What the menu bar shows for a given engine state (pure functions, no AppKit, easy to test)."""
from __future__ import annotations

ACTIVITY = {"thinking": "berpikir…", "working": "mengerjakan…", "speaking": "bicara…"}
MODEL = {"ready": "🧠 Otak: siap", "starting": "🧠 Otak: sedang dinyalakan…",
         "sleeping": "🧠 Otak: istirahat (hemat memori, bangun saat dipanggil)", "down": "⚠️ Otak: server model mati"}


SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"


def spinner(s: dict, n: int) -> str:
    """The menu bar title next to the icon: a turning wheel while Inem works on a request, else nothing."""
    return SPINNER[n % len(SPINNER)] if s.get("processing") else ""


def icon_key(s: dict) -> str:
    """menubar_<key>.png: crossed-out mic when muted / typing mode, else active (color) or standby (gray)."""
    if s.get("muted") or s.get("input_mode") == "text":
        return "muted"
    return "active" if s.get("mode") == "ACTIVE" else "standby"


def status_lines(s: dict) -> tuple[str, str, str]:
    if s.get("mode") == "ACTIVE":
        act = "memproses permintaan…" if s.get("processing") and s.get("activity") != "speaking" else \
            ACTIVITY.get(s.get("activity") or "")
        if not act:
            act = "mendengar…" if s.get("hearing") else ("menunggu ketikan" if s.get("input_mode") == "text" else "mendengarkan")
        mode = f"● ACTIVE · {act}"
    else:
        mode = "○ STANDBY · panggil “Mbak Inem”"
        if s.get("activity") == "speaking":
            mode += " · bicara…"
    if s.get("pending"):
        mode += " · menunggu konfirmasi"
    if s.get("mic_open"):
        mic = "🎤 " + (s.get("mic_name") or "Mic ON")
    elif s.get("muted"):
        mic = "🔇 Mic di-mute"
    else:
        mic = "⌨️ Mode ketik · mic mati"
        if s.get("mic_fail_reason"):
            mic += f" ({s['mic_fail_reason'][:60]})"
    vid = s.get("voice_id")
    if vid == "on":
        mic += " · hanya suara Master" + (f" ({s['ignored']} lain diabaikan)" if s.get("ignored") else "")
    elif vid == "enrolling":
        mic += " · mengenali suara Master…"
    return mode, mic, MODEL.get(s.get("model_state") or "", "🧠 Otak: ?")


def bubble_seconds(text: str, minimum: float = 4.0, maximum: float = 20.0) -> float:
    return max(minimum, min(maximum, 3.0 + len(text) / 14.0))
