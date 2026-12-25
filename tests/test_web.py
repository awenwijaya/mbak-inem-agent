import asyncio
import importlib.util
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from inem.engine import Engine
from inem.web.server import create_app
from conftest import FakeLLM

ROOT = Path(__file__).resolve().parent.parent
H = {"host": "127.0.0.1:8765"}
ORIGIN = {"origin": "http://127.0.0.1:8765", "host": "127.0.0.1:8765"}


@pytest.fixture
def client(cfg, tmp_path):
    cfg.memory.db_path = str(tmp_path / "m.db")
    cfg.history.save = False
    eng = Engine(cfg, mode="text", tts=False, llm=FakeLLM(replies=["Halo juga, Master."]))
    app = create_app(eng, cfg, 8765, token="T0K")
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        c.engine = eng
        yield c
    eng.shutdown()


def test_localhost_only_host_header(client):
    assert client.get("/", headers=H).status_code == 200
    assert client.get("/", headers={"host": "evil.example:8765"}).status_code == 403
    assert client.get("/", headers={"host": "192.168.1.5:8765"}).status_code == 403


def test_page_has_token_and_no_external_resources(client):
    html = client.get("/", headers=H).text
    assert '"token": "T0K"' in html and "http://" not in html.replace("http://127.0.0.1", "") and "https://" not in html
    assert "Content-Security-Policy" in client.get("/", headers=H).headers


def test_api_requires_token(client):
    assert client.get("/api/memory", headers=H).status_code == 401
    assert client.get("/api/memory", headers={**H, "x-inem-token": "T0K"}).json() == []


def test_websocket_rejects_bad_token_or_origin(client):
    for url, hdr in [("/ws?token=nope", ORIGIN), ("/ws?token=T0K", {"origin": "http://evil.example"}), ("/ws?token=T0K", {})]:
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect(url, headers=hdr) as ws:
                ws.receive_json()


def test_websocket_conversation(client):
    with client.websocket_connect("/ws?token=T0K", headers=ORIGIN) as ws:
        hello = ws.receive_json()
        assert hello["type"] == "hello" and hello["state"]["mode"] == "STANDBY"
        ws.send_json({"type": "text", "text": "apa kabar?"})
        ev = next(e for e in iter(ws.receive_json, None) if e["type"] in ("hint", "reply"))
        assert ev["type"] == "hint"  # standby: needs the wake word first
        ws.send_json({"type": "text", "text": "Mbak Inem"})
        ev = next(e for e in iter(ws.receive_json, None) if e["type"] == "reply")
        assert ev["text"] == "Yes Master, ada yang bisa Inem bantu?" and ev["wave"] is True
        ws.send_json({"type": "text", "text": "apa kabar?"})
        ev = next(e for e in iter(ws.receive_json, None) if e["type"] == "reply")
        assert ev["kind"] == "chat" and "Master" in ev["text"]
        ws.send_json({"type": "memories", "q": ""})
        assert next(e for e in iter(ws.receive_json, None) if e["type"] == "memories")["items"] == []


def test_missing_avatar_falls_back(cfg, tmp_path):
    cfg.avatar.generated_dir = str(tmp_path / "gen")
    cfg.memory.db_path = str(tmp_path / "m.db")
    eng = Engine(cfg, mode="text", tts=False, llm=FakeLLM())
    with TestClient(create_app(eng, cfg, 8765, token="T"), base_url="http://127.0.0.1:8765") as c:
        assert c.get("/avatar/header.png", headers=H).status_code == 404
        html = c.get("/", headers=H).text
        assert '"avatar": false' in html and ">MI<" in html
        assert c.get("/avatar/..%2Fconfig.yaml", headers=H).status_code == 404
    eng.shutdown()


def test_build_avatar_missing_source_writes_only_initials(cfg, tmp_path):
    spec = importlib.util.spec_from_file_location("build_avatar", ROOT / "scripts/build_avatar.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    cfg.avatar.path = str(tmp_path / "missing.png")
    cfg.avatar.generated_dir = str(tmp_path / "gen")
    assert mod.main(cfg) == 1
    assert sorted(p.name for p in (tmp_path / "gen").iterdir()) == ["initials.png", "initials_64.png"]


def test_page_boots_avatar_animations(client):
    import json, re
    html = client.get("/", headers=H).text
    boot = json.loads(re.search(r'<script id="boot" type="application/json">(.*?)</script>', html, re.S).group(1))
    ov = boot["overlays"]
    assert ov["animations"] is True and ov["header"] == {"cx": 0.51, "cy": 0.4, "r": 0.4}
    m = ov["mouth"]
    assert 0 < m["cx"] < 1 and 0 < m["w"] < 0.3 and 0 < m["open"] < 0.05 and m["chin"] > 0 and m["fade"] > 0
    xs = [x for x, _ in m["edge"]]
    assert len(xs) >= 2 and xs == sorted(xs)
    # the measured teeth edge spans the mouth, corner to corner, and lies in the lower half of her face
    assert abs(xs[0] - (m["cx"] - m["w"] / 2)) < 0.01 and abs(xs[-1] - (m["cx"] + m["w"] / 2)) < 0.01
    assert all(0.3 < y < 0.5 for _, y in m["edge"])
    assert 'class="ears"' in html and 'class="book"' in html  # listening waves and the book while thinking


def test_animation_settings_fall_back_when_broken(cfg):
    from types import SimpleNamespace
    from inem.web.server import MOUTH, _animation
    cfg.avatar.mouth = SimpleNamespace(cx=0.5, edge="nonsense")
    a = _animation(cfg)
    assert a["mouth"]["cx"] == 0.5 and a["mouth"]["w"] == MOUTH["w"] and a["mouth"]["edge"] == MOUTH["edge"]
    cfg.avatar.mouth = SimpleNamespace(edge=[[0.6, 0.41], [0.5, 0.39]])
    assert _animation(cfg)["mouth"]["edge"] == [[0.5, 0.39], [0.6, 0.41]]  # kept, sorted left to right
    cfg.avatar.animations = False
    assert _animation(cfg)["animations"] is False
    del cfg.avatar.mouth, cfg.avatar.header
    a = _animation(cfg)
    assert a["mouth"]["edge"] == MOUTH["edge"] and a["header"]["r"] == 0.4


def test_generated_avatar_files_exist():
    gen = ROOT / "assets/avatar/generated"
    if not gen.exists():
        pytest.skip("run scripts/build_avatar.py first")
    for f in ["header.png", "medium.png", "medium@2x.png", "wave.jpg", "Inem.icns", "menubar_standby.png",
              "menubar_active@2x.png", "menubar_muted.png", "face_18.png", "face_36.png"]:
        assert (gen / f).exists(), f
    assert (ROOT / "assets/avatar/original/inem.png").read_bytes() == (ROOT / "assets/avatar/inem.png").read_bytes()


def test_tts_envelope_from_real_say(tmp_path):
    import shutil, subprocess
    from inem.audio.tts import envelope
    if not shutil.which("say"):
        pytest.skip("no say")
    wav = tmp_path / "s.wav"
    subprocess.run(["say", "-v", "Damayanti", "-o", str(wav), "--file-format=WAVE", "--data-format=LEI16@22050",
                    "Nggih, Master."], check=True)
    env = envelope(wav)
    assert len(env) > 10 and max(env) == 1.0 and min(env) < 0.2


def test_knowledge_api_requires_token_and_lists_everything(client):
    eng = client.engine
    assert client.get("/api/knowledge", headers=H).status_code == 401
    eng.memory.store.add("Master suka kopi tubruk", source="explicit")
    if eng.reminders is not None:
        import datetime as dt
        eng.reminders.add("minum obat", dt.datetime.now() + dt.timedelta(hours=1))
    k = client.get("/api/knowledge", headers={**H, "x-inem-token": "T0K"}).json()
    assert [m["content"] for m in k["memories"]] == ["Master suka kopi tubruk"]
    assert k["memories"][0]["source"] == "explicit"
    if eng.reminders is not None:
        assert k["reminders"][0]["text"] == "minum obat" and not k["reminders"][0]["late"]
    assert set(k["status"]) >= {"memory", "voice_id", "reminders", "obsidian", "spotify", "web_search", "model"}
    assert k["status"]["memory"] is True
    assert all({"name", "description", "action"} <= set(t) for t in k["tools"])
    assert "Inem" in k["persona"]


def test_knowledge_over_websocket(client):
    client.engine.memory.store.add("Kucing Master bernama Mochi")
    with client.websocket_connect("/ws?token=T0K", headers=ORIGIN) as ws:
        ws.receive_json()  # hello
        ws.send_json({"type": "knowledge"})
        ev = next(e for e in iter(ws.receive_json, None) if e["type"] == "knowledge")
        assert ev["memories"][0]["content"] == "Kucing Master bernama Mochi"


def test_knowledge_shows_obsidian_tasks(cfg, tmp_path):
    vault = tmp_path / "Vault"
    (vault / ".obsidian").mkdir(parents=True)
    (vault / "Tugas.md").write_text("- [ ] bayar listrik 📅 2020-01-01\n- [x] sudah beres\n- [ ] beli beras\n")
    cfg.memory.db_path = str(tmp_path / "m.db")
    cfg.history.save = False
    cfg.tools.enabled = True
    cfg.obsidian.enabled, cfg.obsidian.vault = True, str(vault)
    eng = Engine(cfg, mode="text", tts=False, llm=FakeLLM())
    try:
        k = eng.knowledge()
        items = {t["text"]: t for t in k["tasks"]["items"]}
        assert set(items) == {"bayar listrik", "beli beras"}
        assert items["bayar listrik"]["late"] and items["beli beras"]["due"] is None
        assert k["status"]["obsidian"] == "Vault"
        assert any(t["name"] == "list_tasks" for t in k["tools"])
    finally:
        eng.shutdown()
