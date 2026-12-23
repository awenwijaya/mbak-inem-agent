"""Mbak Inem in the macOS menu bar (PyObjC).

Main thread: AppKit (status item, menu, reply bubble, chat panel). Background thread: the asyncio Engine
(mic, Whisper, model, tools) and the localhost web UI. Events cross threads through a queue drained by a timer.
"""
from __future__ import annotations

import asyncio
import os
import queue
import signal
import threading
from pathlib import Path

import objc
from AppKit import (
    NSApp, NSAppearance, NSAppearanceNameAqua, NSApplication, NSBitmapImageFileTypePNG, NSBox, NSApplicationActivationPolicyAccessory, NSAttributedString, NSBackingStoreBuffered,
    NSButton, NSColor, NSFont, NSFontAttributeName, NSForegroundColorAttributeName, NSImage, NSImageScaleProportionallyUpOrDown,
    NSImageView, NSMakeRect, NSMakeSize, NSMenu, NSMenuItem, NSPanel, NSScreen, NSScrollView, NSStatusBar,
    NSStatusWindowLevel, NSTextField, NSTextView, NSVariableStatusItemLength, NSView, NSWorkspace,
    NSWindowCollectionBehaviorCanJoinAllSpaces, NSWindowCollectionBehaviorStationary, NSWindowStyleMaskBorderless,
    NSWindowStyleMaskClosable, NSWindowStyleMaskNonactivatingPanel, NSWindowStyleMaskResizable, NSWindowStyleMaskTitled,
)
from Foundation import NSURL, NSObject, NSRunLoop, NSRunLoopCommonModes, NSTimer

from ..config import expand
from ..engine import Engine
from . import login
from .view import bubble_seconds, icon_key, spinner, status_lines

W_SIZABLE, H_SIZABLE, MIN_X, MIN_Y, MAX_Y = 2, 16, 1, 8, 32
CREAM = NSColor.colorWithSRGBRed_green_blue_alpha_(0.975, 0.947, 0.902, 0.98)
INK = NSColor.colorWithSRGBRed_green_blue_alpha_(0.17, 0.11, 0.10, 1)
BURGUNDY = NSColor.colorWithSRGBRed_green_blue_alpha_(0.56, 0.17, 0.23, 1)
GRAY = NSColor.colorWithSRGBRed_green_blue_alpha_(0.45, 0.42, 0.40, 1)


# ---- engine thread ------------------------------------------------------------------------------
class Runtime:
    def __init__(self, cfg, engine: Engine, web: bool = True):
        self.cfg, self.engine = cfg, engine
        self.events: queue.Queue = queue.Queue()
        engine.subscribe(self.events.put)
        self.web_url = None
        self.server = None
        if web:
            from ..web.server import make_server
            self.server, self.web_url = make_server(engine, cfg)
        self.loop: asyncio.AbstractEventLoop | None = None
        self._ready = threading.Event()
        self.thread = threading.Thread(target=lambda: asyncio.run(self._main()), name="inem-engine", daemon=True)

    def start(self):
        self.thread.start()
        self._ready.wait(10)

    async def _main(self):
        self.loop = asyncio.get_running_loop()
        self._stop = asyncio.Event()
        self._ready.set()
        try:
            await self.engine.start()
        except Exception as e:
            self.engine.emit("warn", text=f"Inem gagal mulai: {type(e).__name__}: {e}")
        if self.server:
            try:
                await self.server.serve()
            except BaseException as e:  # uvicorn exits via SystemExit if the port is taken
                self.engine.emit("warn", text=f"Web UI tidak bisa jalan ({type(e).__name__}); menu bar tetap jalan.")
                self.server = None
                self.web_url = None
        if not self._stop.is_set() and not self.server:
            await self._stop.wait()
        self.engine.shutdown()

    def run(self, coro):
        if self.loop:
            asyncio.run_coroutine_threadsafe(coro, self.loop)

    def call(self, fn, *args):
        if self.loop:
            self.loop.call_soon_threadsafe(fn, *args)

    def _request_stop(self):
        if self.server:
            self.server.should_exit = True
        self._stop.set()

    def stop(self, timeout=20):
        if self.loop and self.thread.is_alive():
            self.loop.call_soon_threadsafe(self._request_stop)
            self.thread.join(timeout)
        self.engine.shutdown()  # idempotent: stops the model server if we started it


# ---- AppKit helpers -----------------------------------------------------------------------------
def load_image(path: Path, size: float | None = None):
    if not path or not Path(path).is_file():
        return None
    img = NSImage.alloc().initWithContentsOfFile_(str(path))
    if img is not None and size:
        img.setSize_(NSMakeSize(size, size))
    return img


def label(text, size=13, color=INK, bold=False, width=None):
    f = NSTextField.wrappingLabelWithString_(text)
    f.setFont_(NSFont.boldSystemFontOfSize_(size) if bold else NSFont.systemFontOfSize_(size))
    f.setTextColor_(color)
    f.setSelectable_(False)
    if width:
        f.setPreferredMaxLayoutWidth_(width)
    return f


class BubbleView(NSBox):
    """Rounded cream card; a click anywhere (except its buttons) dismisses it."""
    def mouseDown_(self, event):
        cb = getattr(self, "on_click", None)
        if cb:
            cb()


def card(frame, color=CREAM, radius=14):
    b = BubbleView.alloc().initWithFrame_(frame)
    b.setBoxType_(4)  # NSBoxCustom
    b.setTitlePosition_(0)  # NSNoTitle
    b.setBorderWidth_(0)
    b.setFillColor_(color)
    b.setCornerRadius_(radius)
    b.setContentViewMargins_(NSMakeSize(0, 0))
    return b


def snapshot(view, path):
    """Debug aid (INEM_SNAPSHOT_DIR): render a view to PNG without needing Screen Recording permission."""
    rep = view.bitmapImageRepForCachingDisplayInRect_(view.bounds())
    view.cacheDisplayInRect_toBitmapImageRep_(view.bounds(), rep)
    rep.representationUsingType_properties_(NSBitmapImageFileTypePNG, None).writeToFile_atomically_(str(path), True)


# ---- controller -------------------------------------------------------------------------------------
class Controller(NSObject):
    def initWithRuntime_config_(self, rt, cfg):
        self = objc.super(Controller, self).init()
        if self is None:
            return None
        self.rt, self.cfg, self.engine = rt, cfg, rt.engine
        av = getattr(cfg, "avatar", None)
        self.gen = expand(getattr(av, "generated_dir", "assets/avatar/generated"))
        ov = getattr(av, "overlays", None)
        self.wave_seconds = float(getattr(ov, "wave_seconds", 2.5) if ov else 2.5)
        self.state: dict = self.engine.state()
        self.quit_requested = False
        self.bubble = None
        self.bubble_kind = None
        self.chat = None
        self.icons = {k: load_image(self.gen / f"menubar_{k}@2x.png", 18) or load_image(self.gen / f"menubar_{k}.png", 18)
                      for k in ("standby", "active", "muted")}
        self.fallback_icon = load_image(self.gen / "initials_64.png", 18)
        self.face = load_image(self.gen / "medium.png") or load_image(self.gen / "initials.png")
        self.wave = load_image(self.gen / "wave.jpg")
        self._spin_n, self._spin_last = 0, ""  # the "processing" wheel next to the icon
        self.np = getattr(self.engine.tools, "lyrics", None) if self.engine.tools else None
        self.lyrics_win = None
        if self.np is not None:  # the song playing + its lyrics, in a small always-on-top window
            self._start_lyrics()
        self._build_status_item()
        self._apply_state()
        t = NSTimer.timerWithTimeInterval_target_selector_userInfo_repeats_(0.2, self, "tick:", None, True)
        NSRunLoop.mainRunLoop().addTimer_forMode_(t, NSRunLoopCommonModes)
        return self

    # -- status item + menu --
    @objc.python_method
    def _item(self, menu, title, action=None, key=""):
        it = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, action, key)
        if action:
            it.setTarget_(self)
        menu.addItem_(it)
        return it

    @objc.python_method
    def _build_status_item(self):
        self.status = NSStatusBar.systemStatusBar().statusItemWithLength_(NSVariableStatusItemLength)
        self.status.button().setToolTip_("Mbak Inem")
        m = NSMenu.alloc().init()
        m.setAutoenablesItems_(False)
        self.m_mode = self._item(m, "")
        self.m_mic = self._item(m, "")
        self.m_model = self._item(m, "")
        for it in (self.m_mode, self.m_mic, self.m_model):
            it.setEnabled_(False)
        m.addItem_(NSMenuItem.separatorItem())
        self._item(m, "Ketik ke Inem…", "openChat:", "k")
        self.m_yes = self._item(m, "✅ Ya, lanjut", "confirmYes:")
        self.m_no = self._item(m, "✖️ Batal", "confirmNo:")
        m.addItem_(NSMenuItem.separatorItem())
        self.m_mute = self._item(m, "Mute mikrofon", "toggleMute:", "m")
        self.m_voice = self._item(m, "Mode suara (mic)", "toggleMode:", "t")
        self.m_tts = self._item(m, "Suara Inem", "toggleTts:")
        self.m_lyrics = None
        if self.np is not None:
            self.m_lyrics = self._item(m, "Jendela lirik lagu", "toggleLyrics:")
            self.m_lyrics.setState_(1 if self.np.mode == "auto" else 0)
        self._item(m, "Hentikan Inem bicara", "stopSpeaking:", ".")
        self.m_standby = self._item(m, "Standby sekarang", "standby:")
        m.addItem_(NSMenuItem.separatorItem())
        self.m_web = self._item(m, "Buka jendela chat (web)…", "openWeb:")
        self.m_mem = self._item(m, "Yang Inem tahu (ingatan, pengingat, tugas)…", "openMemory:")
        self.m_sleep = self._item(m, "Istirahatkan otak sekarang (hemat memori)", "sleepModel:")
        m.addItem_(NSMenuItem.separatorItem())
        self.m_enroll = self._item(m, "Kenali suara Master…", "enroll:")
        self.m_forget_voice = self._item(m, "Lupakan suara Master", "forgetVoice:")
        m.addItem_(NSMenuItem.separatorItem())
        self.m_login = self._item(m, "Mulai saat login", "toggleLogin:")
        self._item(m, "Keluar Mbak Inem", "quit:", "q")
        self.status.setMenu_(m)

    @objc.python_method
    def _start_lyrics(self):
        from Foundation import NSDistributedNotificationCenter
        from ..spotify.app import SpotifyApp
        from .lyrics_window import LyricsWindow
        self.lyrics_win = LyricsWindow(self.np, snap=self._debug_snap)
        nc = NSDistributedNotificationCenter.defaultCenter()
        nc.addObserver_selector_name_object_(self, "spotifyPlayback:", "com.spotify.client.PlaybackStateChanged", None)
        nc.addObserver_selector_name_object_(self, "musicPlayback:", "com.apple.Music.playerInfo", None)
        self.np.start(SpotifyApp().state)  # Spotify's position, so the highlighted line follows a seek

    @objc.python_method
    def _playback(self, app, note):
        from ..music.lyrics import from_notification
        try:
            info = {str(k): v for k, v in dict(note.userInfo() or {}).items()}
            kw = from_notification(app, info)
            print("playback:", app, (kw or {}).get("state"), "pos" if "position" in (kw or {}) else "")
            if kw:
                self.np.update(**kw)
        except Exception as e:  # a player changed its message: never take the menu bar app down
            print("playback note:", app, e)

    def spotifyPlayback_(self, note):
        self._playback("Spotify", note)

    def musicPlayback_(self, note):
        self._playback("Music", note)

    def toggleLyrics_(self, sender):
        if self.np.mode == "auto":
            self.np.hide()
        else:
            self.np.show()
        self.m_lyrics.setState_(1 if self.np.mode == "auto" else 0)

    @objc.python_method
    def _apply_state(self):
        s = self.state
        img = self.icons.get(icon_key(s)) or self.fallback_icon
        btn = self.status.button()
        if img is not None:
            btn.setImage_(img)
            btn.setTitle_(self._spin_last)
        else:
            btn.setTitle_(self._spin_last or "MI")
        mode, mic, model = status_lines(s)
        self.m_mode.setTitle_(mode)
        self.m_mic.setTitle_(mic)
        self.m_model.setTitle_(model)
        pending = bool(s.get("pending"))
        self.m_yes.setHidden_(not pending)
        self.m_no.setHidden_(not pending)
        self.m_mute.setState_(1 if s.get("muted") else 0)
        self.m_voice.setState_(1 if s.get("input_mode") == "voice" else 0)
        self.m_tts.setState_(1 if s.get("tts") else 0)
        self.m_standby.setEnabled_(s.get("mode") == "ACTIVE")
        self.m_web.setEnabled_(bool(self.rt.web_url))
        self.m_mem.setEnabled_(bool(self.rt.web_url))
        self.m_sleep.setEnabled_(s.get("model_state") == "ready" and bool(getattr(self.engine.llm, "owns_server", False)))
        self.m_login.setState_(1 if login.is_enabled() else 0)
        vid = s.get("voice_id")
        self.m_enroll.setTitle_("Batalkan pengenalan suara" if vid == "enrolling" else
                                ("Kenali ulang suara Master…" if vid == "on" else "Kenali suara Master…"))
        self.m_enroll.setEnabled_(vid != "off")
        self.m_forget_voice.setHidden_(vid != "on")
        if not pending and self.bubble_kind == "confirm":
            self.hideBubble_(None)
        if self.chat is not None:
            self.chat_status.setStringValue_(mode)
        self._debug_snap(btn, f"icon-{icon_key(s)}")

    @objc.python_method
    def _debug_snap(self, view, name):
        d = os.environ.get("INEM_SNAPSHOT_DIR")
        if d:
            try:
                view.layoutSubtreeIfNeeded()
                snapshot(view, Path(d) / f"{name}.png")
            except Exception as e:
                print("snapshot failed:", name, e)

    # -- event pump (main thread) --
    def tick_(self, timer):
        if self.quit_requested:
            self.quit_requested = False
            return self.quit_(None)
        changed = False
        while True:
            try:
                ev = self.rt.events.get_nowait()
            except queue.Empty:
                break
            t = ev["type"]
            if t == "state":
                self.state = {k: v for k, v in ev.items() if k not in ("type", "ts")}
                changed = True
            elif t == "reply":
                self._chat_line("Inem", ev["text"], BURGUNDY)
                self._show_reply(ev)
            elif t == "user":
                self._chat_line("Master" + (" 🎤" if ev.get("source") == "voice" else ""), ev["text"], INK)
            elif t in ("info", "warn", "hint", "tool", "memory"):
                txt = ev.get("text") or f"🧠 Inem mengingat #{ev.get('id')}: {ev.get('content')}"
                self._chat_line(None, txt, GRAY)
                if t == "warn":
                    self._show_bubble(txt, kind="warn")
        if changed:
            self._apply_state()
        self._spin_n += 1
        frame = spinner(self.state or {}, self._spin_n)
        if frame != self._spin_last:  # a turning wheel next to the icon while Inem is processing
            self._spin_last = frame
            btn = self.status.button()
            btn.setImagePosition_(2 if frame else 1)  # NSImageLeft (title beside it) / NSImageOnly
            btn.setTitle_(frame or ("" if btn.image() is not None else "MI"))
        if self.chat is not None:
            self.engine.typing = bool(self.chat.isVisible() and self.chat_field.stringValue())
        if self.lyrics_win is not None:
            self.lyrics_win.refresh()
            if self.m_lyrics is not None and self.m_lyrics.state() != (1 if self.np.mode == "auto" else 0):
                self.m_lyrics.setState_(1 if self.np.mode == "auto" else 0)  # "sembunyikan lirik" said by voice

    # -- reply bubble under the menu bar --
    @objc.python_method
    def _show_reply(self, ev):
        kind = ev.get("kind")
        if kind == "wake" or ev.get("wave"):
            return self._show_bubble(ev["text"], kind="wake", image=self.wave or self.face, image_size=230,
                                     seconds=max(self.wave_seconds, bubble_seconds(ev["text"])))
        if kind == "confirm":
            return self._show_bubble(ev["text"], kind="confirm", buttons=True)
        if self.chat is not None and self.chat.isKeyWindow():
            return  # Master is looking at the chat panel already
        self._show_bubble(ev["text"], kind=kind)

    @objc.python_method
    def _show_bubble(self, text, kind=None, image=None, image_size=44, buttons=False, seconds=None):
        self.hideBubble_(None)
        width = 340 if image_size <= 44 else image_size + 32
        pad = 14
        txt_w = width - pad * 2 - (image_size + 10 if image_size <= 44 else 0)
        lab = label(text, 13, INK, width=txt_w)
        tsize = lab.fittingSize()
        img = image or self.face
        big = image_size > 44
        h = pad * 2 + (image_size + 10 + tsize.height if big else max(image_size, tsize.height)) + (36 if buttons else 0)
        frame = self._bubble_origin(width, h)
        panel = NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            frame, NSWindowStyleMaskBorderless | NSWindowStyleMaskNonactivatingPanel, NSBackingStoreBuffered, False)
        panel.setLevel_(NSStatusWindowLevel)
        panel.setOpaque_(False)
        panel.setBackgroundColor_(NSColor.clearColor())
        panel.setHasShadow_(True)
        panel.setAppearance_(NSAppearance.appearanceNamed_(NSAppearanceNameAqua))  # cream card in dark mode too
        panel.setReleasedWhenClosed_(False)
        panel.setCollectionBehavior_(NSWindowCollectionBehaviorCanJoinAllSpaces | NSWindowCollectionBehaviorStationary)
        box = card(NSMakeRect(0, 0, width, h))
        box.on_click = lambda: self.hideBubble_(None)
        root = box.contentView()
        y_btn = pad
        if img is not None:
            iv = NSImageView.alloc().initWithFrame_(
                NSMakeRect((width - image_size) / 2, h - pad - image_size, image_size, image_size) if big
                else NSMakeRect(pad, h - pad - image_size, image_size, image_size))
            iv.setImage_(img)
            iv.setImageScaling_(NSImageScaleProportionallyUpOrDown)
            root.addSubview_(iv)
        if big:
            lab.setFrame_(NSMakeRect(pad, h - pad - image_size - 10 - tsize.height, txt_w, tsize.height))
            lab.setAlignment_(1)  # center
        else:
            lab.setFrame_(NSMakeRect(pad + image_size + 10, h - pad - tsize.height, txt_w, tsize.height))
        root.addSubview_(lab)
        if buttons:
            yes = NSButton.buttonWithTitle_target_action_("Ya, lanjut", self, "confirmYes:")
            no = NSButton.buttonWithTitle_target_action_("Batal", self, "confirmNo:")
            yes.setKeyEquivalent_("\r")
            yes.setFrame_(NSMakeRect(width - pad - 110, y_btn, 110, 28))
            no.setFrame_(NSMakeRect(width - pad - 110 - 90, y_btn, 84, 28))
            root.addSubview_(yes)
            root.addSubview_(no)
        panel.setContentView_(box)
        panel.orderFrontRegardless()
        self.bubble, self.bubble_kind = panel, kind
        self._debug_snap(box, f"bubble-{kind}")
        if not buttons:
            NSObject.cancelPreviousPerformRequestsWithTarget_selector_object_(self, "hideBubble:", None)
            self.performSelector_withObject_afterDelay_("hideBubble:", None, seconds or bubble_seconds(text))

    @objc.python_method
    def _bubble_origin(self, w, h):
        try:
            f = self.status.button().window().frame()
            x, top = f.origin.x + f.size.width / 2 - w / 2, f.origin.y - 6
        except Exception:
            f = None
        vf = (NSScreen.mainScreen() or NSScreen.screens()[0]).visibleFrame()
        if f is None:
            x, top = vf.origin.x + vf.size.width - w - 12, vf.origin.y + vf.size.height - 6
        x = max(vf.origin.x + 8, min(x, vf.origin.x + vf.size.width - w - 8))
        return NSMakeRect(x, top - h, w, h)

    def hideBubble_(self, _):
        if self.bubble is not None:
            self.bubble.orderOut_(None)
            self.bubble, self.bubble_kind = None, None

    # -- chat panel ("Ketik ke Inem…") --
    @objc.python_method
    def _build_chat(self):
        W, H = 440, 500
        p = NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            NSMakeRect(0, 0, W, H), NSWindowStyleMaskTitled | NSWindowStyleMaskClosable | NSWindowStyleMaskResizable,
            NSBackingStoreBuffered, False)
        p.setTitle_("Mbak Inem")
        p.setAppearance_(NSAppearance.appearanceNamed_(NSAppearanceNameAqua))
        p.setBackgroundColor_(CREAM)
        p.setReleasedWhenClosed_(False)
        p.setHidesOnDeactivate_(False)
        p.setMinSize_(NSMakeSize(340, 300))
        c = p.contentView()
        iv = NSImageView.alloc().initWithFrame_(NSMakeRect(14, H - 62, 48, 48))
        if self.face is not None:
            iv.setImage_(self.face)
        iv.setImageScaling_(NSImageScaleProportionallyUpOrDown)
        iv.setAutoresizingMask_(MIN_Y)
        name = label("Mbak Inem", 15, BURGUNDY, bold=True)
        name.setFrame_(NSMakeRect(72, H - 36, W - 86, 20))
        name.setAutoresizingMask_(MIN_Y | W_SIZABLE)
        self.chat_status = label("", 12, GRAY)
        self.chat_status.setFrame_(NSMakeRect(72, H - 58, W - 86, 18))
        self.chat_status.setAutoresizingMask_(MIN_Y | W_SIZABLE)
        sv = NSScrollView.alloc().initWithFrame_(NSMakeRect(14, 52, W - 28, H - 128))
        sv.setHasVerticalScroller_(True)
        sv.setAutoresizingMask_(W_SIZABLE | H_SIZABLE)
        tv = NSTextView.alloc().initWithFrame_(NSMakeRect(0, 0, W - 32, H - 128))
        tv.setEditable_(False)
        tv.setBackgroundColor_(NSColor.whiteColor())
        tv.setTextContainerInset_(NSMakeSize(6, 8))
        tv.setAutoresizingMask_(W_SIZABLE)
        tv.textContainer().setWidthTracksTextView_(True)
        sv.setDocumentView_(tv)
        f = NSTextField.alloc().initWithFrame_(NSMakeRect(14, 14, W - 112, 26))
        f.setPlaceholderString_("Ketik ke Inem… (Enter untuk kirim)")
        f.setTarget_(self)
        f.setAction_("send:")
        f.setAutoresizingMask_(W_SIZABLE | MAX_Y)
        b = NSButton.buttonWithTitle_target_action_("Kirim", self, "send:")
        b.setFrame_(NSMakeRect(W - 92, 12, 78, 30))
        b.setAutoresizingMask_(MIN_X | MAX_Y)
        for v in (iv, name, self.chat_status, sv, f, b):
            c.addSubview_(v)
        self.chat, self.chat_text, self.chat_field = p, tv, f
        for ev in list(self.engine.log)[-40:]:  # what happened before the panel opened
            if ev["type"] == "reply":
                self._chat_line("Inem", ev["text"], BURGUNDY)
            elif ev["type"] == "user":
                self._chat_line("Master", ev["text"], INK)
        self._apply_state()

    @objc.python_method
    def _chat_line(self, who, text, color):
        if self.chat is None:
            return
        line = (f"{who}: " if who else "   ") + text + "\n"
        attrs = {NSFontAttributeName: NSFont.systemFontOfSize_(13 if who else 11), NSForegroundColorAttributeName: color}
        self.chat_text.textStorage().appendAttributedString_(NSAttributedString.alloc().initWithString_attributes_(line, attrs))
        self.chat_text.scrollToEndOfDocument_(None)
        self._debug_snap(self.chat.contentView(), "chat")

    def openChat_(self, sender):
        if self.chat is None:
            self._build_chat()
            self.chat.center()
        NSApp.activateIgnoringOtherApps_(True)
        self.chat.makeKeyAndOrderFront_(None)
        self.chat.makeFirstResponder_(self.chat_field)

    def send_(self, sender):
        text = str(self.chat_field.stringValue()).strip()
        if text:
            self.chat_field.setStringValue_("")
            self.engine.typing = False
            self.rt.run(self.engine.submit(text, "text"))

    # -- menu actions --
    def confirmYes_(self, sender):
        self.hideBubble_(None)
        self.rt.run(self.engine.submit("ya, lanjut", "text"))

    def confirmNo_(self, sender):
        self.hideBubble_(None)
        self.rt.run(self.engine.submit("batal", "text"))

    def toggleMute_(self, sender):
        self.rt.run(self.engine.set_mute(not self.state.get("muted")))

    def toggleMode_(self, sender):
        self.rt.run(self.engine.set_input_mode("text" if self.state.get("input_mode") == "voice" else "voice"))

    def toggleTts_(self, sender):
        self.rt.call(self.engine.set_tts, not self.state.get("tts"))

    def stopSpeaking_(self, sender):
        self.rt.call(self.engine.stop_speaking)

    def standby_(self, sender):
        self.rt.call(self.engine.go_standby)

    def sleepModel_(self, sender):
        self.rt.run(self.engine.release_model("diminta Master"))

    def enroll_(self, sender):
        if self.state.get("voice_id") == "enrolling":
            self.rt.run(self.engine.cancel_enrollment())
        else:
            self.rt.run(self.engine.start_enrollment())

    def forgetVoice_(self, sender):
        self.rt.run(self.engine.forget_voice())

    def openWeb_(self, sender):
        if self.rt.web_url:
            NSWorkspace.sharedWorkspace().openURL_(NSURL.URLWithString_(self.rt.web_url))

    def openMemory_(self, sender):
        if self.rt.web_url:
            NSWorkspace.sharedWorkspace().openURL_(NSURL.URLWithString_(self.rt.web_url + "#ingatan"))

    def toggleLogin_(self, sender):
        if login.is_enabled():
            login.disable()
            self.engine.emit("info", text="Mulai saat login: mati.")
        else:
            p = login.enable(os.environ.get("INEM_APP_PATH"))
            self.engine.emit("info", text=f"Mulai saat login: nyala ({p.name}).")
        self._apply_state()

    def quit_(self, sender):
        self.hideBubble_(None)
        if self.np is not None:
            self.np.stop()
        if self.lyrics_win is not None:
            self.lyrics_win.close()
        self.status.button().setTitle_("…")
        self.rt.stop()
        NSApp.terminate_(None)


def main(cfg, mode: str | None = None, tts: bool | None = None) -> int:
    app = NSApplication.sharedApplication()
    app.setActivationPolicy_(NSApplicationActivationPolicyAccessory)  # menu bar only, no Dock icon
    engine = Engine(cfg, mode=mode, tts=tts)
    rt = Runtime(cfg, engine, web=bool(getattr(getattr(cfg, "menubar", None), "web", True)))
    ctl = Controller.alloc().initWithRuntime_config_(rt, cfg)
    rt.start()
    if os.environ.get("INEM_DEBUG_OPEN_CHAT"):
        ctl.openChat_(None)
    signal.signal(signal.SIGTERM, lambda *a: setattr(ctl, "quit_requested", True))
    signal.signal(signal.SIGINT, lambda *a: setattr(ctl, "quit_requested", True))
    app.run()
    return 0
