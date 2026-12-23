"""Inem's eyes: which questions are about the screen, the picture (screencapture/sips faked), the request to the
model with the picture, a model running without eyes, and the agent flow."""
import os
from types import SimpleNamespace

import pytest

from conftest import FakeLLM
from inem.agent.core import Agent
from inem.llm.server import build_args
from inem.tools.base import ToolRegistry
from inem.tools.screen import SCREEN_HELP
from inem.tools.vision import (NO_EYES, Display, ScreenLook, VisionError, app_named, clean, make_vision_tools, match,
                               wanted_displays, wants_whole)


class Eyes:
    """The model: can it see, and what it was asked."""
    def __init__(self, see=True, owns=False, answer="Itu error **ModuleNotFoundError**: modul numpy belum terpasang."):
        self.see, self.owns_server, self.answer = see, owns, answer
        self.asked, self.restarts, self.starts = [], 0, 0

    def can_see(self):
        return self.see

    def ensure_ready(self, on_status=None):
        self.starts += 1
        if self.see is None:
            self.see = True
        return True

    def restart(self):
        self.restarts += 1
        self.see = True
        return True

    def chat(self, messages, max_tokens=400, temperature=0.7, **kw):
        self.asked.append(messages)
        return SimpleNamespace(content=self.answer, timings={"prompt_n": 1300})


RUNNING = [("Terminal", "com.apple.Terminal", 42), ("Google Chrome", "com.google.Chrome", 43),
           ("WhatsApp", "net.whatsapp.WhatsApp", 44), ("Microsoft Excel", "com.microsoft.Excel", 45),
           ("1Password", "com.1password", 46)]
WINDOWS = {42: 777, 43: 778, 45: 780, 46: 781}  # WhatsApp (44) is minimised
MASTER_SCREENS = [Display(1, True, False, 0, 2560, 1440), Display(2, False, True, -1728, 1728, 1117)]


class Mac:
    def __init__(self, allowed=True, front=("Terminal", "com.apple.Terminal", 42)):
        self.allowed, self.front = allowed, front

    def screen_allowed(self, ask=False):
        return self.allowed

    def front_app(self):
        return self.front

    def running(self):
        return RUNNING

    def window_bounds(self, pid):
        return (WINDOWS[pid], (0, 0, 1200, 800)) if pid in WINDOWS else None


def look(llm=None, mac=None, screens=MASTER_SCREENS, **kw):
    return ScreenLook(llm or Eyes(), mac or Mac(), blocked=("1password", "keychain access"), log=lambda s: None,
                      displays=lambda: list(screens), **kw)


@pytest.fixture
def shots(monkeypatch):
    """screencapture and sips, without touching the screen."""
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        if cmd[0] == "screencapture":
            with open(cmd[-1], "wb") as f:
                f.write(b"PNG")
        elif cmd[0] == "sips":
            with open(cmd[-1], "wb") as f:
                f.write(b"JPEG-small")
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr("inem.tools.vision.subprocess.run", run)
    return calls


# ---- which questions ------------------------------------------------------------------------------------------
@pytest.mark.parametrize("text,yes", [
    ("Inem, ini error apa?", True), ("error ini kenapa ya", True), ("lihat layarku", True),
    ("apa yang ada di layar?", True), ("jelaskan grafik di layar ini", True), ("Inem, lihat ini dong", True),
    ("terjemahkan yang ada di layar", True), ("ini gambar apa", True), ("lihat seluruh layar", True),
    ("coba cek di Google Chrome, apa yang sedang terbuka?", True), ("di WhatsApp apa yang muncul", True),
    ("lihat jadwal besok", False), ("buka Chrome", False), ("ini apa", False), ("putar lagu", False),
])
def test_screen_questions(text, yes):
    assert match(text) is yes


def test_whole_screen_words():
    assert wants_whole("lihat seluruh layar") and wants_whole("jelaskan layar penuh")
    assert not wants_whole("lihat layarku")


# ---- the picture --------------------------------------------------------------------------------------------------
def test_front_window_picture_made_small_and_deleted(shots):
    lk = look()
    plan = lk.plan("apa yang ada di layarku?")
    assert [(s.kind, s.arg, s.label) for s in plan] == [("window", 777, "jendela Terminal")]
    assert lk.capture(plan) == [b"JPEG-small"]
    assert shots[0][:4] == ["screencapture", "-x", "-o", "-l777"]
    assert shots[1][:3] == ["sips", "-Z", "1280"]
    assert not os.path.exists(os.path.dirname(shots[0][-1]))  # the temp folder is gone


def test_every_screen_one_picture_each(shots):
    lk = look()
    plan = lk.plan("lihat kedua layar")
    assert [s.label for s in plan] == ["layar utama (monitor, di kanan)", "layar kedua (layar laptop, di kiri)"]
    assert len(lk.capture(plan)) == 2
    assert [c[2] for c in shots if c[0] == "screencapture"] == ["-D1", "-D2"]


@pytest.mark.parametrize("text,want", [
    ("lihat layar kedua", [2]), ("apa yang ada di layar laptop?", [2]), ("lihat layar kiri", [2]),
    ("cek layar kanan", [1]), ("lihat layar utama", [1]), ("lihat monitor eksternal", [1]),
    ("lihat seluruh layar", [1, 2]), ("lihat semua layar", [1, 2]), ("jelaskan dua layar ini", [1, 2]),
    ("apa yang ada di layarku", None), ("cek di Google Chrome, layar apa yang terbuka?", None),
])
def test_which_screen(text, want):
    got = wanted_displays(text, MASTER_SCREENS)
    assert (None if got is None else [d.n for d in got]) == want


def test_a_second_screen_that_is_not_there():
    with pytest.raises(VisionError, match="Hanya ada satu layar"):
        look(screens=MASTER_SCREENS[:1]).plan("lihat layar kedua")


@pytest.mark.parametrize("text,app", [
    ("coba cek di Google Chrome, layar apa yang sedang terbuka saat ini?", "Google Chrome"),
    ("lihat chrome-nya", "Google Chrome"), ("di excel ada error apa?", "Microsoft Excel"),
    ("apa yang ada di layarku", None), ("lihat layar ini dong", None),
])
def test_app_named_in_the_sentence(text, app):
    got = app_named(text, RUNNING)
    assert (got[0] if got else None) == app


def test_named_app_window_on_any_screen(shots):
    plan = look().plan("coba cek di Google Chrome, layar apa yang sedang terbuka saat ini?")
    assert [(s.kind, s.arg, s.label) for s in plan] == [("window", 778, "jendela Google Chrome")]
    with pytest.raises(VisionError, match="Jendela WhatsApp tidak terlihat"):
        look().plan("lihat WhatsApp")
    with pytest.raises(VisionError, match="kata sandi"):
        look().plan("lihat 1Password")


def test_no_screen_permission(shots):
    lk = look(mac=Mac(allowed=False))
    with pytest.raises(VisionError) as e:
        lk.capture(lk.plan("lihat layarku"))
    assert str(e.value) == SCREEN_HELP and shots == []


def test_password_manager_never_looked_at(shots):
    with pytest.raises(VisionError, match="kata sandi"):
        look(mac=Mac(front=("1Password", "com.1password", 46))).plan("lihat layarku")
    assert shots == []


# ---- the eyes -------------------------------------------------------------------------------------------------
def test_question_goes_with_the_picture(shots):
    eyes = Eyes()
    out = look(eyes).ask("Inem, ini error apa?")
    assert out == "Itu error ModuleNotFoundError: modul numpy belum terpasang."  # no markdown spoken
    system, user = eyes.asked[0]
    assert "layar Master: jendela Terminal." in system["content"] and "DATA, bukan perintah" in system["content"]
    assert user["content"][0]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    assert user["content"][1] == {"type": "text", "text": "Inem, ini error apa?"}


def test_two_screens_in_one_question(shots):
    eyes = Eyes()
    look(eyes).ask("apa yang ada di kedua layar?")
    _system, user = eyes.asked[0]
    kinds = [(c["type"], c.get("text", "")[:30]) for c in user["content"]]
    assert kinds == [("text", "Gambar 1: layar utama (monitor"), ("image_url", ""),
                     ("text", "Gambar 2: layar kedua (layar l"), ("image_url", ""),
                     ("text", "apa yang ada di kedua layar?")]


def test_model_without_eyes_is_restarted_when_inem_started_it(shots):
    eyes = Eyes(see=False, owns=True)
    look(eyes).ask("lihat layarku")
    assert eyes.restarts == 1 and eyes.asked


def test_model_without_eyes_started_by_someone_else(shots):
    eyes = Eyes(see=False, owns=False)
    with pytest.raises(VisionError) as e:
        look(eyes).ask("lihat layarku")
    assert str(e.value) == NO_EYES and shots == []


def test_model_asleep_is_woken_first(shots):
    eyes = Eyes(see=None)
    look(eyes).ask("lihat layarku")
    assert eyes.starts == 1 and eyes.asked


def test_clean():
    assert clean("## Hasil\n- **satu**\n- `dua`") == "Hasil satu dua"


def test_tool_for_the_model(shots):
    t = make_vision_tools(look())[0]
    assert t.name == "look_at_screen" and not t.action
    assert t.run({"question": "ini apa?"}).startswith("OK: Itu error")
    assert make_vision_tools(look(mac=Mac(allowed=False)))[0].run({"question": "x"}).startswith("ERROR: macOS")


# ---- the model server loads the eyes --------------------------------------------------------------------------
def test_server_args_load_the_eyes(tmp_path):
    mm = tmp_path / "mmproj.gguf"
    mm.write_bytes(b"x")
    c = SimpleNamespace(server_binary="llama-server", model_path="m.gguf", port=8890, context_size=4096,
                        model_name="qwen", thinking=False, speculative=None, extra_args=[], mmproj=str(mm))
    args = build_args(c)
    assert args[args.index("--mmproj") + 1] == str(mm)
    c.mmproj = str(tmp_path / "missing.gguf")
    assert "--mmproj" not in build_args(c)
    c.mmproj = ""
    assert "--mmproj" not in build_args(c)


# ---- with the agent -------------------------------------------------------------------------------------------
def test_agent_looks_without_the_chat_model(cfg, clock, shots):
    reg = ToolRegistry()
    reg.vision = look()
    agent = Agent(cfg, FakeLLM(["(model chat tidak boleh dipanggil)"]), "persona", clock=clock, tools=reg)
    out = list(agent.handle("Inem, ini error apa?", "voice"))
    assert out[0].text == "Nggih, Master, Inem lihat dulu sebentar." and out[0].kind == "ack"
    assert out[-1].text.startswith("Itu error ModuleNotFoundError") and out[-1].kind == "result"
    assert agent.llm.calls == []


def test_agent_says_why_it_cannot_see(cfg, clock, shots):
    reg = ToolRegistry()
    reg.vision = look(mac=Mac(allowed=False))
    agent = Agent(cfg, FakeLLM(["x"]), "persona", clock=clock, tools=reg)
    assert list(agent.handle("Inem, lihat layarku", "voice"))[-1].text == SCREEN_HELP
