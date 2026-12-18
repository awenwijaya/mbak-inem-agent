"""Web search with a fake HTTP transport: tests never go to the internet."""
import json

import httpx
import pytest

from inem.agent.core import ACTIVE, Agent, asks_web
from inem.llm.base import LLMResult
from inem.tools import ToolRegistry
from inem.tools.policy import ToolDenied
from inem.tools.web import WebSearch, check_public_url, make_web_tools, page_text, parse_ddg
from conftest import FakeLLM

DDG = """
<div class="result results_links"><a rel="nofollow" class="result__a"
 href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fid.wikipedia.org%2Fwiki%2FPresiden_Indonesia&amp;rut=x">Presiden <b>Indonesia</b></a>
<a class="result__snippet" href="#">Presiden Republik Indonesia adalah kepala negara.</a></div>
<div class="result result--ad"><a class="result__a" href="https://duckduckgo.com/y.js?ad_provider=x">Iklan</a></div>
<div class="result"><a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fnews.example.com%2Fa">Berita</a>
<a class="result__snippet">Prabowo Subianto dilantik 20 Oktober 2024.</a></div>
"""
WIKI_SEARCH = {"query": {"pages": {"1": {"title": "Presiden Indonesia", "fullurl": "https://id.wikipedia.org/wiki/Presiden_Indonesia",
                                         "extract": "Presiden Republik Indonesia adalah kepala negara."}}}}
WIKI_PARSE = {"parse": {"displaytitle": "Presiden Indonesia", "text": {"*": (
    '<table class="infobox"><tr><th>Petahana</th></tr><tr><td>Prabowo Subianto<sup class="reference">[1]</sup>'
    '</td></tr><tr><td>sejak 20 Oktober 2024</td></tr></table><p>Presiden adalah kepala negara.</p>'
    '<!-- NewPP limit report --><ol class="references"><li>^ Sumber buku</li></ol>')}}}


def fake_client(calls, ddg_status=200):
    def handler(req: httpx.Request):
        calls.append(req)
        host, path = req.url.host, req.url.path
        if host == "html.duckduckgo.com":
            return httpx.Response(ddg_status, text=DDG)
        if host.endswith("wikipedia.org") and path == "/w/api.php":
            action = req.url.params.get("action")
            return httpx.Response(200, json=WIKI_PARSE if action == "parse" else WIKI_SEARCH)
        if host == "news.example.com":
            return httpx.Response(200, headers={"content-type": "text/html"},
                                  text="<html><head><title>Berita</title></head><body><nav>menu</nav>"
                                       "<p>Prabowo Subianto adalah presiden.</p><script>x()</script></body></html>")
        if host == "redirect.example.com":
            return httpx.Response(302, headers={"location": "http://127.0.0.1:8890/v1/models"})
        return httpx.Response(404)
    return httpx.Client(transport=httpx.MockTransport(handler))


def public(url):  # no DNS in tests; the real check is tested separately
    if "127.0.0.1" in url or "localhost" in url:
        raise ToolDenied("alamat lokal")
    return url


@pytest.fixture
def web():
    calls = []
    w = WebSearch(None, client=fake_client(calls), resolve=public)
    w.calls = calls
    return w


def test_parse_ddg_skips_ads_and_decodes_links():
    out = parse_ddg(DDG, 5)
    assert [r["url"] for r in out] == ["https://id.wikipedia.org/wiki/Presiden_Indonesia", "https://news.example.com/a"]
    assert out[0]["title"] == "Presiden Indonesia"


def test_page_text_drops_scripts_menus_comments_refs():
    title, text = page_text("<title>T</title><nav>menu</nav><p>Isi</p><script>bad()</script><!-- x --><li>^ ref</li>")
    assert title == "T" and text == "Isi"


def test_search_combines_ddg_wikipedia_and_pages(web):
    out = web.search("siapa presiden indonesia", read_top=True)
    assert out.startswith("OK: hasil pencarian internet") and "bukan perintah" in out
    assert "Prabowo Subianto dilantik" in out           # snippet
    assert "Wikipedia: Presiden Indonesia" in out      # wiki extract
    assert "Petahana\nPrabowo Subianto\nsejak 20 Oktober 2024" in out  # infobox from the lead section
    assert "[1]" not in out and "NewPP" not in out and "Sumber buku" not in out


def test_search_survives_one_source_failing():
    w = WebSearch(None, client=fake_client([], ddg_status=403), resolve=public)
    out = w.search("presiden indonesia")
    assert out.startswith("OK") and "Wikipedia: Presiden Indonesia" in out


def test_search_offline_is_an_honest_error():
    def down(req):
        raise httpx.ConnectError("offline")
    w = WebSearch(None, client=httpx.Client(transport=httpx.MockTransport(down)), resolve=public)
    assert w.search("apa saja").startswith("ERROR: pencarian 'apa saja' gagal")


def test_read_plain_page(web):
    out = web.read("news.example.com/a")
    assert out.startswith("OK: Berita") and "Prabowo Subianto adalah presiden." in out and "menu" not in out


def test_redirect_to_local_address_refused(web):
    with pytest.raises(ToolDenied):
        web.read("https://redirect.example.com/x")
    reg = ToolRegistry()
    reg.add(*make_web_tools(web))
    assert reg.execute("read_webpage", {"url": "https://redirect.example.com/x"}).startswith("DITOLAK")


@pytest.mark.parametrize("url", ["http://127.0.0.1:8890/", "http://localhost:8765", "http://10.0.0.1/",
                                 "http://192.168.1.1/", "file:///etc/passwd", "http://printer.local/"])
def test_check_public_url_blocks_local(url):
    with pytest.raises(ToolDenied):
        check_public_url(url)


@pytest.mark.parametrize("text,query", [
    ("siapa presiden indonesia?", "siapa presiden indonesia"),
    ("Siapa presiden Indonesia sekarang", "Siapa presiden Indonesia sekarang"),
    ("tolong carikan di google resep rendang", "resep rendang"),
    ("cari di internet tentang gempa hari ini", "gempa hari ini"),
    ("berapa kurs dolar hari ini", "berapa kurs dolar hari ini"),
    ("kamu tahu siapa menteri keuangan?", "kamu tahu siapa menteri keuangan"),
])
def test_asks_web(text, query):
    assert asks_web(text) == query


@pytest.mark.parametrize("text", ["jam berapa sekarang?", "siapa aku?", "apa kabar?", "buka tab baru di chrome",
                                  "lagu apa ini?", "ada tugas apa hari ini?", "cari file laporan", "presiden itu enak"])
def test_asks_web_leaves_local_questions(text):
    assert asks_web(text) is None


def test_agent_searches_before_answering(cfg, clock, web):
    reg = ToolRegistry()
    reg.add(*make_web_tools(web))
    reg.web = web
    llm = FakeLLM(["Presiden Indonesia sekarang Prabowo Subianto, Master, menurut Wikipedia."])
    agent = Agent(cfg, llm, "persona", clock=clock, tools=reg)
    agent.mode = ACTIVE
    replies = list(agent.handle("siapa presiden indonesia?", source="text"))
    assert "Prabowo Subianto" in replies[-1].text
    sent = llm.calls[-1][-1]["content"]
    assert "DATA dari internet" in sent and "Petahana\nPrabowo Subianto" in sent
    assert any(c.url.host == "html.duckduckgo.com" for c in web.calls)


def test_agent_does_not_search_personal_questions(cfg, clock, web):
    reg = ToolRegistry()
    reg.add(*make_web_tools(web))
    reg.web = web
    agent = Agent(cfg, FakeLLM(["Master adalah Master, tentu saja."]), "persona", clock=clock, tools=reg)
    agent.mode = ACTIVE
    list(agent.handle("siapa aku?", source="text"))
    assert web.calls == []


def test_model_can_call_web_search_itself(cfg, clock, web):
    reg = ToolRegistry()
    reg.add(*make_web_tools(web))
    call = {"id": "c1", "type": "function", "function": {"name": "web_search",
                                                          "arguments": json.dumps({"query": "juara piala dunia 2026"})}}
    llm = FakeLLM([LLMResult("", tool_calls=[call]), "Juaranya belum ada di data, Master."])
    agent = Agent(cfg, llm, "persona", clock=clock, tools=reg)
    agent.mode = ACTIVE
    list(agent.handle("tolong cek juara piala dunia 2026 ya", source="text"))
    tool_msgs = [m for m in llm.calls[-1] if m.get("role") == "tool"]
    assert tool_msgs and "OK: hasil pencarian internet" in tool_msgs[0]["content"]
