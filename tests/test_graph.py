import json

import pytest

from inem.knowledge.graph import build_graph
from inem.knowledge.index import Index


class FakeKB:
    def __init__(self, index, names):
        self.index, self.names = index, names

    def project_names(self):
        return self.names


def put(ix, project, rel, text):
    ix.put(f"file:/p/{project}/{rel}", "project", rel, f"/p/{project}/{rel}", project, "1", text)


@pytest.fixture
def kb(tmp_path):
    ix = Index(tmp_path / "k.db")
    ix.put("project:shop", "project", "shop", "/p/shop", "shop", "1",
           "Project shop (/p/shop)\nREADME:\n# Shop\n\nOrder dashboard for the warehouse team, built quickly.")
    put(ix, "shop", "package.json", json.dumps({"dependencies": {"react": "^18", "vite": "^5"}}))
    put(ix, "shop", "src/App.tsx", 'import React from "react";\nexport default function App() {}')
    put(ix, "shop", "src/main.tsx", 'import { createRoot } from "react-dom/client";')
    put(ix, "shop", "api/requirements.txt", "fastapi==0.110\nsqlalchemy>=2\n# comment\n")
    put(ix, "shop", "api/main.py", "from fastapi import FastAPI\napp = FastAPI()")
    put(ix, "shop", "Dockerfile", "FROM python:3.12")
    put(ix, "shop", "docs/a.md", "We may send orders to Shopify later.")
    put(ix, "shop", "docs/b.md", "Shopify notes.")
    put(ix, "todo", "app.py", "import fastapi\nimport sqlite3")
    put(ix, "todo", "x.py", "print(1)")
    put(ix, "todo", "y.py", "print(2)")
    ix.put("notion:abc", "notion", "Rapat klien Desember", "https://notion.so/abc", "Catatan", "2026-12-01", "isi")
    return FakeKB(ix, ["shop", "todo"])


def knowledge():
    tools = [{"name": "spotify_play", "description": "Putar lagu", "action": True},
             {"name": "search_knowledge", "description": "Cari info", "action": False},
             {"name": "debt_record", "description": "Catat hutang", "action": True},
             {"name": "improve_self", "description": "Perbarui Inem", "action": True},
             {"name": "knowledge_graph", "description": "Peta", "action": False}]
    return {"memories": [{"id": 1, "content": "Master sedang mengerjakan project shop, rapat tiap Senin", "source": "explicit"},
                         {"id": 2, "content": "Rapat mingguan dengan tim gudang", "source": "auto"}],
            "reminders": [{"id": 3, "text": "telepon Budi soal shop", "when": "besok jam 09.00", "late": False}],
            "tasks": {"vault": "Notion", "items": [{"text": "Siapkan Rapat klien Desember", "due": None, "time": None, "when": ""}]},
            "tools": tools, "status": {"notion": "tersambung", "knowledge": "1 halaman"}, "persona": ""}


LEDGER = {"people": [{"name": "Budi", "key": "budi", "balance": 50000, "text": "Budi berhutang ke Master Rp50.000",
                      "when": "besok", "late": False, "entries": [{"note": "makan siang"}]}]}


def test_graph_links_skills_knowledge_projects_and_people(kb):
    g = build_graph(knowledge(), kb=kb, ledger=LEDGER, features={"memory": True, "voice_id": "on"},
                    self_project="todo")
    n = g.nodes
    assert n["inem"]["type"] == "inem" and n["master"]["type"] == "master"
    assert n["skill:spotify_play"]["label"] == "Memutar lagu" and n["skill:spotify_play"]["cat"] == "skill"
    rel = {(e["source"], e["target"]): e["rel"] for e in g.edges}
    assert rel[("group:music", "skill:spotify_play")] == "termasuk"
    assert rel[("skill:spotify_play", "app:spotify")] == "memakai"
    assert rel[("skill:search_knowledge", "src:notion")] == "membaca"
    assert rel[("skill:debt_record", "src:ledger")] == "mengubah"
    assert rel[("feat:voice_id", "master")] == "mengenali"
    # what the project is built with: manifests, file types, imports; docs-only names are "menyebut"
    for tech in ("tech:react", "tech:vite", "tech:fastapi", "tech:sqlalchemy", "tech:docker", "tech:typescript"):
        assert rel[("project:shop", tech)] == "memakai", tech
    assert rel[("project:shop", "tech:shopify")] == "menyebut"
    assert rel[("project:todo", "tech:fastapi")] == "memakai" and rel[("project:todo", "tech:sqlite")] == "memakai"
    assert rel[("project:todo", "tech:python")] == "memakai" and ("project:shop", "tech:python") not in rel  # 1 file
    assert n["project:shop"]["detail"] == "Order dashboard for the warehouse team, built quickly."
    assert rel[("project:todo", "inem")] == "kode Inem sendiri" and rel[("skill:improve_self", "project:todo")] == "mengubah"
    # personal notes name a project / person / Notion page; shared words become topics
    assert rel[("mem:1", "project:shop")] == "menyebut" and rel[("rem:3", "person:budi")] == "menyebut"
    assert rel[("task:0", "page:abc")] == "menyebut"
    assert n["person:budi"]["balance"] == 50000 and rel[("src:ledger", "person:budi")] == "berisi"
    assert "topic:rapat" in n and rel[("mem:2", "topic:rapat")] == "tentang"
    data = g.to_json()
    assert data["counts"]["project"] == 2 and all("degree" in x for x in data["nodes"])
    json.dumps(data)  # goes over the websocket


def test_describe_and_relations(kb):
    g = build_graph(knowledge(), kb=kb, ledger=LEDGER, features={})
    out = g.describe("FastAPI")
    assert out.startswith("OK: FastAPI (Teknologi)") and "dipakai oleh: " in out and "shop" in out and "todo" in out
    out = g.describe("project shop")
    assert "memakai: " in out and "menyebut: Shopify" in out and "project yang mirip: todo" in out
    out = g.describe("shop", "todo")
    assert "sama-sama terhubung dengan: " in out and "FastAPI" in out
    out = g.describe("Budi", "FastAPI")  # via the project Budi's reminder names
    assert "shop" in out
    assert g.describe("musik").startswith("OK: Musik (Kelompok kemampuan)")
    assert g.describe("zzzz tidak ada").startswith("ERROR")
    assert g.describe().startswith("OK: peta pengetahuan Inem berisi")


def test_graph_without_index_or_ledger():
    g = build_graph({"memories": None, "reminders": None, "tasks": None, "tools": [], "status": {}}, features={})
    assert set(g.nodes) >= {"inem", "master"} and "src:memory" not in g.nodes
    assert g.describe().startswith("OK:")


def test_engine_graph_tool_and_web(cfg, tmp_path):
    from fastapi.testclient import TestClient
    from conftest import FakeLLM
    from inem.engine import Engine
    from inem.web.server import create_app
    cfg.memory.db_path = str(tmp_path / "m.db")
    cfg.history.save = False
    eng = Engine(cfg, mode="text", tts=False, llm=FakeLLM())
    eng.memory.store.add("Master suka kopi tanpa gula")
    out = eng.tools.execute("knowledge_graph", {"topic": "Hutang piutang"})
    assert out.startswith("OK: Hutang piutang")
    app = create_app(eng, cfg, 8765, token="T0K")
    with TestClient(app, base_url="http://127.0.0.1:8765") as c:
        h = {"host": "127.0.0.1:8765"}
        assert c.get("/api/graph", headers=h).status_code == 401
        data = c.get("/api/graph", headers={**h, "x-inem-token": "T0K"}).json()
        assert any(n["type"] == "memory" for n in data["nodes"]) and data["edges"]
        with c.websocket_connect("/ws?token=T0K", headers={"origin": "http://127.0.0.1:8765", **h}) as ws:
            ws.receive_json()
            ws.send_json({"type": "graph"})
            ev = next(e for e in iter(ws.receive_json, None) if e["type"] == "graph")
            assert ev["nodes"] and ev["types"]["tech"] == "Teknologi"
    eng.shutdown()
