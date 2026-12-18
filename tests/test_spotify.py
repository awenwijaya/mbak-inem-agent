"""Spotify: fast-path phrases, service logic, ducking, Web API client, agent integration. Never touches real Spotify."""
import json
import threading
import urllib.parse
import urllib.request

import httpx
import pytest

from inem.agent.core import ACTIVE, Agent
from inem.spotify import commands as C
from inem.spotify.api import NotLoggedIn, SpotifyAPI, SpotifyError, login, pkce_pair
from inem.spotify.app import Ducker, PlayerState, SpotifyApp
from inem.spotify.service import SpotifyService, best_name_match
from inem.tools import build_registry
from conftest import FakeLLM


# ---- a fake Spotify desktop app (the AppleScript runner is replaced) -----------------------------
class FakeSpotify:
    def __init__(self, running=True, state="playing", volume=70, uri="spotify:track:a1", name="Dan", artist="Sheila On 7"):
        self.is_running, self.st, self.volume = running, state, volume
        self.uri, self.name, self.artist, self.album = uri, name, artist, "Kisah Klasik"
        self.position, self.shuffle, self.repeat = 30.0, False, False
        self.calls, self.launched, self.opened = [], 0, []
        self.off_by_one = True
        self.next_tracks = [("spotify:track:b2", "Sephia", "Sheila On 7")]

    def launcher(self, cmd):
        if cmd[:2] == ["open", "-g"]:
            self.launched += 1
            self.is_running = True
        else:
            self.opened.append(cmd[-1])

    def run(self, script, *args):
        self.calls.append((script.strip(), args))
        if script == 'tell application "Spotify" to return sound volume':
            return str(self.volume)
        if script.startswith('return application "Spotify" is running'):
            return "true" if self.is_running else "false"
        if "NOT_RUNNING" in script:
            if not self.is_running:
                return "NOT_RUNNING"
            base = f"{self.st}\t{self.volume}\t{str(self.shuffle).lower()}\t{str(self.repeat).lower()}"
            if not self.uri:
                return base
            pos = str(self.position).replace(".", ",")  # Indonesian locale decimal comma
            return base + f"\t{self.name}\t{self.artist}\t{self.album}\t{self.uri}\t245000\t{pos}"
        if "play track" in script:
            self.uri, self.st = args[0], "playing"
            self.name, self.artist = {"spotify:track:t9": ("Kangen", "Dewa 19")}.get(args[0], ("Lagu", "Artis"))
            self.played = args
            return ""
        cmd = script.split(" to ", 1)[-1]
        if cmd == "play":
            if self.uri:
                self.st = "playing"
        elif cmd == "pause":
            self.st = "paused"
        elif cmd == "next track":
            self.uri, self.name, self.artist = self.next_tracks.pop(0)
        elif cmd == "previous track":
            if self.position > 3:
                self.position = 0.0
            else:
                self.uri, self.name, self.artist = "spotify:track:z0", "Lapang Dada", "Sheila On 7"
        elif cmd.startswith("set sound volume to "):
            v = int(cmd.rsplit(" ", 1)[1])
            self.volume = v - 1 if self.off_by_one and 0 < v < 100 else v  # like the real app
        elif cmd.startswith("set shuffling to "):
            self.shuffle = cmd.endswith("true")
        elif cmd.startswith("set repeating to "):
            self.repeat = cmd.endswith("true")
        elif cmd.startswith("set player position"):
            self.position = 0.0
        return ""


class FakeAPI:
    def __init__(self, logged_in=True):
        self.client_id, self.logged_in = "cid", logged_in
        self.queued, self.saved, self.played = [], [], []
        self.playlists = [{"name": "Kerja Fokus", "uri": "spotify:playlist:p1"},
                          {"name": "Nostalgia 2000an", "uri": "spotify:playlist:p2"}]

    def search(self, q, kind="track", limit=5):
        self.last_search = (q, kind)
        data = {"track": [{"name": "Kangen", "uri": "spotify:track:t9", "artists": [{"name": "Dewa 19"}],
                           "album": {"uri": "spotify:album:al9"}}],
                "artist": [{"name": "Dewa 19", "uri": "spotify:artist:ar1"}],
                "album": [{"name": "Bintang Lima", "uri": "spotify:album:al9", "artists": [{"name": "Dewa 19"}]}],
                "playlist": [{"name": "Lofi Focus", "uri": "spotify:playlist:lf"}]}
        return [] if q == "tidakada" else data[kind]

    def my_playlists(self):
        return self.playlists

    def queue(self, uri, device_id=None):
        self.queued.append((uri, device_id))

    def save_to_library(self, uris):
        self.saved += uris

    def liked_tracks(self, limit=50):
        return [{"uri": "spotify:track:t9", "name": "Kangen"}, {"uri": "spotify:track:t8", "name": "Separuh Nafas"}]

    def computer_device(self):
        return "mac1"

    def play(self, uris=None, context_uri=None, device_id=None):
        self.played.append((uris, context_uri, device_id))


@pytest.fixture
def fake():
    return FakeSpotify()


def make_svc(fake, api=None, duck=25):
    app = SpotifyApp(run=fake.run, launcher=fake.launcher, sleep=lambda s: None)
    return SpotifyService(app, api if api is not None else FakeAPI(), Ducker(app, duck), sleep=lambda s: None)


# ---- fast-path phrases ------------------------------------------------------------------------------
@pytest.mark.parametrize("text,expected", [
    ("pause lagunya", ("control", {"action": "pause"})),
    ("Tolong jeda dulu musiknya ya", ("control", {"action": "pause"})),
    ("stop musik", ("control", {"action": "pause"})),
    ("lagunya dipause", ("control", {"action": "pause"})),
    ("lanjutkan lagunya", ("control", {"action": "resume"})),
    ("putar musik lagi", ("control", {"action": "resume"})),
    ("lagu berikutnya", ("control", {"action": "next"})),
    ("skip", ("control", {"action": "next"})),
    ("ganti lagu", ("control", {"action": "next"})),
    ("putar lagu selanjutnya", ("control", {"action": "next"})),
    ("lagu sebelumnya", ("control", {"action": "previous"})),
    ("ulangi lagu ini", ("control", {"action": "restart"})),
    ("kecilkan volume", ("control", {"action": "softer", "value": None})),
    ("besarkan suara musiknya sedikit", ("control", {"action": "louder", "value": None})),
    ("volume 40", ("control", {"action": "volume", "value": 40})),
    ("atur volume spotify jadi 80 persen", ("control", {"action": "volume", "value": 80})),
    ("nyalakan shuffle", ("control", {"action": "shuffle_on"})),
    ("matikan repeat", ("control", {"action": "repeat_off"})),
    ("simpan lagu ini ke liked songs", ("control", {"action": "like"})),
    ("lagu apa ini?", ("now_playing", {})),
    ("ini lagu apa sih", ("now_playing", {})),
    ("judul lagunya apa", ("now_playing", {})),
    ("putar lagu Kangen dari Dewa 19", ("play", {"query": "kangen dewa 19", "kind": "lagu"})),
    ("Mbak Inem, puterin lagu Dan Sheila on 7 dong", ("play", {"query": "dan sheila on 7", "kind": "lagu"})),
    ("putar lagu-lagu Tulus", ("play", {"query": "tulus", "kind": "artis"})),
    ("putar album Bintang Lima", ("play", {"query": "bintang lima", "kind": "album"})),
    ("putar playlistku kerja fokus", ("play", {"query": "kerja fokus", "kind": "playlist_saya"})),
    ("putar playlist nostalgia", ("play", {"query": "nostalgia", "kind": "playlist"})),
    ("putar Separuh Nafas di spotify", ("play", {"query": "separuh nafas", "kind": "lagu"})),
    ("putar lagu yang aku suka", ("play", {"kind": "liked"})),
    ("tambahkan lagu Kangen ke antrean", ("play", {"query": "kangen", "kind": "lagu", "queue": True})),
])
def test_fast_phrases(text, expected):
    assert C.match(text) == expected


@pytest.mark.parametrize("text", [
    "putar lagu yang enak buat kerja",   # vague: the model picks something
    "putar video youtube kucing",        # not music on Spotify
    "kecilkan suara",                    # could mean Inem's own voice
    "buka Safari",
    "apa kabar?",
    "aku suka lagu ini",                 # telling, not a command
    "stop",                              # handled elsewhere (standby)
    "putar lagu",                        # = resume, not a search for ''
])
def test_fast_phrases_left_to_model(text):
    m = C.match(text)
    assert m is None or m == ("control", {"action": "resume"}) and text == "putar lagu"


# ---- service ----------------------------------------------------------------------------------------
def test_state_parse_with_decimal_comma_and_ms_duration(fake):
    st = SpotifyApp(run=fake.run).state()
    assert st.playing and st.volume == 70 and st.position_s == 30.0 and st.duration_s == 245.0
    assert st.name == "Dan" and st.artist == "Sheila On 7"


def test_not_running_state_does_not_launch(fake):
    fake.is_running = False
    svc = make_svc(fake)
    assert "tidak dibuka" in svc.now_playing()
    assert svc.control("pause").startswith("OK")
    assert svc.control("next").startswith("ERROR")
    assert fake.launched == 0


def test_pause_resume_next_previous(fake):
    svc = make_svc(fake)
    assert svc.control("pause") == "OK: Musik dijeda." and fake.st == "paused"
    assert svc.control("resume").startswith("OK: Musik dilanjutkan: 'Dan'")
    assert svc.control("next") == "OK: Sekarang diputar 'Sephia' dari Sheila On 7."
    fake.position = 40.0
    r = svc.control("previous")  # first press only rewinds: Inem presses twice
    assert "Lapang Dada" in r


def test_resume_launches_spotify_in_background(fake):
    fake.is_running = False
    svc = make_svc(fake)
    assert svc.control("resume").startswith("OK")
    assert fake.launched == 1


def test_volume_relative_and_absolute(fake):
    svc = make_svc(fake)
    assert svc.control("louder") == "OK: Volume Spotify jadi 85." and fake.volume == 85
    assert svc.control("softer", 50) == "OK: Volume Spotify jadi 35."
    assert svc.control("volume", 150) == "OK: Volume Spotify jadi 100."
    assert svc.control("volume") == "OK: Volume Spotify sekarang 100."


def test_shuffle_repeat_like(fake):
    api = FakeAPI()
    svc = make_svc(fake, api)
    assert svc.control("shuffle_on") == "OK: Shuffle dinyalakan." and fake.shuffle
    assert svc.control("repeat_on").startswith("OK") and fake.repeat
    assert svc.control("like") == "OK: 'Dan' dari Sheila On 7 disimpan ke Liked Songs."
    assert api.saved == ["spotify:track:a1"]


def test_play_track_in_album_context(fake):
    svc = make_svc(fake)
    assert svc.play("kangen dewa 19", "lagu") == "OK: Memutar 'Kangen' dari Dewa 19."
    assert fake.played == ("spotify:track:t9", "spotify:album:al9")


def test_play_artist_album_playlist(fake):
    api = FakeAPI()
    svc = make_svc(fake, api)
    assert svc.play("dewa", "artis").startswith("OK: Memutar lagu-lagu Dewa 19.")
    assert fake.played == ("spotify:artist:ar1",)
    assert svc.play("bintang lima", "album").startswith("OK: Memutar album 'Bintang Lima'")
    # Master's own playlist is preferred over a search result
    assert svc.play("kerja", "playlist").startswith("OK: Memutar playlist Master 'Kerja Fokus'")
    assert svc.play("lofi", "playlist").startswith("OK: Memutar playlist 'Lofi Focus'")
    r = svc.play("gym", "playlist_saya")
    assert r.startswith("ERROR") and "Kerja Fokus" in r


def test_play_not_found_and_queue(fake):
    api = FakeAPI()
    svc = make_svc(fake, api)
    assert svc.play("tidakada", "lagu").startswith("ERROR: lagu 'tidakada' tidak ditemukan")
    assert svc.play("kangen", "lagu", queue=True).startswith("OK: 'Kangen' dari Dewa 19 ditambahkan ke antrean")
    assert api.queued == [("spotify:track:t9", None)]
    assert svc.play("dewa", "artis", queue=True).startswith("ERROR")


def test_play_liked_uses_this_mac(fake):
    api = FakeAPI()
    svc = make_svc(fake, api)
    fake.uri = "spotify:track:old"

    def api_play(uris=None, context_uri=None, device_id=None):
        api.played.append((uris, context_uri, device_id))
        fake.uri, fake.name, fake.st = uris[0], "Kangen", "playing"
    api.play = api_play
    assert svc.play(kind="liked").startswith("OK: Memutar Liked Songs Master (2 lagu terbaru)")
    assert api.played[0][2] == "mac1"


def test_without_login_search_opens_spotify_search_page(fake):
    svc = make_svc(fake, FakeAPI(logged_in=False))
    r = svc.play("kangen dewa", "lagu")
    assert r.startswith("ERROR") and "python -m inem.spotify login" in r
    assert fake.opened == ["spotify:search:kangen%20dewa"]
    assert svc.control("pause").startswith("OK")  # local control still works
    assert svc.control("like").startswith("ERROR") and "login" in svc.control("like")


def test_best_name_match():
    pls = [{"name": "Kerja Fokus"}, {"name": "Nostalgia 2000an"}, {"name": "Kerja"}]
    assert best_name_match("kerja", pls)["name"] == "Kerja"
    assert best_name_match("nostalgia", pls)["name"] == "Nostalgia 2000an"
    assert best_name_match("nostalgai 2000an", pls)["name"] == "Nostalgia 2000an"
    assert best_name_match("jazz", pls) is None


# ---- ducking ----------------------------------------------------------------------------------------
def test_duck_and_restore(fake):
    d = make_svc(fake).ducker
    d.update(True)
    assert fake.volume == 25 and d.ducked
    d.update(False)
    assert fake.volume == 70 and not d.ducked


def test_duck_skips_paused_or_quiet_music(fake):
    fake.st = "paused"
    d = make_svc(fake).ducker
    d.update(True)
    assert fake.volume == 70 and not d.ducked
    fake.st, fake.volume = "playing", 20
    d.update(False)
    d.update(True)
    assert fake.volume == 20 and not d.ducked


def test_restore_leaves_volume_master_changed_himself(fake):
    d = make_svc(fake).ducker
    d.update(True)
    fake.volume = 55  # Master moved the slider in the Spotify app meanwhile
    d.update(False)
    assert fake.volume == 55


def test_volume_command_while_ducked_applies_after_reply(fake):
    svc = make_svc(fake)
    svc.ducker.update(True)
    assert svc.control("louder") == "OK: Volume Spotify jadi 85."  # from Master's 70, not the ducked 25
    assert fake.volume == 25  # still quiet while Inem answers
    svc.ducker.after_reply()
    assert fake.volume == 85


def test_music_stays_down_while_inem_listens_for_a_follow_up(fake):
    """Real bug 2026-12-17: the song came back at full volume right after "putar lagu" while Inem was still ACTIVE,
    so Master's next command was drowned by the music."""
    svc = make_svc(fake)
    svc.ducker.update(True)
    svc.play("kangen", "lagu")
    assert fake.volume == 25 and svc.ducker.ducked
    assert svc.ducker.after_reply(active=True) is True
    assert fake.volume == 25  # still quiet: Inem is listening for the next command
    svc.ducker.update(False)  # STANDBY
    assert fake.volume == 70 and not svc.ducker.ducked


def test_song_started_from_silence_is_turned_down_at_once(fake):
    fake.st = "paused"  # nothing to duck when Master called her
    svc = make_svc(fake)
    svc.ducker.update(True)
    assert not svc.ducker.ducked
    assert svc.control("resume").startswith("OK: Musik dilanjutkan")
    assert fake.volume == 25  # quiet from the start, not loud while she says the result
    svc.ducker.update(False)
    assert fake.volume == 70


def test_after_reply_reports_only_music_commands(fake):
    svc = make_svc(fake)
    assert svc.ducker.after_reply(active=True) is False
    svc.now_playing()
    assert svc.ducker.after_reply(active=True) is False
    svc.control("pause")
    assert svc.ducker.after_reply(active=True) is True


def test_duck_off_when_level_zero(fake):
    d = make_svc(fake, duck=0).ducker
    d.update(True)
    assert fake.volume == 70


# ---- agent integration ------------------------------------------------------------------------------
@pytest.fixture
def agent_with_spotify(cfg, fake):
    svc = make_svc(fake)
    reg = build_registry(cfg, spotify=svc)
    llm = FakeLLM(["(model tidak boleh dipanggil)"])
    a = Agent(cfg, llm, "persona", tools=reg)
    a.mode = ACTIVE
    return a, llm, fake


def test_fast_path_runs_without_model(agent_with_spotify):
    a, llm, fake = agent_with_spotify
    out = list(a.handle("pause lagunya"))
    assert [r.text for r in out] == ["Yes, Master.", "Musik dijeda, Master."]
    assert fake.st == "paused" and llm.calls == []
    out = list(a.handle("lagu apa ini?"))
    assert [r.kind for r in out] == ["chat"]
    assert out[0].text == "Yang sedang dijeda 'Dan' dari Sheila On 7, album Kisah Klasik, Master."
    assert a.history[-1]["content"].endswith("Master.")


def test_fast_path_failure_is_reported_honestly(agent_with_spotify):
    a, llm, fake = agent_with_spotify
    fake.is_running = False
    out = list(a.handle("lagu berikutnya"))
    assert out[-1].text == "Maaf, Inem belum bisa melakukan itu karena aplikasi Spotify sedang tidak dibuka."


def test_fast_path_works_from_standby_with_wake_word(agent_with_spotify):
    a, llm, fake = agent_with_spotify
    a.go_standby()
    out = list(a.handle("Mbak Inem, kecilkan volume musiknya"))
    assert out[-1].text == "Volume Spotify jadi 55, Master." and llm.calls == []


def test_vague_request_goes_to_model_with_spotify_tools(agent_with_spotify):
    a, llm, fake = agent_with_spotify
    list(a.handle("putar lagu yang enak buat kerja"))
    assert llm.calls, "the model decides"
    assert "spotify_play" in a.tools.tools and "spotify_control" in a.tools.tools


def test_fast_path_can_be_turned_off(cfg, fake):
    cfg.spotify.fast_commands = False
    reg = build_registry(cfg, spotify=make_svc(fake))
    llm = FakeLLM(["Baik, Master."])
    a = Agent(cfg, llm, "persona", tools=reg)
    a.mode = ACTIVE
    list(a.handle("pause lagunya"))
    assert llm.calls


def test_tools_validate_and_run(cfg, fake):
    reg = build_registry(cfg, spotify=make_svc(fake))
    assert reg.plan("spotify_control", {"action": "explode"}).kind == "error"
    assert reg.plan("spotify_play", {"query": "x", "kind": "podcast"}).kind == "error"
    assert reg.plan("spotify_control", {"action": "pause"}).kind == "run"  # no confirmation needed
    assert reg.execute("spotify_control", {"action": "volume", "value": "30"}) == "OK: Volume Spotify jadi 30."
    assert reg.execute("spotify_now_playing", {}).startswith("OK: Sedang diputar 'Dan'")


def test_spotify_off_in_test_config(cfg):
    assert build_registry(cfg).spotify is None
    from inem.spotify import build_service
    assert build_service(cfg) is None


def test_token_file_blocked_for_file_tools(cfg, tmp_path):
    from inem.tools.policy import PathPolicy, ToolDenied
    p = tmp_path / "spotify_token.json"
    p.write_text("{}")
    with pytest.raises(ToolDenied):
        PathPolicy(cfg.tools).check_read(p)


# ---- Web API client -----------------------------------------------------------------------------------
def make_api(tmp_path, handler, now=[1000.0]):
    api = SpotifyAPI("cid", tmp_path / "tok.json", http=httpx.Client(transport=httpx.MockTransport(handler)),
                     clock=lambda: now[0])
    return api


def test_api_not_logged_in(tmp_path):
    api = make_api(tmp_path, lambda r: httpx.Response(500))
    assert not api.logged_in
    with pytest.raises(NotLoggedIn):
        api.search("x")


def test_api_refreshes_expired_token_and_keeps_refresh_token(tmp_path):
    seen = []

    def handler(req):
        seen.append(req)
        if req.url.host == "accounts.spotify.com":
            form = dict(urllib.parse.parse_qsl(req.content.decode()))
            assert form == {"grant_type": "refresh_token", "refresh_token": "R1", "client_id": "cid"}
            return httpx.Response(200, json={"access_token": "A2", "expires_in": 3600})
        assert req.headers["Authorization"] == "Bearer A2"
        assert req.url.params["limit"] == "5"
        return httpx.Response(200, json={"tracks": {"items": [None, {"name": "Kangen", "uri": "u"}]}})
    api = make_api(tmp_path, handler)
    api.tokens.save({"client_id": "cid", "access_token": "A1", "refresh_token": "R1", "expires_at": 900})
    assert api.search("kangen") == [{"name": "Kangen", "uri": "u"}]  # null items dropped
    tok = json.loads((tmp_path / "tok.json").read_text())
    assert tok["refresh_token"] == "R1" and tok["access_token"] == "A2"
    assert oct((tmp_path / "tok.json").stat().st_mode & 0o777) == "0o600"


def test_api_retries_once_on_401(tmp_path):
    calls = {"api": 0}

    def handler(req):
        if req.url.host == "accounts.spotify.com":
            return httpx.Response(200, json={"access_token": "NEW", "refresh_token": "R2", "expires_in": 3600})
        calls["api"] += 1
        if req.headers["Authorization"] == "Bearer OLD":
            return httpx.Response(401, json={"error": {"status": 401, "message": "expired"}})
        return httpx.Response(204)
    api = make_api(tmp_path, handler)
    api.tokens.save({"client_id": "cid", "access_token": "OLD", "refresh_token": "R1", "expires_at": 99999})
    api.queue("spotify:track:x")
    assert calls["api"] == 2 and api.tokens.load()["refresh_token"] == "R2"


def test_api_errors_are_readable(tmp_path):
    def handler(req):
        if req.url.path.endswith("/queue"):
            return httpx.Response(404, json={"error": {"status": 404, "message": "x", "reason": "NO_ACTIVE_DEVICE"}})
        return httpx.Response(429, json={"error": {"status": 429, "message": "q", "reason": "QUOTA_EXCEEDED"}})
    api = make_api(tmp_path, handler)
    api.tokens.save({"client_id": "cid", "access_token": "A", "refresh_token": "R", "expires_at": 99999})
    with pytest.raises(SpotifyError) as e:
        api.queue("u")
    assert e.value.reason == "NO_ACTIVE_DEVICE"
    with pytest.raises(SpotifyError) as e:
        api.search("x")
    assert "kuota" in str(e.value)


def test_api_refresh_rejected_means_login_again(tmp_path):
    api = make_api(tmp_path, lambda r: httpx.Response(400, json={"error": "invalid_grant"}))
    api.tokens.save({"client_id": "cid", "access_token": "A", "refresh_token": "R", "expires_at": 0})
    with pytest.raises(NotLoggedIn):
        api.me()


def test_save_to_library_uses_new_endpoint(tmp_path):
    seen = []

    def handler(req):
        seen.append((req.method, req.url.path, req.url.params.get("uris")))
        return httpx.Response(200)
    api = make_api(tmp_path, handler)
    api.tokens.save({"client_id": "cid", "access_token": "A", "refresh_token": "R", "expires_at": 99999})
    api.save_to_library(["spotify:track:1"])
    assert seen == [("PUT", "/v1/me/library", "spotify:track:1")]


def test_pkce_pair():
    import base64
    import hashlib
    v, c = pkce_pair()
    assert 43 <= len(v) <= 128
    assert c == base64.urlsafe_b64encode(hashlib.sha256(v.encode()).digest()).rstrip(b"=").decode()


def test_login_flow_with_loopback_redirect(tmp_path):
    exchanged = {}

    def handler(req):
        if req.url.host == "accounts.spotify.com":
            exchanged.update(dict(urllib.parse.parse_qsl(req.content.decode())))
            return httpx.Response(200, json={"access_token": "A", "refresh_token": "R", "expires_in": 3600})
        return httpx.Response(200, json={"id": "master", "display_name": "Master"})
    api = make_api(tmp_path, handler)

    def browser(url):  # plays the part of Spotify redirecting back after "Agree"
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
        assert q["redirect_uri"].startswith("http://127.0.0.1:") and q["code_challenge_method"] == "S256"
        cb = f"{q['redirect_uri']}?code=CODE&state={q['state']}"
        threading.Thread(target=lambda: urllib.request.urlopen(cb, timeout=5).read(), daemon=True).start()
    me = login(api, port=18898, open_browser=browser, timeout_s=10)
    assert me["display_name"] == "Master"
    assert exchanged["code"] == "CODE" and exchanged["grant_type"] == "authorization_code"
    assert len(exchanged["code_verifier"]) >= 43 and "client_secret" not in exchanged
    assert api.logged_in


def test_login_rejects_wrong_state(tmp_path):
    api = make_api(tmp_path, lambda r: httpx.Response(500))

    def browser(url):
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
        cb = f"{q['redirect_uri']}?code=CODE&state=forged"
        threading.Thread(target=lambda: urllib.request.urlopen(cb, timeout=5).read(), daemon=True).start()
    with pytest.raises(SpotifyError):
        login(api, port=18899, open_browser=browser, timeout_s=10)
    assert not api.logged_in


def test_volume_off_by_one_is_corrected_and_ducking_never_creeps(fake):
    fake.volume = 93
    d = make_svc(fake).ducker
    for _ in range(5):
        d.update(True)
        assert fake.volume == 25
        d.update(False)
    assert fake.volume == 93


@pytest.mark.parametrize("text", ["Putar lagu di Spotify", "putar musik di spotify", "setel lagu dong",
                                  "mainkan musik pakai spotify", "putar spotify"])
def test_generic_play_resumes_instead_of_searching_the_word_lagu(text):
    assert C.match(text) == ("control", {"action": "resume"})


def test_specific_title_with_spotify_suffix_still_searches():
    assert C.match("putar lagu Kangen di spotify") == ("play", {"query": "kangen", "kind": "lagu"})


# ---- follow-up after a music command (engine) -----------------------------------------------------------
def test_engine_listens_for_a_follow_up_with_music_down_then_gives_it_back(cfg, fake, tmp_path):
    import asyncio
    from inem.agent.core import STANDBY
    from inem.engine import Engine
    cfg.memory.db_path = str(tmp_path / "m.db")
    cfg.history.save = False
    eng = Engine(cfg, mode="text", tts=False, llm=FakeLLM(["(model tidak boleh dipanggil)"]))
    svc = make_svc(fake)
    eng.spotify = eng.agent.tools.spotify = svc
    eng.music_follow_up_s = 10
    clock = [1000.0]
    eng.agent.clock = lambda: clock[0]
    fake.st = "paused"

    async def run():
        eng.loop = asyncio.get_running_loop()
        await eng.process("Mbak Inem, lanjutkan lagunya", "text")
        svc.ducker.update(eng.agent.mode == "ACTIVE")
        await eng.process("putar lagu kangen", "text")
        await eng._after_music(eng.agent.mode == "ACTIVE")
        assert fake.name == "Kangen" and fake.volume == 25  # playing, but quiet while she listens
        clock[0] += 5
        assert not eng.agent.check_timeout()  # 5 s later Master can still just say the next command
        await eng.process("lagu berikutnya", "text")
        await eng._after_music(eng.agent.mode == "ACTIVE")
        assert eng.agent.mode == "ACTIVE" and fake.volume == 25
        clock[0] += 10.1
        assert eng.agent.check_timeout() and eng.agent.mode == STANDBY
        svc.ducker.update(False)
        assert fake.volume == 70  # Master's volume back in STANDBY

    asyncio.run(run())
    eng.work_exec.shutdown(wait=False)
