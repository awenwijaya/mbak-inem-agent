"""Right after the app opens, and calling 'Inem': she must hear it, answer once, and never contradict herself.

Bugs from Master's real use (2026-12-22/23): a command said right after opening the app got no answer; a lone
'Inem' was sometimes ignored; and sometimes she said "Yes, Master." followed by "Maaf, Inem tidak mengerti".
"""
import asyncio
import threading
import time
from types import SimpleNamespace

import pytest

from conftest import FakeLLM
from inem.agent import responder as R
from inem.agent.core import ACTIVE, IGNORED, Agent
from inem.agent.wake import detect_wake
from inem.engine import Engine
from inem.llm.base import LLMResult


def run(a, text, source="voice"):
    return [(r.kind, r.text) for r in a.handle(text, source)]


# ---- what Whisper writes for a lone call -----------------------------------------------------------------
@pytest.mark.parametrize("text", ["Innen.", "Inen", "Inim?", "Inam.", "Ineem!", "halo Innen", "Mbak Innen."])
def test_lone_call_spellings_wake_her(text):
    w = detect_wake(text)
    assert w.found and w.remainder == ""


@pytest.mark.parametrize("text", ["Enam.", "Enem.", "Ini.", "Innen, buka Chrome", "innen aussen", "Inner.", "Nem."])
def test_loose_spellings_only_count_alone(text):
    assert not detect_wake(text).found


# ---- answering once -----------------------------------------------------------------------------------------
def test_called_again_gets_a_short_answer(cfg, clock):
    a = Agent(cfg, FakeLLM(), "persona", clock=clock)
    assert run(a, "Inem") == [("wake", R.WAKE_ACK)]
    assert run(a, "Inem") == [("wake", R.WAKE_AGAIN)]  # not the whole sentence again
    assert run(a, "Inem") == [("wake", R.WAKE_AGAIN)]


def tool_call(name, args):
    import json
    return LLMResult("", [{"id": "c1", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}])


class _Reg:
    """Just enough of ToolRegistry for the agent's tool loop."""
    def __init__(self, log):
        self.log, self.tools, self.schemas = log, {"open_app": SimpleNamespace(preview=None)}, []
        self.spotify = self.apps = self.screen = None
    def names(self):
        return "open_app"
    def parse_args(self, raw):
        import json
        return json.loads(raw) if isinstance(raw, str) else (raw or {})
    def plan(self, name, args):
        return SimpleNamespace(kind="run", text="")
    def execute(self, name, args):
        self.log.append(("run", name))
        return "OK: aplikasi Notes dibuka"


def test_yes_master_comes_when_she_acts_not_before(cfg, clock):
    log = []
    a = Agent(cfg, FakeLLM([tool_call("open_app", {"name": "Notes"}), "Notes sudah Inem buka, Master."]), "persona",
              clock=clock, tools=_Reg(log))
    a.mode = ACTIVE
    g = a.handle("buka Notes")
    first = next(g)
    assert (first.kind, first.text) == ("ack", R.YES) and log == []  # said before the tool runs
    rest = [(r.kind, r.text) for r in g]
    assert rest == [("result", "Notes sudah Inem buka, Master.")] and log == [("run", "open_app")]


def test_overheard_command_she_cannot_understand_stays_quiet(cfg, clock):
    llm = FakeLLM([R.CONFUSED_TAG], router=lambda m: "PERINTAH" if "penyaring" in m else None)
    a = Agent(cfg, llm, "persona", clock=clock)
    a.mode = ACTIVE
    out = run(a, "Ikat aja deh, ingatkan jalan luar untuk Pak")  # TV / half-heard, no "Inem" in it
    assert [k for k, _ in out] == [IGNORED]


def test_called_command_she_cannot_understand_is_one_answer(cfg, clock):
    a = Agent(cfg, FakeLLM([R.CONFUSED_TAG]), "persona", clock=clock)
    assert run(a, "Inem, buka jendela waktu di dalam kopi") == [("result", R.CONFUSED)]


# ---- engine: right after opening the app ----------------------------------------------------------------------
class _Mic:
    def __init__(self):
        self.is_open, self.in_speech, self.noise_rms, self.device_name = True, False, 0.003, "Test Mic"
    def set_speaking(self, speaking, listen=False):
        pass
    def start(self, grace=2.0):
        self.is_open = True
    def stop(self):
        self.is_open = False


class _SlowModel(FakeLLM):
    """The model server takes a while to load (like the real one: 5-30 s)."""
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.loaded = threading.Event()
    def ensure_ready(self, on_status=None):
        self.loaded.wait(5)
        return True
    def health(self):
        return self.loaded.is_set()


def _engine(cfg, llm, mode="text"):
    cfg.memory.enabled = False
    cfg.history.save = False
    cfg.tools.enabled = False
    cfg.reminders.enabled = False
    eng = Engine(cfg, mode=mode, tts=False, llm=llm)
    return eng


def test_she_listens_while_the_model_is_still_loading(cfg, monkeypatch):
    llm = _SlowModel(["Baik, Master."])
    eng = _engine(cfg, llm, mode="voice")
    import inem.engine as E
    monkeypatch.setattr(E, "MicListener", lambda *a, **kw: _Mic())
    eng.stt_ready = True
    seen = []
    eng.subscribe(lambda ev: seen.append((ev["type"], ev.get("text"))) if ev["type"] in ("user", "reply") else None)

    async def go():
        t0 = time.monotonic()
        await eng.start()
        assert time.monotonic() - t0 < 1.0 and eng.input_mode == "voice" and eng.mic.is_open  # ears first
        assert eng.model_state == "starting"
        await eng.submit("Mbak Inem, apa kabar?", "voice")
        for _ in range(50):
            await asyncio.sleep(0.02)
            if ("reply", R.MODEL_WAIT) in seen:
                break
        llm.loaded.set()  # the model is ready now
        for _ in range(200):
            await asyncio.sleep(0.02)
            if any(t == "reply" and x != R.MODEL_WAIT for t, x in seen):
                break

    try:
        asyncio.run(go())
    finally:
        eng.shutdown()
    replies = [x for t, x in seen if t == "reply"]
    assert replies[0] == R.MODEL_WAIT and len(replies) == 2 and "Master" in replies[1]
    assert eng.model_state == "ready"


def test_prompt_is_warmed_up_after_the_model_loads(cfg):
    llm = FakeLLM(["Baik, Master."])
    eng = _engine(cfg, llm)

    async def go():
        await eng.start()
        for _ in range(100):
            await asyncio.sleep(0.01)
            if llm.calls:
                break

    try:
        asyncio.run(go())
    finally:
        eng.shutdown()
    assert llm.calls and llm.calls[0][0]["role"] == "system" and llm.calls[0][-1]["content"] == "."


# ---- engine: "Inem" … (pause) …  -----------------------------------------------------------------------------
def test_called_twice_before_she_answers_is_one_answer(cfg):
    eng = _engine(cfg, FakeLLM())
    eng.mic = _Mic()

    async def go():
        eng.loop = asyncio.get_running_loop()
        eng.mic.in_speech = True
        await eng.queue.put(("Inem.", "voice"))  # and "Inem!" again right after
        return await eng._join_command("Inem.")

    async def go2():
        eng.loop = asyncio.get_running_loop()
        await eng.queue.put(("Inem, buka Notes", "voice"))
        return await eng._join_command("Inem.")

    try:
        assert asyncio.run(go()) == "Inem." and eng._carry == []
        assert asyncio.run(go2()) == "Inem, buka Notes" and eng._carry == []
    finally:
        eng.shutdown()


def test_noise_after_the_call_does_not_keep_her_waiting(cfg):
    eng = _engine(cfg, FakeLLM())
    eng.mic = _Mic()
    eng.join_s = 8

    async def go():
        eng.loop = asyncio.get_running_loop()
        eng.mic.in_speech = True  # a sound right after "Inem" (fan, TV, music) ...

        async def dropped():  # ... that turned out not to be Master's command
            await asyncio.sleep(0.3)
            eng.mic.in_speech = False
            eng.muted = True  # _hear() drops it
            await eng.on_utterance(None, time.monotonic())
        asyncio.ensure_future(dropped())
        t0 = time.monotonic()
        out = await eng._join_command("Inem.")
        return out, time.monotonic() - t0

    try:
        out, took = asyncio.run(go())
    finally:
        eng.shutdown()
    assert out == "Inem." and took < 1.5  # was: 8 s of silence before "Yes Master, ada yang bisa Inem bantu?"


def test_call_over_her_wake_reply_is_kept(cfg):
    """Master says "Inem" again while she says the wake reply: she stops (barge-in), and must answer that call."""
    eng = _engine(cfg, FakeLLM())
    eng.mic = _Mic()
    eng.input_mode = "voice"
    now = time.monotonic()
    from inem.audio.tts import speakable
    eng._echo = [speakable(R.WAKE_ACK), now - 2.0, now - 0.5]
    eng._barge_t = now - 1.0
    eng.speaker.check = lambda audio, **kw: SimpleNamespace(accepted=True, reason="", score=1.0)
    eng.stt = SimpleNamespace(transcribe=lambda audio, prompt=None: SimpleNamespace(
        text="Mbak Inem.", no_speech_prob=0.0, avg_logprob=-0.3, compression_ratio=1.0))
    import numpy as np

    async def go():
        eng.loop = asyncio.get_running_loop()
        await eng.on_utterance(np.zeros(int(1.5 * 16000), np.float32), now)
        return eng.queue.get_nowait() if not eng.queue.empty() else None

    try:
        got = asyncio.run(go())
    finally:
        eng.shutdown()
    assert got is not None and detect_wake(got[0]).found and not detect_wake(got[0]).remainder
