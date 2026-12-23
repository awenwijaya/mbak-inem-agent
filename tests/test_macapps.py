"""In-app actions (Chrome tab, Word document, menus, shortcuts) with a fake AppleScript runner: no real app is touched."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from inem.agent.core import ACTIVE, Agent
from inem.tools import ToolRegistry
from inem.tools import macapps as M
from inem.tools.app_commands import match
from inem.tools.macapps import AppActions, make_macapp_tools, normalize_url, parse_keys, resolve_app
from inem.tools.policy import PathPolicy, ToolDenied
from conftest import FakeLLM

INSTALLED = {"Google Chrome", "Safari", "Microsoft Word", "Microsoft Excel", "Microsoft PowerPoint", "Microsoft Outlook",
             "TextEdit", "Finder", "Terminal", "Visual Studio Code", "Warp"}
MENU_ROWS = ("File\tNew Window\ttrue\nFile\tNew File\ttrue\nFile\tOpen Recent\ttrue\nFile\tClose Window\ttrue\n"
             "Edit\tUndo\tfalse\nEdit\tFind…\ttrue\nView\tEnter Full Screen\ttrue\nWindow\tNew Window\ttrue\n")


class FakeOsa:
    def __init__(self):
        self.calls = []
        self.tabs = "1\t1\tGmail\thttps://mail.google.com/\n1\t2\tYouTube\thttps://www.youtube.com/\n"
        self.reply = "OK"

    def __call__(self, script, *args, timeout=20):
        name = next(n for n in ("CHROME", "SAFARI", "WORD", "EXCEL", "POWERPOINT", "OUTLOOK", "TEXTEDIT", "FINDER",
                                "TERMINAL", "MENUS", "CLICK", "KEYS", "TYPE") if getattr(M, n) == script)
        self.calls.append((name, args))
        if name == "MENUS":
            return MENU_ROWS
        if name in ("CHROME", "SAFARI") and args[0] == "list_tabs":
            return self.tabs
        return self.reply


def fake_find(name, policy=None):
    want = name.lower()
    for app in INSTALLED:
        if app.lower() == want or app.lower().startswith(want):
            return Path(f"/Applications/{app}.app")
    return None


@pytest.fixture
def acts(cfg, monkeypatch):
    monkeypatch.setattr(AppActions, "bundle_id", staticmethod(lambda app: "com.test." + app.stem.replace(" ", "")))
    a = AppActions(PathPolicy(cfg.tools), SimpleNamespace(default_browser="Google Chrome", fast_commands=True),
                   runner=FakeOsa(), finder=fake_find, is_running=lambda bid: True, launch=lambda app: None)
    return a


def tools(acts):
    reg = ToolRegistry()
    reg.add(*make_macapp_tools(acts))
    reg.apps = acts
    return reg


# ---- names, urls, keys -------------------------------------------------------------------------------------
def test_resolve_app_aliases():
    assert resolve_app("chrome") == "Google Chrome"
    assert resolve_app("Google Chrome.app") == "Google Chrome"
    assert resolve_app("ms word") == "Microsoft Word"
    assert resolve_app("aplikasi excel") == "Microsoft Excel"
    assert resolve_app("power point") == "Microsoft PowerPoint"
    assert resolve_app("photoshop") is None


def test_normalize_url():
    assert normalize_url("youtube.com") == "https://youtube.com"
    assert normalize_url("https://a.b/c") == "https://a.b/c"
    assert normalize_url("resep rendang").startswith("https://www.google.com/search?q=resep+rendang")
    with pytest.raises(ToolDenied):
        normalize_url("javascript:alert(1)")


def test_parse_keys():
    assert parse_keys("cmd+shift+T") == ("t", ["cmd", "shift"])
    assert parse_keys("command-return") == ("code:36", ["cmd"])
    assert parse_keys("cmd+-") == ("-", ["cmd"])
    with pytest.raises(ValueError):
        parse_keys("hyper+x")


# ---- recipes -----------------------------------------------------------------------------------------------
def test_chrome_new_tab_and_url(acts):
    assert acts.action("chrome", "new_tab").startswith("OK: tab baru dibuka di Google Chrome")
    out = acts.action("Chrome", "new_tab", url="youtube.com")
    assert "https://youtube.com" in out
    assert acts.osa.calls[-1] == ("CHROME", ("new_tab", "https://youtube.com", ""))


def test_default_browser_when_no_app(acts):
    acts.action(None, "new_tab")
    assert acts.osa.calls[-1][0] == "CHROME"


def test_no_window_reported(acts):
    acts.osa.reply = "NOWIN"
    assert acts.action("chrome", "close_tab").startswith("ERROR: tidak ada jendela")


def test_switch_and_list_tabs(acts):
    assert "2 tab terbuka" in acts.action("chrome", "list_tabs")
    out = acts.action("chrome", "switch_tab", text="youtube")
    assert out == "OK: pindah ke tab 'YouTube' di Google Chrome"
    assert acts.osa.calls[-1] == ("CHROME", ("switch_tab", "", "1,2"))
    assert acts.action("chrome", "switch_tab", text="facebook").startswith("ERROR")


def test_word_new_document_with_text(acts):
    out = acts.action("word", "new_document", text="Surat untuk Pak RT")
    assert out.startswith("OK: dokumen baru dibuat di Microsoft Word dan teksnya")
    assert acts.osa.calls[-1] == ("WORD", ("Surat untuk Pak RT",))


def test_action_aliases_and_unknown(acts):
    assert acts.action("excel", "new_workbook").startswith("OK: workbook baru")
    assert acts.action("powerpoint", "new_presentation").startswith("OK: presentasi baru")
    assert "tidak tersedia untuk Microsoft Word" in acts.action("word", "new_tab")
    assert "app_menu" in acts.action("Visual Studio Code", "new_document")


def test_outlook_only_drafts(acts):
    out = acts.action("outlook", "new_email", to="a@b.c", subject="Halo", text="Isi")
    assert "Belum dikirim" in out
    assert acts.osa.calls[-1] == ("OUTLOOK", ("a@b.c", "Halo", "Isi"))


def test_finder_blocks_cloud(acts, tmp_path):
    with pytest.raises(ToolDenied):
        acts.action("finder", "new_window", path="~/Library/CloudStorage")
    reg = tools(acts)
    assert reg.plan("app_action", {"app": "finder", "action": "new_window",
                                   "path": "~/Library/Mobile Documents"}).kind == "deny"
    assert acts.action("finder", "new_window", path=str(tmp_path)).startswith("OK: jendela Finder")


def test_safari_private_uses_shortcut(acts):
    acts.action("safari", "private_window")
    assert acts.osa.calls[-1] == ("KEYS", ("com.test.Safari", "n", "cmd", "shift"))


# ---- generic layer -----------------------------------------------------------------------------------------
def test_menu_click_by_path_and_by_item(acts):
    assert acts.click_menu("Visual Studio Code", "File > New File") == "OK: Visual Studio Code > File > New File dipilih"
    assert acts.osa.calls[-1] == ("CLICK", ("com.test.VisualStudioCode", "File", "New File"))
    assert acts.click_menu("visual studio code", "find") == "OK: Visual Studio Code > Edit > Find… dipilih"  # … and case ignored
    assert "beberapa menu" in acts.click_menu("Visual Studio Code", "New Window")
    assert "nonaktif" in acts.click_menu("Visual Studio Code", "Edit > Undo")
    assert acts.click_menu("Visual Studio Code", "Fiel > Enter Full Screen").startswith("ERROR")
    assert acts.click_menu("Visual Studio Code", "View > Enter Fullscreen").endswith("Enter Full Screen dipilih")


def test_list_menus(acts):
    out = acts.list_menus("Visual Studio Code", "edit")
    assert out.splitlines()[1] == "Edit: Undo (nonaktif); Find…"


def test_confirmations(acts):
    reg = tools(acts)
    assert reg.plan("app_menu", {"app": "Visual Studio Code", "item": "File > New File"}).kind == "run"
    assert reg.plan("app_menu", {"app": "Visual Studio Code", "item": "File > Close Window"}).kind == "confirm"
    assert reg.plan("app_shortcut", {"app": "Safari", "keys": "cmd+t"}).kind == "run"
    for keys in ("cmd+q", "cmd+delete", "cmd+return"):
        assert reg.plan("app_shortcut", {"app": "Outlook", "keys": keys}).kind == "confirm", keys
    assert reg.plan("app_type", {"app": "Word", "text": "halo"}).kind == "run"
    assert reg.plan("app_type", {"app": "Word", "text": "halo\n"}).kind == "confirm"


def test_typing_into_terminals_denied(acts):
    reg = tools(acts)
    for app in ("Terminal", "Warp", "iTerm2"):
        assert reg.plan("app_type", {"app": app, "text": "rm -rf ~"}).kind == "deny", app


def test_tool_errors_never_crash(acts):
    def boom(*a, **k):
        raise PermissionError(M.AX_HELP)
    acts.osa = boom
    out = tools(acts).execute("app_shortcut", {"app": "Safari", "keys": "cmd+t"})
    assert out.startswith("ERROR: PermissionError") and "Accessibility" in out


# ---- fast path ---------------------------------------------------------------------------------------------
@pytest.mark.parametrize("text,want", [
    ("Buka tab baru di Chrome.", ("Google Chrome", "new_tab", {})),
    ("tolong bukain tab baru dong", (None, "new_tab", {})),
    ("buka tab baru di safari ya", ("Safari", "new_tab", {})),
    ("buka youtube.com di chrome", ("Google Chrome", "new_tab", {"url": "youtube.com"})),
    ("buka tab baru ke tokopedia.com", (None, "new_tab", {"url": "tokopedia.com"})),
    ("buka jendela incognito", (None, "private_window", {})),
    ("buka jendela baru di finder", ("Finder", "new_window", {})),
    ("bikin dokumen baru di word", ("Microsoft Word", "new_document", {})),
    ("buat dokumen word baru", ("Microsoft Word", "new_document", {})),
    ("buatkan presentasi baru pakai powerpoint", ("Microsoft PowerPoint", "new_document", {})),
    ("bikin excel baru", ("Microsoft Excel", "new_document", {})),
    ("tutup tab ini", (None, "close_tab", {})),
    ("refresh halamannya", (None, "reload", {})),
])
def test_fast_path_matches(text, want):
    assert match(text) == want


@pytest.mark.parametrize("text", [
    "buka laporan.docx", "buat folder baru", "buka jendela baru", "buka tab baru di word", "buat catatan baru",
    "bikin dokumen baru", "tab baru itu apa sih", "buat dokumen baru di word lalu tulis surat lamaran",
    "buka file laporan", "buka file", "buka foto liburan", "buka youtube",
])
def test_fast_path_leaves_the_rest_to_the_model(text):
    assert match(text) is None


FAKE_APPS = {n.lower(): Path(f"/Applications/{n}.app") for n in
             ["Google Chrome", "Safari", "Spotify", "WhatsApp", "Microsoft Word", "System Settings", "Terminal",
              "Bluetooth File Exchange", "Photo Booth"]}


@pytest.fixture(autouse=True)
def _apps(monkeypatch):  # the same "installed" apps on every machine
    monkeypatch.setattr(M, "installed_apps", lambda max_age_s=60.0: FAKE_APPS)


@pytest.mark.parametrize("text,app", [
    ("buka Google Chrome.", "Google Chrome"), ("buka chrome", "Google Chrome"), ("tolong bukain spotify dong", "Spotify"),
    ("Buka WhatsApp", "WhatsApp"), ("buka word", "Microsoft Word"), ("jalankan aplikasi terminal", "Terminal"),
    ("buka settings", "System Settings"), ("open safari", "Safari"),
])
def test_open_installed_app_without_the_model(text, app):
    got = match(text)
    assert got[:2] == (app, "open_app")
    # one word of a longer name ("settings" -> System Settings) is marked as a guess: an item on screen may win
    assert got[2] == ({"guess": True} if text == "buka settings" else {})


@pytest.mark.parametrize("text", ["buka file", "buka photo", "buka kalkulator", "buka spotify lalu putar lagu jazz",
                                  "buka whatsapp, carikan kontak Budi", "buka chat budi", "buka yang pertama"])
def test_open_app_only_when_clearly_installed(text):
    assert match(text) is None


def test_open_app_fast_path_runs_the_open_app_tool(cfg, acts):
    from inem.tools.base import Tool, params, s
    opened = []
    reg = tools(acts)
    reg.add(Tool("open_app", "Buka aplikasi.", params(["name"], name=s("nama")),
                 lambda a: opened.append(a["name"]) or f"OK: aplikasi {a['name']} dibuka"))
    a = Agent(cfg, FakeLLM(down=True), "persona", tools=reg)
    a.mode = ACTIVE
    out = [(r.kind, r.text) for r in a.handle("buka google chrome", "voice")]
    assert out == [("ack", "Yes, Master."), ("result", "Aplikasi Google Chrome dibuka, Master.")]
    assert opened == ["Google Chrome"] and a.llm.calls == []  # works while the model is still loading


def test_agent_runs_app_command_without_model(cfg, clock, acts):
    llm = FakeLLM(["(model tidak boleh dipanggil)"])
    agent = Agent(cfg, llm, "persona", clock=clock, tools=tools(acts))
    agent.mode = ACTIVE
    replies = list(agent.handle("buka tab baru di chrome", source="text"))
    assert [r.kind for r in replies] == ["ack", "result"]
    assert replies[1].text == "Tab baru dibuka di Google Chrome, Master."
    assert llm.calls == []
    assert acts.osa.calls[-1][0] == "CHROME"


def test_agent_reports_app_failure(cfg, clock, acts):
    def boom(*a, **k):
        raise PermissionError(M.AUTOMATION_HELP)
    acts.osa = boom
    agent = Agent(cfg, FakeLLM(), "persona", clock=clock, tools=tools(acts))
    agent.mode = ACTIVE
    replies = list(agent.handle("bikin dokumen word baru", source="text"))
    assert replies[-1].text.startswith("Maaf, Inem belum bisa melakukan itu karena macOS belum mengizinkan")
