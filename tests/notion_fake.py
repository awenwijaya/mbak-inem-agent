"""An in-memory Notion API (Notion-Version 2026-12-01 behaviour) behind httpx.MockTransport."""
from __future__ import annotations

import datetime as dt
import itertools
import json

import httpx

STATUS = {"type": "status", "status": {
    "options": [{"id": "s1", "name": "Not started"}, {"id": "s2", "name": "In progress"}, {"id": "s3", "name": "Done"}],
    "groups": [{"id": "g1", "name": "To-do", "option_ids": ["s1"]}, {"id": "g2", "name": "In progress", "option_ids": ["s2"]},
               {"id": "g3", "name": "Complete", "option_ids": ["s3"]}]}}


def rt(text):
    return [{"type": "text", "text": {"content": text}, "plain_text": text}]


class FakeNotion:
    def __init__(self, version="2026-12-01"):
        self.version = version
        self.sources: dict[str, dict] = {}
        self.pages: dict[str, dict] = {}
        self.md: dict[str, str] = {}
        self.requests: list[tuple[str, str, dict | None]] = []
        self.fail: list[tuple[int, str]] = []  # (status, code) to answer the next requests with
        self.retry_after = "0"
        self._ids = itertools.count(1)
        self.client = httpx.Client(transport=httpx.MockTransport(self.handle))

    # ---- building the workspace -----------------------------------------------------------------------------
    def add_source(self, name, properties, sid=None) -> str:
        sid = sid or f"ds-{next(self._ids)}"
        self.sources[sid] = {"object": "data_source", "id": sid, "title": rt(name), "properties": properties}
        return sid

    def add_page(self, title, sid=None, props=None, md="", edited="2026-12-20T08:00:00.000Z", pid=None) -> str:
        pid = pid or f"pg-{next(self._ids)}"
        if sid:
            tname = next(n for n, p in self.sources[sid]["properties"].items() if p["type"] == "title")
        else:
            tname = "title"
        properties = {tname: {"id": "title", "type": "title", "title": rt(title)}}
        for k, v in (props or {}).items():
            properties[k] = v
        self.pages[pid] = {"object": "page", "id": pid, "url": f"https://www.notion.so/{pid}", "in_trash": False,
                           "last_edited_time": edited, "properties": properties,
                           "parent": {"type": "data_source_id", "data_source_id": sid} if sid else
                           {"type": "workspace", "workspace": True}}
        self.md[pid] = md
        return pid

    def task_db(self, name="Tugas Kantor") -> str:
        return self.add_source(name, {"Nama": {"id": "title", "type": "title", "title": {}}, "Status": {"id": "st", **STATUS},
                                      "Tenggat": {"id": "dd", "type": "date", "date": {}},
                                      "Prioritas": {"id": "pr", "type": "select", "select": {"options": []}}})

    def task(self, sid, title, status="Not started", due=None, pid=None) -> str:
        props = {"Status": {"type": "status", "status": {"name": status}},
                 "Tenggat": {"type": "date", "date": {"start": due} if due else None}}
        return self.add_page(title, sid, props, pid=pid)

    # ---- the API --------------------------------------------------------------------------------------------
    def _err(self, status, code, msg="x"):
        h = {"Retry-After": self.retry_after} if status in (429, 529) else {}
        return httpx.Response(status, json={"object": "error", "status": status, "code": code, "message": msg}, headers=h)

    def _view(self, page, props: list[str] | None):
        p = json.loads(json.dumps(page))
        keep = set(props or [])
        p["properties"] = {k: v for k, v in p["properties"].items() if v.get("type") == "title" or k in keep}
        return p

    def _match(self, page, f) -> bool:
        if not f:
            return True
        if "and" in f:
            return all(self._match(page, x) for x in f["and"])
        if "or" in f:
            return any(self._match(page, x) for x in f["or"])
        prop = page["properties"].get(f["property"]) or {}
        if "status" in f:
            name = (prop.get("status") or {}).get("name")
            c = f["status"]
            if "does_not_equal" in c:
                return name != c["does_not_equal"]
            return name == c["equals"]
        if "checkbox" in f:
            return bool(prop.get("checkbox")) == f["checkbox"]["equals"]
        if "date" in f:
            start = (prop.get("date") or {}).get("start")
            c = f["date"]
            if "is_empty" in c:
                return start is None
            if "on_or_after" in c:
                return start is not None and start[:10] >= c["on_or_after"][:10]
        raise AssertionError(f"filter not faked: {f}")

    def _list(self, items, body):
        start = int(body.get("start_cursor") or 0)
        size = min(int(body.get("page_size") or 100), 100)
        chunk = items[start:start + size]
        more = start + size < len(items)
        return {"object": "list", "type": "page_or_data_source", "page_or_data_source": {}, "results": chunk,
                "has_more": more, "next_cursor": str(start + size) if more else None}

    def handle(self, req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content) if req.content else None
        path = req.url.path.removeprefix("/v1")
        self.requests.append((req.method, path, body))
        assert req.headers["Notion-Version"] == self.version
        if req.headers.get("Authorization") != "Bearer ntn_test":
            return self._err(401, "unauthorized")
        if self.fail:
            return self._err(*self.fail.pop(0))
        props = req.url.params.get_list("filter_properties")
        m, parts = req.method, path.strip("/").split("/")
        if path == "/users/me":
            return httpx.Response(200, json={"object": "user", "type": "bot", "name": "Mbak Inem"})
        if path == "/search":
            kind = ((body or {}).get("filter") or {}).get("value")
            q = ((body or {}).get("query") or "").lower()
            if kind == "data_source":
                items = [s for s in self.sources.values()]
                items = [s for s in items if q in s["title"][0]["plain_text"].lower()]
            else:
                items = [self._view(p, props) for p in self.pages.values() if not p["in_trash"]]
            return httpx.Response(200, json=self._list(items, body or {}))
        if parts[0] == "data_sources" and m == "GET":
            s = self.sources.get(parts[1])
            return httpx.Response(200, json=s) if s else self._err(404, "object_not_found")
        if parts[0] == "data_sources" and parts[2:] == ["query"]:
            sid = parts[1]
            if sid not in self.sources:
                return self._err(404, "object_not_found")
            for n in props:
                if n not in self.sources[sid]["properties"]:
                    return self._err(400, "validation_error", f"unknown property {n}")
            rows = [p for p in self.pages.values() if not p["in_trash"] and p["parent"].get("data_source_id") == sid
                    and self._match(p, (body or {}).get("filter"))]
            for s in reversed((body or {}).get("sorts") or []):
                key = s["property"]
                rows.sort(key=lambda p: ((p["properties"].get(key) or {}).get("date") or {}).get("start") or "9999")
            return httpx.Response(200, json=self._list([self._view(p, props) for p in rows], body or {}))
        if path == "/pages" and m == "POST":
            sid = body["parent"]["data_source_id"]
            if sid not in self.sources:
                return self._err(404, "object_not_found")
            pid = f"pg-{next(self._ids)}"
            self.pages[pid] = {"object": "page", "id": pid, "url": f"https://www.notion.so/{pid}", "in_trash": False,
                               "last_edited_time": "2026-12-23T03:00:00.000Z", "properties": {
                                   k: {"type": next(iter(v)), **v} for k, v in body["properties"].items()},
                               "parent": {"type": "data_source_id", "data_source_id": sid}}
            st = self.sources[sid]["properties"].get("Status")
            if st and "Status" not in body["properties"]:
                self.pages[pid]["properties"]["Status"] = {"type": "status", "status": {"name": "Not started"}}
            self.md[pid] = ""
            return httpx.Response(200, json=self.pages[pid])
        if parts[0] == "pages" and len(parts) == 2 and m == "PATCH":
            p = self.pages.get(parts[1])
            if not p:
                return self._err(404, "object_not_found")
            for k, v in (body.get("properties") or {}).items():
                p["properties"][k] = {"type": next(iter(v)), **v}
            if "in_trash" in body:
                p["in_trash"] = body["in_trash"]
            p["last_edited_time"] = dt.datetime.now().isoformat()
            return httpx.Response(200, json=p)
        if parts[0] == "pages" and parts[2:] == ["markdown"]:
            if parts[1] not in self.pages:
                return self._err(404, "object_not_found")
            return httpx.Response(200, json={"object": "page_markdown", "id": parts[1], "markdown": self.md[parts[1]],
                                             "truncated": False, "unknown_block_ids": []})
        raise AssertionError(f"endpoint not faked: {m} {path}")
