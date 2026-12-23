"""Reading the screen and opening WhatsApp chats from it, against a fake WhatsApp (never Master's real one).

The fake's layout copies Master's real WhatsApp window (2026-12-23, read by OCR with every text masked):
sidebar at x≈20-130, chat list titles at x≈311 with their time at x≈550 and a preview line 20 pt lower,
the open chat's header at (666, 22) and its messages further right.
"""
from types import SimpleNamespace

import pytest

from conftest import FakeLLM
from inem.agent import responder as R
from inem.agent.core import ACTIVE, STANDBY, Agent
from inem.tools import macapps as M
from inem.tools.base import Tool, ToolRegistry, params, s
from inem.tools.macapps import KEYS, TYPE
from inem.tools.screen import (FIELD_ROLES, WA_BID, Item, ScreenReader, chat_list, decide, make_screen_tools, match,
                               name_score, score_chats, search_queries)

BOX = (0.0, 0.0, 1728.0, 1083.0)
SAFARI = "com.apple.Safari"
VISIBLE = ["Mama", "Dzakir Uqail - Karya Abadi", "Automation Team", "Kantor Pusat", "Rina Kurniawati"]
DIRECTORY = VISIBLE + ["Budi Santoso", "Budi Kantor", "Pak Rudi Hartono", "Grup Arisan RT 05"]


class FakeWA:
    """Just enough of MacBackend + osascript to act like WhatsApp: a chat list, a search field, an open chat."""

    def __init__(self, visible=VISIBLE, directory=DIRECTORY, trusted=True, front=WA_BID):
        self.visible, self.directory = list(visible), list(directory)
        self.trusted, self.front_bid = trusted, front
        self.query, self.open, self.draft = "", None, ""
        self.focused_item = None
        self.pressed, self.scripts, self.activated = [], [], []
        self.asked_ax = 0
        self.press_works = True
        self.list_press_works = True  # False: like the real WhatsApp, only search results open on AXPress
        self.focus_works = True  # AXFocused on the search field
        self.cmd_f_works = True
        self.cmd_a_works = False  # like the real search box: Cmd+A doesn't select, typed text piles up
        self.selected = False
        self.running_wa = True
        self.dx = 0.0  # where the window is (Master drags it between displays)
        self.field = Item("AXTextField", "", 258, 58, 330, 30)
        self.composer = Item("AXTextArea", "", 633, 1030, 1000, 30)

    # -- MacBackend --
    def ax_trusted(self):
        return self.trusted

    def ask_ax(self):
        self.asked_ax += 1

    def screen_allowed(self, ask=False):
        return True

    def front_app(self):
        return {WA_BID: ("WhatsApp", WA_BID, 77), SAFARI: ("Safari", SAFARI, 88)}[self.front_bid]

    def running(self):
        return [("Safari", SAFARI, 88)] + ([("WhatsApp", WA_BID, 77)] if self.running_wa else [])

    def pid_of(self, bid):
        return next((p for _n, b, p in self.running() if b == bid), None)

    def activate(self, bid):
        self.activated.append(bid)
        self.front_bid = bid
        if bid == WA_BID:
            self.running_wa = True

    def window_box(self, pid):
        return (BOX[0] + self.dx, *BOX[1:])

    def window_title(self, pid):
        return "WhatsApp"

    def items(self):
        its = [Item("AXStaticText", "Chats", 399, 23, 40, 13), Item("AXStaticText", "Calls", 48, 158, 35, 13),
               Item("AXStaticText", "Starred", 48, 327, 50, 15), Item("AXStaticText", "You", 45, 1055, 25, 13),
               Item("AXStaticText", "Favorites", 417, 123, 60, 13), Item("AXStaticText", "Unread 12", 316, 123, 65, 13)]
        f = self.field
        its.append(Item(f.role, f"[kolom Search: {self.query}]" if self.query else "[kolom kosong: Search]",
                        f.x, f.y, f.w, f.h, raw=self.query))
        if self.query:  # the box's own clear (x) button
            its.append(Item("AXButton", "[tombol: Clear text]", f.x + f.w - 26, f.y + 8, 13, 17, raw="Clear text"))
        if self.query:
            words = self.query.lower().split()
            rows = [n for n in self.directory if all(w in n.lower() for w in words)]
            its.append(Item("AXStaticText", "Chats", 311, 160, 40, 13))
        else:
            rows = self.visible
        y = 216.0
        for k, name in enumerate(rows):
            its += [Item("AXStaticText", name, 311, y, 8.0 * len(name), 13),
                    Item("AXStaticText", f"11.{20 - k:02d}", 550, y, 35, 13),
                    Item("AXStaticText", f"{name.split()[0]}: oke siap", 311, y + 20, 200, 15)]
            y += 68
        if self.query:  # message search hits: a chat name with a snippet, never something to open
            its += [Item("AXStaticText", "Messages", 311, y, 70, 13),
                    Item("AXStaticText", f"Kantor Pusat", 311, y + 30, 110, 13),
                    Item("AXStaticText", "Senin", 545, y + 30, 40, 13),
                    Item("AXStaticText", f"tolong hubungi {self.query} ya", 311, y + 50, 220, 15)]
        if self.open:
            its += [Item("AXStaticText", self.open, 666, 22, 8.0 * len(self.open), 15),
                    Item("AXStaticText", "click here for contact info", 633, 60, 161, 13),
                    Item("AXStaticText", "Dzakir Uqail bilang Automation Team rapat jam 9", 1060, 369, 344, 15),
                    Item("AXStaticText", "16.59", 1650, 201, 53, 13), Item("AXStaticText", "12.39", 1653, 739, 48, 13)]
        return its

    def ax_items(self, pid, max_nodes=4000, max_s=4.0):
        for i in (its := self.items()):
            i.ref = i.label  # an AX element (OCR items have none)
            i.x += self.dx
        return its

    def moved(self, item):  # the fake's own items are at the window's x = 0
        return Item(item.role, item.text, item.x + self.dx, item.y, item.w, item.h, item.ref, item.raw)

    def ocr_items(self, pid):  # what a screenshot shows: the search box shows its text, not "[kolom ...]"
        f = self.field
        return [Item("ocr", i.text, i.x, i.y, i.w, i.h) for i in self.items() if not i.text.startswith("[")] + \
            [Item("ocr", self.query or "Search", f.x + 30, f.y + 8, 8.0 * len(self.query or "Search"), 14)]

    def focused(self, pid):
        return self.moved(self.focused_item) if self.focused_item is not None else None

    def focus(self, item):
        if item.role in FIELD_ROLES and self.focus_works and item.center[1] < 160:
            self.focused_item = self.field
            return True
        return False

    def press(self, item):
        if item.label == "Clear text":
            self.query = ""
            return "ax"
        self.pressed.append(item.label)
        if self.press_works and (self.list_press_works or self.query):
            self.open, self.focused_item = item.label, self.composer  # WhatsApp moves the focus to the message box
        return "ax"

    def click(self, x, y):
        return True

    # -- osascript (System Events keystrokes) --
    def osa(self, script, *args, timeout=20):
        self.scripts.append((script, args))
        if script == KEYS:
            if args[1:] == ("f", "cmd") and self.cmd_f_works:
                self.focused_item = self.field
            elif args[1:] == ("a", "cmd") and self.focused_item is self.field:
                self.selected = self.cmd_a_works
            elif args[1] == "code:51" and self.focused_item is self.field:
                self.query = "" if self.selected else self.query[:-1]
                self.selected = False
        elif script == TYPE:
            if self.focused_item is self.field:
                self.query = args[1] if self.selected else self.query + args[1]
                self.selected = False
            else:
                self.draft += args[1]  # what Inem must never do
        return "OK"

    def typed(self):
        return [a[1] for sc, a in self.scripts if sc == TYPE]


def reader(wa, clock=None, **cfg):
    scfg = SimpleNamespace(whatsapp_wait_s=0, whatsapp_open_wait_s=0, **cfg)
    kw = {"clock": clock} if clock else {}
    return ScreenReader(scfg, backend=wa, runner=wa.osa, sleep=lambda s: None, **kw)


# ---- names -------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("said,shown", [
    ("Dzakir Uqail", "Dzakir Uqail - Karya Abadi"), ("Zakir Ukail", "Dzakir Uqail - Karya Abadi"),
    ("Dakir Ukail", "Dzakir Uqail - Karya Abadi"), ("Zaki Rukail", "Dzakir Uqail - Karya Abadi"),
    ("grup automation team", "Automation Team"), ("automation tim", "Automation Team"),
    ("Otomation Team", "Automation Team"), ("pak rudi", "Rudi Hartono"), ("dzakir", "Dzakir Uqail - Karya Abadi"),
])
def test_spoken_names_fit_what_is_on_screen(said, shown):
    assert name_score(said, shown) >= 0.78


@pytest.mark.parametrize("said,shown", [
    ("Dzakir Uqail", "Dzikri Ulum"), ("Zakir Ukail", "Zainal Abidin"), ("Budi", "Automation Team"),
    ("Automation Team", "Mama"), ("Rina", "Kantor Pusat"),
])
def test_other_names_do_not(said, shown):
    assert name_score(said, shown) < 0.6


def test_exact_name_wins_over_longer_lookalikes():
    chats = [SimpleNamespace(name=n, row=True, item=None) for n in ["Automation Team 2", "Automation Team"]]
    kind, got = decide(score_chats(chats, "automation team"), "automation team")
    assert kind == "one" and got[0].name == "Automation Team"


def test_search_queries_drop_descriptions_and_honorifics():
    assert search_queries("grup automation team") == ["automation team", "automation"]
    assert search_queries("pak rudi") == ["pak rudi", "rudi"]
    assert search_queries("dzakir") == ["dzakir"]


# ---- the chat list on screen -------------------------------------------------------------------------------
def test_chat_list_takes_row_titles_only():
    wa = FakeWA()
    wa.open = "Mama"
    chats, right = chat_list(wa.items(), BOX)
    assert [c.name for c in chats] == VISIBLE and all(c.row for c in chats)
    assert 580 < right < 620  # the open chat's messages (x >= 633) are never a chat to press


def test_chat_list_stops_at_message_search_hits():
    wa = FakeWA()
    wa.query = "budi"
    chats, _ = chat_list(wa.items(), BOX)
    assert [c.name for c in chats] == ["Budi Santoso", "Budi Kantor"]


def test_ax_row_labels_keep_the_name_part():
    its = [Item("AXCell", "Automation Team, Rina: oke siap, 11.07", 311, 216, 240, 13),
           Item("AXStaticText", "11.07", 550, 216, 35, 13)]
    chats, _ = chat_list(its, BOX)
    assert [c.name for c in chats] == ["Automation Team"]


# ---- opening a chat ----------------------------------------------------------------------------------------
def test_open_chat_on_screen_without_typing():
    wa = FakeWA()
    out = reader(wa).wa_open("dzakir uqail")
    assert out == "OK: chat Dzakir Uqail - Karya Abadi sudah terbuka di WhatsApp."
    assert wa.pressed == ["Dzakir Uqail - Karya Abadi"] and wa.typed() == []


def test_misheard_name_still_opens_the_right_chat():
    wa = FakeWA()
    assert reader(wa).wa_open("zakir ukail").startswith("OK: chat Dzakir Uqail - Karya Abadi sudah terbuka")


def test_open_group():
    wa = FakeWA()
    assert reader(wa).wa_open("grup automation team") == "OK: chat Automation Team sudah terbuka di WhatsApp."


def test_not_on_screen_uses_whatsapps_search():
    wa = FakeWA()
    out = reader(wa).wa_open("budi santoso")
    assert out == "OK: chat Budi Santoso sudah terbuka di WhatsApp."
    assert wa.typed() == ["budi santoso"] and wa.draft == ""


def test_text_left_in_the_search_box_is_cleared_first():
    wa = FakeWA()
    wa.focused_item, wa.query = wa.field, "siti nurhaliza"  # left over: a search hides the chat list
    out = reader(wa).wa_open("budi santoso")
    assert out == "OK: chat Budi Santoso sudah terbuka di WhatsApp." and wa.typed() == ["budi santoso"]


def test_window_moved_to_another_display():
    wa = FakeWA()
    wa.dx = -1728.0  # on the display on the left
    sr = reader(wa)
    assert sr.wa_open("dzakir uqail").startswith("OK: chat Dzakir Uqail")
    wa.dx = 0.0  # Master drags it to the main display: the list edge learned before must move with it
    assert sr.wa_open("budi santoso") == "OK: chat Budi Santoso sudah terbuka di WhatsApp."
    assert wa.draft == ""


def test_garbled_typing_is_retried_then_cleared():
    wa = FakeWA()
    real = wa.osa

    def garble(script, *args, timeout=20):  # the real WhatsApp once got "vutomation team"
        if script == TYPE:
            args = (args[0], "v" + args[1][1:])
        return real(script, *args, timeout=timeout)
    sr = ScreenReader(SimpleNamespace(whatsapp_wait_s=0, whatsapp_open_wait_s=0), backend=wa, runner=garble,
                      sleep=lambda s: None)
    assert sr.wa_open("budi santoso").startswith("ERROR: Inem tidak menemukan chat")
    assert len(wa.typed()) == 2 and wa.query == "" and wa.pressed == [] and wa.draft == ""


def test_honorific_is_dropped_when_the_search_finds_nothing():
    wa = FakeWA(directory=VISIBLE + ["Rudi Hartono"])
    out = reader(wa).wa_open("pak rudi")
    assert out == "OK: chat Rudi Hartono sudah terbuka di WhatsApp." and wa.typed() == ["pak rudi", "rudi"]


def test_never_types_unless_the_focus_is_in_the_search_field():
    wa = FakeWA()
    wa.focus_works = wa.cmd_f_works = False
    wa.focused_item = wa.composer  # a chat is open: typing now would write a draft message
    out = reader(wa).wa_open("budi santoso")
    assert out == "ERROR: Inem tidak menemukan chat bernama Budi Santoso di WhatsApp"
    assert wa.typed() == [] and wa.draft == ""


def test_second_chat_after_the_first_types_into_search_not_the_message_box():
    wa = FakeWA()
    sr = reader(wa)
    assert sr.wa_open("dzakir uqail").startswith("OK")  # focus is now in Dzakir's message box
    assert sr.wa_open("budi santoso") == "OK: chat Budi Santoso sudah terbuka di WhatsApp."
    assert wa.draft == "" and wa.typed() == ["budi santoso"]


def test_not_found_leaves_the_search_empty():
    wa = FakeWA()
    out = reader(wa).wa_open("siti nurhaliza")
    assert out == "ERROR: Inem tidak menemukan chat bernama Siti Nurhaliza di WhatsApp"
    assert wa.query == "" and wa.pressed == []


def test_several_matches_ask_which_then_open_by_number(clock):
    wa = FakeWA()
    sr = reader(wa, clock)
    out = sr.wa_open("budi")  # numbered as they appear on screen, top to bottom
    assert out == "OK: ada 2 chat yang mirip Budi di WhatsApp: 1. Budi Santoso; 2. Budi Kantor. Yang mana, Master?"
    assert wa.pressed == []
    assert sr.wa_open(index=2) == "OK: chat Budi Kantor sudah terbuka di WhatsApp."


def test_plain_list_ignoring_presses_opens_through_search():
    wa = FakeWA()
    wa.list_press_works = False  # what Master's WhatsApp does (2026-12-23)
    out = reader(wa).wa_open("zakir ukail")
    assert out == "OK: chat Dzakir Uqail - Karya Abadi sudah terbuka di WhatsApp."
    assert wa.typed() == ["dzakir uqail - karya abadi"]  # the exact name from the screen, not what Whisper heard
    assert wa.pressed == ["Dzakir Uqail - Karya Abadi"] * 2 and wa.draft == ""


def test_unverified_open_is_reported_honestly():
    wa = FakeWA()
    wa.press_works = False
    out = reader(wa).wa_open("automation team")
    assert out == ("OK: chat Automation Team sudah Inem tekan di WhatsApp, tapi Inem belum bisa memastikan "
                   "chatnya terbuka.")


def test_without_accessibility_she_says_how_to_allow_it():
    wa = FakeWA(trusted=False)
    tool = {t.name: t for t in make_screen_tools(reader(wa))}["whatsapp_open_chat"]
    out = tool.run({"name": "dzakir uqail"})
    assert out.startswith("ERROR: macOS belum memberi Inem izin mengontrol aplikasi. Buka System Settings > Privacy "
                          "& Security > System & App Protection Override")
    assert out.endswith("supaya Inem bisa membuka chat di WhatsApp")
    assert wa.asked_ax == 1 and wa.pressed == [] and wa.scripts == []


def test_opens_whatsapp_first_when_it_is_not_in_front():
    wa = FakeWA(front=SAFARI)
    assert reader(wa).wa_open("mama").startswith("OK: chat Mama sudah terbuka")
    assert wa.activated == [WA_BID]


# ---- context: "buka WhatsApp", then "buka chat dengan X" ---------------------------------------------------
@pytest.mark.parametrize("text,want", [
    ("buka chat dengan Dzakir Uqail", ("open", {"name": "dzakir uqail"})),
    ("Buka chat dengan Zakir Ukail.", ("open", {"name": "zakir ukail"})),
    ("buka chat sama dzakir ya", ("open", {"name": "dzakir"})),
    ("buka grup Automation Team", ("open", {"name": "automation team"})),
    ("buka group automation team", ("open", {"name": "automation team"})),
    ("buka chat grup Automation Team", ("open", {"name": "automation team"})),
    ("masuk ke chat Kantor Pusat", ("open", {"name": "kantor pusat"})),
    ("chat sama Rina", ("open", {"name": "rina"})),
    ("cari kontak Budi", ("find", {"name": "budi"})),
    ("buka Dzakir Uqail", ("open_visible", {"name": "dzakir uqail"})),
])
def test_whatsapp_commands_in_context(text, want):
    assert match(text, 0, wa=True) == want
    assert match(text, 0, wa=False) is None  # elsewhere (Safari in front): left to the model


@pytest.mark.parametrize("text", ["buka chat baru", "buka tab baru", "buka file laporan", "buka youtube.com",
                                  "buka pengaturan", "buka chat", "buka whatsapp"])
def test_not_chat_names_even_in_whatsapp(text):
    assert match(text, 0, wa=True) is None


@pytest.mark.parametrize("text,want", [
    ("buka whatsapp lalu buka chat dengan Budi", ("open", {"name": "budi"})),
    ("buka chat budi di wa", ("open", {"name": "budi"})),
    ("buka whatsapp, carikan kontak Budi", ("find", {"name": "budi"})),
])
def test_naming_whatsapp_needs_no_context(text, want):
    assert match(text, 0, wa=False) == want


def test_context_is_asked_only_when_needed():
    asked = []
    assert match("putar lagu jazz", 0, wa=lambda: asked.append(1) or True) is None
    assert asked == []


def test_whatsapp_context(clock):
    wa = FakeWA(front=SAFARI)
    sr = reader(wa, clock)
    assert not sr.wa_context()
    sr.note_app("WhatsApp")  # "buka WhatsApp" through Inem
    assert sr.wa_context()
    clock.advance(301)
    assert not sr.wa_context()
    wa.front_bid = WA_BID  # Master is looking at it
    assert sr.wa_context()


# ---- the whole flow, by voice ------------------------------------------------------------------------------
@pytest.fixture
def flow(cfg, clock, monkeypatch):
    monkeypatch.setattr(M, "installed_apps", lambda max_age_s=60.0: {"whatsapp": M.Path("/Applications/WhatsApp.app"),
                                                                     "safari": M.Path("/Applications/Safari.app")})
    wa = FakeWA(front=SAFARI)
    wa.running_wa = False
    sr = reader(wa, clock)
    reg = ToolRegistry()
    reg.add(*make_screen_tools(sr))

    def open_app(a):
        wa.activate(WA_BID if a["name"] == "WhatsApp" else SAFARI)
        return f"OK: aplikasi {a['name']} dibuka"
    reg.add(Tool("open_app", "Buka aplikasi.", params(["name"], name=s("nama")), open_app))
    reg.apps, reg.screen, reg.spotify = SimpleNamespace(fast=True), sr, None
    agent = Agent(cfg, FakeLLM(["(model tidak boleh dipanggil)"]), "persona", clock=clock, tools=reg)
    return agent, wa


def say(agent, text):
    return [(r.kind, r.text) for r in agent.handle(text, "voice")]


def test_open_whatsapp_then_open_a_chat(flow):
    agent, wa = flow
    assert say(agent, "Inem, buka WhatsApp.") == [("ack", R.YES), ("result", "Aplikasi WhatsApp dibuka, Master.")]
    assert agent.mode == ACTIVE
    # no "Inem" needed: she is ACTIVE and WhatsApp is what Master is in
    assert say(agent, "Buka chat dengan Dzakir Uqail.") == [
        ("ack", R.YES), ("result", "Chat Dzakir Uqail - Karya Abadi sudah terbuka di WhatsApp, Master.")]
    assert wa.pressed == ["Dzakir Uqail - Karya Abadi"]
    assert say(agent, "buka grup Automation Team") == [
        ("ack", R.YES), ("result", "Chat Automation Team sudah terbuka di WhatsApp, Master.")]
    assert agent.llm.calls == []  # all in code: works even while the model is still loading
    assert wa.draft == ""


def test_whatsapp_opened_by_hand_counts_too(flow):
    agent, wa = flow
    wa.activate(WA_BID)  # Master opened WhatsApp himself; Inem is in STANDBY
    assert agent.mode == STANDBY
    assert say(agent, "Inem, buka chat sama Zakir Ukail") == [
        ("ack", R.YES), ("result", "Chat Dzakir Uqail - Karya Abadi sudah terbuka di WhatsApp, Master.")]


def test_bare_name_opens_only_a_chat_on_screen(flow):
    agent, wa = flow
    wa.activate(WA_BID)
    agent.mode = ACTIVE
    assert say(agent, "buka Kantor Pusat") == [
        ("ack", R.YES), ("result", "Chat Kantor Pusat sudah terbuka di WhatsApp, Master.")]
    agent.llm.replies = ["Maaf, Inem belum bisa melakukan itu karena file itu tidak ketemu."]
    say(agent, "buka laporan keuangan")  # not a chat on screen: the model's job, nothing pressed in WhatsApp
    assert wa.pressed == ["Kantor Pusat"] and agent.llm.calls


def test_which_one_then_the_second(flow):
    agent, wa = flow
    wa.activate(WA_BID)
    agent.mode = ACTIVE
    out = say(agent, "buka chat dengan Budi")
    assert out[-1] == ("result", "Ada 2 chat yang mirip Budi di WhatsApp: 1. Budi Santoso; 2. Budi Kantor. "
                                 "Yang mana, Master?")
    assert say(agent, "yang kedua") == [("ack", R.YES), ("result", "Chat Budi Kantor sudah terbuka di WhatsApp, Master.")]


def test_failure_is_said_plainly(flow):
    agent, wa = flow
    wa.activate(WA_BID)
    agent.mode = ACTIVE
    out = say(agent, "buka chat dengan Siti Nurhaliza")
    assert out == [("ack", R.YES), ("result", R.failure("Inem tidak menemukan chat bernama Siti Nurhaliza di WhatsApp"))]


def test_chat_command_elsewhere_goes_to_the_model_with_the_front_app(flow):
    agent, wa = flow
    agent.mode = ACTIVE
    agent.llm.replies = ["Maaf, Inem belum bisa melakukan itu karena tidak ada aplikasi chat yang terbuka."]
    say(agent, "Inem, buka chat dengan Budi")
    sent = [m["content"] for call in agent.llm.calls for m in call if m["role"] == "user"]
    assert any("[Aplikasi paling depan di layar Master: Safari]" in c for c in sent)
    assert wa.pressed == []


def test_model_is_told_whatsapp_is_open(flow):
    agent, wa = flow
    wa.activate(WA_BID)
    msgs = agent.build_messages("kirim pesan ke Budi", True)
    assert "Di layar Master sedang terbuka WhatsApp" in msgs[-1]["content"]


def test_overheard_tv_in_whatsapp_is_still_ignored(flow):
    agent, wa = flow
    wa.activate(WA_BID)
    agent.mode = ACTIVE
    say(agent, "jadi kemarin itu dia bilang mau datang")
    assert wa.pressed == [] and wa.scripts == []  # talk in the room never drives WhatsApp
