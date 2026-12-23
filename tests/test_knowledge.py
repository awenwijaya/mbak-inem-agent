"""Looking things up about Master: Notion pages + project files in a local index (fake Notion, temp projects)."""
import subprocess
from types import SimpleNamespace

import pytest

from inem.knowledge import Knowledge, terms
from inem.knowledge.index import chunks_of
from inem.notion.api import NotionAPI, title_of
from inem.tools.policy import PathPolicy
from notion_fake import FakeNotion, rt


def git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                   env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@x", "GIT_COMMITTER_NAME": "t",
                        "GIT_COMMITTER_EMAIL": "t@x", "PATH": "/usr/bin:/bin:/opt/homebrew/bin", "HOME": str(cwd)})


@pytest.fixture
def projects(tmp_path):
    root = tmp_path / "projects"
    pt = root / "production-tracker"
    (pt / "src").mkdir(parents=True)
    (pt / "README.md").write_text("# Production Tracker\n\nMencatat output produksi per line jahit.\n\n"
                                  "## Status\n\nLine 7 sudah pakai barcode, line 8 menyusul Januari.\n")
    (pt / "src" / "app.py").write_text("def hitung_output(line):\n    return TARGET_HARIAN[line]\n")
    (pt / ".env").write_text("API_KEY=rahasia-sekali\n")
    (pt / "node_modules" / "x").mkdir(parents=True)
    (pt / "node_modules" / "x" / "index.js").write_text("// barcode library noise\n")
    (pt / ".gitignore").write_text("node_modules/\n.env\n")
    git(pt, "init", "-q")
    git(pt, "add", ".")
    git(pt, "commit", "-qm", "Tambah halaman laporan line 7")
    wd = root / "wholesale-dashboard"
    wd.mkdir()
    (wd / "notes.md").write_text("Dashboard grosir: harga khusus untuk Toko Sinar Jaya.\n")
    (root / "prompt_testing.md").write_text("Catatan uji prompt.\n")
    return root


@pytest.fixture
def notion(tmp_path):
    fake = FakeNotion()
    sid = fake.add_source("Meeting Notes", {"Judul": {"type": "title", "title": {}},
                                            "Klien": {"type": "select", "select": {"options": []}},
                                            "Tanggal": {"type": "date", "date": {}}})
    fake.add_page("Rapat dengan Sinar Jaya", sid, {"Klien": {"type": "select", "select": {"name": "Sinar Jaya"}},
                                                   "Tanggal": {"type": "date", "date": {"start": "2026-12-18"}}},
                  md="Sinar Jaya minta kirim 500 kodi kaos polos sebelum 10 Januari.\n\nHarga disepakati Rp 42.000.")
    fake.add_page("SOP Packing", md="# SOP Packing\n\nSetiap karton diberi label barcode dan ditimbang.")
    api = NotionAPI(tmp_path / "notion_token.json", http=fake.client, sleep=lambda s: None, min_interval=0)
    api.tokens.update(token="ntn_test")
    return fake, api


@pytest.fixture
def kb(tmp_path, projects, notion, cfg):
    fake, api = notion
    kcfg = SimpleNamespace(db_path=str(tmp_path / "knowledge.db"), project_roots=[str(projects)], max_file_kb=300,
                           project_minutes=10, prefetch=True)
    k = Knowledge(kcfg, PathPolicy(cfg.tools), api, SimpleNamespace(index=True, index_minutes=15, max_pages=2000))
    k.sync("all")
    return k


def test_question_words(tmp_path):
    assert terms("Apa isi laporannya Master tentang barcode line 7?") == ["laporan", "barcode", "line", "7"]
    assert chunks_of("a\n\n" + "b" * 2500)[0] == "a"


def test_notion_pages_and_their_columns_are_searchable(kb, notion):
    out = kb.report("kapan Sinar Jaya minta kirim kaos?")
    assert out.startswith("OK: hasil pencarian")
    notion_part, project_part = out.split("DARI PROJECT DI KOMPUTER:") if "DARI PROJECT" in out else (out, "")
    assert "DARI NOTION:\n1. Rapat dengan Sinar Jaya (database Meeting Notes)" in notion_part
    assert "500 kodi kaos polos sebelum 10 Januari" in notion_part and "Klien: Sinar Jaya" in kb.index.text(
        kb.find_notion("rapat sinar jaya")[0])
    assert "Toko Sinar Jaya" in project_part  # the project that mentions them too, after Notion


def test_project_files_are_searchable_but_not_secrets_or_ignored_files(kb):
    out = kb.report("barcode line 7")
    assert "production-tracker/README.md" in out and "Line 7 sudah pakai barcode" in out
    assert "node_modules" not in out
    assert "rahasia-sekali" not in kb.report("API_KEY rahasia")
    ids = kb.index.ids("project")
    assert not any(i.endswith("/.env") for i in ids) and any(i.endswith("prompt_testing.md") for i in ids)


def test_project_question_looks_in_that_project_first(kb):
    _, hits = kb.search("project production tracker statusnya bagaimana?")
    assert hits[0].project == "production-tracker"
    assert kb.mentioned_project("gimana wholesale dashboard?") == "wholesale-dashboard"


def test_project_info_reads_readme_and_git(kb):
    out = kb.project_info("production tracker")
    assert out.startswith("OK: Project production-tracker")
    assert "Mencatat output produksi" in out and "Tambah halaman laporan line 7" in out and "Git: branch" in out


def test_read_a_notion_page_by_title(kb):
    out = kb.read_notion("sop packing")
    assert out.startswith("OK: halaman Notion 'SOP Packing'") and "ditimbang" in out


def test_unchanged_pages_are_not_read_again_and_removed_ones_go(kb, notion):
    fake, api = notion
    before = sum(1 for m, p, b in fake.requests if p.endswith("/markdown"))
    assert kb.sync("notion")["notion"]["read"] == 0
    assert sum(1 for m, p, b in fake.requests if p.endswith("/markdown")) == before
    pid = next(p for p, v in fake.pages.items() if title_of(v) == "SOP Packing")
    fake.pages[pid]["in_trash"] = True
    assert kb.sync("notion")["notion"]["removed"] == 1
    assert "SOP Packing" not in kb.report("sop packing karton")


def test_changed_project_file_is_read_again(kb, projects):
    (projects / "wholesale-dashboard" / "notes.md").write_text("Dashboard grosir: diskon Toko Makmur 5%.\n")
    kb.sync("projects")
    assert "Toko Makmur" in kb.report("diskon toko makmur")


def test_without_notion_only_projects_are_searched(tmp_path, projects, cfg):
    kcfg = SimpleNamespace(db_path=str(tmp_path / "k2.db"), project_roots=[str(projects)])
    k = Knowledge(kcfg, PathPolicy(cfg.tools))
    k.sync("all")
    assert "production-tracker" in k.report("barcode line 7") and k.notion is None


# ---- the agent looks things up before answering -------------------------------------------------------------
@pytest.fixture
def agent(cfg, kb):
    from conftest import FakeLLM
    from inem.agent.core import ACTIVE, Agent
    from inem.tools import build_registry
    reg = build_registry(cfg)
    from inem.tools.knowledge import make_knowledge_tools
    reg.knowledge = kb
    reg.add(*make_knowledge_tools(kb))
    llm = FakeLLM(["Menurut catatan rapat di Notion, Sinar Jaya minta 500 kodi, Master."])
    a = Agent(cfg, llm, "Kamu Inem.", tools=reg)
    a.mode = ACTIVE
    return a, llm


def test_question_about_masters_work_is_answered_from_notion(agent):
    a, llm = agent
    list(a.handle("Sinar Jaya minta kirim berapa kodi?"))
    prompt = llm.calls[-1][-1]["content"]
    assert "DATA dari Notion Master dan project" in prompt and "500 kodi kaos polos" in prompt
    assert prompt.index("DARI NOTION") < prompt.index("Rapat dengan Sinar Jaya")


def test_small_talk_gets_no_lookup(agent):
    a, llm = agent
    list(a.handle("apa kabar hari ini?"))
    assert "DATA dari Notion" not in llm.calls[-1][-1]["content"]
