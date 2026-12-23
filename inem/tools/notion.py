"""Tasks and reminders in Master's Notion (replaces the Obsidian task tools when notion.enabled).

Same tool names as before (add_task, list_tasks, complete_task, set_reminder, ...), so the rest of Inem is
unchanged: "ada tugas apa?" is read from Notion, "ingatkan saya ... jam ..." becomes a Notion row that Inem
also says out loud at that time.
"""
from __future__ import annotations

import datetime as dt

from ..notion.api import NotionError
from .base import Tool, params, s
from .reminders import describe_when, hhmm, resolve_due


def _err(e: Exception) -> str:
    return "ERROR: " + (e.human() if isinstance(e, NotionError) else str(e))


def make_notion_tools(tasks, store=None) -> list[Tool]:
    from ..notion.tasks import day_word

    def guarded(fn):
        def run(a):
            try:
                return fn(a)
            except (NotionError, ValueError) as e:
                return _err(e)
        return run

    def now() -> dt.datetime:
        return (store.now() if store else tasks.clock()).replace(second=0, microsecond=0)

    def mirror(t, when: dt.datetime, repeat: str = "none"):
        """The spoken reminder for a Notion row (one per row)."""
        if store is None:
            return None
        for r in store.linked().get(t.id, []):
            if r.status == "pending":
                return r
        return store.add(t.title, when, repeat, notion_id=t.id, origin="inem")

    # ---- tasks ----------------------------------------------------------------------------------------------
    def add_task(a):
        text = (a.get("text") or "").strip().rstrip(".")
        if not text:
            return "ERROR: isi tugasnya kosong"
        due_date, when = None, None
        if a.get("date"):
            due_date = dt.date.fromisoformat(str(a["date"]).strip())
        if a.get("time"):
            when = resolve_due({"time": a["time"], "date": a.get("date")}, now())
        t, created = tasks.add(text, due_date, when)
        sc = tasks.schema()
        rem = ""
        if when and store is not None:
            r = mirror(t, when)
            rem = f" Inem juga akan mengingatkan dengan suara {describe_when(r.due, now())}."
        if not created:
            return f"OK: tugas '{t.title}' sudah ada di Notion (database {sc.name}), tidak ditulis dua kali.{rem}"
        day = when.date() if when else due_date
        tail = (f" (tenggat {day_word(day, now().date())}" + (f" jam {hhmm(when)}" if when else "") + ")") if day else ""
        return f"OK: tugas '{t.title}'{tail} ditulis di Notion, database {sc.name}.{rem}"

    def v_add(a):
        if not (a.get("text") or "").strip():
            raise ValueError("isi tugas (text) kosong")
        if a.get("date"):
            dt.date.fromisoformat(str(a["date"]).strip())
        if a.get("time"):
            resolve_due({"time": a["time"], "date": a.get("date")}, now())

    def list_tasks(a):
        return tasks.summary()

    def complete_task(a):
        q = (a.get("query") or "").strip()
        hits = tasks.match(q) if q else []
        if not hits:
            return f"ERROR: tidak ada tugas belum selesai yang cocok dengan '{q}' di Notion"
        if len(hits) > 1:
            return "ERROR: ada beberapa tugas yang cocok, sebut yang mana: " + "; ".join(t.title for t in hits[:6])
        t = hits[0]
        tasks.complete(t)
        if store is not None:
            for r in store.linked().get(t.id, []):
                if r.status == "pending":
                    store.cancel(r.id)
        return f"OK: tugas '{t.title}' ditandai selesai di Notion (database {tasks.schema().name})."

    # ---- reminders --------------------------------------------------------------------------------------------
    def set_reminder(a):
        text = (a.get("text") or "").strip().rstrip(".")
        if not text:
            return "ERROR: isi pengingatnya kosong"
        n = now()
        due = resolve_due(a, n)
        repeat = "daily" if str(a.get("repeat") or "").lower() in ("daily", "harian", "setiap hari") else "none"
        every = " (diulang setiap hari)" if repeat == "daily" else ""
        try:
            t, _created = tasks.add(text, None, due)
        except (NotionError, ValueError) as e:  # Notion can't be written now: still remind, and say so
            if store is None:
                return _err(e)
            r = store.add(text, due, repeat)
            why = e.human() if isinstance(e, NotionError) else str(e)
            return (f"OK: pengingat #{r.id} '{text}' dijadwalkan {describe_when(due, n)}{every}; Inem akan "
                    f"mengingatkan dengan suara. TAPI belum tersimpan di Notion: {why}.")
        sc = tasks.schema()
        if store is None:
            return f"OK: pengingat '{text}' {describe_when(due, n)} ditulis di Notion, database {sc.name}."
        r = mirror(t, due, repeat)
        return (f"OK: pengingat '{text}' {describe_when(r.due, n)}{every} ditulis di Notion (database {sc.name}). "
                f"Inem juga akan mengingatkan Master dengan suara saat waktunya tiba (selama Inem menyala).")

    def v_set(a):
        if not (a.get("text") or "").strip():
            raise ValueError("isi pengingat (text) kosong")
        resolve_due(a, now())

    def list_reminders(a):
        rs = store.pending() if store else []
        if not rs:
            return "OK: tidak ada pengingat suara yang menunggu."
        n = now()
        return "OK: pengingat suara yang menunggu (dari tugas berjam di Notion dan permintaan Master):\n" + "\n".join(
            f"#{r.id} {describe_when(r.due, n)}: {r.text}" + (" (setiap hari)" if r.repeat == "daily" else "")
            + (" [di Notion]" if r.notion_id else "") for r in rs)

    def cancel_reminder(a):
        if store is None:
            return "ERROR: pengingat suara tidak aktif"
        rid, q = a.get("id"), (a.get("query") or "").strip()
        if rid not in (None, ""):
            try:
                rid = int(str(rid).lstrip("#"))
            except ValueError:
                return f"ERROR: nomor pengingat '{rid}' tidak valid"
            r = store.get(rid)
            if not r or r.status != "pending":
                return f"ERROR: tidak ada pengingat aktif nomor {rid}"
            hits = [r]
        elif q:
            hits = store.find(q)
            if not hits:
                return f"ERROR: tidak ada pengingat aktif tentang '{q}'"
            if len(hits) > 1:
                return "ERROR: ada beberapa yang cocok, sebut nomornya: " + "; ".join(
                    f"#{r.id} jam {hhmm(r.due)}: {r.text}" for r in hits)
        else:
            return "ERROR: sebut nomor (id) atau isi pengingat yang mau dibatalkan"
        r = hits[0]
        store.cancel(r.id)
        if not r.notion_id:
            return f"OK: pengingat #{r.id} '{r.text}' dibatalkan."
        if r.origin != "inem":  # Master's own task in Notion: only the voice reminder stops
            return f"OK: pengingat suara '{r.text}' dibatalkan. Tugasnya di Notion tetap ada."
        try:
            tasks.trash(r.notion_id)  # Inem wrote that row only for this reminder
        except (NotionError, ValueError) as e:
            return f"OK: pengingat '{r.text}' dibatalkan, tapi barisnya di Notion belum terhapus: {_err(e)[7:]}"
        return f"OK: pengingat '{r.text}' dibatalkan dan barisnya di Notion dipindah ke Trash."

    return [
        Tool("add_task",
             "Tulis TUGAS baru Master ke database tugas Notion. Pakai untuk 'ada tugas baru ...', 'catat tugas ...', "
             "'tambah to-do ...'. Jika Master menyebut jam, isi 'time': Inem juga mengingatkan dengan suara.",
             params(["text"], text=s("isi tugas, singkat dan jelas, mis. 'kirim laporan ke Pak Budi'"),
                    date=s("tenggat YYYY-MM-DD jika Master menyebut hari/tanggal (mis. besok, Jumat)"),
                    time=s("jam HH:MM 24 jam jika Master menyebut jam")),
             guarded(add_task), validate=v_add),
        Tool("list_tasks", "Cek pekerjaan Master yang belum selesai, dari database tugas di Notion.", params(),
             guarded(list_tasks), action=False),
        Tool("complete_task", "Tandai tugas di Notion sebagai selesai ('tugas X sudah beres').",
             params(["query"], query=s("isi tugas yang sudah selesai")), guarded(complete_task)),
        Tool("set_reminder",
             "Pengingat Master ('ingatkan saya ... jam ...', 'ingetin aku ... hari Jumat', 'remind me ...'): ditulis "
             "di database tugas Notion DAN Inem mengingatkan dengan suara saat waktunya. Isi 'time' (24 jam) ATAU "
             "'in_minutes'; 'date' hanya jika Master menyebut hari/tanggal.",
             params(["text"],
                    text=s("apa yang diingatkan, singkat, mis. 'makan siang', 'kirim invoice ke Pak Budi'"),
                    time=s("jam format HH:MM 24 jam, mis. 'jam 12 siang' = 12:00, 'jam 3 sore' = 15:00, "
                           "'jam 7 malam' = 19:00; program memilih jam itu yang berikutnya"),
                    date=s("tanggal YYYY-MM-DD, HANYA jika Master menyebut hari/tanggal (mis. 'besok', 'Jumat')"),
                    in_minutes={"type": "number", "description": "untuk 'X menit lagi' / 'X jam lagi' (dalam menit)"},
                    repeat={"type": "string", "enum": ["none", "daily"],
                            "description": "'daily' hanya jika Master bilang 'setiap hari'"}),
             guarded(set_reminder), validate=v_set),
        Tool("list_reminders", "Lihat pengingat suara yang menunggu (termasuk tugas berjam dari Notion).", params(),
             list_reminders, action=False),
        Tool("cancel_reminder", "Batalkan pengingat, berdasarkan nomor atau isinya.",
             params([], id={"type": "integer", "description": "nomor pengingat"}, query=s("isi pengingat, mis. 'makan siang'")),
             cancel_reminder),
    ]
