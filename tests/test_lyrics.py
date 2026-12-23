"""The song playing and its lyrics for the small window: LRC lines, the LRCLIB lookup (faked, never the internet),
what the window shows as the song goes on, and "tampilkan / sembunyikan lirik". The lyrics here are made up."""
import time

import pytest

from conftest import FakeLLM
from inem.agent.core import Agent
from inem.music.lyrics import LrcLib, NowPlaying, _clean_title, from_notification, match, parse_lrc
from inem.tools.base import ToolRegistry

LRC = """[ar:Inem]
[00:05.00] Pagi datang pelan-pelan
[00:09.50] Kopi hangat di tangan
[00:14.00]
[00:18.25] Jalan kecil penuh cahaya
[00:22.00][01:02.00] Kita pulang bersama
"""


class FakeDb:
    """lrclib.net as far as these tests go: /get knows one song, /search knows another."""
    def __init__(self, get=None, search=None, fail=False):
        self.calls, self.get_ans, self.search_ans, self.fail = [], get, search, fail

    def __call__(self, url, params):
        self.calls.append((url.rsplit("/", 1)[1], dict(params)))
        if self.fail:
            raise OSError("no internet")
        if url.endswith("/get"):
            return (200, self.get_ans) if self.get_ans else (404, None)
        return 200, self.search_ans or []


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def song(lrc=LRC, **kw):
    return dict({"trackName": "Pagi", "artistName": "Inem", "duration": 70.0, "instrumental": False,
                 "plainLyrics": "", "syncedLyrics": lrc}, **kw)


# ---- lyrics -------------------------------------------------------------------------------------------------------
def test_lrc_lines_in_time_order():
    got = parse_lrc(LRC)
    assert got[0] == (5.0, "Pagi datang pelan-pelan") and got[2] == (14.0, "")
    assert (62.0, "Kita pulang bersama") in got and [t for t, _ in got] == sorted(t for t, _ in got)


def test_found_by_title_artist_album_and_length():
    db = FakeDb(get=song())
    ly = LrcLib(db).find("Pagi", "Inem, Budi", "Album Pagi", 70.4)
    assert ly.synced and ly.lines[0] == (5.0, "Pagi datang pelan-pelan")
    assert db.calls == [("get", {"track_name": "Pagi", "artist_name": "Inem", "album_name": "Album Pagi",
                                 "duration": 70})]


def test_search_when_the_exact_entry_is_missing():
    far, near_plain, near_synced = song(duration=200.0), song(lrc="", plainLyrics="satu\ndua"), song(duration=71.0)
    db = FakeDb(search=[far, near_plain, near_synced])
    ly = LrcLib(db).find("Pagi - Remastered 2011", "Inem", "", 70)
    assert db.calls[1] == ("search", {"track_name": "Pagi", "artist_name": "Inem"})
    assert ly.synced  # the time-stamped one first, within 5 s of the song's length


def test_plain_instrumental_and_missing():
    assert LrcLib(FakeDb(get=song(lrc="", plainLyrics="satu\ndua"))).find("Pagi", "Inem").lines == [(None, "satu"),
                                                                                                  (None, "dua")]
    assert LrcLib(FakeDb(get=song(lrc="", instrumental=True))).find("Pagi", "Inem").instrumental
    assert LrcLib(FakeDb()).find("Tidak Ada", "Siapa") is None


@pytest.mark.parametrize("title,clean", [("Song - Remastered 2011", "Song"), ("Song (feat. Budi)", "Song"),
                                         ("Song - Live at Home", "Song"), ("Satu - Dua", "Satu - Dua")])
def test_titles_as_lyrics_databases_name_them(title, clean):
    assert _clean_title(title) == clean


# ---- what plays -------------------------------------------------------------------------------------------------
def test_player_notifications():
    sp = from_notification("Spotify", {"Player State": "Playing", "Name": "Pagi", "Artist": "Inem", "Album": "A",
                                       "Duration": 70000, "Playback Position": 12.5, "Track ID": "spotify:track:1"})
    assert sp == {"app": "Spotify", "state": "playing", "title": "Pagi", "artist": "Inem", "album": "A",
                  "duration": 70.0, "position": 12.5}
    mu = from_notification("Music", {"Player State": "Paused", "Name": "Pagi", "Artist": "Inem", "Total Time": 70000})
    assert mu["state"] == "paused" and mu["duration"] == 70.0 and "position" not in mu
    assert from_notification("Spotify", {"Player State": "Playing", "Name": "Iklan",
                                         "Track ID": "spotify:ad:123"})["state"] == "stopped"


def playing(db=None, clock=None, **kw):
    clock = clock or Clock()
    np = NowPlaying(LrcLib(db or FakeDb(get=song())), clock=clock, fetch_in_background=False, **kw)
    np.update("Spotify", "playing", "Pagi", "Inem", "A", 70.0, position=0.0)
    return np, clock


def test_the_line_being_sung_follows_the_music():
    np, clock = playing()
    assert np.view()["lines"][0] == ("♪", "now")  # before the first line
    clock.t += 10
    v = np.view()
    assert v["title"] == "Pagi" and v["artist"] == "Inem" and v["app"] == "Spotify"
    assert v["lines"][:2] == [("Pagi datang pelan-pelan", "past"), ("Kopi hangat di tangan", "now")]
    assert v["lines"][2] == ("♪", "next")  # an empty line is a pause in the singing
    np.update("Spotify", "playing", "Pagi", "Inem", "A", 70.0, position=63.0)  # Master skipped ahead
    assert [t for t, k in np.view()["lines"] if k == "now"] == ["Kita pulang bersama"]


def test_pause_freezes_then_the_window_goes():
    np, clock = playing(hide_after_pause_s=8)
    clock.t += 10
    np.update("Spotify", "paused")
    clock.t += 5
    assert np.view()["paused"] and np.position() == pytest.approx(10)
    clock.t += 4
    assert np.view() is None
    np.update("Spotify", "playing")
    assert np.view() is not None and np.position() == pytest.approx(10)


def test_a_song_found_paused_is_not_shown():
    np = NowPlaying(LrcLib(FakeDb(get=song())), clock=Clock(), fetch_in_background=False)
    np.update("Spotify", "paused", "Pagi", "Inem", "A", 70.0, position=30.0)
    assert np.view() is None
    np.update("Spotify", "playing")
    assert np.view() is not None


def test_another_player_pausing_does_not_touch_the_song():
    np, clock = playing()
    np.update("Music", "paused")
    assert np.state == "playing" and np.track.app == "Spotify"


def test_close_hides_this_song_only():
    np, _ = playing()
    np.close_current()
    assert np.view() is None
    np.update("Spotify", "playing", "Lagu Lain", "Inem", "A", 60.0, position=0.0)
    assert np.view()["title"] == "Lagu Lain"


def test_hide_and_show():
    np, _ = playing()
    np.hide()
    assert np.view() is None
    np.show()
    assert np.view() is not None
    assert NowPlaying(LrcLib(FakeDb()), auto_show=False).mode == "off"


def test_what_the_window_says_without_lyrics():
    assert playing(FakeDb())[0].view()["note"] == "Lirik lagu ini tidak ditemukan"
    np, _ = playing(FakeDb(fail=True))
    assert np.view()["note"] == "Lirik tidak bisa diambil (internet?)"
    np.source = LrcLib(FakeDb(get=song()))
    np.show()  # asked again: the internet may be back
    assert np.view()["lines"]
    unsynced = FakeDb(get=song(lrc="", plainLyrics="\n".join(f"baris {k}" for k in range(10))))
    np2, clock = playing(unsynced)
    clock.t += 35  # half way through 70 s
    v = np2.view()
    assert ("baris 5", "now") in v["lines"] and "perkiraan" in v["note"]


def test_lyrics_are_looked_up_in_the_background():
    db = FakeDb(get=song())
    slow = LrcLib(lambda u, p: (time.sleep(0.2), db(u, p))[1])
    np = NowPlaying(slow)
    np.update("Spotify", "playing", "Pagi", "Inem", "A", 70.0, position=10.0)
    assert np.view()["note"] == "Mencari lirik…"
    for _ in range(50):
        time.sleep(0.02)
        if np.view()["lines"]:
            break
    assert np.view()["lines"]


def test_spotify_already_playing_when_inem_starts():
    from types import SimpleNamespace
    np = NowPlaying(LrcLib(FakeDb(get=song())), fetch_in_background=False)
    st = SimpleNamespace(state="playing", name="Pagi", artist="Inem", album="A", duration_s=70.0, position_s=20.0)
    np.start(lambda: st, every_s=0.01, idle_s=0.01)
    for _ in range(100):
        if np.track is not None:
            break
        time.sleep(0.01)
    np.stop()
    assert np.track.title == "Pagi" and np.attached and np.position() >= 20.0


# ---- by voice -------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("text,want", [
    ("Inem, tampilkan lirik", "show"), ("tampilkan lirik lagu ini dong", "show"), ("lihat liriknya", "show"),
    ("munculkan lirik", "show"), ("liriknya mana", "show"), ("sembunyikan lirik", "hide"),
    ("tutup jendela lirik", "hide"), ("matikan lirik dulu", "hide"),
    ("putar lagu tulus", None), ("lirik lagu ini tentang apa?", None), ("nyanyi dong", None),
])
def test_lyrics_commands(text, want):
    assert match(text) == want


def _agent(cfg, clock, np):
    reg = ToolRegistry()
    reg.lyrics = np
    return Agent(cfg, FakeLLM(["(model tidak boleh dipanggil)"]), "persona", clock=clock, tools=reg)


def test_show_and_hide_by_voice(cfg, clock):
    np, _ = playing()
    np.attached = True
    np.hide()
    agent = _agent(cfg, clock, np)
    assert list(agent.handle("Inem, tampilkan lirik", "voice"))[-1].text == \
        "Nggih, Master, lirik Pagi Inem tampilkan."
    assert np.mode == "auto"
    assert list(agent.handle("Inem, sembunyikan lirik", "voice"))[-1].text.startswith(
        "Nggih, Master, jendela liriknya Inem sembunyikan.")
    assert np.mode == "off" and agent.llm.calls == []


def test_no_window_outside_the_menu_bar_app(cfg, clock):
    agent = _agent(cfg, clock, NowPlaying(LrcLib(FakeDb())))
    assert list(agent.handle("Inem, tampilkan lirik", "voice"))[-1].text == \
        "Jendela lirik hanya ada di aplikasi menu bar Mbak Inem, Master."
