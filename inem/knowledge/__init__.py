"""Where Inem looks things up about Master: Notion first, then the projects on this Mac.

A background thread keeps the local index (data/knowledge.db) in step: projects every
`knowledge.project_minutes`, Notion every `notion.index_minutes`. Searching is local and instant.
"""
from __future__ import annotations

import datetime as dt
import difflib
import logging
import re
import threading
import time
from pathlib import Path

from ..notion.api import NotionError
from .index import Hit, Index, excerpt, terms
from .sources import NotionSource, ProjectSource, project_overview

log = logging.getLogger(__name__)
__all__ = ["Knowledge", "Hit", "terms"]


def _norm(s: str) -> str:
    return " ".join(re.sub(r"[^0-9a-z]+", " ", (s or "").lower()).split())


class Knowledge:
    def __init__(self, kcfg, policy, notion_api=None, ncfg=None):
        from ..config import expand
        self.index = Index(expand(getattr(kcfg, "db_path", "data/knowledge.db")))
        roots = [Path(expand(r)) for r in getattr(kcfg, "project_roots", ["~/Documents/Projects"]) or []]
        self.projects = ProjectSource(roots, policy, self.index, int(getattr(kcfg, "max_file_kb", 300)))
        self.notion = None
        if notion_api is not None and getattr(ncfg, "index", True):
            self.notion = NotionSource(notion_api, self.index, int(getattr(ncfg, "max_pages", 2000)))
        self.api = notion_api
        self.every = {"projects": float(getattr(kcfg, "project_minutes", 10)) * 60,
                      "notion": float(getattr(ncfg, "index_minutes", 15) if ncfg else 15) * 60}
        self.prefetch = bool(getattr(kcfg, "prefetch", True))
        self.last: dict[str, float] = {}
        self.result: dict[str, str] = {}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._sync_lock = threading.Lock()

    # ---- keeping the index fresh -------------------------------------------------------------------------
    def start(self):
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name="inem-knowledge", daemon=True)
            self._thread.start()

    def stop(self):
        self._stop.set()

    def _loop(self):
        self._stop.wait(5)  # let Inem start up first
        while not self._stop.is_set():
            for which in ("projects", "notion"):
                if which == "notion" and (self.notion is None or not self.api.connected):
                    continue
                if time.monotonic() - self.last.get(which, -1e9) >= self.every[which]:
                    self.sync(which)
            self._stop.wait(30)

    def sync(self, which: str = "all") -> dict:
        out = {}
        with self._sync_lock:
            for name in (("projects", "notion") if which == "all" else (which,)):
                src = self.projects if name == "projects" else self.notion
                if src is None:
                    continue
                self.last[name] = time.monotonic()
                try:
                    out[name] = src.sync()
                    self.result[name] = f"OK {dt.datetime.now():%H.%M}: {out[name]}"
                    self.index.set_meta(f"synced_{name}", dt.datetime.now().isoformat(timespec="minutes"))
                except NotionError as e:
                    out[name] = {"error": e.human()}
                    self.result[name] = f"gagal: {e.human()}"
                except Exception as e:  # never kill the thread
                    log.exception("knowledge sync %s", name)
                    out[name] = {"error": str(e)}
                    self.result[name] = f"gagal: {e}"
        return out

    def synced(self, name: str) -> str | None:
        v = self.index.meta(f"synced_{name}")
        if not v:
            return None
        t = dt.datetime.fromisoformat(v)
        return f"{t:%H.%M}" if t.date() == dt.date.today() else f"{t:%d-%m %H.%M}"

    # ---- looking things up ---------------------------------------------------------------------------------
    def project_names(self) -> list[str]:
        return [p.name for p in self.projects.projects()]

    def mentioned_project(self, text: str) -> str | None:
        t = f" {_norm(text)} "
        best = None
        for name in self.project_names():
            n = _norm(name)
            if n and f" {n} " in t and (best is None or len(n) > len(_norm(best))):
                best = name
        return best

    def about_master(self, text: str) -> bool:
        """Does this question name something in Master's Notion or projects (a project, a page title)?"""
        if self.mentioned_project(text):
            return True
        words = [w for w in terms(text) if len(w) >= 4]
        return bool(words and self.index.search(words, "notion", 1, column="title"))

    def search(self, question: str, source: str | None = None, limit: int = 6) -> tuple[list[str], list[Hit]]:
        words = terms(question)
        proj = self.mentioned_project(question) if source != "notion" else None
        hits: list[Hit] = []
        if source in (None, "notion"):
            hits += self.index.search(words, "notion", limit)
        if source in (None, "projects", "project"):
            if proj:  # "project production tracker ...": its overview (README + git), then its own files
                meta = self.index.doc(f"project:{proj}")
                if meta:
                    hits.append(Hit(f"project:{proj}", "project", meta[0], meta[1], proj,
                                    self.index.text(f"project:{proj}"), -1e9))
                pw = [w for w in words if w not in _norm(proj).split()] or words
                hits += [h for h in self.index.search(pw, "project", limit, project=proj)
                         if h.doc_id != f"project:{proj}"]
            hits += [h for h in self.index.search(words, "project", limit) if h.doc_id not in {x.doc_id for x in hits}]
        return words, hits

    def report(self, question: str, source: str | None = None, max_chars: int = 3600) -> str:
        words, hits = self.search(question, source)
        when = []
        if self.notion is not None:
            when.append(f"Notion dibaca {self.synced('notion') or 'belum pernah'}")
        when.append(f"project dibaca {self.synced('projects') or 'belum pernah'}")
        if not words:
            return "ERROR: sebut kata kuncinya (mis. nama project, klien, atau judul catatan)"
        if not hits:
            extra = "" if self.notion is not None and self.api.connected else \
                " (Notion belum dihubungkan, jadi hanya project yang dicari)"
            return f"OK: tidak ada yang cocok dengan '{' '.join(words)}' di Notion maupun project Master{extra}. ({'; '.join(when)})"
        notion = [h for h in hits if h.source == "notion"][:4]
        proj = [h for h in hits if h.source == "project"][:4]
        out = [f"OK: hasil pencarian '{' '.join(words)}' ({'; '.join(when)}):"]
        n = 0
        for label, group in (("DARI NOTION", notion), ("DARI PROJECT DI KOMPUTER", proj)):
            if not group:
                continue
            out.append(label + ":")
            for h in group:
                n += 1
                where = f" (database {h.project})" if h.source == "notion" and h.project else ""
                loc = h.location.replace(str(Path.home()), "~")
                out.append(f"{n}. {h.title}{where} [{loc}]\n   {excerpt(h.body, words, 650)}")
        text = "\n".join(out)
        return text[:max_chars] + (" …" if len(text) > max_chars else "")

    def find_notion(self, query: str) -> tuple[str, str] | None:
        q = _norm(query)
        titles = self.index.titles("notion")
        exact = [t for t in titles if _norm(t[1]) == q]
        if exact:
            return exact[0]
        inside = [t for t in titles if q and q in _norm(t[1])]
        if len(inside) >= 1:
            return min(inside, key=lambda t: len(t[1]))
        close = difflib.get_close_matches(q, [_norm(t[1]) for t in titles], n=1, cutoff=0.6)
        if close:
            return next(t for t in titles if _norm(t[1]) == close[0])
        words = terms(query)
        hit = self.index.search(words, "notion", 1, column="title") or self.index.search(words, "notion", 1)
        return (hit[0].doc_id, hit[0].title) if hit else None

    def read_notion(self, query: str, max_chars: int = 6000) -> str:
        found = self.find_notion(query)
        if not found:
            return f"ERROR: tidak ada halaman Notion yang cocok dengan '{query}'"
        doc_id, title = found
        meta = self.index.doc(doc_id)
        text = None
        if self.api is not None and self.api.connected:
            try:  # fresh from Notion, plus the database columns from the index
                body = self.api.markdown(doc_id.split(":", 1)[1])
                cols = self.index.text(doc_id).split("\n\n", 1)[0] if meta and meta[2] else ""
                text = "\n\n".join(x for x in (cols, body) if x.strip())
            except NotionError as e:
                log.info("read_notion live: %s", e)
        if text is None:
            text = self.index.text(doc_id)
        where = f" (database {meta[2]})" if meta and meta[2] else ""
        url = f" {meta[1]}" if meta else ""
        return f"OK: halaman Notion '{title}'{where}{url}:\n" + (text[:max_chars] + (" …" if len(text) > max_chars else "")
                                                                  if text.strip() else "(halaman kosong)")

    def project_info(self, name: str) -> str:
        names = self.project_names()
        by = {_norm(n): n for n in names}
        want = _norm(re.sub(r"^(?:project|projek|proyek)\s+", "", name or "", flags=re.I))
        pick = by.get(want) or next((n for k, n in by.items() if want and (want in k or k in want)), None)
        if not pick:
            close = difflib.get_close_matches(want, list(by), n=1, cutoff=0.6)
            pick = by[close[0]] if close else None
        if not pick:
            return f"ERROR: project '{name}' tidak ada. Project Master: {', '.join(names)}"
        root = next(p for p in self.projects.projects() if p.name == pick)
        return "OK: " + project_overview(root)
