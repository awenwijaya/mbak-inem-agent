import asyncio
from pathlib import Path
import numpy as np
import pytest

from inem.audio import mic as micmod
from inem.audio.mic import MicListener, MicUnavailable
from inem.audio.tts import speakable
from inem.audio.vad import FRAME, Segmenter, SileroVAD
from inem.config import expand

AUDIO = Path(__file__).resolve().parent.parent / "bench" / "audio"


def test_no_microphone_raises(monkeypatch):
    monkeypatch.setattr(micmod, "input_devices", lambda: [])
    with pytest.raises(MicUnavailable, match="tidak ada mikrofon"):
        micmod.pick_device("MacBook")


def test_no_microphone_falls_back_to_text(cfg, monkeypatch):
    from inem.engine import Engine
    from conftest import FakeLLM
    monkeypatch.setattr(micmod, "input_devices", lambda: [])
    eng = Engine(cfg, mode="voice", tts=False, llm=FakeLLM())
    eng.stt_ready = True  # skip Whisper load
    events = []
    eng.subscribe(events.append)
    asyncio.run(eng.enable_voice())
    assert eng.input_mode == "text" and "tidak ada mikrofon" in eng.mic_fail_reason
    said = [e["text"] for e in events if e["type"] == "reply"]
    assert said and said[0].startswith("Master, Inem pindah ke mode ketik karena tidak ada mikrofon")


def test_permission_denied_silence_detected(cfg):
    errors = []
    m = MicListener(cfg, on_utterance=lambda a: None, on_error=errors.append)
    m._running, m._started_at = True, 0.0  # pretend it started long ago
    for _ in range(3):
        m._q.put(np.zeros(FRAME, dtype=np.float32))
    m._loop()
    assert errors and "izin mikrofon" in errors[0]


def test_segmenter_finds_utterance_and_drops_blips():
    s = Segmenter(min_speech_ms=250, end_silence_ms=300)
    f = np.ones(FRAME, dtype=np.float32)
    assert all(s.feed(f, 0.9) is None for _ in range(3))  # 96 ms blip: too short
    assert all(s.feed(f, 0.0) is None for _ in range(9))
    out = None
    for p in [0.9] * 20 + [0.0] * 10:
        out = s.feed(f, p) if out is None else out
    assert out is not None and len(out) >= 20 * FRAME


def test_vad_on_real_speech_clip(cfg):
    import wave
    vad = SileroVAD(expand(cfg.vad.model_path))
    with wave.open(str(AUDIO / "cmd1.wav")) as w:
        audio = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768
    silence = np.zeros(16000, dtype=np.float32)
    seg = Segmenter()
    utts = []
    x =np.concatenate([silence, audio, silence])
    for i in range(0, len(x) - FRAME, FRAME):
        fr = x[i:i + FRAME]
        u = seg.feed(fr, vad(fr))
        if u is not None:
            utts.append(u)
    assert len(utts) >= 1 and sum(len(u) for u in utts) > 0.6 * len(audio)


def test_speakable_strips_markdown_and_emoji():
    assert speakable("**Halo** Master! 😊\n- satu\n- dua") == "Halo Master! satu dua"
