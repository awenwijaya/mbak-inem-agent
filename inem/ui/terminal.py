"""Terminal front-end: renders Engine events, prompt with status bar, slash commands and shortcuts."""
from __future__ import annotations

import asyncio

from prompt_toolkit import PromptSession, print_formatted_text
from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.patch_stdout import patch_stdout
from prompt_toolkit.styles import Style

from ..agent.core import ACTIVE
from ..engine import Engine

STYLE = Style.from_dict({
    "inem": "#c08a2e bold", "you": "#6aa0d8 bold", "heard": "#888888 italic", "info": "#7a9a7a",
    "warn": "#d9a43a bold", "dim": "#666666", "wave": "#c08a2e",
    "bottom-toolbar": "bg:#2a1a1a #dddddd", "tb.standby": "bg:#2a1a1a #9a9a9a", "tb.active": "bg:#2a1a1a #6fd36f bold",
    "tb.mic": "bg:#2a1a1a #ff6b6b bold", "tb.muted": "bg:#2a1a1a #aaaaaa",
})

HELP = ("Perintah: /voice  /text  /mute  /unmute  /tts on|off  /standby  /status  /restart  /quit\n"
        "Ingatan: /memory [cari]  /forget <nomor...>|all   (atau bilang \"ingat ya, ...\" / \"lupakan soal ...\")\n"
        "Suara Master: /enroll (kenali suara Master, abaikan orang lain)  /enroll batal  /enroll lupa\n"
        "Shortcut: Ctrl-T ganti suara/ketik · Ctrl-G mute mic · Ctrl-X hentikan Inem bicara · Ctrl-D keluar")
ACTIVITY_ID = {"thinking": "berpikir", "working": "mengerjakan", "speaking": "bicara", "": "mendengarkan"}


class TerminalApp:
    def __init__(self, cfg, mode: str | None = None, tts: bool | None = None, engine: Engine | None = None):
        self.engine = engine or Engine(cfg, mode=mode, tts=tts)
        self.session: PromptSession | None = None

    # ---- rendering ---------------------------------------------------------------
    def out(self, *parts):
        print_formatted_text(FormattedText(list(parts)), style=STYLE)

    def render(self, ev: dict):
        t = ev["type"]
        if t == "reply":
            if ev.get("wave"):
                self.out(("class:wave", "  👋 (Mbak Inem melambai)"))
            self.out(("class:inem", "Inem ▸ "), ("", ev["text"]))
        elif t == "user" and ev.get("source") == "voice":
            self.out(("class:heard", f"  🎤 terdengar: “{ev['text']}”"))
        elif t == "info":
            self.out(("class:info", f"  · {ev['text']}"))
        elif t == "warn":
            self.out(("class:warn", f"  ! {ev['text']}"))
        elif t in ("tool", "hint"):
            self.out(("class:dim", f"  {ev['text']}" if t == "tool" else f"  ({ev['text']})"))
        elif t == "memory":
            self.out(("class:dim", f"  🧠 Inem mengingat #{ev['id']}: {ev['content']}   (hapus: /forget {ev['id']})"))

    def toolbar(self):
        e = self.engine
        st = ("class:tb.active", f" ● ACTIVE · {ACTIVITY_ID.get(e.activity, e.activity)} ") \
            if e.agent.mode == ACTIVE else ("class:tb.standby", " ○ STANDBY ")
        if e.input_mode == "voice" and e.mic and e.mic.is_open:
            mic = ("class:tb.mic", " 🎤 MIC ON ")
        elif e.muted:
            mic = ("class:tb.muted", " 🔇 MUTED ")
        else:
            mic = ("class:tb.muted", " ⌨  mic off ")
        rest = f"│ input: {e.input_mode} │ suara Inem: {'on' if e.tts.enabled else 'off'} │ ^T suara/ketik ^G mute ^X stop /help"
        return FormattedText([st, mic, ("", rest)])

    # ---- main loop -------------------------------------------------------------------
    async def run(self):
        e = self.engine
        e.subscribe(self.render)
        self.out(("class:inem", "Mbak Inem"), ("", " · asisten lokal · semua jalan di Mac ini, offline"))
        self.out(("class:info", "  · " + HELP))
        await e.start()
        self.session = PromptSession(key_bindings=self._keys(), bottom_toolbar=self.toolbar, refresh_interval=0.5,
                                     style=STYLE)
        typing_task = asyncio.create_task(self._typing_watch())
        try:
            with patch_stdout(raw=True):
                while True:
                    try:
                        line = await self.session.prompt_async(FormattedText([("class:you", "Master ▸ ")]))
                    except (EOFError, KeyboardInterrupt):
                        break
                    line = line.strip()
                    if not line:
                        continue
                    if line.startswith("/"):
                        if await self.slash(line) == "quit":
                            break
                        continue
                    await e.submit(line, "text")
        finally:
            typing_task.cancel()
            e.shutdown()
            self.out(("class:inem", "Inem ▸ "), ("", "Monggo, Master. Sampai jumpa."))

    async def _typing_watch(self):
        while True:
            await asyncio.sleep(0.25)
            self.engine.typing = bool(self.session and self.session.app.current_buffer.text)

    def _keys(self):
        kb = KeyBindings()
        e = self.engine

        @kb.add("c-x")
        def _(ev):
            e.stop_speaking()

        @kb.add("c-g")
        def _(ev):
            asyncio.ensure_future(e.set_mute(not e.muted))

        @kb.add("c-t")
        def _(ev):
            asyncio.ensure_future(e.set_input_mode("text" if e.input_mode == "voice" else "voice"))
        return kb

    async def slash(self, line: str):
        e = self.engine
        cmd, *arg = line[1:].split()
        cmd = cmd.lower()
        if cmd in ("quit", "exit", "keluar"):
            return "quit"
        if cmd in ("voice", "text"):
            await e.set_input_mode(cmd)
        elif cmd in ("mute", "unmute"):
            await e.set_mute(cmd == "mute")
        elif cmd == "tts":
            e.set_tts((arg[:1] or ["on"])[0].lower() != "off")
        elif cmd in ("memory", "ingatan"):
            if not e.memory:
                return e.info("Fitur ingatan dimatikan (memory.enabled di config.yaml).")
            mems = e.memories(" ".join(arg))
            for m in mems:
                self.out(("class:dim", f"  #{m.id:<4}"), ("", m.content), ("class:dim", f"   [{m.source}, {m.updated_at[:10]}]"))
            e.info(f"{len(mems)} ingatan" + (f" cocok dengan '{' '.join(arg)}'" if arg else f" (file: {e.memory.store.path})"))
        elif cmd in ("forget", "lupakan"):
            if not arg:
                return e.info("Pakai: /forget <nomor> [nomor...]  atau  /forget all")
            await e.forget("all" if arg[0].lower() in ("all", "semua") else [int(a) for a in arg if a.isdigit()])
        elif cmd in ("enroll", "kenali"):
            sub = (arg[:1] or [""])[0].lower()
            if sub in ("batal", "cancel"):
                await e.cancel_enrollment()
            elif sub in ("lupa", "forget", "hapus"):
                await e.forget_voice()
            else:
                await e.start_enrollment()
        elif cmd == "cancel":
            e.cancel_pending()
        elif cmd == "restart":
            if not e.selfupdate:
                return e.info("Restart diri dimatikan (self_update.enabled / code.claude_enabled di config.yaml).")
            await e.submit("Mbak Inem, restart", "text")  # same path as asking her: confirm, check, restart
        elif cmd == "standby":
            e.go_standby()
        elif cmd == "status":
            s = e.state()
            e.info(" ".join(f"{k}={v}" for k, v in s.items() if v not in (None, "")) +
                   f" history_turns={len(e.agent.history)//2}")
        else:
            e.info(HELP)
