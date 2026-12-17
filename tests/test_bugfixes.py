"""Regression tests for bugs found in review (2026-12-16)."""
import asyncio
import datetime as dt
from pathlib import Path

from inem.engine import Engine
from inem.tools import build_registry
from conftest import FakeLLM
from test_code import FAKE_CLAUDE, project, reg as code_reg, wait_job  # noqa: F401  (fixtures)
from test_mic_follow import AIRPODS, MAC, _FollowMic
from test_obsidian import vault  # noqa: F401  (fixture)


def _speaking_engine(cfg):
    eng = Engine(cfg, mode="text", tts=True, llm=FakeLLM())
    eng.spoken = []
    eng.tts.enabled = True
    eng.tts.speak = lambda text, on_audio=None: eng.spoken.append(text) or True
    return eng


def test_reminder_is_spoken_even_after_master_stopped_an_earlier_reply(cfg):
    eng = _speaking_engine(cfg)
    eng.stop_speaking()  # Master pressed "stop talking" on some earlier answer
    eng.reminders.add("makan siang", eng.reminders.now() - dt.timedelta(seconds=1))

    async def go():
        eng.loop = asyncio.get_running_loop()
        await eng.deliver_reminder(eng.reminders.due()[0])
    asyncio.run(go())
    eng.shutdown()
    assert eng.spoken and "makan siang" in eng.spoken[0]


def test_edit_file_keeps_windows_line_endings(code_reg, project):
    f = project / "win.txt"
    f.write_bytes(b"a = 1\r\nb = 2\r\nc = 3\r\n")
    assert code_reg.execute("edit_file", {"path": str(f), "old_text": "a = 1\nb = 2", "new_text": "a = 1\nb = 20"}).startswith("OK")
    assert f.read_bytes() == b"a = 1\r\nb = 20\r\nc = 3\r\n"
    assert code_reg.execute("undo_code_change", {}).startswith("OK")
    assert f.read_bytes() == b"a = 1\r\nb = 2\r\nc = 3\r\n"


def test_undo_edit_refuses_when_master_changed_the_file_since(code_reg, project):
    f = project / "x.py"
    f.write_text("x = 1\n")
    code_reg.execute("edit_file", {"path": str(f), "old_text": "x = 1", "new_text": "x = 2"})
    f.write_text(f.read_text() + "# Master's own later work\n")
    assert "sudah berubah lagi" in code_reg.execute("undo_code_change", {})
    assert "Master's own later work" in f.read_text()


def test_undo_claude_job_refuses_when_project_changed_since(code_reg, project):
    code_reg.execute("delegate_to_claude", {"project": "mbak-inem", "task": "ubah f"})
    wait_job(code_reg.code)
    (project / "app.py").write_text((project / "app.py").read_text() + "# Master kept working\n")
    out = code_reg.execute("undo_code_change", {})
    assert "sudah berubah lagi" in out and "refs/inem/job-1-" in out
    assert "# Master kept working" in (project / "app.py").read_text() and (project / "new_module.py").exists()


def test_read_code_past_the_end(code_reg, project):
    assert code_reg.execute("read_code", {"path": str(project / "app.py"), "start_line": 50}).startswith("ERROR")


def test_obsidian_ticks_the_right_task_and_keeps_crlf(cfg, vault):
    reg = build_registry(cfg)
    n = vault / "Sep.md"
    n.write_text("catatan lanjutan\n- [ ] alpha\n- [ ] beta\n")  # odd line separator from a paste
    assert reg.execute("complete_task", {"query": "alpha"}).startswith("OK")
    assert "- [x] alpha" in n.read_text() and "- [ ] beta" in n.read_text()
    w = vault / "Win.md"
    w.write_bytes(b"# T\r\n- [ ] satu\r\n- [ ] dua\r\n")
    assert reg.execute("complete_task", {"query": "dua"}).startswith("OK")
    assert w.read_bytes().startswith(b"# T\r\n- [ ] satu\r\n- [x] dua ") and w.read_bytes().count(b"\r\n") == 3


def test_add_task_text_stays_one_line(cfg, vault):
    reg = build_registry(cfg)
    reg.execute("add_task", {"text": "kirim\nlaporan"})
    assert "- [ ] kirim laporan" in (vault / "Tugas.md").read_text()


def test_mic_switch_does_not_reopen_a_muted_mic(cfg, monkeypatch):
    import inem.engine as engine_mod
    cfg.tools.enabled = False
    eng = Engine(cfg, mode="text", tts=False, llm=FakeLLM())
    eng.mic = _FollowMic(MAC)
    eng.input_mode = "voice"
    eng.mic.in_speech = True  # Master is talking: the switch waits...
    monkeypatch.setattr(engine_mod, "default_input", lambda: (7, AIRPODS))

    async def go():
        eng.loop = asyncio.get_running_loop()
        sw = asyncio.create_task(eng.switch_mic(AIRPODS))
        await asyncio.sleep(0.1)
        await eng.set_mute(True)  # ...and meanwhile Master mutes
        eng.mic.in_speech = False
        await sw
    asyncio.run(go())
    eng.shutdown()
    assert not eng.mic.is_open and eng.mic.starts == []
