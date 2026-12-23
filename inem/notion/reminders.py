"""Spoken reminders from Notion: every open task with a date AND time is said out loud at that time.

Notion is the source: the local reminder store (data/reminders.db) only mirrors it, so a reminder still
fires when Notion can't be reached at that moment, and nothing is said twice. Each sync:
- an open timed task without a reminder gets one (only if its time is still ahead, or just passed);
- a task whose time changed in Notion moves its reminder; one that was ticked off, trashed or lost its
  time cancels it. A daily reminder ("setiap hari") repeats locally and moves its Notion date forward.
"""
from __future__ import annotations

import datetime as dt
import logging

from .api import NotionError

log = logging.getLogger(__name__)
JUST_PASSED = dt.timedelta(minutes=15)  # a task written for "now" still gets said


class NotionReminderSync:
    def __init__(self, tasks, store):
        self.tasks = tasks
        self.store = store
        self.last_error = ""

    def sync(self) -> int:
        """Bring the spoken reminders in line with Notion; the number of changes. Raises NotionError/ValueError
        (and then changes nothing) when Notion can't be read."""
        now = self.store.now()
        open_tasks = self.tasks.open_tasks()
        linked = self.store.linked()
        seen, changes = set(), 0
        for t in open_tasks:
            if not t.at:
                continue
            seen.add(t.id)
            rems = linked.get(t.id, [])
            if any(r.repeat == "daily" for r in rems):
                continue  # repeats on Inem's side
            pending = [r for r in rems if r.status == "pending"]
            if pending:
                r = pending[0]
                if r.due != t.at or r.text != t.title:
                    self.store.set_due(r.id, t.at, t.title)
                    changes += 1
                continue
            if any(r.due == t.at for r in rems):
                continue  # already said (or cancelled) for this time
            if t.at < now - JUST_PASSED:
                continue  # an old overdue task: it shows up in "ada tugas apa?", not as a sudden reminder
            self.store.add(t.title, t.at, notion_id=t.id, origin="notion")
            changes += 1
        for nid, rems in linked.items():
            for r in rems:
                if r.status == "pending" and r.repeat != "daily" and nid not in seen:
                    self.store.cancel(r.id)  # done, deleted or no time any more in Notion
                    changes += 1
        self.last_error = ""
        return changes

    def safe_sync(self) -> int:
        try:
            return self.sync()
        except (NotionError, ValueError) as e:
            msg = e.human() if isinstance(e, NotionError) else str(e)
            if msg != self.last_error:
                log.warning("Notion reminder sync: %s", msg)
            self.last_error = msg
            return 0

    def delivered(self, r):
        """After a daily reminder was said: its Notion row shows the next time."""
        if not r.notion_id or r.repeat != "daily":
            return
        nxt = self.store.get(r.id)
        if nxt and nxt.status == "pending":
            try:
                self.tasks.move(r.notion_id, nxt.due)
            except (NotionError, ValueError) as e:
                log.warning("Notion: could not move daily reminder: %s", e)
