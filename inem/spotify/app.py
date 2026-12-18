"""The Spotify desktop app on this Mac, driven by AppleScript (local, no account or internet needed).

Also `Ducker`: turns the music down while Inem listens or speaks, and back up afterwards.
"""
from __future__ import annotations

import subprocess
import threading
import time
from dataclasses import dataclass
from typing import Callable

from ..tools.apps import osascript

STATE_SCRIPT = """
if application "Spotify" is not running then return "NOT_RUNNING"
tell application "Spotify"
    set out to (player state as text) & tab & (sound volume as text) & tab & (shuffling as text) & tab & (repeating as text)
    try
        set t to current track
        set out to out & tab & (name of t) & tab & (artist of t) & tab & (album of t) & tab & (spotify url of t) & tab & ((duration of t) as text) & tab & ((player position) as text)
    end try
    return out
end tell
"""

PLAY_URI_SCRIPT = """
on run argv
    tell application "Spotify"
        if (count of argv) > 1 then
            play track (item 1 of argv) in context (item 2 of argv)
        else
            play track (item 1 of argv)
        end if
    end tell
end run
"""


def _num(s: str) -> float:
    try:
        return float(s.strip().replace(",", "."))  # AppleScript writes reals with the locale's decimal comma
    except ValueError:
        return 0.0


@dataclass
class PlayerState:
    state: str  # playing | paused | stopped
    volume: int
    shuffle: bool
    repeat: bool
    name: str = ""
    artist: str = ""
    album: str = ""
    uri: str = ""
    duration_s: float = 0.0
    position_s: float = 0.0

    @property
    def playing(self) -> bool:
        return self.state == "playing"

    @classmethod
    def parse(cls, out: str) -> "PlayerState | None":
        if not out or out == "NOT_RUNNING":
            return None
        f = out.split("\t")
        st = cls(f[0], int(_num(f[1])), f[2] == "true", f[3] == "true")
        if len(f) >= 10:
            st.name, st.artist, st.album, st.uri = f[4], f[5], f[6], f[7]
            dur = _num(f[8])
            st.duration_s = dur / 1000 if dur > 10000 else dur  # Spotify reports milliseconds despite its dictionary
            st.position_s = _num(f[9])
        return st


def mmss(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 60}.{s % 60:02d}"


class SpotifyApp:
    """Thin AppleScript wrapper. `run` is injectable so tests never touch the real app."""

    def __init__(self, run: Callable[..., str] = osascript, launcher: Callable[[list[str]], None] | None = None,
                 sleep: Callable[[float], None] = time.sleep):
        self.run = run
        self.launcher = launcher or (lambda cmd: subprocess.run(cmd, check=True, timeout=20))
        self.sleep = sleep

    def running(self) -> bool:
        return self.run('return application "Spotify" is running') == "true"

    def state(self) -> PlayerState | None:
        return PlayerState.parse(self.run(STATE_SCRIPT))

    def _tell(self, cmd: str):
        self.run(f'tell application "Spotify" to {cmd}')

    def launch(self, wait_s: float = 12.0) -> bool:
        """Open Spotify in the background (no window in front) and wait until it answers."""
        if self.running():
            return True
        self.launcher(["open", "-g", "-a", "Spotify"])
        t = 0.0
        while t < wait_s:
            self.sleep(0.5)
            t += 0.5
            if self.running():
                self.sleep(2.0)  # the player needs a moment after the process appears
                return True
        return False

    def play(self):
        self._tell("play")

    def pause(self):
        self._tell("pause")

    def next(self):
        self._tell("next track")

    def previous(self):
        self._tell("previous track")

    def restart(self):
        self._tell("set player position to 0")

    def set_volume(self, v: int):
        """Spotify stores N-1 for most values (set 93 → reads 92): read back and correct once, so ducking and
        restoring never makes the volume creep down."""
        v = max(0, min(100, int(v)))
        self._tell(f"set sound volume to {v}")
        try:
            got = int(self.run('tell application "Spotify" to return sound volume'))
        except (ValueError, TypeError):
            return
        if got != v:
            self._tell(f"set sound volume to {max(0, min(100, v + (v - got)))}")

    def set_shuffle(self, on: bool):
        self._tell(f"set shuffling to {'true' if on else 'false'}")

    def set_repeat(self, on: bool):
        self._tell(f"set repeating to {'true' if on else 'false'}")

    def play_uri(self, uri: str, context: str | None = None):
        self.run(PLAY_URI_SCRIPT, *([uri, context] if context else [uri]))

    def open_uri(self, uri: str):
        self.launcher(["open", uri])


class Ducker:
    """Music down while Inem is ACTIVE (listening/speaking), back to Master's volume afterwards.

    Only a volume Inem set herself is put back: if Master changed it meanwhile, it is left alone.
    """

    def __init__(self, app: SpotifyApp, level: int = 25):
        self.app, self.level = app, int(level)
        self.saved: int | None = None  # Master's volume while ducked
        self._set_to: int | None = None
        self.music_ran = False  # a music command ran in this reply: Inem listens briefly for a follow-up
        self.release_pending = False  # Master asked for a new volume: let him hear it once Inem finished speaking
        self._active = False
        self._lock = threading.Lock()

    @property
    def enabled(self) -> bool:
        return self.level > 0

    @property
    def ducked(self) -> bool:
        return self.saved is not None

    def duck(self):
        if not self.enabled:
            return
        with self._lock:
            if self.saved is not None:
                return
            try:
                st = self.app.state()
                if not st or not st.playing or st.volume <= self.level:
                    return
                self.app.set_volume(self.level)
                self.saved, self._set_to = st.volume, self.level
            except Exception:
                pass

    def restore(self):
        with self._lock:
            if self.saved is None:
                return
            saved, self.saved = self.saved, None
            try:
                st = self.app.state()
                if st and self._set_to is not None and abs(st.volume - self._set_to) <= 2:
                    self.app.set_volume(saved)
            except Exception:
                pass

    def update(self, active: bool):
        """Called when Inem's state changes: ACTIVE/speaking → duck, STANDBY → restore."""
        if active == self._active:
            return
        self._active = active
        if active:
            self.duck()
        else:
            self.restore()

    def base_volume(self, current: int) -> int:
        """The volume Master hears normally (not the ducked one)."""
        return self.saved if self.saved is not None else current

    def set_volume(self, v: int):
        """Master asked for a volume: while ducked it applies once Inem has finished her reply."""
        v = max(0, min(100, int(v)))
        with self._lock:
            if self.saved is not None:
                self.saved = v
                self.release_pending = True
                return
        self.app.set_volume(v)

    def hold(self):
        """Music just (re)started while Inem is ACTIVE: turn it down now, not after her reply."""
        if self._active:
            self.duck()

    def music_command(self):
        self.music_ran = True

    def after_reply(self, active: bool = False) -> bool:
        """Inem finished a reply. Returns True if a music command ran in it.

        Music Inem just started (or skipped to) stays turned down while she is still ACTIVE, so Master's next
        command isn't drowned by the song; it gets Master's volume back when she goes to STANDBY. Only a volume
        command is applied right away, so Master hears the new volume.
        """
        ran, release = self.music_ran, self.release_pending
        self.music_ran = self.release_pending = False
        if release:
            self.restore()
        elif ran and active:
            self.duck()
        return ran
