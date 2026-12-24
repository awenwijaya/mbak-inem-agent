"""Mbak Inem's runtime, shared by every front-end (terminal, web, menu bar).

Owns the agent, mic/VAD/Whisper, TTS, the input queue and the standby timer, and publishes everything
that happens as events (plain dicts) to subscribers. Front-ends only render events and call methods.
"""
from __future__ import annotations

import asyncio
import collections
import contextlib
import datetime as dt
import difflib
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable

from .agent import responder as R
from .agent.core import ACTIVE, IGNORED, STANDBY, Agent, Pending, Reply
from .agent.wake import detect_wake
from .audio.devices import default_input
from .audio.mic import MicListener, MicUnavailable, input_devices
from .audio.stt import WhisperSTT, is_garbage
from .audio.echo import BargeIn, strip_echo
from .audio.speaker import Enrollment, SpeakerID, level_db
from .audio.tts import SayTTS, speakable
from .config import expand, load_persona
from .llm.openai_compat import make_backend
from .memory.manager import MemoryManager
from .tools import build_registry
from .tools.reminders import ReminderStore, reminder_message

LOGGED = {"reply", "user", "info", "warn", "tool", "memory", "hint"}  # kept for late subscribers (web reload)


class Engine:
    def __init__(self, cfg, mode: str | None = None, tts: bool | None = None, llm=None):
        self.cfg = cfg
        self.llm = llm or make_backend(cfg)
        hist = expand(cfg.history.dir) if getattr(cfg.history, "save", False) else None
        mem_cfg = getattr(cfg, "memory", None)
        self.memory = MemoryManager(cfg, self.llm) if mem_cfg and getattr(mem_cfg, "enabled", False) else None
        rcfg = getattr(cfg, "reminders", None)
        self.reminders = ReminderStore(expand(rcfg.db_path)) if rcfg and getattr(rcfg, "enabled", False) else None
        self.notify = bool(getattr(rcfg, "notify", True))
        self.missed_max_s = float(getattr(rcfg, "missed_max_hours", 12)) * 3600
        from .spotify import build_service
        self.spotify = build_service(cfg)  # None unless spotify.enabled
        self._duck_want = False
        self.music_follow_up_s = float(getattr(getattr(cfg, "spotify", None), "follow_up_s", 10) or 0)
        from .notion import build_notion
        self.notion_api, self.notion_tasks = build_notion(cfg)  # (None, None) unless notion.enabled
        self.notion_sync = None
        ncfg = getattr(cfg, "notion", None)
        if self.notion_tasks is not None and self.reminders is not None and getattr(ncfg, "voice_reminders", True):
            from .notion.reminders import NotionReminderSync
            self.notion_sync = NotionReminderSync(self.notion_tasks, self.reminders)
        self.notion_sync_s = float(getattr(ncfg, "reminder_sync_s", 60) or 60)
        self.tools = build_registry(cfg, reminders=self.reminders, spotify=self.spotify,
                                    notion=(self.notion_api, self.notion_tasks), llm=self.llm)
        self.selfupdate = getattr(self.tools, "selfupdate", None) if self.tools else None
        if self.tools is not None:  # "apa hubungan project A dengan B?": her map of what she can do and knows
            from .tools.graph import make_graph_tools
            self.tools.add(*make_graph_tools(self.knowledge_graph))
        self.agent = Agent(cfg, self.llm, load_persona(cfg), history_dir=hist, memory=self.memory, tools=self.tools)
        self.tts = SayTTS(cfg)
        if tts is not None:
            self.tts.enabled = tts and self.tts.enabled
        self.stt = WhisperSTT(cfg)
        self.stt_ready = False
        self.speaker = SpeakerID(cfg)  # only Master's voice counts (after enrollment)
        self.enrolling: Enrollment | None = None
        self.ignored = 0  # utterances ignored: other voices, too far away, noise
        self.want_mode = mode or cfg.input.default_mode
        self.input_mode = "text"
        self.muted = False
        self.activity = ""  # "" | thinking | working | speaking
        self.processing = False  # a request is being worked on and its answer hasn't come yet (loading indicator)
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
        ac = cfg.agent
        # "Permintaan Master sedang Inem proses, mohon tunggu sebentar.": once per request, when the work is still
        # going this long after she last spoke (instant answers stay instant). 0 = right away. Off: false.
        self.notice_on = bool(getattr(ac, "processing_notice", True))
        self.notice_s = float(getattr(ac, "processing_notice_after_s", 2.0))
        self._hush = False
        self._join_wait: asyncio.Event | None = None  # set when an utterance was dropped (no command coming)
        self._subs: list[Callable[[dict], None]] = []
        self.log: collections.deque = collections.deque(maxlen=300)
        self._last_state: dict | None = None
        self.stt_exec = ThreadPoolExecutor(1, thread_name_prefix="stt")
        self.work_exec = ThreadPoolExecutor(1, thread_name_prefix="agent")
        self.tts_exec = ThreadPoolExecutor(1, thread_name_prefix="tts")
        self.spk_exec = ThreadPoolExecutor(1, thread_name_prefix="speaker")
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
                "processing": bool(self.processing and self.agent.working),
                "muted": self.muted, "mic_open": bool(self.mic and self.mic.is_open), "tts": self.tts.enabled,
                "pending": bool(self.agent.pending), "model_ok": self.model_ok, "model_state": self.model_state,
                "mic_fail_reason": self.mic_fail_reason, "hearing": bool(self.mic and self.mic.is_open and self.mic.in_speech),
                "voice_id": self.voice_id, "ignored": self.ignored,
                "mic_name": getattr(self.mic, "device_name", "") if self.mic and self.mic.is_open else ""}

    @property
    def voice_id(self) -> str:
        if self.enrolling:
            return "enrolling"
        if not self.speaker.available:
            return "off"
        return "on" if self.speaker.ready else "not_enrolled"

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
        self.agent.model_ready = lambda: self.model_state == "ready"
        self.push_state(force=True)
        # The model (5-30 s) loads while the mic and Whisper get ready: Master can talk as soon as the app is open.
        # Music / app commands work at once; anything that needs the model waits for it ("sebentar ya, Master").
        model = asyncio.ensure_future(self.wake_model(initial=True))
        if self.want_mode == "voice":
            await self.enable_voice()
        else:
            self.info("Mode ketik.")
        self.info("Inem STANDBY. Panggil 'Mbak Inem' atau 'Inem' (suara atau ketik) untuk membangunkan.")
        if self.voice_id == "not_enrolled":
            self.info("Tips: pakai 'Kenali suara Master' (/enroll) supaya Inem mengabaikan suara orang lain dan TV.")
        self.code = getattr(self.tools, "code", None) if self.tools else None
        self.selfupdate = getattr(self.tools, "selfupdate", None) if self.tools else None
        loops = [self.worker(), self.ticker(), self.mic_watcher()] + \
            ([self.background_loop()] if self.reminders or self.code else [])
        kb = getattr(self.tools, "knowledge", None) if self.tools else None
        if kb is not None:
            kb.start()  # keeps the local index of Notion + projects fresh, in its own thread
        if self.notion_api is not None and not self.notion_api.connected:
            self.info("Notion belum dihubungkan: jalankan .venv/bin/python -m inem.notion login")
        loops.append(self.device_watcher())
        self._tasks = [asyncio.create_task(c) for c in loops] + [model]
        if self.reminders and self.reminders.pending():
            n = len(self.reminders.pending())
            self.info(f"{n} pengingat menunggu. Inem akan mengingatkan Master saat waktunya tiba.")
        from .selfupdate import SelfUpdater
        SelfUpdater.mark_healthy()  # after a self-update restart: tells the guard this version came up fine
        res = self.selfupdate.pop_result() if self.selfupdate else None
        if res:
            self._tasks.append(asyncio.create_task(self._announce_update(res)))

    def shutdown(self):
        if getattr(self, "_shut", False):
            return
        self._shut = True
        for t in self._tasks:
            t.cancel()
        kb = getattr(self.tools, "knowledge", None) if self.tools else None
        if kb is not None:
            kb.stop()
        if self.mic:
            self.mic.stop()
        self.tts.stop()
        if self.spotify:
            try:
                self.spotify.ducker.restore()  # never leave Master's music turned down
            except Exception:
                pass
        self.llm.shutdown()
        for ex in (self.stt_exec, self.work_exec, self.tts_exec, self.spk_exec):
            ex.shutdown(wait=False, cancel_futures=True)

    # ---- model server: unload when idle, wake on demand -----------------------------------
    def _model_starting(self, text: str):  # called from worker threads
        self.model_state = "starting"
        self.emit_threadsafe("info", text=text)

    async def wake_model(self, initial: bool = False):
        if (self.model_state == "ready" and not initial) or getattr(self, "_waking", False):
            return
        self._waking = True
        self.model_state = "starting"
        self.push_state()
        try:
            self.model_ok = await self.loop.run_in_executor(None, self.llm.ensure_ready, self._model_starting)
            self.model_state = "ready" if self.model_ok else "down"
            if self.model_ok:
                self.info("Otak Inem (model) siap.")
                self._spawn(self.warm_model())
            elif initial:
                self.emit("warn", text="Server model tidak bisa dinyalakan. Inem tetap jalan, tapi akan minta maaf "
                                       "sampai server hidup.")
        finally:
            self._waking = False
            self.push_state()

    async def warm_model(self):
        """Read Inem's long fixed prompt (persona + tools, ~6000 tokens) once in advance, so the first request
        after a (re)start doesn't wait ~12 s for it: llama-server keeps it in its prompt cache."""
        try:
            msgs = await self.loop.run_in_executor(self.work_exec, self.agent.warmup_messages)
            if msgs and not self.agent.busy:
                schemas = self.tools.schemas if self.tools else None
                await self.loop.run_in_executor(None, lambda: self.llm.chat(msgs, tools=schemas, max_tokens=1,
                                                                            temperature=0))
        except Exception:
            pass  # only an optimisation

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
                self.speaker.device = self.mic.device_name
        except MicUnavailable as e:
            return await self.fallback_to_text(str(e))
        except Exception as e:
            return await self.fallback_to_text(f"mikrofon gagal disiapkan ({type(e).__name__}: {e})")
        self.input_mode, self.mic_fail_reason, self._mic_offer_done = "voice", None, False
        name = f" lewat {self.mic.device_name}" if self.mic.is_open and self.mic.device_name else ""
        self.info("Mode suara aktif" + (" (mic di-mute)" if self.muted else f"{name}. Mengetik tetap bisa kapan saja."))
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

    def _knowledge_status(self) -> str | None:
        kb = getattr(self.tools, "knowledge", None) if self.tools else None
        if kb is None:
            return None
        n_notion, n_proj = kb.index.count("notion"), kb.index.count("project")
        return (f"{n_notion} halaman Notion, {n_proj} file project (Notion dibaca {kb.synced('notion') or 'belum'}, "
                f"project dibaca {kb.synced('projects') or 'belum'})")

    def knowledge(self) -> dict:
        """Everything Inem knows, for the "Yang Inem tahu" view (read-only; runs in a worker thread)."""
        from .tools.reminders import describe_when
        now = dt.datetime.now()
        out: dict = {"memories": [m.__dict__ for m in self.memories()] if self.memory else None,
                     "reminders": None, "tasks": None, "tools": [], "status": {}, "persona": ""}
        if self.reminders is not None:
            out["reminders"] = [{"id": r.id, "text": r.text, "due": r.due.isoformat(timespec="minutes"),
                                 "when": describe_when(r.due, now), "repeat": r.repeat, "late": r.due < now}
                                for r in self.reminders.pending()]
        vault = getattr(self.tools, "vault", None) if self.tools else None
        if vault is not None:
            from .tools.obsidian import _day
            try:
                today = vault.today()
                out["tasks"] = {"vault": vault.root.name, "items": [
                    {"text": t.text, "due": t.due.isoformat() if t.due else None, "time": t.time,
                     "when": _day(t.due, today) if t.due else "", "late": bool(t.due and t.due < today),
                     "where": str(t.file.relative_to(vault.root).with_suffix(""))} for t in vault.open_tasks()]}
            except Exception as e:  # a broken vault must not break the whole view
                out["tasks"] = {"vault": vault.root.name, "items": [], "error": str(e)}
        nt = self.notion_tasks
        if nt is not None:
            from .notion.tasks import day_word
            try:
                today = nt.today()
                out["tasks"] = {"vault": f"Notion, database {nt.schema().name}", "items": [
                    {"text": t.title, "due": t.due.isoformat() if t.due else None, "time": t.time,
                     "when": day_word(t.due, today) if t.due else "", "late": bool(t.due and t.due < today),
                     "where": t.status} for t in nt.open_tasks(cache_s=30)]}
            except Exception as e:  # Notion not connected / unreachable: say so in the view
                msg = e.human() if hasattr(e, "human") else str(e)
                out["tasks"] = {"vault": "Notion", "items": [], "error": msg}
        if self.tools:
            out["tools"] = [{"name": t.name, "description": t.description, "action": t.action}
                            for t in self.tools.tools.values()]
        ledger = getattr(self.tools, "ledger", None) if self.tools else None
        out["ledger"] = None
        if ledger is not None:
            from .tools.ledger import ledger_view
            out["ledger"] = ledger_view(ledger)
        sp = self.spotify
        api = getattr(sp, "api", None)
        out["status"] = {
            "memory": self.memory is not None, "memory_auto": bool(getattr(self.memory, "auto", False)),
            "voice_id": self.voice_id, "reminders": self.reminders is not None,
            "obsidian": vault.root.name if vault is not None else None,
            "notion": None if self.notion_api is None else (
                "tersambung" + (f", database tugas {self.notion_tasks._schema[1].name}" if self.notion_tasks._schema else "")
                if self.notion_api.connected else "belum dihubungkan (python -m inem.notion login)"),
            "knowledge": self._knowledge_status(),
            "spotify": None if sp is None else ("web" if api and api.client_id and api.logged_in else "app"),
            "web_search": bool(getattr(self.tools, "web", None)) if self.tools else False,
            "code": bool(getattr(self.tools, "code", None)) if self.tools else False,
            "self_update": bool(self.selfupdate), "model": self.model_state}
        with contextlib.suppress(OSError):
            out["persona"] = load_persona(self.cfg)
        return out

    def knowledge_graph(self, k: dict | None = None):
        """Inem's knowledge graph (inem/knowledge/graph.py), built fresh from what she has now (worker thread)."""
        from .knowledge.graph import build_graph
        k = k if k is not None else self.knowledge()
        kb = getattr(self.tools, "knowledge", None) if self.tools else None
        features = {"memory": self.memory is not None, "voice_id": self.voice_id,
                    "briefing": bool(getattr(self.tools, "briefing", None)) if self.tools else False,
                    "lyrics": bool(getattr(self.tools, "lyrics", None)) if self.tools else False}
        return build_graph(k, kb=kb, ledger=k.get("ledger"), features=features,
                           self_project=Path(__file__).resolve().parents[1].name)

    def graph_json(self) -> dict:
        return self.knowledge_graph().to_json()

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
        queued = False
        try:
            queued = await self._hear(audio, t_end)
        finally:
            if not queued and self._join_wait is not None:
                self._join_wait.set()  # "Mbak Inem" + (noise that was dropped): don't keep waiting for a command

    async def _hear(self, audio, t_end: float | None = None) -> bool:
        """Check + transcribe one utterance; True if it was put in the queue."""
        if self.muted or self.input_mode != "voice":
            return False
        t_end = t_end or time.monotonic()
        t_start = t_end - len(audio) / 16000
        echo = self._echo_for(t_start, t_end)
        prompt = None
        barged = False
        if echo:
            bt = self._barge_t
            if bt is not None and t_start < bt < t_end:
                barged = True
                # Master talked over her: she stopped at bt, so keep only from just before Master began
                audio = audio[max(0, int((bt - 0.6 - t_start) * 16000)):]
            else:
                prompt = echo  # helps Whisper write her part exactly, so it can be removed
        if self.enrolling:
            await self._enroll_step(audio)
            return False
        # Only Master, close to the Mac: other people, the TV, far-away voices and her own echo are ignored
        chk = await self.loop.run_in_executor(self.spk_exec, self._check_speaker, audio, t_start, bool(echo))
        if not chk.accepted:
            self.ignored += 1
            self.emit("ignored", reason=chk.reason, score=chk.score)
            self.push_state()
            return False
        try:
            tr = await self.loop.run_in_executor(self.stt_exec, self.stt.transcribe, audio, prompt)
            if echo:  # heard while she said the wake reply: keep only Master's words
                raw = tr.text
                tr.text = strip_echo(tr.text, echo)
                if not tr.text and barged and echo == speakable(R.WAKE_ACK) and detect_wake(raw).found:
                    # Master called her again over her reply (she stopped for it): that call is Master's, even
                    # though "Inem" is also one of her own words. Answer it instead of going quiet.
                    tr.text = "Inem"
                if not tr.text and prompt and len(audio) / 16000 > 1.5:
                    # With her sentence as the hint Whisper can write only her part and drop Master's words
                    # spoken under it; listen once more without the hint.
                    tr = await self.loop.run_in_executor(self.stt_exec, self.stt.transcribe, audio, None)
                    tr.text = strip_echo(tr.text, echo) if not is_garbage(tr) else ""
                    if len(tr.text.split()) < 2:  # a lone leftover is usually her own word misheard
                        tr.text = ""
                if not tr.text:
                    return False
        except Exception as e:
            await self.fallback_to_text(f"pengenalan suara gagal ({type(e).__name__})")
            return False
        finally:
            del audio  # standby audio is never kept
        if not echo and is_garbage(tr):
            return False
        if self._is_echo(tr.text):
            return False
        await self.queue.put((tr.text, "voice"))
        return True

    def _check_speaker(self, audio, t_start: float, echo: bool):
        if not echo:
            return self.speaker.check(audio)
        # Heard while she said the wake reply, which only follows a call that already passed this check. Her
        # voice is mixed into the clip, so judge the voice on what came after she stopped, if there is enough;
        # otherwise only loudness (Master answering her right away is trusted; Whisper removes her words).
        e = self._echo
        end = e[2] if e and e[2] is not None else None
        if self._barge_t is None:
            if end is not None:
                tail = audio[max(0, int((end + 0.3 - t_start) * 16000)):]
                if len(tail) / 16000 >= self.speaker.short_s + 0.7:  # + VAD's trailing silence
                    return self.speaker.check(tail, lenient=True)
            return self.speaker.check(audio, voice=False)
        return self.speaker.check(audio, lenient=True)  # she was cut off: the clip is (mostly) Master

    # ---- learning Master's voice ---------------------------------------------------------
    async def start_enrollment(self):
        if not self.speaker.available:
            return self.info("Model pengenal suara belum ada (speaker.model_path di config.yaml).")
        if self.input_mode != "voice" or not (self.mic and self.mic.is_open):
            return await self.show_and_speak(Reply(
                "Master, nyalakan mode suara dan buka mic dulu, nggih. Inem perlu mendengar suara Master.", "chat"))
        self.enrolling = Enrollment()
        self.push_state()
        n = len(self.enrolling.phrases)
        await self.show_and_speak(Reply(
            f"Nggih, Master. Supaya Inem hanya menuruti suara Master, ucapkan {n} kalimat berikut satu per satu, "
            f"dengan suara biasa dari tempat Master biasa duduk. Kalimat 1: {self.enrolling.phrase}", "chat"))

    async def cancel_enrollment(self):
        if self.enrolling:
            self.enrolling = None
            self.push_state()
            await self.show_and_speak(Reply("Nggih, Master. Pengenalan suara dibatalkan, tidak ada yang disimpan.", "chat"))

    async def forget_voice(self):
        self.speaker.forget()
        self.push_state()
        await self.show_and_speak(Reply("Nggih, Master. Suara Master sudah Inem lupakan; sekarang Inem mendengar "
                                        "semua suara lagi.", "chat"))

    async def _enroll_step(self, audio):
        en = self.enrolling
        if len(audio) / 16000 < 1.0:
            return await self.show_and_speak(Reply(f"Terlalu pendek, Master. Ulangi: {en.phrase}", "chat"))
        lvl = level_db(audio)
        if lvl < self.speaker.min_level_db:
            return await self.show_and_speak(Reply(f"Suaranya terlalu pelan, Master. Ulangi sedikit lebih keras: "
                                                   f"{en.phrase}", "chat"))
        emb = await self.loop.run_in_executor(self.spk_exec, self.speaker.embed, audio)
        del audio  # the recording itself is never kept, only the voiceprint numbers
        en.embeddings.append(emb)
        en.levels.append(lvl)
        if not en.done:
            return await self.show_and_speak(Reply(f"Bagus. Kalimat {en.index + 1}: {en.phrase}", "chat"))
        ok, consistency = await self.loop.run_in_executor(self.spk_exec, self.speaker.finish, en)
        self.enrolling = None
        self.push_state()
        if ok:
            via = f" lewat {self.speaker.device}" if len(self.speaker.prints) > 1 and self.speaker.device else ""
            await self.show_and_speak(Reply(f"Sudah, Master. Suara Master{via} sudah Inem kenali; mulai sekarang suara "
                                            "orang lain dan suara latar Inem abaikan.", "chat"))
        else:
            await self.show_and_speak(Reply("Maaf, Master, rekamannya kurang konsisten, mungkin ada suara lain atau "
                                            "ramai. Belum Inem simpan; coba lagi di tempat yang lebih tenang.", "chat"))

    # ---- follow the mic Master picked in macOS (AirPods on -> AirPods, off -> MacBook mic) --------------
    async def device_watcher(self, poll_s: float = 1.0):
        seen, count = None, 0
        while True:
            await asyncio.sleep(poll_s)
            m = self.mic
            if not (m and m.is_open and getattr(m, "follow_system", False)):
                seen, count = None, 0
                continue
            cur = default_input()
            name = cur[1] if cur else ""
            if not name or name == m.device_name:
                seen, count = None, 0
                continue
            count = count + 1 if name == seen else 1  # Bluetooth flaps while connecting: must stay for 2 polls
            seen = name
            if count >= 2:
                seen, count = None, 0
                await self.switch_mic(name)

    async def switch_mic(self, name: str):
        for _ in range(40):  # a quiet moment: Master not talking, Inem not talking (max ~20 s)
            if not (self.mic.in_speech or self.activity == "speaking"):
                break
            await asyncio.sleep(0.5)
        if self.muted or not self.mic.is_open or self.input_mode != "voice":
            return  # Master muted / switched to typing while we waited: leave the mic off
        if self.enrolling:
            self.enrolling = None
            self.emit("hint", text="Mic berganti, jadi pengenalan suara dibatalkan. Ulangi 'Kenali suara Master'.")
        old = self.mic.device_name

        def reopen():
            self.mic.stop(wait=True)
            self.mic.start(grace=8.0)  # Bluetooth mics can send silence for a few seconds while connecting
        try:
            await self.loop.run_in_executor(None, reopen)
        except MicUnavailable as e:
            return await self.fallback_to_text(str(e))
        self.speaker.device = self.mic.device_name
        self.info(f"🎤 Mic pindah: {old or '?'} → {self.mic.device_name or name}")
        if self.speaker.ready and not self.speaker.enrolled_here:
            self.emit("hint", text=f"Suara Master belum pernah dikenali lewat {self.mic.device_name}. Kalau Inem tidak "
                                   "merespons, bilang 'Kenali suara Master' sambil memakai mic ini.")
        self.push_state()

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
            nxt = await self._next_heard(self.join_s)
            if nxt is None:  # nothing usable came (noise, another voice, timeout): answer the call now
                return text
        else:
            return text
        if nxt[1] != "voice":
            self._carry.append(nxt)
            return text
        w = detect_wake(nxt[0])
        if w.found:  # called twice ("Inem … Inem!"): one answer; "Inem … Inem, buka Chrome": that request
            return nxt[0] if w.remainder else text
        return f"{text.rstrip(' .!?,')}, {nxt[0]}"

    async def _next_heard(self, timeout: float):
        """The next queued input, or None if nothing usable comes: the utterance being heard was dropped (noise,
        another voice, a Whisper guess) and Master isn't talking any more, or the time ran out."""
        deadline = time.monotonic() + timeout
        get = asyncio.ensure_future(self.queue.get())
        try:
            while True:
                self._join_wait = asyncio.Event()
                dropped = asyncio.ensure_future(self._join_wait.wait())
                done, _ = await asyncio.wait({get, dropped}, timeout=max(0.0, deadline - time.monotonic()),
                                             return_when=asyncio.FIRST_COMPLETED)
                dropped.cancel()
                if get in done:
                    return get.result()
                if dropped not in done:
                    return None  # time is up
                await asyncio.sleep(0.05)
                if get.done():
                    return get.result()
                if not (self.mic and self.mic.is_open and self.mic.in_speech):
                    return None  # that was all, and it was not Master's command
                # dropped, but someone is talking again right now: give that utterance its chance too
        finally:
            self._join_wait = None
            if not get.done():
                get.cancel()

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
                if self.enrolling and src != "voice":
                    if text.strip().lower() in ("batal", "cancel", "stop"):
                        await self.cancel_enrollment()
                    else:
                        self.emit("hint", text="Inem sedang mengenali suara Master: ucapkan kalimatnya, atau ketik 'batal'")
                    continue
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
                if self.spotify:
                    await self._after_music(self.agent.mode == ACTIVE)
                await self.after_turn()
                if self.selfupdate and self.selfupdate.requested:
                    await self.restart_self()
            except Exception as e:  # keep the loop alive no matter what
                self.emit("warn", text=f"Ada error: {type(e).__name__}: {e}")
                self.agent.set_busy(False)
            finally:
                self.push_state()

    async def _after_music(self, active: bool):
        """A music command ran: keep the song turned down while Inem listens a few seconds for the next command
        ("lagu berikutnya", "kecilkan volume", "buka Chrome" ...), then STANDBY gives Master's volume back."""
        ran = await self.loop.run_in_executor(None, self.spotify.ducker.after_reply, active)
        if ran and active and self.music_follow_up_s > 0:
            self.agent.follow_up(self.music_follow_up_s)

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
        self.processing = True
        self.push_state()
        gen = self.agent.handle(text, source)
        pending = None
        turn = {"last": time.monotonic(), "notice": None, "said": False}
        try:
            while True:
                reply = await self._next_reply(gen, turn, lambda: pending)
                if turn["notice"] is not None:
                    await turn["notice"]  # "mohon tunggu sebentar" is said to the end before the answer
                    turn["notice"] = None
                if reply is None:
                    break
                if reply.text == R.MODEL_WAIT or (reply.kind == "ack" and "sebentar" in reply.text.lower()):
                    turn["said"] = True  # she already said she is getting ready: one "please wait" is enough
                elif reply.kind == "ack" and reply.text == R.YES and turn["said"]:
                    continue  # "mohon tunggu sebentar" was the acknowledgement already
                if reply.kind not in ("ack", "wait"):
                    self.processing = False  # the answer (or a question back) is here: loading indicator off
                if reply.kind == IGNORED:  # heard while ACTIVE but not meant for Inem: no answer
                    self.ignored += 1
                    self.emit("hint", text=f"Diabaikan ({reply.text}). Panggil 'Mbak Inem' kalau itu untuk Inem")
                    continue
                if pending:
                    await pending
                self.emit("reply", kind=reply.kind, text=reply.text, wave=reply.wave)
                if reply.kind == "wake" and self.spotify and self.spotify.ducker.enabled:
                    self.loop.run_in_executor(None, self.spotify.ducker.duck)  # hear Master's command over the music
                if reply.kind == "ack":
                    pending = asyncio.create_task(self.speak(reply.text))  # say it while the task runs
                    self.activity = "working"
                elif reply.kind == "song":
                    pending = None
                    await self.speak(reply.text, audio=reply.audio)  # sung, the lyrics are only shown
                else:
                    pending = None
                    await self.speak(reply.text, listen=reply.kind == "wake" and source == "voice")
                turn["last"] = time.monotonic()
                self.push_state()
            if pending:
                await pending
        finally:
            self.activity = ""
            self.processing = False
            self.agent.set_busy(False)
            self.push_state()

    async def _next_reply(self, gen, turn: dict, ack):
        """The agent's next reply. While it works on a request (not on talk that wasn't for her) and nothing was said
        for notice_s, she says once: "Permintaan Master sedang Inem proses, mohon tunggu sebentar." """
        fut = self.loop.run_in_executor(self.work_exec, next, gen, None)
        while True:
            done, _ = await asyncio.wait({fut}, timeout=0.1)
            if done:
                return fut.result()
            self.push_state()  # the loading indicator comes on as soon as the input is taken as a request
            if not self.notice_on or turn["said"] or not self.agent.working or self.agent.pending:
                continue
            a = ack()
            if a is not None and not a.done():
                turn["last"] = time.monotonic()  # still saying "Yes, Master."
                continue
            if time.monotonic() - turn["last"] >= self.notice_s:
                turn["said"] = True
                self.emit("reply", kind="wait", text=R.PROCESSING, wave=False)
                turn["notice"] = asyncio.ensure_future(self.speak(R.PROCESSING))

    async def speak(self, text: str, listen: bool = False, audio: str | None = None):
        """Say it (audio: play that .wav instead, a song). listen=True (wake reply) keeps the mic open so a command
        said right away isn't lost."""
        if not self.tts.enabled or self._hush:
            return
        await self._wait_user_done()
        if audio:
            listen = False  # her own singing must not be heard as Master talking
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
            if audio:
                done = await self.loop.run_in_executor(self.tts_exec, self.tts.play, audio, on_audio)
            else:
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
            if self.typing:
                self.agent.touch()
            elif self.mic and self.mic.is_open and self.mic.in_speech:
                self.agent.keep_alive()
            if self.agent.check_timeout():
                self.emit("hint", text="Inem kembali STANDBY, panggil 'Mbak Inem' kalau perlu")
            self._update_duck()
            self.push_state()

    def _update_duck(self):
        """Spotify quieter while Inem is ACTIVE or speaking, Master's volume again in STANDBY."""
        if not self.spotify or not self.spotify.ducker.enabled:
            return
        want = self.agent.mode == ACTIVE or self.activity == "speaking"
        if want != self._duck_want:
            self._duck_want = want
            self.loop.run_in_executor(None, self.spotify.ducker.update, want)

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


    # ---- reminders ("Inem, ingatkan aku jam 12 untuk makan siang") ------------------------
    async def background_loop(self):
        """Things Inem says on her own: due reminders and finished Claude Code jobs."""
        last_notion = -1e9
        while True:
            await asyncio.sleep(1)
            if self.notion_sync is not None and self.notion_api.connected and \
                    time.monotonic() - last_notion >= self.notion_sync_s:
                last_notion = time.monotonic()  # timed tasks in Notion become spoken reminders
                await self.loop.run_in_executor(None, self.notion_sync.safe_sync)
            try:
                due = self.reminders.due() if self.reminders else []
                jobs = self.code.finished() if self.code else []
            except Exception as e:
                self.emit("warn", text=f"Pengingat error: {e}")
                await asyncio.sleep(30)
                continue
            for r in due:
                await self.deliver_reminder(r)
            for j in jobs:
                await self.deliver_job(j)

    async def _wait_quiet(self):
        for _ in range(60):  # don't talk over Master or over her own answer (max ~30 s)
            busy = self.activity or self.agent.busy or (self.mic and self.mic.is_open and self.mic.in_speech)
            if not busy:
                return
            await asyncio.sleep(0.5)

    async def restart_self(self):
        """Master approved a restart (new code after a self-update): clean shutdown, then the guard takes over."""
        self.emit("info", text="Inem restart untuk memakai kode terbaru...")
        await asyncio.sleep(0.3)  # let the front-ends show it
        self.shutdown()
        from . import instance
        instance.release()  # the new Inem takes the lock
        self.selfupdate.exec_restart()

    async def _announce_update(self, res: dict):
        text = self.selfupdate.result_message(res)
        await self._wait_quiet()
        self.agent.reminded(text, "[Catatan sistem: Inem baru saja restart setelah pembaruan diri]")
        if res.get("status") != "ok" and self.notify:
            self.loop.run_in_executor(None, _notify, "Mbak Inem", text)
        self.emit("reply", kind="code", text=text, wave=False)
        self.push_state()
        await self.speak(text)

    async def deliver_job(self, j):
        said, details = self.code.announcement(j)
        await self._wait_quiet()
        if self.notify:
            self.loop.run_in_executor(None, _notify, "Mbak Inem", said)
        self.agent.reminded(said, "[Catatan sistem: tugas Claude Code yang Master minta sudah selesai]")
        if self.selfupdate and j.self_update and j.check_ok and not self.agent.pending:
            su = self.selfupdate

            def go():  # "ya, lanjut" right after the announcement: restart into the new version
                if su.running_job():
                    return "Maaf, Master, Claude Code masih bekerja, jadi Inem belum restart."
                su.request_restart(j.task[:80])
                return "Yes, Master. Inem restart sekarang, kira-kira setengah menit."
            self.agent.pending = Pending(said, go)
        self.emit("tool", text=details)
        self.emit("reply", kind="code", text=said, wave=False)
        self.push_state()
        self._hush = False
        await self.speak(said)

    async def deliver_reminder(self, r):
        now = self.reminders.now()
        late_s = (now - r.due).total_seconds()
        if late_s > self.missed_max_s:  # Inem was off for too long: don't announce it out of the blue
            self.reminders.mark_missed(r, now)
            self.info(f"Pengingat terlewat (Inem tidak menyala jam {r.due:%d-%m %H.%M}): {r.text}")
            return
        self.reminders.mark_delivered(r, now)  # first, so it is never said twice
        if self.notion_sync is not None and r.notion_id and r.repeat == "daily":
            self.loop.run_in_executor(None, self.notion_sync.delivered, r)  # its Notion row shows the next time
        text = reminder_message(r, now, late=late_s > 120)
        await self._wait_quiet()
        if self.notify:
            self.loop.run_in_executor(None, _notify, "Mbak Inem", text)
        self.agent.reminded(text)  # becomes ACTIVE so Master can answer without the wake word
        self.emit("reply", kind="reminder", text=text, wave=False)
        self.push_state()
        self._hush = False  # stopping an earlier reply must not silence a reminder that comes later
        await self.speak(text)


def _notify(title: str, text: str):
    """macOS notification banner (text passed as argv, never interpolated into the script)."""
    import subprocess
    try:
        subprocess.run(["osascript", "-e", "on run argv", "-e", "display notification (item 2 of argv) with title "
                        "(item 1 of argv) sound name \"Glass\"", "-e", "end run", title, text],
                       capture_output=True, timeout=10)
    except Exception:
        pass


def _safe_devices():
    try:
        return input_devices()
    except Exception:
        return []
