import importlib.util
import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from inem import instance
from inem.menubar import login
from inem.menubar.view import bubble_seconds, icon_key, status_lines

ROOT = Path(__file__).resolve().parent.parent


def test_icon_follows_state():
    assert icon_key({"mode": "STANDBY", "input_mode": "voice"}) == "standby"
    assert icon_key({"mode": "ACTIVE", "input_mode": "voice"}) == "active"
    assert icon_key({"mode": "ACTIVE", "input_mode": "voice", "muted": True}) == "muted"
    assert icon_key({"mode": "STANDBY", "input_mode": "text"}) == "muted"  # typing mode = crossed-out mic


def test_status_lines():
    mode, mic, model = status_lines({"mode": "STANDBY", "input_mode": "voice", "mic_open": True, "model_state": "sleeping"})
    assert mode.startswith("○ STANDBY") and mic == "🎤 Mic ON" and "istirahat" in model
    mode, mic, _ = status_lines({"mode": "ACTIVE", "activity": "thinking", "pending": True, "muted": True})
    assert "berpikir" in mode and "konfirmasi" in mode and "mute" in mic
    _, mic, _ = status_lines({"mode": "ACTIVE", "input_mode": "text", "mic_fail_reason": "tidak ada mikrofon"})
    assert "Mode ketik" in mic and "tidak ada mikrofon" in mic
    assert 4 <= bubble_seconds("ok") <= bubble_seconds("x" * 300) <= 20


def test_single_instance_lock(tmp_path):
    lock = tmp_path / "inem.lock"
    instance.acquire(lock)
    try:
        # a second process must be refused while the first one holds the lock
        code = ("import sys; sys.path.insert(0, %r); from inem import instance\n"
                "try:\n    instance.acquire(%r)\nexcept instance.AlreadyRunning as e:\n    print('refused', e); sys.exit(0)\n"
                "sys.exit(1)") % (str(ROOT), str(lock))
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
        assert r.returncode == 0 and "sudah jalan" in r.stdout and str(os.getpid()) in r.stdout
    finally:
        instance.release(lock)
    instance.acquire(lock)  # free again after release
    instance.release(lock)


def test_login_item_is_a_user_launch_agent(tmp_path):
    assert not login.is_enabled(tmp_path)
    app = tmp_path / "Mbak Inem.app"
    app.mkdir()
    p = login.enable(str(app), home=tmp_path)
    assert p == tmp_path / "Library/LaunchAgents/local.mbakinem.plist" and login.is_enabled(tmp_path)
    data = plistlib.loads(p.read_bytes())
    assert data["ProgramArguments"] == ["/usr/bin/open", "-a", str(app)] and data["RunAtLoad"] is True
    login.disable(tmp_path)
    assert not login.is_enabled(tmp_path)
    # without an .app it falls back to the venv python
    assert login.program(None)[-2:] == ["inem", "--menubar"]


def _build_app_module():
    spec = importlib.util.spec_from_file_location("build_app", ROOT / "scripts/build_app.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_info_plist_explains_permissions_and_hides_dock_icon():
    info = _build_app_module().info_plist()
    assert info["LSUIElement"] is True and info["CFBundleIdentifier"] == "local.mbakinem"
    assert "Mac ini" in info["NSMicrophoneUsageDescription"] and "On My Mac" in info["NSAppleEventsUsageDescription"]


@pytest.mark.skipif(not shutil.which("clang"), reason="needs Xcode command line tools")
def test_build_app_bundle(tmp_path):
    app = _build_app_module().build(tmp_path, sign=False)
    exe = app / "Contents/MacOS/MbakInem"
    assert exe.exists() and os.access(exe, os.X_OK)
    assert plistlib.loads((app / "Contents/Info.plist").read_bytes())["CFBundleExecutable"] == "MbakInem"


def test_menubar_controller_actions(cfg, tmp_path):
    AppKit = pytest.importorskip("AppKit")
    import asyncio
    from conftest import FakeLLM
    from inem.engine import Engine
    from inem.menubar.app import Controller, Runtime

    AppKit.NSApplication.sharedApplication()
    cfg.memory.db_path = str(tmp_path / "m.db")
    cfg.history.save = False
    eng = Engine(cfg, mode="text", tts=False, llm=FakeLLM())
    rt = Runtime(cfg, eng, web=False)
    calls = []
    rt.run = lambda coro: (calls.append(coro.cr_code.co_name), coro.close())
    rt.call = lambda fn, *a: calls.append(fn.__name__)
    ctl = Controller.alloc().initWithRuntime_config_(rt, cfg)
    try:
        ctl.confirmYes_(None)
        ctl.toggleMute_(None)
        ctl.toggleMode_(None)
        ctl.stopSpeaking_(None)
        ctl.standby_(None)
        ctl.sleepModel_(None)
        assert calls == ["submit", "set_mute", "set_input_mode", "stop_speaking", "go_standby", "release_model"]
        # state events reach the menu: pending shows the confirm items
        rt.events.put({"type": "state", **eng.state(), "pending": True, "mode": "ACTIVE"})
        rt.events.put({"type": "reply", "kind": "confirm", "text": "Hapus, lanjut?", "wave": False})
        ctl.tick_(None)
        assert not ctl.m_yes.isHidden() and ctl.bubble_kind == "confirm"
        assert ctl.m_mode.title().startswith("● ACTIVE")
        rt.events.put({"type": "state", **eng.state(), "pending": False})
        ctl.tick_(None)
        assert ctl.m_yes.isHidden() and ctl.bubble is None  # confirm bubble closes once answered
    finally:
        ctl.hideBubble_(None)
        AppKit.NSStatusBar.systemStatusBar().removeStatusItem_(ctl.status)
        eng.shutdown()


def test_menu_bar_wheel_turns_only_while_processing():
    from inem.menubar.view import SPINNER, spinner, status_lines
    busy = {"mode": "ACTIVE", "activity": "working", "processing": True}
    assert spinner(busy, 0) == SPINNER[0] and spinner(busy, 1) == SPINNER[1]
    assert spinner({"mode": "ACTIVE", "activity": "speaking"}, 3) == ""
    assert "memproses permintaan" in status_lines(busy)[0]
