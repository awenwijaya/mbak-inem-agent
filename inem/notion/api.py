"""Notion REST API (plain HTTP, Notion-Version 2026-12-01) for an internal connection token.

The token lives only in `notion.token_file` (data/, git-ignored, chmod 600, blocked for Inem's file tools).
Notion sees only pages/databases Master connected to the connection ("..." > Connections), nothing else.
API facts (Dec 2026): databases hold data sources (rows are queried/created on the data source id); search and
data-source queries return only the title property unless `filter_properties` names others; `archived` is now
`in_trash`; GET /v1/pages/{id}/markdown returns a page as Markdown; 429/529/503 come with Retry-After.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

import httpx

BASE = "https://api.notion.com/v1"
VERSION = "2026-12-01"
SETUP_HELP = ("Notion belum dihubungkan ke Inem. Di Terminal jalankan: .venv/bin/python -m inem.notion login "
              "(lalu hubungkan halaman/database Notion ke koneksi Inem lewat menu ... > Connections)")


class NotionError(RuntimeError):
    def __init__(self, status: int, code: str, message: str):
        self.status, self.code = status, code
        super().__init__(message)

    def human(self) -> str:
        if self.status == 401:
            return "token Notion ditolak (sudah dicabut atau salah); jalankan lagi: python -m inem.notion login"
        if self.status == 404 or self.code == "object_not_found":
            return "halaman/database itu belum dihubungkan ke koneksi Inem di Notion (menu ... > Connections)"
        if self.status in (429, 529):
            return "Notion sedang membatasi permintaan, coba sebentar lagi"
        if self.status == 0:
            return f"tidak bisa menghubungi Notion ({self})"
        return f"Notion menolak ({self.status} {self.code}): {self}"


class NotSetUp(NotionError):
    def __init__(self):
        super().__init__(0, "not_set_up", SETUP_HELP)

    def human(self) -> str:
        return SETUP_HELP


class TokenStore:
    """{"token": ..., "tasks_data_source": ..., "tasks_name": ...}; only this Mac account can read it."""
    def __init__(self, path: str | Path):
        self.path = Path(path)

    def load(self) -> dict:
        try:
            return json.loads(self.path.read_text())
        except (OSError, ValueError):
            return {}

    def save(self, data: dict):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(data, f)
        os.replace(tmp, self.path)
        os.chmod(self.path, 0o600)

    def update(self, **kv):
        d = self.load()
        d.update({k: v for k, v in kv.items() if v is not None})
        for k in [k for k, v in kv.items() if v is None]:
            d.pop(k, None)
        self.save(d)

    def clear(self):
        self.path.unlink(missing_ok=True)


def plain(rich: list | None) -> str:
    return "".join((r or {}).get("plain_text") or ((r or {}).get("text") or {}).get("content", "") for r in rich or [])


def title_of(obj: dict) -> str:
    """A page's or data source's title."""
    if obj.get("object") == "data_source" or isinstance(obj.get("title"), list):
        return plain(obj.get("title")).strip()
    for p in (obj.get("properties") or {}).values():
        if p.get("type") == "title":
            return plain(p.get("title")).strip()
    return ""


class NotionAPI:
    def __init__(self, token_file: str | Path, http: httpx.Client | None = None, version: str = VERSION,
                 sleep=time.sleep, min_interval: float = 0.34):
        self.tokens = TokenStore(token_file)
        self.http = http or httpx.Client(timeout=20.0)
        self.version = version
        self.sleep = sleep
        self.min_interval = min_interval  # ~3 requests/s: Notion allows 180/min on most plans
        self._last = 0.0

    @property
    def token(self) -> str:
        return str(self.tokens.load().get("token") or "")

    @property
    def connected(self) -> bool:
        return bool(self.token)

    def request(self, method: str, path: str, body: dict | None = None, params=None, token: str | None = None) -> dict:
        tok = token or self.token
        if not tok:
            raise NotSetUp()
        headers = {"Authorization": f"Bearer {tok}", "Notion-Version": self.version}
        for attempt in range(4):
            wait = self.min_interval - (time.monotonic() - self._last)
            if wait > 0:
                self.sleep(wait)
            self._last = time.monotonic()
            try:
                r = self.http.request(method, BASE + path, json=body, params=params, headers=headers)
            except httpx.HTTPError as e:
                if attempt == 3 or method != "GET":
                    raise NotionError(0, "network", type(e).__name__) from e
                self.sleep(1.0 + attempt)
                continue
            if r.status_code in (429, 529, 503, 502, 504) and attempt < 3 and (method == "GET" or r.status_code != 503):
                # (a 503 on a write may still have saved it: never repeat a write after one)
                try:
                    delay = float(r.headers.get("Retry-After") or 0)
                except ValueError:
                    delay = 0.0
                self.sleep(min(max(delay, 1.0 + attempt), 30.0))
                continue
            try:
                data = r.json()
            except ValueError:
                data = {}
            if r.status_code >= 400:
                raise NotionError(r.status_code, str(data.get("code") or ""), str(data.get("message") or r.text[:200]))
            return data
        raise NotionError(429, "rate_limited", "terlalu banyak permintaan")

    # ---- endpoints ----------------------------------------------------------------------------------------
    def me(self, token: str | None = None) -> dict:
        return self.request("GET", "/users/me", token=token)

    def search(self, query: str = "", kind: str | None = None, cursor: str | None = None, page_size: int = 100,
               props: list[str] | None = None) -> dict:
        body: dict = {"page_size": page_size, "sort": {"timestamp": "last_edited_time", "direction": "descending"}}
        if query:
            body["query"] = query
        if kind:
            body["filter"] = {"property": "object", "value": kind}
        if cursor:
            body["start_cursor"] = cursor
        return self.request("POST", "/search", body, params=[("filter_properties", p) for p in props or []] or None)

    def iter_search(self, kind: str | None = None, query: str = "", limit: int = 2000, props=None):
        cursor, n = None, 0
        while True:
            res = self.search(query, kind, cursor, props=props)
            for o in res.get("results") or []:
                yield o
                n += 1
                if n >= limit:
                    return
            if not res.get("has_more") or not res.get("next_cursor"):
                return
            cursor = res["next_cursor"]

    def data_source(self, ds_id: str) -> dict:
        return self.request("GET", f"/data_sources/{ds_id}")

    def database(self, db_id: str) -> dict:
        return self.request("GET", f"/databases/{db_id}")

    def query(self, ds_id: str, filter: dict | None = None, sorts: list | None = None, props: list[str] | None = None,
              limit: int = 1000):
        """Rows of a data source (pages), all pages of results."""
        cursor, n = None, 0
        params = [("filter_properties", p) for p in props or []] or None
        while True:
            body: dict = {"page_size": 100}
            if filter:
                body["filter"] = filter
            if sorts:
                body["sorts"] = sorts
            if cursor:
                body["start_cursor"] = cursor
            res = self.request("POST", f"/data_sources/{ds_id}/query", body, params=params)
            for o in res.get("results") or []:
                if o.get("object") == "page":
                    yield o
                    n += 1
                    if n >= limit:
                        return
            if not res.get("has_more") or not res.get("next_cursor"):
                return
            cursor = res["next_cursor"]

    def create_page(self, ds_id: str, properties: dict) -> dict:
        return self.request("POST", "/pages", {"parent": {"type": "data_source_id", "data_source_id": ds_id},
                                               "properties": properties})

    def update_page(self, page_id: str, properties: dict | None = None, in_trash: bool | None = None) -> dict:
        body: dict = {}
        if properties:
            body["properties"] = properties
        if in_trash is not None:
            body["in_trash"] = in_trash
        return self.request("PATCH", f"/pages/{page_id}", body)

    def page(self, page_id: str) -> dict:
        return self.request("GET", f"/pages/{page_id}")

    def markdown(self, page_id: str) -> str:
        res = self.request("GET", f"/pages/{page_id}/markdown")
        return str(res.get("markdown") or "")
