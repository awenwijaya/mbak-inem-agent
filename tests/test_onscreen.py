"""Acting in any app by what its window shows, against fake apps (never Master's real screen).

The fakes copy how the real apps look to Accessibility: Notes (folders, a note list of static texts, a search box,
a Delete button), System Settings (a sidebar plus a Wi-Fi switch with the same name), Chrome tabs, Finder."""
from types import SimpleNamespace

import pytest

from conftest import FakeLLM
from inem.agent import responder as R
from inem.agent.core import ACTIVE, Agent
from inem.tools import macapps as M
from inem.tools.base import Tool, ToolRegistry, params, s
from inem.tools.macapps import KEYS, TYPE
from inem.tools.onscreen import (FINDER_BID, FINDER_DIR, FINDER_GO, SETTINGS_BID, AppScreen, Confirm,
                                 make_onscreen_tools, match)
from inem.tools.policy import PathPolicy
from inem.tools.screen import FIELD_ROLES, WA_BID, Item, ScreenReader

NOTES, CHROME, TERM = "com.apple.Notes", "com.google.Chrome", "dev.warp.Warp-Stable"
APPS = {NOTES: ("Notes", 10), SETTINGS_BID: ("System Settings", 11), CHROME: ("Google Chrome", 12),
        FINDER_BID: ("Finder", 13), WA_BID: ("WhatsApp", 77), TERM: ("Warp", 14)}
TITLES = ["Belanja Bulanan", "Rapat Klien Sinar Jaya", "Ide Konten Instagram"]
ARCHIVE = ["Resep Rendang", "Rapat Vendor Kain", "Catatan Lama 2025"]  # only found through the search box
TG_CHATS = [("Work Storage", "Oct 5", "file terbaru"), ("Tim Lumbung Group", "Jan 18", "Galih: lokasi rapat"),
            ("Saved Messages", "Jul 14", "Photo"), ("Galih Saputra", "14:13", "nanti saya kabari ya"),
            ("Vihara Buddha Sakyamuni", "10:05", "jadwal minggu ini")]
TG_HIDDEN = ["Lala", "Bayu Santoso"]


class FakeApps:
    def __init__(self, front=NOTES, trusted=True):
        self.front_bid, self.trusted = front, trusted
        self.running_bids = {NOTES, SETTINGS_BID, CHROME, FINDER_BID, WA_BID, TERM}
        self.note, self.query, self.pane, self.wifi = None, "", "Wi-Fi", True
        self.pressed, self.opened, self.scrolled, self.scripts, self.activated = [], [], [], [], []
        self.focused_item = None
        self.press_shows = True  # False: a single press only selects (Finder-like rows need a double click)
        self.finder_dir, self.finder_went = "", []
        self.search = Item("AXTextField", "", 700, 20, 220, 28)
        self.body = Item("AXTextArea", "", 600, 300, 900, 600)  # the note's text: never typed into
        self.page_on, self.page_reads_left, self.web_calls, self.tg_chat = False, 2, 0, None
        self.chrome_tab = "New Tab"

    # -- MacBackend --
    def ax_trusted(self):
        return self.trusted

    def ask_ax(self):
        pass

    def screen_allowed(self, ask=False):
        return False

    def front_app(self):
        n, pid = APPS[self.front_bid]
        return n, self.front_bid, pid

    def running(self):
        return [(APPS[b][0], b, APPS[b][1]) for b in APPS if b in self.running_bids]

    def pid_of(self, bid):
        return APPS[bid][1] if bid in self.running_bids else None

    def activate(self, bid):
        self.activated.append(bid)
        self.running_bids.add(bid)
        self.front_bid = bid

    def window_box(self, pid):
        return (0.0, 0.0, 1500.0, 950.0)

    def window_title(self, pid):
        return {10: self.note or "Notes", 11: self.pane}.get(pid, "")

    def ax_items(self, pid, max_nodes=4000, max_s=4.0):
        its = self._items(pid)
        for i in its:
            i.ref = i.ref or i.label
        return its

    def _items(self, pid):
        if pid == 10:
            f = self.search
            its = [Item(f.role, f"[kolom Search: {self.query}]" if self.query else "[kolom kosong: Search]",
                        f.x, f.y, f.w, f.h, raw=self.query),
                   Item("AXButton", "[tombol: Delete]", 500, 20, 30, 28, raw="Delete"),
                   Item("AXCheckBox", "Pin", 540, 20, 30, 28, raw="Pin"),
                   Item("AXStaticText", "Notes", 20, 100, 80, 16), Item("AXStaticText", "Work", 20, 130, 80, 16)]
            rows = [t for t in TITLES + ARCHIVE if all(w in t.lower() for w in self.query.lower().split())] \
                if self.query else TITLES
            for k, t in enumerate(rows):
                its += [Item("AXStaticText", t, 250, 100 + 60 * k, 8.0 * len(t), 16),
                        Item("AXStaticText", f"isi {t.split()[0].lower()}...", 250, 120 + 60 * k, 200, 14)]
            if self.note:
                its += [Item("AXStaticText", self.note, 600, 80, 300, 22),
                        Item("AXStaticText", f"teks catatan {self.note}", 600, 120, 500, 16)]
            return its
        if pid == 11:
            its = [Item("AXTextField", "[kolom kosong: Search]", 20, 40, 180, 26)]
            its += [Item("AXStaticText", n, 30, 100 + 30 * k, 90, 16)
                    for k, n in enumerate(["Wi-Fi", "Bluetooth", "Network", "Notifications", "Sound"])]
            its.append(Item("AXHeading", self.pane, 400, 40, 120, 22))
            if self.pane == "Wi-Fi":
                its.append(Item("AXCheckBox", "Wi-Fi", 1300, 120, 40, 22, raw="Wi-Fi"))
            return its
        if pid == 14:
            return [Item("AXStaticText", "awen@mac ~ % ls", 10, 40, 300, 16)]
        if pid == 12:
            return self._chrome()
        return []

    def _chrome(self):
        """Chrome as Accessibility sees it (Dec 2026, web.telegram.org): only the toolbar until the screen-reader
        flag is set; then each chat is a link labelled with the whole row, holding a button with just the name.
        Chats scrolled out of the list stay in the tree as 1-px lines at the bottom."""
        its = [Item("AXRadioButton", "Telegram - Pinned", 12, 168, 32, 32, raw="Telegram - Pinned"),
               Item("AXRadioButton", "New Tab", 12, 204, 32, 32, raw="New Tab"),
               Item("AXButton", "[tombol: Back]", 114, 6, 34, 34, raw="Back"),
               Item("AXTextField", "[kolom Address and search bar: web.telegram.org/a/]", 400, 8, 500, 30)]
        if not self.page_on:
            return its
        if self.page_reads_left > 0:  # the page tree takes a moment to be built
            self.page_reads_left -= 1
            return its + [Item("AXWebArea", "Telegram Web", 56, 47, 1416, 830)]
        its.append(Item("AXWebArea", "Telegram Web", 56, 47, 1416, 830))
        for k, (name, when, preview) in enumerate(TG_CHATS):
            y = 231 + 65 * k
            its += [Item("AXLink", f"{name} {when} {preview}", 77, y, 340, 65, raw=f"{name} {when} {preview}"),
                    Item("AXButton", f"[tombol: {name}]", 141, y + 11, 8.0 * len(name), 22, raw=name),
                    Item("AXStaticText", when, 370, y + 12, 40, 16)]
            if ": " in preview:  # "Galih: lokasi rapat": the sender is a text of its own
                who, msg = preview.split(": ", 1)
                its += [Item("AXStaticText", who, 141, y + 38, 8.0 * len(who), 18),
                        Item("AXStaticText", msg, 141 + 8.0 * len(who) + 10, y + 38, 200, 18)]
            else:
                its.append(Item("AXStaticText", preview, 141, y + 38, 260, 18))
        for name in TG_HIDDEN:
            its += [Item("AXLink", f"{name} kemarin halo", 77, 862, 340, 1, raw=f"{name} kemarin halo"),
                    Item("AXButton", f"[tombol: {name}]", 141, 862, 60, 1, raw=name)]
        if self.tg_chat:
            its += [Item("AXHeading", self.tg_chat, 760, 60, 200, 24), Item("AXStaticText", "online", 760, 86, 60, 14),
                    Item("AXStaticText", "pesan terakhir", 900, 700, 200, 18)]
            if self.tg_chat == "Tim Lumbung Group":  # a message in the group: its sender's name is a text too
                its += [Item("AXStaticText", "Galih", 900, 640, 70, 16),
                        Item("AXStaticText", "https://maps.app.goo.gl/1abc", 900, 660, 220, 16)]
        return its

    def enable_web(self, pid):
        self.web_calls += 1
        self.page_on = True
        return True

    def ocr_items(self, pid):
        return []

    def focused(self, pid):
        return self.focused_item

    def focus(self, item):
        if item.role in FIELD_ROLES and item.x == self.search.x:
            self.focused_item = self.search
            return True
        return False

    def set_value(self, item, value):
        if item.x == self.search.x:
            self.query = value
            return True
        return False

    def press(self, item):
        self.pressed.append(item.label)
        if item.role == "AXCheckBox":
            self.wifi = not self.wifi
        elif item.label in TITLES + ARCHIVE and self.press_shows:
            self.note = item.label
            self.focused_item = self.body  # Notes moves the focus into the note's text
        elif item.label in ("Wi-Fi", "Bluetooth", "Network", "Notifications", "Sound"):
            self.pane = item.label
        elif item.label == "Telegram - Pinned":
            self.chrome_tab = "Telegram"
        elif item.label in [c[0] for c in TG_CHATS] + [f"{c[0]} {c[1]} {c[2]}" for c in TG_CHATS]:
            self.tg_chat = item.label.split(" 1")[0] if item.role == "AXLink" else item.label
        return "ax"

    def open_item(self, item):
        self.opened.append(item.label)
        if item.label in TITLES + ARCHIVE:
            self.note = item.label
        return True

    def click(self, x, y, count=1):
        return True

    def scroll(self, x, y, lines):
        self.scrolled.append(lines)
        return True

    # -- osascript --
    def osa(self, script, *args, timeout=20):
        self.scripts.append((script, args))
        if script == TYPE:
            if self.focused_item is self.search:
                self.query += args[1]
            else:
                raise AssertionError("typed outside the search box")
        elif script == KEYS and args[1:] == ("a", "cmd") and self.focused_item is self.search:
            self.query = ""  # typing next replaces the selection
        elif script == FINDER_DIR:
            return self.finder_dir
        elif script == FINDER_GO:
            self.finder_went.append(args[0])
        return "OK"

    def typed(self):
        return [a[1] for sc, a in self.scripts if sc == TYPE]


class FakeActs:
    def __init__(self):
        self.switched = []
        self.menu_clicks = []

    def tabs(self, canon):
        return [(1, 1, "Gmail - Inbox", "https://mail.google.com"), (1, 2, "YouTube", "https://youtube.com"),
                (1, 3, "Dashboard Produksi", "http://localhost:3000")]

    def switch_to(self, canon, w, t):
        self.switched.append((canon, w, t))

    def resolve_menu(self, app, item):
        menus = {"new folder": (["File", "New Folder"], True), "close window": (["File", "Close Window"], True)}
        return menus.get(item.lower(), f"ERROR: item menu '{item}' tidak ada")

    def click_menu(self, app, item):
        self.menu_clicks.append(item)
        return f"OK: {app} > {item} dipilih"


@pytest.fixture
def apps(cfg, clock, monkeypatch, tmp_path):
    monkeypatch.setattr(M, "installed_apps", lambda max_age_s=60.0: {
        n.lower(): M.Path(f"/Applications/{n}.app") for n in ("Notes", "System Settings", "Google Chrome", "Finder",
                                                               "WhatsApp", "Warp")})
    fake = FakeApps()
    sr = ScreenReader(SimpleNamespace(), backend=fake, runner=fake.osa, sleep=lambda s: None, clock=clock)
    ui = AppScreen(sr, FakeActs(), PathPolicy(cfg.tools), SimpleNamespace(apps_wait_s=0, apps_search_wait_s=0))
    monkeypatch.setattr(ui, "_bid_of", lambda app: {"Notes": NOTES, "System Settings": SETTINGS_BID}.get(app))
    return ui, fake


def run(ui, text):
    p = ui.plan(text)
    return None if p is None else ui.run(p)


# ---- understanding --------------------------------------------------------------------------------------------
@pytest.mark.parametrize("text,kind,name,verb,what,weak", [
    ("buka catatan belanja bulanan", "press", "belanja bulanan", "open", "catatan", False),
    ("Inem, klik tombol simpan dong", "press", "simpan", "press", "tombol", False),
    ("tolong buka folder Downloads", "press", "downloads", "open", "folder", False),
    ("buka Wi-Fi", "press", "wi-fi", "open", "", True),
    ("pilih Bluetooth", "press", "bluetooth", "press", "", False),
    ("pindah ke tab YouTube", "press", "youtube", "open", "tab", False),
    ("cari rapat di notes", "search", "rapat", "open", "", False),
    ("scroll ke bawah", "scroll", "", "open", "", False),
])
def test_commands_are_understood(text, kind, name, verb, what, weak):
    p = match(text)
    assert (p.kind, p.name, p.verb, p.what, p.weak) == (kind, name, verb, what, weak)


@pytest.mark.parametrize("text", ["buka youtube.com", "buka tab baru", "lihat cuaca hari ini", "apa kabar Inem",
                                  "buka", "klik", "buka folder", "geser", "tekan enter"])
def test_not_in_app_commands(text):
    assert match(text) is None


def test_scroll_directions():
    assert match("gulir ke atas").down is False and match("scroll").down is True and match("naik").down is False


def test_app_named_at_the_end():
    p = match("buka catatan belanja di notes")
    assert (p.name, p.app) == ("belanja", "notes")


# ---- acting -----------------------------------------------------------------------------------------------------
def test_open_a_note_shown_on_screen(apps):
    ui, fake = apps
    out = run(ui, "buka catatan belanja bulanan")
    assert out == "OK: Belanja Bulanan sudah Inem buka di Notes." and fake.note == "Belanja Bulanan"
    assert fake.typed() == []


def test_misheard_name_still_fits(apps):
    ui, fake = apps
    assert run(ui, "buka catatan rapat klien sinar jaya").startswith("OK: Rapat Klien Sinar Jaya sudah Inem buka")


def test_not_on_screen_goes_through_the_apps_search_box(apps):
    ui, fake = apps
    out = run(ui, "buka catatan resep rendang")
    assert out == "OK: Resep Rendang sudah Inem buka di Notes." and fake.typed() == ["resep rendang"]


def test_never_types_unless_the_focus_is_in_the_search_box(apps):
    ui, fake = apps
    fake.focus = lambda item: False  # the box doesn't take the focus...
    fake.focused_item = fake.body    # ...and it stays in the note's text
    out = run(ui, "buka catatan resep rendang")
    assert out.startswith("ERROR: Inem tidak bisa menaruh kursor di kolom pencarian Notes") and fake.typed() == []


def test_several_matches_ask_which_then_the_second(apps):
    ui, fake = apps
    fake.query = "rapat"
    out = run(ui, "buka catatan rapat")
    assert out == ("OK: ada 2 yang mirip Rapat di Notes: 1. Rapat Klien Sinar Jaya; 2. Rapat Vendor Kain. "
                   "Yang mana, Master?")
    assert run(ui, "yang kedua") == "OK: Rapat Vendor Kain sudah Inem buka di Notes."


def test_a_row_that_only_gets_selected_is_opened_like_master_would(apps):
    ui, fake = apps
    fake.press_shows = False
    assert run(ui, "buka catatan ide konten instagram") == "OK: Ide Konten Instagram sudah Inem buka di Notes."
    assert fake.opened == ["Ide Konten Instagram"]


def test_risky_button_waits_for_master(apps):
    ui, fake = apps
    out = run(ui, "klik tombol delete")
    assert isinstance(out, Confirm) and "Delete" in out.question and fake.pressed == []
    assert out.run().startswith("OK: Delete sudah Inem") and fake.pressed == ["Delete"]


def test_switches_wait_for_master(apps):
    ui, fake = apps
    out = run(ui, "klik pin")
    assert isinstance(out, Confirm) and "sakelar" in out.question and fake.pressed == []


def test_settings_sidebar_item_never_its_switch(apps):
    ui, fake = apps
    fake.front_bid = SETTINGS_BID
    fake.pane = "Bluetooth"
    ui.note_app("System Settings")
    assert run(ui, "buka wifi") == "OK: Wi-Fi sudah Inem buka di System Settings."
    assert fake.wifi is True and fake.pane == "Wi-Fi"  # the pane, not the switch: Wi-Fi stays on


def test_settings_from_another_app_opens_system_settings(apps):
    ui, fake = apps
    out = run(ui, "buka pengaturan bluetooth")
    assert fake.activated[-1] == SETTINGS_BID and out == "OK: Bluetooth sudah Inem buka di System Settings."


def test_bare_name_only_right_after_inem_opened_the_app(apps, clock):
    ui, fake = apps
    assert ui.plan("buka belanja bulanan") is None  # Master opened Notes himself: "buka X" is the model's
    ui.note_app("Notes")
    assert run(ui, "buka belanja bulanan") == "OK: Belanja Bulanan sudah Inem buka di Notes."
    assert ui.plan("buka laporan keuangan") is None  # not on screen: nothing pressed, the model decides
    clock.advance(400)
    assert ui.plan("buka ide konten instagram") is None  # long ago


def test_press_falls_back_to_the_menu_bar(apps):
    ui, fake = apps
    assert run(ui, "klik new folder") == "OK: Notes > File > New Folder dipilih"
    out = run(ui, "klik close window")
    assert isinstance(out, Confirm) and ui.acts.menu_clicks == ["File > New Folder"]


def test_browser_tab_by_its_title(apps):
    ui, fake = apps
    fake.front_bid = CHROME
    assert run(ui, "buka tab youtube") == "OK: pindah ke tab YouTube di Google Chrome."
    assert run(ui, "pindah ke tab dashboard produksi").endswith("Dashboard Produksi di Google Chrome.")
    assert ui.acts.switched == [("Google Chrome", 1, 2), ("Google Chrome", 1, 3)]


def test_search_in_a_named_app_lists_the_results(apps):
    ui, fake = apps
    fake.front_bid = SETTINGS_BID
    out = run(ui, "cari rapat di notes")
    assert fake.activated[-1] == NOTES and fake.typed() == ["rapat"]
    assert out.startswith("OK: hasil pencarian 'rapat' di Notes: 1. Rapat Klien Sinar Jaya; 2. Rapat Vendor Kain")
    assert run(ui, "buka yang pertama") == "OK: Rapat Klien Sinar Jaya sudah Inem buka di Notes."


def test_scroll(apps):
    ui, fake = apps
    assert run(ui, "scroll ke bawah") == "OK: Notes sudah Inem gulir ke bawah." and fake.scrolled == [-10]


def test_whatsapp_keeps_its_own_flow(apps):
    ui, fake = apps
    fake.front_bid = WA_BID
    assert ui.plan("klik tombol kirim") is None and ui.plan("buka catatan belanja") is None


def test_terminal_is_never_typed_into(apps):
    ui, fake = apps
    fake.front_bid = TERM
    assert run(ui, "klik tombol deploy").startswith("ERROR: Inem tidak menemukan Deploy") and fake.typed() == []


def test_without_accessibility_she_says_how_to_allow_it(apps):
    ui, fake = apps
    fake.trusted = False
    assert "System & App Protection Override" in run(ui, "buka catatan belanja bulanan")


def test_finder_opens_a_folder_by_its_own_scripting(apps, tmp_path):
    ui, fake = apps
    (tmp_path / "Laporan Produksi").mkdir()
    (tmp_path / "Foto Kantor").mkdir()
    fake.front_bid, fake.finder_dir = FINDER_BID, str(tmp_path)
    assert run(ui, "buka folder laporan produksi") == "OK: folder Laporan Produksi sudah Inem buka di Finder."
    assert fake.finder_went == [str((tmp_path / "Laporan Produksi").resolve())]


def test_finder_never_in_cloud_folders(apps, tmp_path):
    ui, fake = apps
    cloud = tmp_path / "Google Drive"
    (cloud / "Rahasia").mkdir(parents=True)
    fake.front_bid, fake.finder_dir = FINDER_BID, str(cloud)
    assert "cloud" in run(ui, "buka folder rahasia") and fake.finder_went == []


# ---- the whole flow, by voice ------------------------------------------------------------------------------
@pytest.fixture
def flow(cfg, clock, apps):
    ui, fake = apps
    fake.front_bid = CHROME
    reg = ToolRegistry()
    reg.add(*make_onscreen_tools(ui))

    def open_app(a):
        fake.activate(NOTES if a["name"] == "Notes" else CHROME)
        return f"OK: aplikasi {a['name']} dibuka"
    reg.add(Tool("open_app", "Buka aplikasi.", params(["name"], name=s("nama")), open_app))
    reg.apps, reg.screen, reg.ui, reg.spotify = SimpleNamespace(fast=True), None, ui, None
    agent = Agent(cfg, FakeLLM(["(model tidak boleh dipanggil)"]), "persona", clock=clock, tools=reg)
    return agent, fake


def say(agent, text):
    return [(r.kind, r.text) for r in agent.handle(text, "voice")]


def test_open_notes_then_a_note_then_scroll(flow):
    agent, fake = flow
    assert say(agent, "Inem, buka Notes.") == [("ack", R.YES), ("result", "Aplikasi Notes dibuka, Master.")]
    assert agent.mode == ACTIVE
    assert say(agent, "Buka Belanja Bulanan.") == [  # bare name: Inem just opened Notes
        ("ack", R.YES), ("result", "Belanja Bulanan sudah Inem buka di Notes, Master.")]
    assert say(agent, "scroll ke bawah") == [("ack", R.YES), ("result", "Notes sudah Inem gulir ke bawah, Master.")]
    assert agent.llm.calls == []  # all in code, even while the model is still loading


def test_risky_button_by_voice_needs_ya_lanjut(flow):
    agent, fake = flow
    fake.front_bid = NOTES
    out = say(agent, "Inem, klik tombol delete")
    assert out[0] == ("ack", R.YES) and out[1][0] == "confirm" and fake.pressed == []
    assert say(agent, "ya, lanjut")[-1][1].startswith("Delete sudah Inem") and fake.pressed == ["Delete"]


def test_risky_button_cancelled(flow):
    agent, fake = flow
    fake.front_bid = NOTES
    say(agent, "Inem, klik tombol delete")
    assert say(agent, "jangan")[-1][0] == "cancel" and fake.pressed == []


def test_talk_in_the_room_never_presses_anything(flow):
    agent, fake = flow
    say(agent, "Inem, buka Notes.")
    agent.llm.replies = ["OBROLAN"]
    say(agent, "jadi kemarin itu dia bilang mau datang")
    assert fake.pressed == [] and fake.typed() == []


def test_model_is_told_to_use_screen_press(flow):
    agent, fake = flow
    fake.front_bid = NOTES
    msgs = agent.build_messages("tolong bukain yang tadi", True)
    assert "pakai screen_press (app 'Notes')" in msgs[-1]["content"]


def test_visible_item_beats_an_app_guessed_from_one_word(flow, monkeypatch):
    """Live 2026-12-23: in System Settings "buka Bluetooth" opened the app "Bluetooth File Exchange"."""
    agent, fake = flow
    monkeypatch.setattr(M, "installed_apps", lambda max_age_s=60.0: {
        n.lower(): M.Path(f"/Applications/{n}.app") for n in ("Notes", "System Settings", "Bluetooth File Exchange")})
    fake.front_bid, fake.pane = SETTINGS_BID, "Wi-Fi"
    agent.tools.ui.note_app("System Settings")
    agent.mode = ACTIVE
    assert say(agent, "buka Bluetooth") == [("ack", R.YES), ("result", "Bluetooth sudah Inem buka di System Settings, Master.")]
    assert fake.pane == "Bluetooth"
    fake.front_bid = NOTES  # not on screen there: the app is opened as before
    assert say(agent, "buka bluetooth")[-1] == ("result", "Aplikasi Bluetooth File Exchange dibuka, Master.")


def test_chrome_web_page_chat_opened_by_name(flow):
    """Live 2026-12-23: in Chrome (web.telegram.org) "buka Galih Saputra" found nothing: Chrome showed Inem only
    its toolbar. Now she asks Chrome for the page's tree (once) and opens the chat by the name in its row."""
    agent, fake = flow
    fake.front_bid = CHROME
    agent.tools.ui.note_app("Google Chrome")
    agent.mode = ACTIVE
    assert say(agent, "buka Galih Saputra") == [("ack", R.YES),
                                                    ("result", "Galih Saputra sudah Inem buka di Google Chrome, Master.")]
    assert fake.tg_chat == "Galih Saputra" and fake.web_calls == 1
    assert say(agent, "buka chat Saved Messages")[-1][1].startswith("Saved Messages sudah Inem buka")
    assert fake.web_calls == 1  # the page tree is already there


def test_rows_folded_away_are_not_pressed(apps):
    ui, fake = apps
    fake.front_bid = CHROME
    ui.note_app("Google Chrome")
    out = run(ui, "klik Bayu Santoso di Google Chrome")
    assert out.startswith("ERROR") and "Bayu Santoso" not in fake.pressed and fake.tg_chat is None


@pytest.mark.parametrize("group_open", [False, True])
def test_a_first_name_opens_that_chat_not_a_group_where_they_wrote_last(flow, group_open):
    """Live 2026-12-23: "buka Galih" opened "Tim Lumbung Group", whose last message read "Galih: https://..."
    (the sender is a text of its own, exactly "Galih"). Only a row's first line names it."""
    agent, fake = flow
    fake.front_bid, fake.page_on, fake.page_reads_left = CHROME, True, 0
    fake.tg_chat = "Tim Lumbung Group" if group_open else None
    agent.tools.ui.note_app("Google Chrome")
    agent.mode = ACTIVE
    assert say(agent, "Buka, Galih.")[-1] == ("result", "Galih Saputra sudah Inem buka di Google Chrome, Master.")
    assert fake.tg_chat == "Galih Saputra"


def test_web_list_rows_are_named_by_their_first_line(apps):
    ui, fake = apps
    fake.page_on, fake.page_reads_left = True, 0
    names = sorted(c.name for c in ui.targets(fake._chrome(), (0, 0, 1500, 950)) if c.item.role == "AXLink")
    assert names == sorted(c[0] for c in TG_CHATS)


def test_pinned_tab_found_in_the_tab_strip(apps, monkeypatch):
    """Live 2026-12-23: "buka tab telegram" found no tab through Chrome's scripting; the window shows it as a
    pinned tab ("Telegram - Pinned")."""
    ui, fake = apps
    fake.front_bid = CHROME
    monkeypatch.setattr(ui.acts, "tabs", lambda canon: [(1, 1, "New Tab", "chrome://newtab/")])
    assert run(ui, "buka tab telegram") == "OK: pindah ke tab Telegram di Google Chrome."
    assert fake.chrome_tab == "Telegram" and ui.acts.switched == []


def test_tab_command_goes_to_the_browser_from_another_app(apps):
    ui, fake = apps
    fake.front_bid = TERM
    assert run(ui, "buka tab YouTube") == "OK: pindah ke tab YouTube di Google Chrome."
    assert fake.front_bid == CHROME and ui.acts.switched == [("Google Chrome", 1, 2)]
