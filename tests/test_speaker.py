"""Speaker ID decisions without the real model (embeddings are faked)."""
import numpy as np
from types import SimpleNamespace

from inem.audio.speaker import Enrollment, SpeakerID, level_db


def make(tmp_path, **kw):
    s = dict(enabled=True, model_path=str(tmp_path / "model.onnx"), voiceprint=str(tmp_path / "vp.npz"),
             threshold=0.45, short_threshold=0.35, short_seconds=1.2, min_level_db=-50, max_below_master_db=18)
    s.update(kw)
    (tmp_path / "model.onnx").write_bytes(b"x")
    return SpeakerID(SimpleNamespace(speaker=SimpleNamespace(**s)))


def tone(db, seconds=2.0):
    t = np.arange(int(16000 * seconds)) / 16000
    return (np.sin(2 * np.pi * 220 * t) * 10 ** (db / 20) * np.sqrt(2)).astype(np.float32)


def unit(v):
    v = np.asarray(v, np.float32)
    return v / np.linalg.norm(v)


def test_level_db_matches_tone():
    assert abs(level_db(tone(-20)) - -20) < 1.5


def test_without_voiceprint_everyone_heard_but_quiet_ignored(tmp_path):
    sp = make(tmp_path)
    assert not sp.ready
    assert sp.check(tone(-25)).accepted
    assert not sp.check(tone(-60)).accepted


def test_enroll_then_only_master(tmp_path):
    sp = make(tmp_path)
    master = unit([1, 0.1, 0])
    en = Enrollment()
    for _ in en.phrases:
        en.embeddings.append(unit(master + np.random.default_rng(len(en.embeddings)).normal(0, 0.05, 3)))
        en.levels.append(-22.0)
    ok, cons = sp.finish(en)
    assert ok and cons > 0.9 and sp.ready and (tmp_path / "vp.npz").exists()
    sp.embed = lambda a: master
    assert sp.check(tone(-22)).accepted
    sp.embed = lambda a: unit([0, 1, 0])  # someone else
    c = sp.check(tone(-22))
    assert not c.accepted and "bukan suara Master" in c.reason
    sp.embed = lambda a: master
    assert not sp.check(tone(-45)).accepted  # far quieter than Master's enrolled level
    # reload from disk, then forget
    sp2 = make(tmp_path)
    assert sp2.ready and abs(sp2.master_level - -22.0) < 1e-6
    sp2.forget()
    assert not sp2.ready and not (tmp_path / "vp.npz").exists()


def test_inconsistent_enrollment_not_saved(tmp_path):
    sp = make(tmp_path)
    en = Enrollment()
    for i, _ in enumerate(en.phrases):
        en.embeddings.append(unit(np.eye(5)[i]))  # five different people
        en.levels.append(-22.0)
    ok, _ = sp.finish(en)
    assert not ok and not sp.ready and not (tmp_path / "vp.npz").exists()


def test_short_clip_uses_lenient_threshold(tmp_path):
    sp = make(tmp_path)
    sp.centroid, sp.master_level = unit([1, 0, 0]), -22.0
    sp.embed = lambda a: unit([0.4, 0.92, 0])  # similarity ~0.40
    assert sp.check(tone(-22, 0.8)).accepted       # short "Inem"
    assert not sp.check(tone(-22, 2.5)).accepted   # long sentence needs 0.45


def test_master_found_inside_mixed_clip(tmp_path):
    """TV first, then Master: the whole clip is a mix, but a window of it is Master."""
    sp = make(tmp_path)
    sp.centroid, sp.master_level = unit([1, 0, 0]), -22.0
    audio = np.concatenate([tone(-22, 2.0), tone(-22, 2.0) * 1.001])  # second half marked as "Master"
    sp.embed = lambda a: unit([1, 0, 0]) if len(a) < 30000 and a[-1] != 0 and np.isclose(
        np.abs(a).max(), np.abs(audio[-16000:]).max()) else unit([0.2, 1, 0])
    assert sp.check(audio).accepted
    sp.embed = lambda a: unit([0.2, 1, 0])  # nobody in the clip is Master
    assert not sp.check(audio).accepted
