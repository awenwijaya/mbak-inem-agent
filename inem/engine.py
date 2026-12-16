"""Mbak Inem's runtime, shared by every front-end (terminal, web, menu bar).

Owns the agent, mic/VAD/Whisper, TTS, the input queue and the standby timer, and publishes everything
that happens as events (plain dicts) to subscribers. Front-ends only render events and call methods.
"""
from __future__ import annotations

import asyncio
import collections
import difflib
import re
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Callable

from .agent.core import ACTIVE, STANDBY, Agent, Reply
from .agent.wake import detect_wake
from .audio.mic import MicListener, MicUnavailable, input_devices
from .audio.stt import WhisperSTT, is_garbage
from .audio.echo import BargeIn, strip_echo
from .audio.tts import SayTTS, speakable
from .config import expand, load_persona
from .llm.openai_compat import make_backend
from .memory.manager import MemoryManager
from .tools import build_registry

LOGGED = {"reply", "user", "info", "warn", "tool", "memory", "hint"}  # kept for late subscribers (web reload)


class Engine:
    def __init__(self, cfg, mode: str | None = None, tts: bool | None = None, llm=None):
        self.cfg = cfg
        self.llm = llm or make_backend(cfg)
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
        self.activity = ""  # "" | thinking | working | speaking
        self.model_ok = False
        self.model_state = "starting"  # ready | starting | sleeping (unloaded after idle) | down
        self.typing = False  # a front-end says Master is typing (pauses the standby timer)
        self.mic: MicListener | None = None
        self.mic_fail_reason: str | None = None
        self._mic_offer_done = False
        self._recent_spoken: list[str] = []
        self._echo: list | None = None  # [text, start, end] of the wake reply spoken with the mic still open
        self._carry: list[tuple[str, str]] = []  # inputs taken out of the queue early, processed next
        self._barge: BargeIn | None = None
        self._barge_t: float | None = None  # capture time when Master started talking over her
        self.barged = 0  # times Master talked over the wake reply (she stopped to listen)
        v = cfg.vad
        self.listen_during_wake = bool(getattr(v, "listen_during_wake_reply", True))
        self.wait_user_s = float(getattr(v, "wait_for_user_s", 2.5))
        self.join_s = float(getattr(v, "join_command_s", 8))
        self.join_grace_s = float(getattr(v, "join_grace_s", 0.6))
        self._hush = False
        self._subs: list[Callable[[dict], None]] = []
        self.log: collections.deque = collections.deque(maxlen=300)
        self._last_state: dict | None = None
        self.stt_exec = ThreadPoolExecutor(1, thread_name_prefix="stt")
        self.work_exec = ThreadPoolExecutor(1, thread_name_prefix="agent")
        self.tts_exec = ThreadPoolExecutor(1, thread_name_prefix="tts")
        self.queue: asyncio.Queue = asyncio.Queue()
        self.loop: asyncio.AbstractEventLoop | None = None
        self._tasks: list[asyncio.Task] = []

    # ---- events ------------------------------------------------------------------
    def subscribe(self, fn: Callable[[dict], None]) -> Callable[[], None]:
        self._subs.append(fn)
        return lambda: self._subs.remove(fn) if fn in self._subs else None

    def emit(self, type_: str, **data):
        ev = {"type": type_, "ts": time.time(), **data}
        if type_ in LOGGED:
            self.log.append(ev)
        for fn in list(self._subs):
            try:
                fn(ev)
            except Exception:
                pass

    def emit_threadsafe(self, type_: str, **data):
        if self.loop:
            self.loop.call_soon_threadsafe(lambda: self.emit(type_, **data))

    def info(self, text):
        self.emit("info", text=text)

    def state(self) -> dict:
        return {"mode": self.agent.mode, "activity": self.activity, "input_mode": self.input_mode,
                "muted": self.muted, "mic_open": bool(self.mic and self.mic.is_open), "tts": self.tts.enabled,
                "pending": bool(self.agent.pending), "model_ok": self.model_ok, "model_state": self.model_state,
                "mic_fail_reason": self.mic_fail_reason, "hearing": bool(self.mic and self.mic.is_open and self.mic.in_speech)}

    def push_state(self, force=False):
        s = self.state()
        if force or s != self._last_state:
            self._last_state = s
            self.emit("state", **s)

    # ---- lifecycle -----------------------------------------------------------------
    async def start(self):
        self.loop = asyncio.get_running_loop()
        self.agent.on_event = lambda msg: self.emit_threadsafe("tool", text=msg)
        if hasattr(self.llm, "on_status"):
            self.llm.on_status = self._model_starting
        self.push_state(force=True)
        self.model_ok = await self.loop.run_in_executor(self.work_exec, self.llm.ensure_ready, self.info)
        self.model_state = "ready" if self.model_ok else "down"
        if self.model_ok:
            self.info("Otak Inem (model) siap.")
        else:
            self.emit("warn", text="Server model tidak bisa dinyalakan. Inem tetap jalan, tapi akan minta maaf sampai server hidup.")
        if self.want_mode == "voice":
            await self.enable_voice()
        else:
            self.info("Mode ketik.")
        self.info("Inem STANDBY. Panggil 'Mbak Inem' (suara atau ketik) untuk membangunkan.")
        self._tasks = [asyncio.create_task(c) for c in (self.worker(), self.ticker(), self.mic_watcher())]

    def shutdown(self):
        if getattr(self, "_shut", False):
            return
        self._shut = True
        for t in self._tasks:
            t.cancel()
        if self.mic:
            self.mic.stop()
        self.tts.stop()
        self.llm.shutdown()
        for ex in (self.stt_exec, self.work_exec, self.tts_exec):
            ex.shutdown(wait=False, cancel_futures=True)

    # ---- model server: unload when idle, wake on demand -----------------------------------
    def _model_starting(self, text: str):  # called from worker threads
        self.model_state = "starting"
        self.emit_threadsafe("info", text=text)

    async def wake_model(self):
        if self.model_state == "ready" or getattr(self, "_waking", False):
            return
        self._waking = True
        self.model_state = "starting"
        self.push_state()
        try:
            self.model_ok = await self.loop.run_in_executor(None, self.llm.ensure_ready, self._model_starting)
            self.model_state = "ready" if self.model_ok else "down"
            if self.model_ok:
                self.info("Otak Inem (model) siap.")
        finally:
            self._waking = False
            self.push_state()

    async def release_model(self, reason: str = "") -> bool:
        if self.agent.busy or self.agent.pending:
            return False
        released = await self.loop.run_in_executor(None, self.llm.release)
        if released:
            self.model_ok, self.model_state = False, "sleeping"
            self.info("Otak Inem diistirahatkan untuk menghemat memori" + (f" ({reason})" if reason else "") +
                      "; otomatis bangun lagi saat dipanggil.")
            self.push_state()
        return released

    async def check_idle_unload(self) -> bool:
        mins = float(getattr(self.cfg.llm, "idle_unload_minutes", 0) or 0)
        if mins > 0 and self.llm.owns_server and self.llm.idle_seconds() > mins * 60:
            return await self.release_model(f"tidak dipakai {mins:g} menit")
        return False

    # ---- input ---------------------------------------------------------------------
    async def submit(self, text: str, source: str = "text"):
        text = (text or "").strip()
        if text:
            await self.queue.put((text, source))

    # ---- voice on/off ----------------------------------------------------------------
    async def enable_voice(self):
        loop = asyncio.get_running_loop()
        self.loop = self.loop or loop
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
                    on_utterance=lambda a: loop.call_soon_threadsafe(
                        self._spawn, self.on_utterance(a, time.monotonic())),
                    on_error=lambda r: loop.call_soon_threadsafe(self._spawn, self.fallback_to_text(r)),
                    on_speech_start=lambda: loop.call_soon_threadsafe(self.agent.touch))
                self.mic.on_level = self._on_level
            if not self.muted and not self.mic.is_open:
                self.mic.start()
        except MicUnavailable as e:
            return await self.fallback_to_text(str(e))
        except Exception as e:
            return await self.fallback_to_text(f"mikrofon gagal disiapkan ({type(e).__name__}: {e})")
        self.input_mode, self.mic_fail_reason, self._mic_offer_done = "voice", None, False
        self.info("Mode suara aktif" + (" (mic di-mute)" if self.muted else ". Mengetik tetap bisa kapan saja."))
        self.push_state()

    async def fallback_to_text(self, reason: str):
        if self.mic:
            self.mic.stop()
        if self.input_mode == "text" and self.mic_fail_reason == reason:
            return
        self.input_mode, self.mic_fail_reason, self._mic_offer_done = "text", reason, False
        self.push_state()
        await self.show_and_speak(Reply(f"Master, Inem pindah ke mode ketik karena {reason}.", "chat"),
                                  spoken=f"Master, Inem pindah ke mode ketik karena {reason.split('(')[0]}.")
        self.info("Pilih mode suara lagi (/voice) kalau mikrofon sudah siap.")

    async def set_input_mode(self, mode: str):
        self.want_mode = mode
        if mode == "voice":
            self.muted = False
            await self.enable_voice()
        else:
            if self.mic:
                self.mic.stop()
            self.input_mode, self.mic_fail_reason = "text", None
            self.info("Mode ketik. Mic mati.")
        self.push_state()

    async def set_mute(self, muted: bool):
        self.muted = muted
        if muted:
            if self.mic:
                self.mic.stop()
            self.stop_speaking()
            self.info("Mic di-mute (indikator mic macOS mati).")
        elif self.input_mode == "voice" or self.want_mode == "voice":
            await self.enable_voice()
        self.push_state()

    def stop_speaking(self):
        self._hush = True
        self.tts.stop()

    def set_tts(self, on: bool):
        self.tts.enabled = on
        if not on:
            self.tts.stop()
        self.info(f"Suara Inem {'on' if on else 'off'}.")
        self.push_state()

    def go_standby(self):
        self.agent.go_standby()
        self.info("Inem STANDBY.")
        self.push_state()

    def cancel_pending(self):
        if self.agent.pending:
            self.agent.pending = None
            self.info("Dibatalkan.")
            self.push_state()

    # ---- memory (view / delete with confirmation) ------------------------------------------
    def memories(self, q: str = "") -> list:
        if not self.memory:
            return []
        st = self.memory.store
        return st.search(q, 50) if q else st.all()

    async def forget(self, ids: list[int] | str):
        if not self.memory:
            return self.info("Fitur ingatan dimatikan (memory.enabled di config.yaml).")
        if ids == "all":
            replies = await self.loop.run_in_executor(
                self.work_exec, lambda: [r for r in self.agent._cmd_forget("/forget all", "semua") if r.kind != "ack"])
        else:
            found = [i for i in ids if self.memory.store.get(i)]
            if not found:
                return self.info("Nomor ingatan tidak ditemukan.")
            replies = [await self.loop.run_in_executor(self.work_exec, self.agent.forget_confirmation, found)]
        self.push_state()
        for r in replies:
            await self.show_and_speak(r)

    # ---- pipeline --------------------------------------------------------------------------
    def _spawn(self, coro):
        asyncio.ensure_future(coro)

    def _echo_for(self, t_start: float, t_end: float) -> str | None:
        """Inem's wake reply text if this utterance overlaps the time she was saying it."""
        e = self._echo
        if not e:
            return None
        end = (e[2] if e[2] is not None else float("inf")) + 0.8  # room reverb + VAD end padding
        return e[0] if t_start < end and t_end > e[1] else None

    async def on_utterance(self, audio, t_end: float | None = None):
        if self.muted or self.input_mode != "voice":
            return
        t_end = t_end or time.monotonic()
        t_start = t_end - len(audio) / 16000
        echo = self._echo_for(t_start, t_end)
        prompt = None
        if echo:
            bt = self._barge_t
            if bt is not None and t_start < bt < t_end:
                # Master talked over her: she stopped at bt, so keep only from just before Master began
                audio = audio[max(0, int((bt - 0.6 - t_start) * 16000)):]
            else:
                prompt = echo  # helps Whisper write her part exactly, so it can be removed
        try:
            tr = await self.loop.run_in_executor(self.stt_exec, self.stt.transcribe, audio, prompt)
        except Exception as e:
            return await self.fallback_to_text(f"pengenalan suara gagal ({type(e).__name__})")
        finally:
            del audio  # standby audio is never kept
        if echo:  # heard while she said the wake reply: keep only Master's words
            tr.text = strip_echo(tr.text, echo)
            if not tr.text:
                return
        elif is_garbage(tr):
            return
        if self._is_echo(tr.text):
            return
        await self.queue.put((tr.text, "voice"))

    def _on_level(self, rms: float, prob: float, t: float):  # mic thread, only while listening through her reply
        b = self._barge
        if b is not None and b.feed(rms, prob, t):
            self.barged += 1
            self._barge_t = t
            self.tts.stop()  # Master is talking over her: stop and listen

    async def _next_input(self):
        return self._carry.pop(0) if self._carry else await self.queue.get()

    async def _join_command(self, text: str) -> str:
        """'Mbak Inem' … (pause) … 'buka Safari': if Master is already saying more, treat it as one request."""
        t0 = time.monotonic()  # short grace: is Master already saying more?
        while (self.queue.empty() and self.mic and self.mic.is_open and not self.mic.in_speech
               and time.monotonic() - t0 < self.join_grace_s):
            await asyncio.sleep(0.03)
        if not self.queue.empty():
            nxt = self.queue.get_nowait()
        elif self.mic and self.mic.is_open and self.mic.in_speech:
            try:
                nxt = await asyncio.wait_for(self.queue.get(), self.join_s)
            except asyncio.TimeoutError:
                return text
        else:
            return text
        if nxt[1] != "voice" or detect_wake(nxt[0]).found:
            self._carry.append(nxt)
            return text
        return f"{text.rstrip(' .!?,')}, {nxt[0]}"

    async def _wait_user_done(self):
        """Don't start talking while Master is still speaking (briefly; the mic hands over what it has anyway)."""
        t0 = time.monotonic()
        while self.mic and self.mic.is_open and self.mic.in_speech and time.monotonic() - t0 < self.wait_user_s:
            await asyncio.sleep(0.05)

    def _is_echo(self, text: str) -> bool:
        norm = lambda s: re.sub(r"\W+", " ", s.lower()).strip()
        t = norm(text)
        return any(difflib.SequenceMatcher(None, t, norm(s)).ratio() > 0.75 for s in self._recent_spoken)

    async def worker(self):
        while True:
            text, src = await self._next_input()
            try:
                wake = detect_wake(text)
                if self.agent.mode == STANDBY and not self.agent.pending and not wake.found:
                    if src != "voice":
                        self.emit("hint", text="Inem sedang standby. Panggil dulu: 'Mbak Inem'")
                    continue  # voice in standby: dropped silently, never shown or stored
                if src == "voice" and wake.found and not wake.remainder and not self.agent.pending:
                    text = await self._join_command(text)
                if self.model_state in ("sleeping", "down"):
                    asyncio.ensure_future(self.wake_model())  # load while she answers the call
                self.emit("user", text=text, source=src)
                await self.process(text, src)
                await self.after_turn()
            except Exception as e:  # keep the loop alive no matter what
                self.emit("warn", text=f"Ada error: {type(e).__name__}: {e}")
                self.agent.set_busy(False)
            finally:
                self.push_state()

    async def after_turn(self):
        new = await self.loop.run_in_executor(self.work_exec, self.agent.post_turn)
        for m in new:
            self.emit("memory", id=m.id, content=m.content)
        if self.agent.correction:
            text, self.agent.correction = self.agent.correction, None
            await self.show_and_speak(Reply(text, "chat"))

    async def show_and_speak(self, reply: Reply, spoken: str | None = None):
        self.emit("reply", kind=reply.kind, text=reply.text, wave=reply.wave)
        await self.speak(spoken or reply.text)

    async def process(self, text: str, source: str = "text"):
        self._hush = False
        self.agent.set_busy(True)
        self.activity = "thinking"
        self.push_state()
        gen = self.agent.handle(text, source)
        pending = None
        try:
            while True:
                reply = await self.loop.run_in_executor(self.work_exec, next, gen, None)
                if reply is None:
                    break
                if pending:
                    await pending
                self.emit("reply", kind=reply.kind, text=reply.text, wave=reply.wave)
                if reply.kind == "ack":
                    pending = asyncio.create_task(self.speak(reply.text))  # say it while the task runs
                    self.activity = "working"
                else:
                    pending = None
                    await self.speak(reply.text, listen=reply.kind == "wake" and source == "voice")
                self.push_state()
            if pending:
                await pending
        finally:
            self.activity = ""
            self.agent.set_busy(False)
            self.push_state()

    async def speak(self, text: str, listen: bool = False):
        """Say it. listen=True (wake reply) keeps the mic open so a command said right away isn't lost."""
        if not self.tts.enabled or self._hush:
            return
        await self._wait_user_done()
        self._recent_spoken = (self._recent_spoken + [speakable(text)])[-4:]
        prev = self.activity
        self.activity = "speaking"
        self.push_state()
        listen = listen and self.listen_during_wake and bool(self.mic and self.mic.is_open)
        echo = [speakable(text), time.monotonic(), None] if listen else None
        if echo:
            self._echo = echo
        if self.mic:
            self.mic.set_speaking(True, listen=listen)
        try:
            def on_audio(env, frame):  # tts thread, right before playback starts
                if echo and self.mic:
                    self._barge_t = None
                    self._barge = BargeIn(env, frame, time.monotonic(), noise=self.mic.noise_rms)
                self.emit_threadsafe("speak", envelope=env, frame=frame)
            done = await self.loop.run_in_executor(self.tts_exec, self.tts.speak, text, on_audio)
            if not done and self.tts.interrupted:
                self._hush = True
        finally:
            if self.mic:
                self.mic.set_speaking(False)
            if echo:
                echo[2] = time.monotonic()
                self._barge = None
            self.activity = prev if prev != "speaking" else ""
            self.emit("speak_end")
            self.push_state()

    async def ticker(self):
        while True:
            await asyncio.sleep(0.25)
            if self.typing or (self.mic and self.mic.is_open and self.mic.in_speech):
                self.agent.touch()
            if self.agent.check_timeout():
                self.emit("hint", text="Inem kembali STANDBY, panggil 'Mbak Inem' kalau perlu")
            self.push_state()

    async def mic_watcher(self):
        while True:
            await asyncio.sleep(5)
            if self.input_mode == "text" and self.mic_fail_reason and not self._mic_offer_done:
                devs = await self.loop.run_in_executor(None, _safe_devices)
                if devs and "tidak ada mikrofon" in self.mic_fail_reason:
                    self._mic_offer_done = True
                    self.emit("reply", kind="chat", wave=False,
                              text="Master, mikrofon sudah terdeteksi lagi. Pilih mode suara kalau mau kembali.")
            self.model_ok = await self.loop.run_in_executor(None, self.llm.health)
            if self.model_ok:
                self.model_state = "ready"
            elif self.model_state == "ready":
                self.model_state = "down"
            await self.check_idle_unload()


def _safe_devices():
    try:
        return input_devices()
    except Exception:
        return []
