"""The small always-on-top window with the song playing and its lyrics (main thread, AppKit).

It follows `music.lyrics.NowPlaying`: shown while a song plays (and a few seconds after a pause), the line being sung
in the middle, bold. Drag it anywhere (the place is remembered); × hides it for this song."""
from __future__ import annotations

from AppKit import (
    NSAppearance, NSAppearanceNameAqua, NSBackingStoreBuffered, NSBox, NSButton, NSColor, NSFont, NSMakeRect,
    NSMakeSize, NSPanel, NSScreen, NSTextField, NSWindowStyleMaskBorderless, NSWindowStyleMaskNonactivatingPanel,
)
from Foundation import NSObject

CREAM = NSColor.colorWithSRGBRed_green_blue_alpha_(0.975, 0.947, 0.902, 0.97)
INK = NSColor.colorWithSRGBRed_green_blue_alpha_(0.17, 0.11, 0.10, 1)
BURGUNDY = NSColor.colorWithSRGBRed_green_blue_alpha_(0.56, 0.17, 0.23, 1)
GRAY = NSColor.colorWithSRGBRed_green_blue_alpha_(0.45, 0.42, 0.40, 1)
FLOATING = 3  # NSFloatingWindowLevel: above normal windows, below menus
ALL_SPACES, STATIONARY, IGNORES_CYCLE, FULLSCREEN_AUX = 1, 16, 64, 256
W, PAD, LINE_H, NOW_H = 360, 14, 20, 42
AUTOSAVE = "MbakInemLyrics"


class DragCard(NSBox):
    """The cream card: dragging it anywhere moves the window."""
    def mouseDown_(self, event):
        self.window().performWindowDragWithEvent_(event)


class _Target(NSObject):
    def close_(self, sender):
        cb = getattr(self, "cb", None)
        if cb:
            cb()


def _label(size=13, color=INK, bold=False, center=True, lines=1):
    f = NSTextField.wrappingLabelWithString_("")
    f.setFont_(NSFont.boldSystemFontOfSize_(size) if bold else NSFont.systemFontOfSize_(size))
    f.setTextColor_(color)
    f.setSelectable_(False)
    f.setAlignment_(1 if center else 0)  # NSTextAlignmentCenter / Left
    f.setMaximumNumberOfLines_(lines)
    f.cell().setLineBreakMode_(0 if lines > 1 else 4)  # NSLineBreakByWordWrapping / ByTruncatingTail
    f.cell().setTruncatesLastVisibleLine_(True)
    return f


class LyricsWindow:
    def __init__(self, now_playing, before: int = 1, after: int = 3, snap=None):
        self.np, self.before, self.after = now_playing, before, after
        self.panel = None
        self.last = None
        self.snap = snap  # debug: render the card to PNG (INEM_SNAPSHOT_DIR)
        self.target = _Target.alloc().init()
        self.target.cb = self.np.close_current

    # -- building --
    def _height(self) -> float:
        return PAD + 20 + 16 + 10 + LINE_H * (self.before + self.after) + NOW_H + 8 + 14 + 10

    def _build(self):
        h = self._height()
        vf = (NSScreen.mainScreen() or NSScreen.screens()[0]).visibleFrame()
        frame = NSMakeRect(vf.origin.x + vf.size.width - W - 24, vf.origin.y + 24, W, h)
        p = NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            frame, NSWindowStyleMaskBorderless | NSWindowStyleMaskNonactivatingPanel, NSBackingStoreBuffered, False)
        p.setLevel_(FLOATING)
        p.setOpaque_(False)
        p.setBackgroundColor_(NSColor.clearColor())
        p.setHasShadow_(True)
        p.setAppearance_(NSAppearance.appearanceNamed_(NSAppearanceNameAqua))  # cream card in dark mode too
        p.setReleasedWhenClosed_(False)
        p.setHidesOnDeactivate_(False)
        p.setCollectionBehavior_(ALL_SPACES | STATIONARY | IGNORES_CYCLE | FULLSCREEN_AUX)
        p.setFrameUsingName_(AUTOSAVE)  # where Master last dragged it
        p.setFrameAutosaveName_(AUTOSAVE)
        box = DragCard.alloc().initWithFrame_(NSMakeRect(0, 0, W, h))
        box.setBoxType_(4)  # NSBoxCustom
        box.setTitlePosition_(0)
        box.setBorderWidth_(0)
        box.setFillColor_(CREAM)
        box.setCornerRadius_(14)
        box.setContentViewMargins_(NSMakeSize(0, 0))
        root = box.contentView()
        y = h - PAD - 20
        self.title = _label(14, BURGUNDY, bold=True, center=False)
        self.title.setFrame_(NSMakeRect(PAD, y, W - PAD * 2 - 26, 20))
        y -= 16
        self.artist = _label(12, GRAY, center=False)
        self.artist.setFrame_(NSMakeRect(PAD, y, W - PAD * 2 - 26, 16))
        close = NSButton.buttonWithTitle_target_action_("×", self.target, "close:")
        close.setBordered_(False)
        close.setFont_(NSFont.systemFontOfSize_(17))
        close.setContentTintColor_(GRAY)
        close.setToolTip_("Tutup lirik lagu ini")
        close.setFrame_(NSMakeRect(W - PAD - 22, h - PAD - 22, 22, 22))
        y -= 10
        self.rows = []
        for k in range(self.before + 1 + self.after):
            now = k == self.before
            lab = _label(15 if now else 13, INK if now else GRAY, bold=now, lines=2 if now else 1)
            hh = NOW_H if now else LINE_H
            y -= hh
            lab.setFrame_(NSMakeRect(PAD, y, W - PAD * 2, hh))
            self.rows.append(lab)
            root.addSubview_(lab)
        self.note = _label(11, GRAY)
        self.note.setFrame_(NSMakeRect(PAD, 10, W - PAD * 2, 14))
        for v in (self.title, self.artist, close, self.note):
            root.addSubview_(v)
        p.setContentView_(box)
        self.panel, self.box = p, box

    # -- every tick of the menu bar app (0.2 s) --
    def refresh(self):
        v = self.np.view(self.before, self.after)
        if v is None:
            if self.panel is not None and self.panel.isVisible():
                self.panel.orderOut_(None)
            self.last = None
            return
        if self.panel is None:
            self._build()
        if v != self.last:
            self._fill(v)
            self.last = v
            if self.snap:
                self.snap(self.box, "lyrics")  # only with INEM_SNAPSHOT_DIR
        if not self.panel.isVisible():
            self.panel.orderFrontRegardless()

    def _fill(self, v: dict):
        self.title.setStringValue_(v["title"])
        self.artist.setStringValue_(" · ".join(x for x in (v["artist"], v["app"]) if x))
        lines = v["lines"]
        now = next((i for i, (_t, kind) in enumerate(lines) if kind == "now"), None)
        # put the line being sung in the middle row; rows above/below get the lines around it
        slots: list[tuple[str, str]] = [("", "past")] * len(self.rows)
        if now is not None:
            for i, item in enumerate(lines):
                r = self.before + (i - now)
                if 0 <= r < len(slots):
                    slots[r] = item
        for lab, (txt, kind) in zip(self.rows, slots):
            lab.setStringValue_(txt)
        self._center_now()
        note = v["note"]
        if v.get("paused"):
            note = "⏸ dijeda" + (f" · {note}" if note else "")
        self.note.setStringValue_(note or "lirik: lrclib.net")
        if not lines and v["note"]:
            self.rows[self.before].setStringValue_("♪")
            self._center_now()

    def _center_now(self):
        """One line or two: the line being sung sits in the middle of its slot."""
        lab = self.rows[self.before]
        f = lab.frame()
        top = getattr(self, "_now_top", None)
        if top is None:
            top = self._now_top = f.origin.y + f.size.height
        need = min(NOW_H, lab.cell().cellSizeForBounds_(NSMakeRect(0, 0, f.size.width, 1000)).height)
        lab.setFrame_(NSMakeRect(f.origin.x, top - NOW_H + (NOW_H - need) / 2, f.size.width, need))

    def close(self):
        if self.panel is not None:
            self.panel.orderOut_(None)
