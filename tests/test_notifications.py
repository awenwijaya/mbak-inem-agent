"""Reading messaging notifications aloud, as a summary, against a fake Notification Center (never Master's own).

The fake copies how macOS 27 shows Notification Center to Accessibility (Dec 2026): each notification is an AXGroup
(subrole AXNotificationCenterBanner / ...Alert / ...BannerStack) described "App, title, [subtitle,] body, [stacked]"
with static texts identified title / subtitle / body; older ones hide behind "12 more notifications"."""
import pytest

from conftest import FakeLLM
from inem.agent import responder as R
from inem.agent.core import ACTIVE, Agent
from inem.tools.base import ToolRegistry
from inem.tools.notifications import Node, NotificationReader, make_notification_tools, match, parse, summary


def notif(app, title, body, subtitle="", sub="AXNotificationCenterBanner", stacked=False, depth=5):
    fields = [f"\u200e{app}" if app == "WhatsApp" else app, title] + ([subtitle] if subtitle else []) + [body]
    if stacked:
        sub = "AXNotificationCenterBannerStack"
        fields.append("stacked")
    out = [Node(depth, "AXGroup", sub, ", ".join(fields), actions=("AXPress", "Show Details", "Close"))]
    out.append(Node(depth + 1, "AXStaticText", value=title, ident="title"))
    if subtitle:
        out.append(Node(depth + 1, "AXStaticText", value=subtitle, ident="subtitle"))
    out.append(Node(depth + 1, "AXStaticText", value=body, ident="body"))
    out.append(Node(depth + 1, "AXStaticText", value="6m ago"))
    out.append(Node(depth + 1, "AXImage"))
    return out


RECENT = (notif("WhatsApp", "Yoga Prasetyo - Karya Abadi", "Aku sudah di jalan kak, nanti sore jadi rapat di kantor ya "
                "jangan lupa bawa sampel kain yang kemarin", stacked=True)
          + notif("Google Chrome", "Info Toko", "web.whatsapp.com", stacked=True)
          + notif("Mail", "Promo Akhir Tahun", "Diskon 50% semua produk")
          + notif("WhatsApp", "Fajar - Karya Abadi", "misalnya ada daftar ordernya gini", subtitle="Tim Desain")
          + notif("WhatsApp", "Nadia", "Sent a sticker", subtitle="Tim Grosir", stacked=True)
          + notif("Google Chrome", "Rapat mingguan", "calendar.google.com")
          + notif("Calendar", "Standup", "09:00"))
OLDER = (notif("Messages", "BANK", "Kode OTP Anda 482913, jangan berikan ke siapa pun")
         + notif("Telegram", "~ Lala", "\U0001f4f7 ini lokasinya")
         + notif("Instagram", "akun_baru", "mulai mengikuti Anda"))


class FakeCenter:
    def __init__(self, open_=False, trusted=True):
        self.open, self.is_trusted = open_, trusted
        self.toggles, self.pressed, self.history = 0, [], False

    def trusted(self):
        return self.is_trusted

    def panel_open(self):
        return self.open

    def toggle_panel(self):
        self.toggles += 1
        self.open = not self.open
        return True

    def nodes(self):
        if not self.open:
            return []
        win = [Node(0, "AXWindow", "AXSystemDialog", title="Notification Center"),
               Node(4, "AXGroup", ident="AXNotificationListItems")]
        more = [] if self.history else [Node(5, "AXButton", desc="12 more notifications", ident="AXShowHistoryButton")]
        return win + RECENT + (OLDER if self.history else []) + more

    def press(self, node, action="AXPress"):
        self.pressed.append(node.ident)
        if node.ident == "AXShowHistoryButton":
            self.history = True
        return True


def test_only_messaging_notifications_are_kept():
    got = parse(RECENT + OLDER)
    assert [(n.app, n.sender) for n in got] == [
        ("WhatsApp", "Yoga Prasetyo - Karya Abadi"), ("WhatsApp Web", "Info Toko"), ("WhatsApp", "Fajar - Karya Abadi"),
        ("WhatsApp", "Nadia"), ("Messages", "BANK"), ("Telegram", "~ Lala")]
    assert got[2].group == "Tim Desain"  # WhatsApp: the person is the title, the group the subtitle
    assert got[1].body == "" and got[0].more == 1  # Chrome shows only the site; a stack hides older ones


def test_each_notification_in_turn():
    text = summary(parse(RECENT + OLDER))
    assert text == (
        "Ada 6 notifikasi pesan. "
        "Notifikasi pertama dari aplikasi WhatsApp, Yoga Prasetyo mengatakan bahwa Aku sudah di jalan kak, nanti "
        "sore jadi rapat di kantor ya jangan lupa bawa sampel kain yang kemarin. "
        "Notifikasi kedua dari aplikasi WhatsApp Web, Info Toko mengirim pesan. "
        "Notifikasi ketiga dari aplikasi WhatsApp, Fajar di grup Tim Desain mengatakan bahwa misalnya ada daftar "
        "ordernya gini. "
        "Notifikasi keempat dari aplikasi WhatsApp, Nadia di grup Tim Grosir mengirim stiker. "
        "Notifikasi kelima dari aplikasi Messages, BANK mengatakan bahwa Kode OTP Anda [kode], jangan berikan ke "
        "siapa pun. "
        "Notifikasi keenam dari aplikasi Telegram, Lala mengirim foto dan mengatakan bahwa ini lokasinya.")
    assert "bertumpuk" not in text and "beberapa" not in text and "482913" not in text


def test_long_lists_say_how_many_more():
    many = sum((notif("WhatsApp", f"Teman {k}", "halo") for k in range(13)), [])
    text = summary(parse(many), max_items=10)
    assert "Notifikasi kesepuluh dari aplikasi WhatsApp, Teman 9 mengatakan bahwa halo." in text
    assert text.endswith("Masih ada 3 notifikasi pesan lainnya.") and "Teman 10" not in text


def test_just_one():
    assert summary(parse(notif("WhatsApp", "Budi", "Sudah sampai?"))) == \
        "Ada 1 notifikasi pesan, dari aplikasi WhatsApp: Budi mengatakan bahwa Sudah sampai?"


def test_nothing_to_report():
    assert summary(parse(notif("Mail", "Promo", "Diskon"))) == "Tidak ada notifikasi pesan di Notification Center"


def test_panel_is_opened_read_with_older_ones_and_closed_again():
    fake = FakeCenter()
    out = NotificationReader(fake, sleep=lambda s: None).report()
    assert out.startswith("OK: Ada 6 notifikasi pesan") and "Lala mengirim foto" in out
    assert fake.toggles == 2 and fake.open is False and fake.pressed == ["AXShowHistoryButton"]


def test_panel_master_opened_stays_open():
    fake = FakeCenter(open_=True)
    NotificationReader(fake, sleep=lambda s: None).report()
    assert fake.toggles == 0 and fake.open is True


def test_without_permission_she_says_so():
    tool = make_notification_tools(NotificationReader(FakeCenter(trusted=False), sleep=lambda s: None))[0]
    assert tool.run({}).startswith("ERROR: Inem belum diizinkan membaca layar")


@pytest.mark.parametrize("text,ok", [
    ("Inem, ada notifikasi apa?", True), ("bacakan notifikasi", True), ("cek notif dong", True),
    ("ada pesan masuk?", True), ("ada chat baru nggak", True), ("siapa yang kirim pesan", True),
    ("Mbak Inem, baca notifikasi pesan", True),
    ("kirim pesan ke Budi", False), ("matikan notifikasi", False), ("buka WhatsApp", False),
])
def test_asking_for_notifications(text, ok):
    assert match(text) is ok


def test_by_voice_without_the_model(cfg, clock):
    reg = ToolRegistry()
    reg.notifs = NotificationReader(FakeCenter(), sleep=lambda s: None)
    reg.add(*make_notification_tools(reg.notifs))
    agent = Agent(cfg, FakeLLM(["(model tidak boleh dipanggil)"]), "persona", clock=clock, tools=reg)
    out = list(agent.handle("Inem, ada notifikasi apa?", "voice"))
    assert [r.kind for r in out] == ["ack", "result"] and out[0].text == R.YES
    assert out[1].text.startswith("Ada 6 notifikasi pesan. Notifikasi pertama dari aplikasi WhatsApp, Yoga")
    assert agent.llm.calls == []
    agent.mode = ACTIVE
    assert list(agent.handle("ada pesan masuk?", "voice"))[-1].text.startswith("Ada 6 notifikasi")


def test_emoji_are_not_read_out():
    text = summary(parse(notif("WhatsApp", "Budi", "\U0001f4f7 Foto kain \u200eyang baru \U0001f49f")))
    assert text == "Ada 1 notifikasi pesan, dari aplikasi WhatsApp: Budi mengirim foto dan mengatakan bahwa Foto kain " \
                   "yang baru."


def test_long_message_is_cut_with_dots():
    body = " ".join(f"kata{k}" for k in range(30))
    assert summary(parse(notif("WhatsApp", "Budi", body)), snippet_words=20).endswith("kata19...")
