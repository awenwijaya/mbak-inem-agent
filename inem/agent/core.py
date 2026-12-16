"""Mbak Inem's brain: STANDBY/ACTIVE state machine, idle timeout, history, memory, confirmations.

UI-independent and synchronous so it can be tested with a fake LLM and a fake clock.
`handle()` is a generator: for a command it yields the "Yes, Master." acknowledgement *before*
doing the work, so the UI can say it while the task runs.
"""
from __future__ import annotations

import datetime as dt
import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import intent, responder as R
from .commands import ALL_RE, is_confirm, match_forget, match_remember
from .wake import detect_wake, is_stop
from ..llm.base import LLMBackend, LLMUnavailable
from ..memory.store import content_words, looks_sensitive

STANDBY, ACTIVE = "STANDBY", "ACTIVE"

_DAYS = ["Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"]
_MONTHS = ["Januari", "Februari", "Maret", "April", "Mei", "Juni", "Juli", "Agustus", "September", "Oktober",
           "November", "Desember"]

COMMAND_NOTE = ("[Catatan sistem, bukan dari Master: input ini PERINTAH. 'Yes, Master.' sudah diucapkan oleh "
                "program, jangan diulang. Tool yang tersedia: {tools}. Jika perintah butuh aksi di komputer "
                "yang tidak ada tool-nya, jawab diawali 'Maaf, Inem belum bisa melakukan itu karena'.]")
CONFIRM_HINT = 'Jawab "ya, lanjut" untuk melanjutkan, atau apa saja untuk batal.'
CANCELLED = "Nggih, Master. Inem batalkan, tidak ada yang diubah."


@dataclass
class Reply:
    text: str
    kind: str  # wake | ack | result | chat | standby | confirm | cancel
    wave: bool = False  # show the full waving avatar (wake call)


@dataclass
class Pending:
    """An action waiting for Master's confirmation."""
    question: str
    action: Callable[[], str]  # runs the action, returns the result text


class Agent:
    def __init__(self, cfg, llm: LLMBackend, persona: str, clock=time.monotonic, history_dir: Path | None = None,
                 memory=None):
        self.cfg = cfg
        self.llm = llm
        self.persona = persona
        self.memory = memory  # MemoryManager or None
        self.clock = clock
        self.mode = STANDBY
        self.busy = False  # thinking / speaking: timeout paused
        self.pending: Pending | None = None  # waiting for confirmation: timeout paused too
        self._idle_since = clock()
        self.timeout_s = float(getattr(cfg.agent, "standby_timeout_s", 30))
        self.max_tokens = int(getattr(cfg.agent, "max_reply_tokens", 400))
        self.max_turns = int(getattr(cfg.agent, "history_max_turns", 40))
        self.use_llm_intent = bool(getattr(cfg.agent, "llm_intent_fallback", True))
        self.history: list[dict] = []
        self.tools_desc = "tidak ada"
        self._last_exchange: tuple[str, str] | None = None
        self._claimed_save = False
        self.correction: str | None = None  # honesty fix to deliver after post_turn()
        self._log = None
        if history_dir is not None:
            history_dir.mkdir(parents=True, exist_ok=True)
            self._log = history_dir / f"session-{dt.datetime.now():%Y%m%d-%H%M%S}.jsonl"

    # ---- state / timeout ----------------------------------------------------
    def touch(self):
        """Reset the idle clock (user activity, or Inem finished speaking/working)."""
        self._idle_since = self.clock()

    def set_busy(self, busy: bool):
        self.busy = busy
        self.touch()

    def check_timeout(self) -> bool:
        """Call periodically. Returns True if it just went back to STANDBY."""
        if self.mode == ACTIVE and not self.busy and not self.pending \
                and self.clock() - self._idle_since >= self.timeout_s:
            self.mode = STANDBY
            return True
        return False

    def go_standby(self):
        self.mode = STANDBY
        self.pending = None

    # ---- main entry ----------------------------------------------------------
    def handle(self, text: str, source: str = "text"):
        """Yield Reply objects for one user input (voice transcript or typed line)."""
        t = (text or "").strip()
        if not t:
            return
        if self.pending:
            yield from self._resolve_pending(t, source)
            return
        if self.mode == STANDBY:
            w = detect_wake(t)
            if not w.found:
                return  # ignored, not stored anywhere
            self.mode = ACTIVE
            self.touch()
            if not w.remainder:
                self._log_turn(t, R.WAKE_ACK)
                yield Reply(R.WAKE_ACK, "wake", wave=True)
                return
            t = w.remainder
        else:
            self.touch()
            if is_stop(t):
                self.mode = STANDBY
                self._log_turn(t, R.STANDBY_ACK)
                yield Reply(R.STANDBY_ACK, "standby")
                return
            w = detect_wake(t)
            if w.found:
                if not w.remainder:
                    yield Reply(R.WAKE_ACK, "wake", wave=True)
                    return
                t = w.remainder
        yield from self._respond(t)

    def _respond(self, t: str):
        prev = next((m["content"] for m in reversed(self.history) if m["role"] == "assistant"), "")
        fact, forget_q = match_remember(t), match_forget(t)
        if fact is not None:
            yield from self._cmd_remember(t, fact)
        elif forget_q is not None:
            yield from self._cmd_forget(t, forget_q)
        elif intent.classify(t, self.llm if self.use_llm_intent else None) == intent.COMMAND:
            yield Reply(R.YES, "ack")  # said BEFORE the task starts
            try:
                body = R.finalize_command(self._ask(t, command=True))
            except LLMUnavailable as e:
                body = R.failure(f"otak Inem (server model) sedang tidak bisa dihubungi: {e}")
            self._remember(t, f"{R.YES} {body}")
            self._last_exchange, self._claimed_save = (t, prev), R.claims_saved(body)
            yield Reply(body, "result")
        else:
            try:
                body = R.finalize_chat(self._ask(t, command=False))
            except LLMUnavailable as e:
                body = f"Maaf, Master, otak Inem (server model) sedang tidak bisa dihubungi: {e}."
            self._remember(t, body)
            self._last_exchange, self._claimed_save = (t, prev), R.claims_saved(body)
            yield Reply(body, "chat")
        self.touch()

    # ---- confirmations ---------------------------------------------------------
    def ask_confirmation(self, question: str, action: Callable[[], str]) -> Reply:
        self.pending = Pending(question, action)
        return Reply(f"{question} {CONFIRM_HINT}", "confirm")

    def _resolve_pending(self, t: str, source: str):
        p, self.pending = self.pending, None
        self.touch()
        if is_stop(t):
            self.mode = STANDBY
            yield Reply("Nggih, Master. Inem batalkan dan standby dulu.", "standby")
        elif is_confirm(t, source):
            try:
                result = p.action()
            except Exception as e:
                result = f"Maaf, Master, ternyata gagal: {e}."
            self._log_turn(t, result)
            yield Reply(R.ensure_address(result), "result")
        else:
            self._log_turn(t, CANCELLED)
            yield Reply(CANCELLED, "cancel")

    # ---- memory commands -------------------------------------------------------
    def _cmd_remember(self, t: str, fact: str):
        yield Reply(R.YES, "ack")
        if not self.memory:
            body = R.failure("fitur ingatan sedang dimatikan di config")
        elif looks_sensitive(fact):
            body = R.failure("kata sandi, PIN, atau nomor kartu tidak aman disimpan di ingatan Inem. "
                             "Lebih baik Master simpan di Keychain atau Passwords")
        else:
            mem, created = self.memory.remember(fact)
            body = (f"Sudah Inem ingat: {mem.content}" if created else f"Inem sudah ingat itu kok: {mem.content}")
        self._remember(t, f"{R.YES} {body}")
        yield Reply(body, "result")

    def _cmd_forget(self, t: str, q: str):
        yield Reply(R.YES, "ack")
        if not self.memory:
            yield Reply(R.failure("fitur ingatan sedang dimatikan di config"), "result")
            return
        store = self.memory.store
        if ALL_RE.match(q):
            n = store.count()
            if n == 0:
                yield Reply(R.failure("ingatan Inem memang masih kosong"), "result")
                return
            def wipe():
                n = store.clear()
                self.history.clear()
                return f"Sudah, Master. {n} ingatan Inem hapus semua."
            yield self.ask_confirmation(f"Semua {n} ingatan Inem tentang Master akan terhapus permanen, lanjut?", wipe)
            return
        hits = store.search(q, 5) if q else []
        if not hits:
            yield Reply(R.failure(f"Inem tidak menemukan ingatan tentang \"{q}\"" if q else
                                  "Master belum bilang ingatan yang mana"), "result")
            return
        yield self.forget_confirmation([m.id for m in hits], q)

    def forget_confirmation(self, ids: list[int], q: str = "") -> Reply:
        store = self.memory.store
        mems = [m for m in (store.get(i) for i in ids) if m]
        listing = "; ".join(f"nomor {m.id}: \"{m.content}\"" for m in mems)
        what = "Ingatan ini" if len(mems) == 1 else f"{len(mems)} ingatan ini"
        ids = [m.id for m in mems]
        words = content_words(q) | set().union(*(content_words(m.content) for m in mems))

        def forget():
            n = store.delete(ids)
            self._scrub_history(words)
            return f"Sudah, Master. {n} ingatan Inem hapus."
        return self.ask_confirmation(f"Inem akan menghapus {listing}. {what} akan terhapus permanen, lanjut?", forget)

    def _scrub_history(self, words: set[str]):
        """Drop this session's user/assistant pairs that mention a forgotten memory."""
        if not words:
            return
        keep = []
        for i in range(0, len(self.history) - 1, 2):
            pair = self.history[i:i + 2]
            if not any(content_words(m["content"]) & words for m in pair):
                keep += pair
        self.history = keep

    def post_turn(self):
        """After a chat reply has been delivered: let memory pick up lasting facts. Returns new memories."""
        ex, self._last_exchange = self._last_exchange, None
        claimed, self._claimed_save = self._claimed_save, False
        new, found = [], 0
        if ex and self.memory:
            try:
                new = self.memory.extract(*ex)
                found = self.memory.last_found
            except Exception:
                new = []
        if claimed and not found:  # she said "sudah Inem catat" but nothing was stored: own up
            self.correction = R.SAVE_CORRECTION
            self.history.append({"role": "assistant", "content": R.SAVE_CORRECTION})
        return new

    # ---- model call ----------------------------------------------------------
    def _system_prompt(self) -> str:
        # Only the date + memories here (they rarely change) so the server can reuse its prompt cache.
        now = dt.datetime.now().astimezone()
        mem = self.memory.core_block() if self.memory else ""
        return (f"{self.persona}\n\n{mem}\n\nTanggal hari ini: {_DAYS[now.weekday()]}, {now.day} "
                f"{_MONTHS[now.month - 1]} {now.year}.").replace("\n\n\n\n", "\n\n")

    @staticmethod
    def _time_note() -> str:
        now = dt.datetime.now().astimezone()
        return f"[Jam sekarang, sebut hanya jika ditanya: {now:%H.%M} {now.tzname()}]"

    def build_messages(self, t: str, command: bool) -> list[dict]:
        # Per-turn notes go into the newest message only; history keeps the clean text.
        notes = [self._time_note()]
        if self.memory:
            notes.append(self.memory.turn_note(t))
        if command:
            notes.append(COMMAND_NOTE.format(tools=self.tools_desc))
        user = t + "\n\n" + "\n".join(n for n in notes if n)
        return [{"role": "system", "content": self._system_prompt()}, *self.history[-2 * self.max_turns:],
                {"role": "user", "content": user}]

    def _ask(self, t: str, command: bool) -> str:
        return self.llm.chat(self.build_messages(t, command), max_tokens=self.max_tokens).content

    def _remember(self, user: str, assistant: str):
        self.history += [{"role": "user", "content": user}, {"role": "assistant", "content": assistant}]
        self.history = self.history[-2 * self.max_turns:]
        self._log_turn(user, assistant)

    def _log_turn(self, user: str, assistant: str):
        if self._log:
            with open(self._log, "a", encoding="utf-8") as f:
                f.write(json.dumps({"t": dt.datetime.now().isoformat(timespec="seconds"), "user": user,
                                    "inem": assistant}, ensure_ascii=False) + "\n")
