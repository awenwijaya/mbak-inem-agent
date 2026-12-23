"""Inem sings: syllables, songs, the singing voice itself (against a fake `say`), and the flow by voice.
Also: the loading indicator and "Permintaan Master sedang Inem proses, mohon tunggu sebentar.\""""
import asyncio
import json
import math
import re
import time
import wave
from pathlib import Path

import numpy as np
import pytest

from conftest import FakeLLM
from inem.agent import responder as R
from inem.agent.core import Agent
from inem.audio import sing as S
from inem.engine import Engine
from inem.llm.base import LLMResult
from inem.tools.base import ToolRegistry
from inem.tools.sing import make_sing_tools


class FakeSay:
    """Writes what `say` would: each syllable a voiced tone at its [[pbas]] pitch (a bit off and wobbly, like the
    real voice), separated by the [[slnc]] silences."""

    def __init__(self, split_ok=True):
        self.calls, self.split_ok = [], split_ok

    def __call__(self, args):
        self.calls.append(args)
        text, out = args[-1], Path(args[args.index("-o") + 1])
        parts = re.findall(r"\[\[pbas (\d+)\]\]\s*([^\[]+)", text)
        sr = S.SR
        chunks = []
        for k, (pb, syl) in enumerate(parts):
            f = float(np.interp(int(pb), [p for p, _ in S.PBAS_HZ], [h for _, h in S.PBAS_HZ])) * 2 ** (40 / 1200)
            t = np.arange(int(0.22 * sr)) / sr
            f_t = f * (1 + 0.02 * np.sin(2 * np.pi * 3 * t))  # speech-like wobble that singing must flatten
            ph = 2 * np.pi * np.cumsum(f_t) / sr
            tone = 0.4 * (np.sin(ph) + 0.5 * np.sin(2 * ph) + 0.25 * np.sin(3 * ph)) * np.hanning(len(t)) ** 0.3
            noise = 0.05 * np.random.default_rng(k).standard_normal(int(0.04 * sr))  # the consonant
            chunks += [noise, tone]
            if self.split_ok or k % 2:
                chunks.append(np.zeros(int(0.26 * sr)))
        x = np.concatenate(chunks) if chunks else np.zeros(sr // 10)
        with wave.open(str(out), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(sr)
            w.writeframes((np.clip(x, -1, 1) * 32767).astype(np.int16).tobytes())


def pitch(x, sr=S.SR):
    """The median pitch of a stretch of sound (autocorrelation, 100-600 Hz)."""
    out = []
    n = int(0.04 * sr)
    for i in range(0, len(x) - 2 * n, n):
        s_ = x[i:i + 2 * n] - x[i:i + 2 * n].mean()
        if np.sqrt(np.mean(s_ ** 2)) < 0.02:
            continue
        ac = np.correlate(s_, s_, "full")[len(s_) - 1:]
        lo, hi = sr // 600, sr // 100
        k = lo + int(np.argmax(ac[lo:hi]))
        out.append(sr / k)
    return float(np.median(out)) if out else 0.0


# ---- words and songs ------------------------------------------------------------------------------------------
@pytest.mark.parametrize("word,syls", [
    ("bangun", ["ba", "ngun"]), ("matahari", ["ma", "ta", "ha", "ri"]), ("pantai", ["pan", "tai"]),
    ("berkilau", ["ber", "ki", "lau"]), ("nyanyi", ["nya", "nyi"]), ("Master", ["mas", "ter"]),
    ("kopi", ["ko", "pi"]), ("pagi", ["pa", "gi"]), ("main", ["ma", "in"]), ("tua", ["tu", "a"]),
])
def test_indonesian_syllables(word, syls):
    assert S.syllables(word) == syls


@pytest.mark.parametrize("text,want", [
    ("nyanyi dong", ("", "")), ("Mbak Inem nyanyi", ("", "")), ("ayo nyanyi lagi", ("", "")),
    ("nyanyikan lagu bintang kelip", ("bintang kelip", "")),
    ("nyanyikan selamat ulang tahun untuk Budi", ("selamat ulang tahun", "Budi")),
    ("nyanyiin lagu ulang tahun buat aku", ("selamat ulang tahun", "")),
    ("sing happy birthday", ("selamat ulang tahun", "")),
    ("nyanyikan frere jacques", ("bapak yakub", "")),
])
def test_sing_commands(text, want):
    assert S.match(text) == want


@pytest.mark.parametrize("text", ["nyanyikan lagu tentang kopi", "nyanyikan hati-hati di jalan",
                                  "kamu suka nyanyi?", "putar lagu tulus", "siapa penyanyi favoritmu"])
def test_not_a_song_she_knows_goes_to_the_model(text):
    assert S.match(text) is None


def test_lyrics_read_back_as_words():
    song = S.known_song("bintang kelip")
    assert song.lyrics.splitlines()[0] == "Bintang kelip di langit"


def test_birthday_song_sings_the_name():
    song = S.known_song("selamat ulang tahun", "Budi")
    assert song.title == "Selamat Ulang Tahun, Budi" and "Bu" in [n.syl for n in song.notes]
    assert "Mas" in [n.syl for n in S.known_song("selamat ulang tahun").notes]  # no name: "Master"


@pytest.mark.parametrize("key", list(S.SONGS))
def test_every_song_sits_in_her_voice(key):
    song = S.known_song(key, "Budi")
    fs = [S.hz(n.midi + song.shift) for n in song.notes if n.midi is not None]
    assert S.LOW_HZ * 0.97 <= min(fs) and max(fs) <= S.HIGH_HZ * 1.03
    assert sum(n.beats for n in song.notes) > 0 and song.seconds < 60


def test_her_own_song_gets_a_melody():
    song = S.compose("Lagu Kopi", "Kopi hitam di pagi hari\nHangatnya sampai ke hati")
    sung = [n for n in song.notes if n.midi is not None]
    assert len(sung) == len(S.syllables("kopi") + S.syllables("hitam") + ["di"] + S.syllables("pagi") +
                            S.syllables("hari") + S.syllables("hangatnya") + S.syllables("sampai") + ["ke"] +
                            S.syllables("hati"))
    assert song.lyrics.splitlines() == ["Kopi hitam di pagi hari", "Hangatnya sampai ke hati"]
    assert S.compose("Lagu Kopi", "Kopi hitam di pagi hari").notes == S.compose("Lagu Kopi", "Kopi hitam di pagi hari").notes


# ---- the singing voice ----------------------------------------------------------------------------------------
def test_each_note_is_sung_on_pitch_and_held(tmp_path):
    say = FakeSay()
    singer = S.Singer(cache_dir=tmp_path, runner=say, accompany=False)
    song = S.known_song("bapak yakub")
    x = S._read_wav(singer.render(song))
    assert len(say.calls) == 1  # every syllable in one `say` call
    assert abs(len(x) / S.SR - song.seconds) < 0.8
    spb, t, errs = 60 / song.bpm, 0, []
    for n in song.notes:
        length = int(n.beats * spb * S.SR)
        if n.midi is not None and n.beats >= 1:
            got = pitch(x[t + int(0.3 * length):t + int(0.85 * length)])
            errs.append(abs(1200 * math.log2(got / S.hz(n.midi + song.shift))))
        t += length
    assert errs and np.median(errs) < 35  # the fake voice was 40 cents off and wobbling: now on the note


def test_made_once_then_from_the_cache(tmp_path):
    say = FakeSay()
    singer = S.Singer(cache_dir=tmp_path, runner=say)
    song = S.known_song("bintang kelip")
    a = singer.render(song)
    b = singer.render(S.known_song("bintang kelip"))
    assert a == b and a.exists() and len(say.calls) == 1


def test_one_syllable_at_a_time_when_the_cut_goes_wrong(tmp_path):
    say = FakeSay(split_ok=False)
    singer = S.Singer(cache_dir=tmp_path, runner=say)
    song = S.compose("Tes", "satu dua tiga")
    singer.render(song)
    assert len(say.calls) == 1 + len({(n.syl.lstrip("+").lower(), S.pbas_for(S.hz(n.midi + song.shift)))
                                      for n in song.notes if n.midi is not None})


# ---- by voice -------------------------------------------------------------------------------------------------
def _agent(cfg, clock, tmp_path, llm):
    reg = ToolRegistry()
    reg.singer = S.Singer(cache_dir=tmp_path, runner=FakeSay())
    reg.add(*make_sing_tools(reg.singer))
    return Agent(cfg, llm, "persona", clock=clock, tools=reg)


def test_sing_dong_without_the_model(cfg, clock, tmp_path):
    agent = _agent(cfg, clock, tmp_path, FakeLLM(["(model tidak boleh dipanggil)"]))
    out = list(agent.handle("Inem, nyanyi dong", "voice"))
    assert [r.kind for r in out] == ["ack", "song"] and out[0].text == R.YES
    assert out[1].audio and Path(out[1].audio).exists() and out[1].text.startswith("🎵 Bintang Kelip\n")
    nxt = list(agent.handle("nyanyi lagi", "voice"))
    assert nxt[-1].text.startswith("🎵 Bapak Yakub")  # another one
    assert agent.llm.calls == []


def test_birthday_song_for_a_name(cfg, clock, tmp_path):
    agent = _agent(cfg, clock, tmp_path, FakeLLM(["(model tidak boleh dipanggil)"]))
    out = list(agent.handle("Inem, nyanyikan selamat ulang tahun untuk Budi", "voice"))
    assert out[-1].text.startswith("🎵 Selamat Ulang Tahun, Budi")


def test_a_song_about_something_is_written_by_the_model(cfg, clock, tmp_path):
    call = LLMResult("", tool_calls=[{"id": "c1", "type": "function", "function": {
        "name": "sing_song", "arguments": json.dumps({"title": "Lagu Kopi",
                                                      "lyrics": "Kopi hitam di pagi hari\nHangatnya sampai ke hati"})}}])
    agent = _agent(cfg, clock, tmp_path, FakeLLM([call, "Ini lagunya, Master."]))
    out = list(agent.handle("Inem, nyanyikan lagu tentang kopi", "voice"))
    assert out[-2].text.endswith("Ini lagunya, Master.") and out[-1].kind == "song"
    assert out[-1].text == "🎵 Lagu Kopi\nKopi hitam di pagi hari\nHangatnya sampai ke hati"


def test_someone_elses_song_is_not_sung(cfg, clock, tmp_path):
    agent = _agent(cfg, clock, tmp_path, FakeLLM())
    result = agent.tools.execute("sing_song", {"song": "Hati-Hati di Jalan"})
    assert result.startswith("ERROR: Inem belum hafal") and "Spotify" in result and agent.tools.singer.last is None


# ---- "mohon tunggu sebentar" + the loading indicator ----------------------------------------------------------
class _SlowLLM(FakeLLM):
    def __init__(self, delay, *a, **kw):
        super().__init__(*a, **kw)
        self.delay = delay

    def chat(self, *a, **kw):
        time.sleep(self.delay)
        return super().chat(*a, **kw)


def _engine(cfg, llm, notice_s=0.15):
    cfg.memory.enabled = False
    cfg.history.save = False
    cfg.tools.enabled = False
    cfg.reminders.enabled = False
    cfg.agent.processing_notice_after_s = notice_s
    cfg.agent.llm_intent_fallback = False
    return Engine(cfg, mode="text", tts=False, llm=llm)


def _run(eng, *inputs):
    seen, states = [], []
    eng.subscribe(lambda ev: seen.append((ev.get("kind"), ev.get("text"))) if ev["type"] == "reply" else
                  states.append(ev.get("processing")) if ev["type"] == "state" else None)

    async def go():
        eng.loop = asyncio.get_running_loop()
        for text, src in inputs:
            await eng.process(text, src)
    try:
        asyncio.run(go())
    finally:
        eng.shutdown()
    return seen, states


def test_slow_request_gets_please_wait_once(cfg):
    eng = _engine(cfg, _SlowLLM(0.6, ["Baik, Master, ini jawabannya."]))
    eng.agent.mode = "ACTIVE"
    seen, states = _run(eng, ("jelaskan apa itu fotosintesis", "text"))
    assert seen[0] == ("wait", R.PROCESSING) and seen[-1][1].endswith("Baik, Master, ini jawabannya.")
    assert [k for k, _ in seen].count("wait") == 1
    assert True in states and states[-1] is False  # loading indicator on while working, off at the end


def test_quick_answer_has_no_please_wait(cfg):
    eng = _engine(cfg, FakeLLM(["Baik, Master."]), notice_s=1.0)
    eng.agent.mode = "ACTIVE"
    seen, _ = _run(eng, ("halo", "text"))
    assert ("wait", R.PROCESSING) not in seen


def test_talk_not_meant_for_her_never_gets_please_wait(cfg):
    eng = _engine(cfg, _SlowLLM(0.5, ["OBROLAN"]), notice_s=0.1)
    eng.agent.use_llm_intent = True
    eng.agent.mode = "ACTIVE"
    from inem.agent import intent
    orig = intent.classify_overheard
    intent.classify_overheard = lambda t, last, llm: (time.sleep(0.5), intent.IGNORE)[1]
    try:
        seen, states = _run(eng, ("jadi kemarin itu dia bilang mau datang", "voice"))
    finally:
        intent.classify_overheard = orig
    assert seen == [] and True not in states
