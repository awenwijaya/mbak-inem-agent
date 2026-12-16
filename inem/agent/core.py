"""Mbak Inem's brain: STANDBY/ACTIVE state machine, idle timeout, history, and command/chat handling.

UI-independent and synchronous so it can be tested with a fake LLM and a fake clock.
`handle()` is a generator: for a command it yields the "Yes, Master." acknowledgement *before*
calling the model, so the UI can say it while the task runs.
"""
from __future__ import annotations

import datetime as dt
import json
import time
from dataclasses import dataclass
from pathlib import Path

from . import intent, responder as R
from .wake import detect_wake, is_stop
from ..llm.base import LLMBackend, LLMUnavailable

STANDBY, ACTIVE = "STANDBY", "ACTIVE"

_DAYS = ["Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"]
_MONTHS = ["Januari", "Februari", "Maret", "April", "Mei", "Juni", "Juli", "Agustus", "September", "Oktober",
           "November", "Desember"]

COMMAND_NOTE = ("[Catatan sistem, bukan dari Master: input ini PERINTAH. 'Yes, Master.' sudah diucapkan oleh "
                "program, jangan diulang. Tool yang tersedia: {tools}. Jika perintah butuh aksi di komputer "
                "yang tidak ada tool-nya, jawab diawali 'Maaf, Inem belum bisa melakukan itu karena'.]")


@dataclass
class Reply:
    text: str
    kind: str  # wake | ack | result | chat | standby
    wave: bool = False  # show the full waving avatar (wake call)


class Agent:
    def __init__(self, cfg, llm: LLMBackend, persona: str, clock=time.monotonic, history_dir: Path | None = None):
        self.cfg = cfg
        self.llm = llm
        self.persona = persona
        self.clock = clock
        self.mode = STANDBY
        self.busy = False  # thinking / speaking / waiting for confirmation: timeout paused
        self._idle_since = clock()
        self.timeout_s = float(getattr(cfg.agent, "standby_timeout_s", 30))
        self.max_tokens = int(getattr(cfg.agent, "max_reply_tokens", 400))
        self.max_turns = int(getattr(cfg.agent, "history_max_turns", 40))
        self.use_llm_intent = bool(getattr(cfg.agent, "llm_intent_fallback", True))
        self.history: list[dict] = []
        self.tools_desc = "tidak ada"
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
        if self.mode == ACTIVE and not self.busy and self.clock() - self._idle_since >= self.timeout_s:
            self.mode = STANDBY
            return True
        return False

    def go_standby(self):
        self.mode = STANDBY

    # ---- main entry ----------------------------------------------------------
    def handle(self, text: str):
        """Yield Reply objects for one user input (voice transcript or typed line)."""
        t = (text or "").strip()
        if not t:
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
        kind = intent.classify(t, self.llm if self.use_llm_intent else None)
        if kind == intent.COMMAND:
            yield Reply(R.YES, "ack")  # said BEFORE the task starts
            try:
                body = R.finalize_command(self._ask(t, command=True))
            except LLMUnavailable as e:
                body = R.failure(f"otak Inem (server model) sedang tidak bisa dihubungi: {e}")
            self._remember(t, f"{R.YES} {body}")
            yield Reply(body, "result")
        else:
            try:
                body = R.finalize_chat(self._ask(t, command=False))
            except LLMUnavailable as e:
                body = f"Maaf, Master, otak Inem (server model) sedang tidak bisa dihubungi: {e}."
            self._remember(t, body)
            yield Reply(body, "chat")
        self.touch()

    # ---- model call ----------------------------------------------------------
    def _system_prompt(self) -> str:
        # Only the date here (changes once a day) so the server can reuse its prompt cache.
        now = dt.datetime.now().astimezone()
        return (f"{self.persona}\n\nTanggal hari ini: {_DAYS[now.weekday()]}, {now.day} "
                f"{_MONTHS[now.month - 1]} {now.year}.")

    @staticmethod
    def _time_note() -> str:
        now = dt.datetime.now().astimezone()
        return f"[Jam sekarang: {now:%H.%M} {now.tzname()}]"

    def build_messages(self, t: str, command: bool) -> list[dict]:
        # Per-turn notes go into the newest message only; history keeps the clean text.
        notes = [self._time_note()] + ([COMMAND_NOTE.format(tools=self.tools_desc)] if command else [])
        user = t + "\n\n" + "\n".join(notes)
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
