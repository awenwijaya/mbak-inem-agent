"""Terminal UI: voice-first with typing always available, status bar, shortcuts, automatic text fallback."""
from __future__ import annotations

import asyncio
import difflib
import re
from concurrent.futures import ThreadPoolExecutor

from prompt_toolkit import PromptSession, print_formatted_text
from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.patch_stdout import patch_stdout
from prompt_toolkit.styles import Style

from ..agent.core import ACTIVE, STANDBY, Agent, Reply
from ..agent.wake import detect_wake
from ..audio.mic import MicListener, MicUnavailable, input_devices
from ..audio.stt import WhisperSTT, is_garbage
from ..audio.tts import SayTTS, speakable
from ..config import expand, load_persona
from ..llm.openai_compat import make_backend
from ..memory.manager import MemoryManager
from ..tools import build_registry

STYLE = Style.from_dict({
    "inem": "#c08a2e bold", "you": "#6aa0d8 bold", "heard": "#888888 italic", "info": "#7a9a7a",
    "warn": "#d9a43a bold", "dim": "#666666", "wave": "#c08a2e",
    "bottom-toolbar": "bg:#2a1a1a #dddddd", "tb.standby": "bg:#2a1a1a #9a9a9a", "tb.active": "bg:#2a1a1a #6fd36f bold",
    "tb.mic": "bg:#2a1a1a #ff6b6b bold", "tb.muted": "bg:#2a1a1a #aaaaaa",
})

HELP = ("Perintah: /voice  /text  /mute  /unmute  /tts on|off  /standby  /status  /quit\n"
        "Ingatan: /memory [cari]  /forget <nomor...>|all   (atau bilang \"ingat ya, ...\" / \"lupakan soal ...\")\n"
        "Shortcut: Ctrl-T ganti suara/ketik · Ctrl-G mute mic · Ctrl-X hentikan Inem bicara · Ctrl-D keluar")


class TerminalApp:
    def __init__(self, cfg, mode: str | None = None, tts: bool | None = None):
        self.cfg = cfg
        self.llm = make_backend(cfg)
        hist = expand(cfg.history.dir) if getattr(cfg.history, "save", False) else None
        mem_cfg = getattr(cfg, "memory", None)
        self.memory = MemoryManager(cfg, self.llm) if mem_cfg and getattr(mem_cfg, "enabled", False) else None
        self.tools = build_registry(cfg)
        self.agent = Agent(cfg, self.llm, load_persona(cfg), history_dir=hist, memory=self.memory, tools=self.tools)
        self.tts = SayTTS(cfg)
        if tts is not None:
            self.tts.enabled = tts and self.tts.enabled
        self.stt = WhisperSTT(cfg)
        self.stt_ready = False
        self.want_mode = mode or cfg.input.default_mode
        self.input_mode = "text"
        self.muted = False
        self.activity = ""
        self.mic: MicListener | None = None
        self.mic_fail_reason: str | None = None
        self._mic_offer_done = False
        self._recent_spoken: list[str] = []
        self._hush = False
        self.stt_exec = ThreadPoolExecutor(1, thread_name_prefix="stt")
        self.work_exec = ThreadPoolExecutor(1, thread_name_prefix="agent")
        self.tts_exec = ThreadPoolExecutor(1, thread_name_prefix="tts")
        self.queue: asyncio.Queue = asyncio.Queue()
        self.session: PromptSession | None = None

    # ---- output --------------------------------------------------------------
    def out(self, *parts):
        print_formatted_text(FormattedText(list(parts)), style=STYLE)

    def info(self, msg):
        self.out(("class:info", f"  · {msg}"))

    def warn(self, msg):
        self.out(("class:warn", f"  ! {msg}"))

    def toolbar(self):
        a = self.agent
        st = ("class:tb.active", f" ● ACTIVE{(' · ' + self.activity) if self.activity else ' · mendengarkan'} ") \
            if a.mode == ACTIVE else ("class:tb.standby", " ○ STANDBY ")
        if self.input_mode == "voice" and self.mic and self.mic.is_open:
            mic = ("class:tb.mic", " 🎤 MIC ON ")
        elif self.muted:
            mic = ("class:tb.muted", " 🔇 MUTED ")
        else:
            mic = ("class:tb.muted", " ⌨  mic off ")
        rest = f"│ input: {self.input_mode} │ suara Inem: {'on' if self.tts.enabled else 'off'} │ ^T suara/ketik ^G mute ^X stop /help"
        return FormattedText([st, mic, ("", rest)])

    # ---- lifecycle -------------------------------------------------------------
    async def run(self):
        loop = asyncio.get_running_loop()
        self.loop = loop
        self.agent.on_event = lambda msg: loop.call_soon_threadsafe(self.out, ("class:dim", f"  {msg}"))
        self.out(("class:inem", "Mbak Inem"), ("", " · asisten lokal · semua jalan di Mac ini, offline"))
        self.info(HELP)
        ok = await loop.run_in_executor(self.work_exec, self.llm.ensure_ready, self.info)
        if ok:
            self.info("Otak Inem (model) siap.")
        else:
            self.warn("Server model tidak bisa dinyalakan. Inem tetap jalan, tapi akan minta maaf sampai server hidup.")
        if self.want_mode == "voice":
            await self.enable_voice()
        else:
            self.info("Mode ketik.")
        self.info("Inem STANDBY. Panggil 'Mbak Inem' (suara atau ketik) untuk membangunkan.")
        tasks = [asyncio.create_task(c) for c in (self.worker(), self.ticker(), self.mic_watcher())]
        self.session = PromptSession(key_bindings=self._keys(), bottom_toolbar=self.toolbar, refresh_interval=0.5,
                                     style=STYLE)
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
                    await self.queue.put((line, "text"))
        finally:
            for t in tasks:
                t.cancel()
            self.shutdown()

    def shutdown(self):
        if self.mic:
            self.mic.stop()
        self.tts.stop()
        self.llm.shutdown()
        for ex in (self.stt_exec, self.work_exec, self.tts_exec):
            ex.shutdown(wait=False, cancel_futures=True)
        self.out(("class:inem", "Inem ▸ "), ("", "Monggo, Master. Sampai jumpa."))

    # ---- voice on/off ------------------------------------------------------------
    async def enable_voice(self):
        loop = asyncio.get_running_loop()
        if not self.stt_ready:
            self.info("Memuat pengenal suara (Whisper)...")
            try:
                await loop.run_in_executor(self.stt_exec, self.stt.warmup)
                self.stt_ready = True
            except Exception as e:
                return await self.fallback_to_text(f"pengenal suara gagal dimuat ({type(e).__name__}: {e})")
        try:
            if self.mic is None:
                self.mic = MicListener(
                    self.cfg,
                    on_utterance=lambda a: loop.call_soon_threadsafe(self._spawn, self.on_utterance(a)),
                    on_error=lambda r: loop.call_soon_threadsafe(self._spawn, self.fallback_to_text(r)),
                    on_speech_start=lambda: loop.call_soon_threadsafe(self.agent.touch))
            if not self.muted and not self.mic.is_open:
                self.mic.start()
        except MicUnavailable as e:
            return await self.fallback_to_text(str(e))
        except Exception as e:
            return await self.fallback_to_text(f"mikrofon gagal disiapkan ({type(e).__name__}: {e})")
        self.input_mode, self.mic_fail_reason, self._mic_offer_done = "voice", None, False
        self.info("Mode suara aktif" + (" (mic di-mute)" if self.muted else ". Mengetik tetap bisa kapan saja."))

    async def fallback_to_text(self, reason: str):
        if self.mic:
            self.mic.stop()
        if self.input_mode == "text" and self.mic_fail_reason == reason:
            return
        self.input_mode, self.mic_fail_reason, self._mic_offer_done = "text", reason, False
        msg = f"Master, Inem pindah ke mode ketik karena {reason}."
        self.out(("class:inem", "Inem ▸ "), ("", msg))
        self.info("Ketik /voice untuk mencoba mode suara lagi.")
        await self.speak(f"Master, Inem pindah ke mode ketik karena {reason.split('(')[0]}.")

    def set_text_mode(self):
        if self.mic:
            self.mic.stop()
        self.input_mode, self.mic_fail_reason = "text", None
        self.info("Mode ketik. Mic mati.")

    async def set_mute(self, muted: bool):
        self.muted = muted
        if muted:
            if self.mic:
                self.mic.stop()
            self.tts.stop()
            self.info("Mic di-mute (indikator mic macOS mati).")
        elif self.input_mode == "voice" or self.want_mode == "voice":
            await self.enable_voice()

    # ---- background tasks ----------------------------------------------------------
    def _spawn(self, coro):
        asyncio.ensure_future(coro)

    async def on_utterance(self, audio):
        if self.muted or self.input_mode != "voice":
            return
        try:
            tr = await self.loop.run_in_executor(self.stt_exec, self.stt.transcribe, audio)
        except Exception as e:
            return await self.fallback_to_text(f"pengenalan suara gagal ({type(e).__name__})")
        finally:
            del audio  # standby audio is never kept
        if is_garbage(tr) or self._is_echo(tr.text):
            return
        await self.queue.put((tr.text, "voice"))

    def _is_echo(self, text: str) -> bool:
        norm = lambda s: re.sub(r"\W+", " ", s.lower()).strip()
        t = norm(text)
        return any(difflib.SequenceMatcher(None, t, norm(s)).ratio() > 0.75 for s in self._recent_spoken)

    async def worker(self):
        while True:
            text, src = await self.queue.get()
            try:
                if self.agent.mode == STANDBY and not self.agent.pending and not detect_wake(text).found:
                    if src == "text":
                        self.out(("class:dim", "  (Inem sedang standby. Panggil dulu: 'Mbak Inem')"))
                    continue  # voice in standby: dropped silently, never shown or stored
                if src == "voice":
                    self.out(("class:heard", f"  🎤 terdengar: “{text}”"))
                await self.process(text, src)
                await self.after_turn()
            except Exception as e:  # keep the loop alive no matter what
                self.warn(f"Ada error: {type(e).__name__}: {e}")
                self.agent.set_busy(False)

    async def after_turn(self):
        """Let memory pick up lasting facts from the last chat exchange; always shown on screen."""
        new = await self.loop.run_in_executor(self.work_exec, self.agent.post_turn)
        for m in new:
            self.out(("class:dim", f"  🧠 Inem mengingat #{m.id}: {m.content}   (hapus: /forget {m.id})"))
        if self.agent.correction:
            text, self.agent.correction = self.agent.correction, None
            await self.show_and_speak(Reply(text, "chat"))

    async def show_and_speak(self, reply):
        self.out(("class:inem", "Inem ▸ "), ("", reply.text))
        await self.speak(reply.text)

    async def process(self, text: str, source: str = "text"):
        self._hush = False
        self.agent.set_busy(True)
        self.activity = "berpikir"
        gen = self.agent.handle(text, source)
        pending = None
        try:
            while True:
                reply = await self.loop.run_in_executor(self.work_exec, next, gen, None)
                if reply is None:
                    break
                if pending:
                    await pending
                if reply.wave:
                    self.out(("class:wave", "  👋 (Mbak Inem melambai)"))
                self.out(("class:inem", "Inem ▸ "), ("", reply.text))
                if reply.kind == "ack":
                    pending = asyncio.create_task(self.speak(reply.text))  # say it while the task runs
                    self.activity = "mengerjakan"
                else:
                    pending = None
                    await self.speak(reply.text)
            if pending:
                await pending
        finally:
            self.activity = ""
            self.agent.set_busy(False)

    async def speak(self, text: str):
        if not self.tts.enabled or self._hush:
            return
        self._recent_spoken = (self._recent_spoken + [speakable(text)])[-4:]
        prev = self.activity
        self.activity = "bicara"
        if self.mic:
            self.mic.set_speaking(True)
        try:
            done = await self.loop.run_in_executor(self.tts_exec, self.tts.speak, text)
            if not done and self.tts.interrupted:
                self._hush = True
        finally:
            if self.mic:
                self.mic.set_speaking(False)
            self.activity = prev if prev != "bicara" else ""

    async def ticker(self):
        while True:
            await asyncio.sleep(0.5)
            typing = bool(self.session and self.session.app.current_buffer.text)
            if typing or (self.mic and self.mic.is_open and self.mic.in_speech):
                self.agent.touch()
            if self.agent.check_timeout():
                self.out(("class:dim", "  (Inem kembali STANDBY, panggil 'Mbak Inem' kalau perlu)"))

    async def mic_watcher(self):
        while True:
            await asyncio.sleep(5)
            if self.input_mode == "text" and self.mic_fail_reason and not self._mic_offer_done:
                devs = await self.loop.run_in_executor(None, _safe_devices)
                if devs and "tidak ada mikrofon" in self.mic_fail_reason:
                    self._mic_offer_done = True
                    self.out(("class:inem", "Inem ▸ "),
                             ("", "Master, mikrofon sudah terdeteksi lagi. Ketik /voice kalau mau kembali ke mode suara."))

    # ---- commands --------------------------------------------------------------------
    def _keys(self):
        kb = KeyBindings()

        @kb.add("c-x")
        def _(e):
            self._hush = True
            self.tts.stop()

        @kb.add("c-g")
        def _(e):
            self._spawn(self.set_mute(not self.muted))

        @kb.add("c-t")
        def _(e):
            self._spawn(self.slash("/text" if self.input_mode == "voice" else "/voice"))
        return kb

    async def slash(self, line: str):
        cmd, *arg = line[1:].split()
        cmd = cmd.lower()
        if cmd in ("quit", "exit", "keluar"):
            return "quit"
        if cmd == "voice":
            self.want_mode = "voice"
            self.muted = False
            await self.enable_voice()
        elif cmd == "text":
            self.want_mode = "text"
            self.set_text_mode()
        elif cmd == "mute":
            await self.set_mute(True)
        elif cmd == "unmute":
            await self.set_mute(False)
        elif cmd == "tts":
            self.tts.enabled = (arg[:1] or ["on"])[0].lower() != "off"
            if not self.tts.enabled:
                self.tts.stop()
            self.info(f"Suara Inem {'on' if self.tts.enabled else 'off'}.")
        elif cmd in ("memory", "ingatan"):
            if not self.memory:
                return self.info("Fitur ingatan dimatikan (memory.enabled di config.yaml).")
            st = self.memory.store
            mems = st.search(" ".join(arg), 50) if arg else st.all()
            for m in mems:
                self.out(("class:dim", f"  #{m.id:<4}"), ("", f"{m.content}"), ("class:dim", f"   [{m.source}, {m.updated_at[:10]}]"))
            self.info(f"{len(mems)} ingatan" + (f" cocok dengan '{' '.join(arg)}'" if arg else f" (file: {st.path})"))
        elif cmd in ("forget", "lupakan"):
            if not self.memory or not arg:
                return self.info("Pakai: /forget <nomor> [nomor...]  atau  /forget all")
            if arg[0].lower() in ("all", "semua"):
                gen = self.agent._cmd_forget("/forget all", "semua")
                replies = [r for r in gen if r.kind != "ack"]
            else:
                ids = [int(a) for a in arg if a.isdigit()]
                found = [i for i in ids if self.memory.store.get(i)]
                if not found:
                    return self.info("Nomor ingatan tidak ditemukan. Lihat daftar dengan /memory.")
                replies = [self.agent.forget_confirmation(found)]
            for r in replies:
                await self.show_and_speak(r)
        elif cmd == "cancel":
            if self.agent.pending:
                self.agent.pending = None
                self.info("Dibatalkan.")
        elif cmd == "standby":
            self.agent.go_standby()
            self.info("Inem STANDBY.")
        elif cmd == "status":
            self.info(f"state={self.agent.mode} input={self.input_mode} muted={self.muted} "
                      f"mic_open={bool(self.mic and self.mic.is_open)} model_ok={self.llm.health()} "
                      f"history_turns={len(self.agent.history)//2}" +
                      (f" alasan_mode_ketik={self.mic_fail_reason}" if self.mic_fail_reason else ""))
        else:
            self.info(HELP)


def _safe_devices():
    try:
        return input_devices()
    except Exception:
        return []
