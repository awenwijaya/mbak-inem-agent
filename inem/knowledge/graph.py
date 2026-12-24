"""Inem's knowledge graph: what she can do (skills, the apps and services they use) and what she knows about
Master (memories, reminders, tasks, hutang piutang, Notion, the projects on this Mac and what they are built with),
as nodes and links.

Built locally from data Inem already has, without the model; nothing is sent anywhere. Two hubs: Inem (her skills)
and Master (what she knows). The skills that read or change a kind of knowledge link the two halves, and projects
that use the same technology, or notes that name the same project, person or topic, are linked through it.
"""
from __future__ import annotations

import datetime as dt
import difflib
import json
import re
from collections import Counter, deque
from pathlib import Path

from .index import terms

# Legend categories (the web view colours by these; types inside one category share a colour).
CATEGORY = {"inem": "hub", "master": "hub", "group": "skill", "skill": "skill", "app": "app", "source": "source",
            "project": "project", "tech": "tech", "memory": "personal", "reminder": "personal", "task": "personal",
            "topic": "personal", "person": "money", "database": "notion", "page": "notion"}
TYPE_LABEL = {"inem": "Inem", "master": "Master", "group": "Kelompok kemampuan", "skill": "Kemampuan",
              "app": "Aplikasi / layanan", "source": "Sumber pengetahuan", "project": "Project", "tech": "Teknologi",
              "memory": "Ingatan", "reminder": "Pengingat", "task": "Tugas", "topic": "Topik", "person": "Orang",
              "database": "Database Notion", "page": "Halaman Notion"}
INVERSE = {"bisa": "kemampuan milik", "termasuk": "termasuk kelompok", "memakai": "dipakai oleh",
           "membaca": "dibaca oleh", "mengubah": "diubah oleh", "punya": "milik", "berisi": "ada di",
           "menyebut": "disebut di", "tentang": "dibahas di", "melayani": "dilayani oleh",
           "kode Inem sendiri": "kodenya ada di", "berhutang ke Master": "dihutangi", "dihutangi Master": "berhutang ke",
           "lunas": "lunas dengan"}

# ---- Inem's skills ---------------------------------------------------------------------------------------------
GROUPS = [  # (id, label, which tools) — first match wins
    ("money", "Hutang piutang", r"^debt_"),
    ("music", "Musik", r"^(spotify_|sing_)"),
    ("time", "Waktu & jadwal", r"reminder|^calendar_"),
    ("tasks", "Tugas", r"^(add_task|list_tasks|complete_task)$"),
    ("know", "Pengetahuan", r"^(search_knowledge|read_notion_page|project_info|list_projects|knowledge_graph)$"),
    ("code", "Kode", r"^(read_code|edit_file|undo_code_change|delegate_to_claude|code_job_status)$"),
    ("self", "Memperbaiki diri", r"_self$"),
    ("web", "Internet", r"^(web_search|read_webpage)$"),
    ("chat", "Pesan & notifikasi", r"^(whatsapp_|read_notifications)"),
    ("screen", "Layar", r"^(read_screen|screen_|app_search|look_at_screen)"),
    ("apps", "Aplikasi Mac", r"^(open_app|quit_app|app_|create_note|run_shell)"),
    ("files", "File & folder", r"file|folder|path"),
    ("voice", "Suara", r"^$"),  # built-in features only
]
SKILL_LABEL = {
    "read_file": "Membaca file", "list_folder": "Melihat isi folder", "search_files": "Mencari file",
    "file_info": "Info file", "create_file": "Membuat file", "append_file": "Menambah isi file",
    "make_folder": "Membuat folder", "move_path": "Memindah / mengganti nama", "delete_path": "Menghapus file",
    "open_path": "Membuka file / folder", "open_app": "Membuka aplikasi", "quit_app": "Menutup aplikasi",
    "app_action": "Aksi di dalam aplikasi", "app_menus": "Melihat menu aplikasi", "app_menu": "Memilih menu aplikasi",
    "app_shortcut": "Shortcut keyboard", "app_type": "Mengetik di aplikasi", "create_note": "Catatan di Notes",
    "create_reminder": "Apple Reminders", "run_shell": "Perintah Terminal", "set_reminder": "Pengingat suara",
    "list_reminders": "Daftar pengingat", "cancel_reminder": "Membatalkan pengingat", "add_task": "Mencatat tugas",
    "list_tasks": "Daftar tugas", "complete_task": "Mencentang tugas", "calendar_events": "Melihat jadwal",
    "calendar_add": "Menambah acara", "calendar_delete": "Menghapus acara", "spotify_play": "Memutar lagu",
    "spotify_control": "Mengatur musik", "spotify_now_playing": "Lagu apa ini?", "spotify_playlists": "Playlist Master",
    "sing_song": "Bernyanyi", "web_search": "Cari di internet", "read_webpage": "Membaca halaman web",
    "search_knowledge": "Cari di Notion & project", "read_notion_page": "Membaca halaman Notion",
    "project_info": "Ringkasan project", "list_projects": "Daftar project", "knowledge_graph": "Peta pengetahuan",
    "read_code": "Membaca kode", "edit_file": "Mengubah kode", "undo_code_change": "Membatalkan perubahan kode",
    "delegate_to_claude": "Minta Claude Code", "code_job_status": "Status pekerjaan Claude Code",
    "improve_self": "Memperbarui diri", "restart_self": "Restart diri", "rollback_self": "Kembali ke versi lama",
    "read_screen": "Membaca layar", "screen_press": "Menekan tombol di layar", "screen_scroll": "Menggulir layar",
    "app_search": "Mencari di aplikasi", "look_at_screen": "Melihat layar (mata)",
    "whatsapp_find_contact": "Mencari kontak WhatsApp", "whatsapp_open_chat": "Membuka chat WhatsApp",
    "read_notifications": "Membaca notifikasi", "debt_record": "Mencatat hutang piutang",
    "debt_payment": "Mencatat pembayaran", "debt_list": "Daftar hutang piutang", "debt_delete": "Menghapus catatan hutang",
}
APPS = {"spotify": "Spotify", "whatsapp": "WhatsApp", "notif": "Pusat Notifikasi", "calendar": "Kalender macOS",
        "notes": "Notes", "apple_reminders": "Apple Reminders", "internet": "Internet (DuckDuckGo, Wikipedia)",
        "claude": "Claude Code", "screen": "Layar Mac", "vision": "Model gambar lokal", "apps": "Aplikasi di Mac",
        "terminal": "Terminal", "files": "File di Mac", "whisper": "Whisper (pendengaran)",
        "say": "Suara Damayanti", "model": "Model bahasa lokal"}
USES = [  # (which tools, apps / knowledge sources they use)
    (r"^spotify_", ["app:spotify"]), (r"^sing_song$", ["app:say"]), (r"^whatsapp_", ["app:whatsapp"]),
    (r"^read_notifications$", ["app:notif"]), (r"^calendar_", ["app:calendar"]), (r"^create_note$", ["app:notes"]),
    (r"^create_reminder$", ["app:apple_reminders"]), (r"^(web_search|read_webpage)$", ["app:internet"]),
    (r"^(delegate_to_claude|code_job_status|improve_self)$", ["app:claude"]),
    (r"^(read_screen|screen_press|screen_scroll|app_search)$", ["app:screen"]),
    (r"^look_at_screen$", ["app:screen", "app:vision"]),
    (r"^(open_app|quit_app|app_action|app_menus?|app_shortcut|app_type)$", ["app:apps"]),
    (r"^run_shell$", ["app:terminal"]),
    (r"^(read_file|list_folder|search_files|file_info|create_file|append_file|make_folder|move_path|delete_path|"
     r"open_path)$", ["app:files"]),
    (r"reminder$", ["src:reminders"]), (r"^(add_task|list_tasks|complete_task)$", ["src:tasks"]),
    (r"^search_knowledge$", ["src:notion", "src:projects"]), (r"^read_notion_page$", ["src:notion"]),
    (r"^(project_info|list_projects|read_code|edit_file|undo_code_change|delegate_to_claude)$", ["src:projects"]),
    (r"_self$", ["self:project"]), (r"^debt_", ["src:ledger"]),
    (r"^knowledge_graph$", ["src:memory", "src:reminders", "src:tasks", "src:notion", "src:projects", "src:ledger"]),
]
SOURCES = {"memory": "Ingatan tentang Master", "reminders": "Daftar pengingat", "tasks": "Daftar tugas",
           "notion": "Notion", "projects": "Project di Mac", "ledger": "Catatan hutang piutang"}

# ---- what projects are built with -----------------------------------------------------------------------------
LANG_EXT = {"py": "Python", "ipynb": "Jupyter Notebook", "ts": "TypeScript", "tsx": "TypeScript", "js": "JavaScript",
            "jsx": "JavaScript", "mjs": "JavaScript", "cjs": "JavaScript", "sql": "SQL", "gs": "Google Apps Script",
            "liquid": "Shopify Liquid", "lua": "Luau", "luau": "Luau", "swift": "Swift", "go": "Go", "rs": "Rust",
            "php": "PHP", "java": "Java", "kt": "Kotlin", "rb": "Ruby", "cs": "C#", "dart": "Dart", "vue": "Vue",
            "svelte": "Svelte"}
FILE_TECH = [  # (file name / path pattern, technology)
    (r"(^|/)(dockerfile|docker-compose\.ya?ml|compose\.ya?ml)$", "Docker"), (r"(^|/)default\.project\.json$", "Roblox"),
    (r"(^|/)vercel\.json$", "Vercel"), (r"(^|/)netlify\.toml$", "Netlify"), (r"(^|/)firebase\.json$", "Firebase"),
    (r"(^|/)\.github/workflows/", "GitHub Actions"), (r"nginx[^/]*\.conf$|/nginx/", "Nginx"),
    (r"(^|/)tailwind\.config\.", "Tailwind CSS"), (r"(^|/)vite\.config\.", "Vite"), (r"(^|/)next\.config\.", "Next.js"),
    (r"(^|/)alembic\.ini$", "Alembic"), (r"(^|/)appsscript\.json$", "Google Apps Script"),
    (r"(^|/)(pytest\.ini|conftest\.py)$", "pytest"), (r"(^|/)playwright\.config\.", "Playwright"),
    (r"\.tsx$|\.jsx$", "React"),
]
DEP_TECH = {  # package name in package.json / requirements / pyproject -> technology
    "fastapi": "FastAPI", "flask": "Flask", "django": "Django", "sqlalchemy": "SQLAlchemy", "pydantic": "Pydantic",
    "pandas": "pandas", "numpy": "NumPy", "openpyxl": "openpyxl (Excel)", "xlsxwriter": "openpyxl (Excel)",
    "streamlit": "Streamlit", "playwright": "Playwright", "@playwright/test": "Playwright", "selenium": "Selenium",
    "pytest": "pytest", "celery": "Celery", "redis": "Redis", "psycopg": "PostgreSQL", "psycopg2": "PostgreSQL",
    "psycopg2-binary": "PostgreSQL", "asyncpg": "PostgreSQL", "pg": "PostgreSQL", "alembic": "Alembic",
    "pytesseract": "OCR (Tesseract)", "easyocr": "OCR (Tesseract)", "opencv-python": "OpenCV",
    "opencv-python-headless": "OpenCV", "scikit-learn": "scikit-learn", "torch": "PyTorch", "gspread": "Google Sheets",
    "google-api-python-client": "Google API", "googleapis": "Google API", "shopifyapi": "Shopify",
    "@shopify/shopify-api": "Shopify", "boto3": "AWS", "anthropic": "Claude API", "@anthropic-ai/sdk": "Claude API",
    "openai": "OpenAI API", "httpx": "httpx", "jinja2": "Jinja", "uvicorn": "FastAPI", "pyobjc": "PyObjC (macOS)",
    "faster-whisper": "Whisper (pendengaran)", "react": "React", "next": "Next.js", "vue": "Vue", "svelte": "Svelte",
    "vite": "Vite", "tailwindcss": "Tailwind CSS", "express": "Express", "typescript": "TypeScript",
    "@tanstack/react-query": "TanStack Query", "recharts": "Recharts", "chart.js": "Chart.js", "d3": "D3",
    "prisma": "Prisma", "@prisma/client": "Prisma", "electron": "Electron", "three": "Three.js",
    "socket.io": "Socket.IO", "zustand": "Zustand", "firebase": "Firebase", "@supabase/supabase-js": "Supabase",
    "react-router-dom": "React Router", "react-router": "React Router", "@mui/material": "MUI", "antd": "Ant Design",
    "vitest": "Vitest", "jest": "Jest", "leaflet": "Leaflet", "dexie": "IndexedDB (Dexie)", "xlsx": "SheetJS (Excel)",
    "exceljs": "SheetJS (Excel)", "telegraf": "Telegram", "python-telegram-bot": "Telegram", "aiogram": "Telegram",
}
MENTION_TECH = {  # distinctive names counted when at least 2 files of a project mention them
    "fastapi": "FastAPI", "flask": "Flask", "django": "Django", "sqlalchemy": "SQLAlchemy", "pandas": "pandas",
    "streamlit": "Streamlit", "postgresql": "PostgreSQL", "sqlite": "SQLite", "mysql": "MySQL", "redis": "Redis",
    "docker": "Docker", "nginx": "Nginx", "shopify": "Shopify", "telegram": "Telegram", "whatsapp": "WhatsApp",
    "spotify": "Spotify", "notion": "Notion", "gspread": "Google Sheets", "google sheets": "Google Sheets",
    "tesseract": "OCR (Tesseract)", "playwright": "Playwright", "selenium": "Selenium", "metabase": "Metabase",
    "bigquery": "BigQuery", "supabase": "Supabase", "firebase": "Firebase", "dropbox": "Dropbox",
    "llama.cpp": "Model bahasa lokal", "claude code": "Claude Code", "roblox": "Roblox", "obsidian": "Obsidian",
}
IMPORT_TECH = {  # module imported in source code (Python import / JS import or require) -> technology
    "fastapi": "FastAPI", "uvicorn": "FastAPI", "flask": "Flask", "django": "Django", "sqlalchemy": "SQLAlchemy",
    "pandas": "pandas", "numpy": "NumPy", "pydantic": "Pydantic", "streamlit": "Streamlit", "gspread": "Google Sheets",
    "playwright": "Playwright", "selenium": "Selenium", "pytesseract": "OCR (Tesseract)", "sqlite3": "SQLite",
    "psycopg2": "PostgreSQL", "psycopg": "PostgreSQL", "asyncpg": "PostgreSQL", "redis": "Redis",
    "openpyxl": "openpyxl (Excel)", "anthropic": "Claude API", "openai": "OpenAI API", "telegram": "Telegram",
    "react": "React", "express": "Express", "firebase": "Firebase", "supabase": "Supabase", "objc": "PyObjC (macOS)",
    "AppKit": "PyObjC (macOS)", "sherpa_onnx": "sherpa-onnx", "faster_whisper": "Whisper (pendengaran)",
    "mlx_whisper": "Whisper (pendengaran)", "pywhispercpp": "Whisper (pendengaran)", "httpx": "httpx",
    "recharts": "Recharts", "leaflet": "Leaflet", "xlsx": "SheetJS (Excel)", "dexie": "IndexedDB (Dexie)",
}
TECH_IS = {"Spotify": "app:spotify", "WhatsApp": "app:whatsapp", "Notion": "src:notion", "Claude Code": "app:claude",
           "Whisper (pendengaran)": "app:whisper", "Model bahasa lokal": "app:model"}
README_SKIP = re.compile(r"^(#|!\[|\[!\[|<|```|\||-{3,}|=+$)")


def _norm(s: str) -> str:
    return " ".join(re.sub(r"[^0-9a-zà-ÿ]+", " ", (s or "").lower()).split())


def _slug(s: str) -> str:
    return _norm(s).replace(" ", "-")


def _short(text: str, n: int = 48) -> str:
    t = " ".join((text or "").split())
    return t if len(t) <= n else t[:n - 1].rstrip() + "…"


def _contains(hay: str, needle: str) -> bool:
    return bool(needle) and f" {needle} " in f" {hay} "


def _deps(name: str, text: str) -> set[str]:
    """Package names from a manifest's text."""
    out: set[str] = set()
    low = name.lower()
    if low == "package.json":
        try:
            data = json.loads(text)
            for k in ("dependencies", "devDependencies", "peerDependencies"):
                out |= {d.lower() for d in (data.get(k) or {})}
            return out
        except (ValueError, AttributeError):
            return {m.lower() for m in re.findall(r'"(@?[\w./-]+)"\s*:\s*"[\^~>=<*]?\d', text)}
    if low.startswith("requirements") and low.endswith(".txt"):
        for line in text.splitlines():
            m = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9_.\-]*)", line)
            if m and not line.lstrip().startswith(("#", "-")):
                out.add(m.group(1).lower())
        return out
    if low == "pyproject.toml":
        return {m.lower() for m in re.findall(r'"([A-Za-z][A-Za-z0-9_.\-]*)(?:\[[^\]]*\])?\s*(?:[<>=~!;][^"]*)?"', text)}
    return out


_FACTS: dict[str, tuple[tuple, dict]] = {}


def project_facts(index, names: list[str]) -> dict[str, dict]:
    """{project: {"files": n, "tech": {technology: why}, "mentions": {technology: why}, "about": text}} from the
    local index (cached until the next project sync). "tech" has evidence (a manifest, file type, or source code
    naming it); "mentions" are only named in docs/config, so the map says "menyebut", not "memakai"."""
    key = (index.meta("synced_projects"), tuple(names), index.count("project"))
    hit = _FACTS.get(str(index.path))
    if hit and hit[0] == key:
        return hit[1]
    facts = {n: {"files": 0, "tech": {}, "mentions": {}, "about": ""} for n in names}
    langs: dict[str, Counter] = {n: Counter() for n in names}
    for doc_id, _title, loc, proj, _stamp in index.listing("project"):
        if proj not in facts:
            continue
        if doc_id.startswith("project:"):
            facts[proj]["about"] = _about(index.text(doc_id))
            continue
        facts[proj]["files"] += 1
        rel = loc.lower()
        ext = rel.rsplit(".", 1)[-1] if "." in rel.rsplit("/", 1)[-1] else ""
        if "node_modules/" in rel or "/dist/" in rel:
            continue
        if ext in LANG_EXT:
            langs[proj][LANG_EXT[ext]] += 1
        for pat, tech in FILE_TECH:
            if re.search(pat, rel):
                facts[proj]["tech"].setdefault(tech, "file " + rel.rsplit("/", 1)[-1])
        base = rel.rsplit("/", 1)[-1]
        if base in ("package.json", "pyproject.toml") or (base.startswith("requirements") and base.endswith(".txt")):
            for dep in _deps(base, index.text(doc_id)):
                tech = DEP_TECH.get(dep) or (DEP_TECH.get(dep.split("[")[0]) if "[" in dep else None)
                if not tech and dep.startswith("pyobjc"):
                    tech = "PyObjC (macOS)"
                if tech:
                    facts[proj]["tech"].setdefault(tech, f"{base}: {dep}")
    for proj, c in langs.items():
        if not c:
            continue
        top = c.most_common(1)[0][0]
        for lang, n in c.items():
            if n >= 3 or lang == top:
                facts[proj]["tech"].setdefault(lang, f"{n} file")
    for mod, tech in IMPORT_TECH.items():
        py = re.compile(rf"^\s*(?:from|import)\s+{re.escape(mod)}\b", re.M)
        js = re.compile(rf"""(?:\bfrom\s+|\brequire\(\s*|\bimport\s*\(?\s*)['"]{re.escape(mod)}(?:/[^'"]*)?['"]""")
        seen: Counter = Counter()
        for proj, loc, body in index.code_mentioning(mod):
            if proj in facts and tech not in facts[proj]["tech"] and (py if loc.endswith(".py") else js).search(body):
                seen[proj] += 1
                if seen[proj] == 1:
                    facts[proj]["tech"][tech] = "import di " + loc.rsplit("/", 1)[-1]
    for word, tech in MENTION_TECH.items():
        for proj, (n, _in_code) in index.docs_mentioning(word).items():
            if proj not in facts or tech in facts[proj]["tech"]:
                continue
            if n >= 2:
                facts[proj]["mentions"][tech] = f"disebut di {n} file"
    _FACTS[str(index.path)] = (key, facts)
    return facts


def _about(overview: str) -> str:
    m = re.search(r"^Deskripsi \([^)]*\): (.+)$", overview, re.M)
    if m:
        return _short(m.group(1), 200)
    readme = overview.split("README:", 1)[1] if "README:" in overview else ""
    for line in readme.splitlines():
        line = line.strip()
        if len(line) >= 20 and not README_SKIP.match(line):
            return _short(re.sub(r"[*_`]", "", line), 200)
    return ""


# ---- the graph -------------------------------------------------------------------------------------------------
class Graph:
    def __init__(self):
        self.nodes: dict[str, dict] = {}
        self.edges: list[dict] = []
        self._keys: set[tuple] = set()
        self._adj: dict[str, list[tuple[str, str, bool]]] | None = None

    def node(self, nid: str, type_: str, label: str, detail: str = "", **extra) -> str:
        if nid not in self.nodes:
            self.nodes[nid] = {"id": nid, "type": type_, "cat": CATEGORY.get(type_, "personal"), "label": label,
                               "detail": detail, **extra}
            self._adj = None
        return nid

    def edge(self, a: str, b: str, rel: str):
        if a in self.nodes and b in self.nodes and a != b and (a, b) not in self._keys and (b, a) not in self._keys:
            self._keys.add((a, b))
            self.edges.append({"source": a, "target": b, "rel": rel})
            self._adj = None

    # ---- reading it --------------------------------------------------------------------------------------------
    @property
    def adj(self) -> dict[str, list[tuple[str, str, bool]]]:
        """node -> [(other node, relation, True if the link goes out of node)]."""
        if self._adj is None:
            self._adj = {n: [] for n in self.nodes}
            for e in self.edges:
                self._adj[e["source"]].append((e["target"], e["rel"], True))
                self._adj[e["target"]].append((e["source"], e["rel"], False))
        return self._adj

    def degree(self, nid: str) -> int:
        return len(self.adj.get(nid, ()))

    def to_json(self) -> dict:
        counts = Counter(n["type"] for n in self.nodes.values())
        for n in self.nodes.values():
            n["degree"] = self.degree(n["id"])
        return {"nodes": list(self.nodes.values()), "edges": self.edges, "counts": dict(counts),
                "types": TYPE_LABEL, "built": dt.datetime.now().isoformat(timespec="seconds")}

    def find(self, query: str) -> dict | None:
        q = _norm(re.sub(r"^\s*(?:project|projek|proyek|teknologi|aplikasi|kemampuan|skill|orang|topik|halaman|"
                         r"database)\s+", "", query or "", flags=re.I))
        if not q:
            return None
        nodes = list(self.nodes.values())
        exact = [n for n in nodes if _norm(n["label"]) == q or n["id"].split(":", 1)[-1] == q.replace(" ", "_")
                 or _norm(n.get("name", "")) == q]
        if exact:
            return max(exact, key=lambda n: self.degree(n["id"]))
        inside = [n for n in nodes if _contains(_norm(n["label"]), q) or
                  (len(_norm(n["label"])) >= 4 and _contains(q, _norm(n["label"])))]
        if inside:
            return max(inside, key=lambda n: (n["type"] not in ("memory", "page", "task", "reminder"),
                                              self.degree(n["id"]), -len(n["label"])))
        labels = {_norm(n["label"]): n for n in nodes}
        close = difflib.get_close_matches(q, list(labels), n=1, cutoff=0.75)
        return labels[close[0]] if close else None

    def path(self, a: str, b: str) -> list[str] | None:
        """The shortest chain from a to b, avoiding the two hubs and the big containers if it can."""
        busy = {n for n, d in self.nodes.items() if d["type"] in ("inem", "master", "source", "group")}
        for blocked in (busy - {a, b}, set()):
            prev, todo = {a: None}, deque([a])
            while todo:
                cur = todo.popleft()
                if cur == b:
                    out = [b]
                    while prev[out[-1]] is not None:
                        out.append(prev[out[-1]])
                    return out[::-1]
                for nxt, _rel, _out in self.adj[cur]:
                    if nxt not in prev and nxt not in blocked:
                        prev[nxt] = cur
                        todo.append(nxt)
        return None

    def _rel(self, a: str, b: str) -> str:
        for nxt, rel, out in self.adj[a]:
            if nxt == b:
                return rel if out else INVERSE.get(rel, rel)
        return "terhubung dengan"

    def _name(self, nid: str) -> str:
        n = self.nodes[nid]
        return f"{n['label']}" + (f" ({TYPE_LABEL[n['type']].lower()})" if n["type"] in ("memory", "task", "reminder",
                                                                                           "page", "topic") else "")

    def summary(self) -> str:
        c = Counter(n["type"] for n in self.nodes.values())
        parts = [f"{c[t]} {TYPE_LABEL[t].lower()}" for t in TYPE_LABEL if c.get(t) and t not in ("inem", "master")]
        top = sorted((n for n in self.nodes.values() if n["type"] in ("tech", "app", "project", "person", "topic")),
                     key=lambda n: -self.degree(n["id"]))[:8]
        return (f"OK: peta pengetahuan Inem berisi {len(self.nodes)} simpul dan {len(self.edges)} hubungan: "
                + ", ".join(parts) + ". Paling banyak terhubung: "
                + ", ".join(f"{n['label']} ({self.degree(n['id'])})" for n in top) + ".")

    def describe(self, topic: str = "", other: str = "", per_group: int = 12) -> str:
        if not (topic or "").strip():
            return self.summary()
        a = self.find(topic)
        if a is None:
            ex = [n["label"] for n in sorted(self.nodes.values(), key=lambda n: -self.degree(n["id"]))
                  if n["type"] in ("project", "tech", "app", "person")][:8]
            return f"ERROR: '{topic}' tidak ada di peta pengetahuan Inem. Contoh yang ada: {', '.join(ex)}"
        if (other or "").strip():
            b = self.find(other)
            if b is None:
                return f"ERROR: '{other}' tidak ada di peta pengetahuan Inem"
            return self._between(a, b)
        aid = a["id"]
        lines = [f"OK: {a['label']} ({TYPE_LABEL[a['type']]})" + (f": {a['detail']}" if a.get("detail") else "")]
        groups: dict[str, list[str]] = {}
        for nxt, rel, out in sorted(self.adj[aid], key=lambda x: -self.degree(x[0])):
            groups.setdefault(rel if out else INVERSE.get(rel, rel), []).append(self._name(nxt))
        for rel, names in groups.items():
            more = f" (+{len(names) - per_group} lainnya)" if len(names) > per_group else ""
            lines.append(f"- {rel}: {', '.join(names[:per_group])}{more}")
        if a["type"] in ("project", "person", "topic"):  # what else shares its links
            mine = {n for n, _r, _o in self.adj[aid] if self.nodes[n]["type"] in ("tech", "app", "topic", "person",
                                                                                 "project", "database", "page")}
            similar = Counter()
            for n in mine:
                for o, _r, _o in self.adj[n]:
                    if o != aid and self.nodes[o]["type"] == a["type"]:
                        similar[o] += 1
            if similar:
                lines.append(f"- {TYPE_LABEL[a['type']].lower()} yang mirip: " + ", ".join(
                    f"{self.nodes[o]['label']} ({k} kesamaan)" for o, k in similar.most_common(6)))
        return "\n".join(lines)

    def _between(self, a: dict, b: dict) -> str:
        na = {n for n, _r, _o in self.adj[a["id"]]}
        nb = {n for n, _r, _o in self.adj[b["id"]]}
        shared = [self.nodes[n]["label"] for n in sorted(na & nb, key=lambda n: -self.degree(n))
                  if self.nodes[n]["type"] not in ("inem", "master")]
        out = [f"OK: hubungan {a['label']} ({TYPE_LABEL[a['type']]}) dan {b['label']} ({TYPE_LABEL[b['type']]}):"]
        if b["id"] in na:
            out.append(f"- langsung: {a['label']} {self._rel(a['id'], b['id'])} {b['label']}")
        if shared:
            out.append(f"- sama-sama terhubung dengan: {', '.join(shared[:15])}")
        p = self.path(a["id"], b["id"])
        if p and len(p) > 2 and not shared:
            steps = [self.nodes[p[0]]["label"]]
            for x, y in zip(p, p[1:]):
                steps.append(f"{self._rel(x, y)} {self.nodes[y]['label']}")
            out.append("- jalurnya: " + " → ".join(steps))
        if len(out) == 1:
            out.append("- tidak ada hubungan yang Inem tahu")
        return "\n".join(out)


# ---- building it -----------------------------------------------------------------------------------------------
def build_graph(k: dict, kb=None, ledger: dict | None = None, features: dict | None = None,
                self_project: str = "") -> Graph:
    """k = Engine.knowledge(); kb = the Notion + projects index (or None); ledger = ledger_view() (or None)."""
    g = Graph()
    features = features or {}
    st = k.get("status") or {}
    g.node("inem", "inem", "Inem", "Asisten pribadi Master, jalan lokal di Mac ini")
    g.node("master", "master", "Master", "Yang Inem layani")
    g.edge("inem", "master", "melayani")

    # what Inem knows: the containers, under Master
    have = {"memory": k.get("memories") is not None, "reminders": k.get("reminders") is not None,
            "tasks": k.get("tasks") is not None, "ledger": ledger is not None,
            "notion": bool(st.get("notion")), "projects": kb is not None}
    for sid, label in SOURCES.items():
        if not have[sid]:
            continue
        detail = {"tasks": (k.get("tasks") or {}).get("vault", ""), "notion": st.get("notion") or "",
                  "projects": st.get("knowledge") or ""}.get(sid, "")
        g.node(f"src:{sid}", "source", label, detail)
        g.edge("master", f"src:{sid}", "punya")

    # what Inem can do
    tools = k.get("tools") or []
    for t in tools:
        name = t["name"]
        gid, glabel = next(((i, lab) for i, lab, pat in GROUPS if re.search(pat, name)), ("other", "Lainnya"))
        g.node(f"group:{gid}", "group", glabel)
        g.edge("inem", f"group:{gid}", "bisa")
        g.node(f"skill:{name}", "skill", SKILL_LABEL.get(name) or _short(re.split(r"[.:(]", t["description"])[0], 40),
               t["description"], name=name, action=bool(t.get("action")))
        g.edge(f"group:{gid}", f"skill:{name}", "termasuk")
    builtin = []
    if features.get("memory"):
        builtin.append(("memory", "Mengingat tentang Master", "know", "Menyimpan hal yang Master minta diingat "
                        "atau yang Inem simpulkan dari obrolan", ["src:memory"], True))
    builtin += [("listen", "Mendengar Master", "voice", "Wake word 'Mbak Inem', suara diubah jadi teks di Mac ini",
                 ["app:whisper"], False),
                ("speak", "Berbicara", "voice", "Menjawab dengan suara", ["app:say"], False),
                ("think", "Berpikir dan menjawab", "voice", "Model bahasa yang jalan lokal", ["app:model"], False)]
    if features.get("voice_id") and features.get("voice_id") != "off":
        builtin.append(("voice_id", "Mengenali suara Master", "voice", "Suara orang lain dan TV diabaikan",
                        ["master"], False))
    if features.get("briefing"):
        builtin.append(("briefing", "Briefing pagi", "time", "Cuaca, jadwal, tugas, pengingat, dan pesan saat pagi",
                        ["app:calendar", "src:tasks", "src:reminders", "app:notif", "app:internet"], False))
    if features.get("lyrics"):
        builtin.append(("lyrics", "Lirik lagu", "music", "Jendela lirik lagu yang sedang diputar",
                        ["app:spotify", "app:internet"], False))
    for fid, label, gid, detail, uses, _act in builtin:
        glabel = next(lab for i, lab, _p in GROUPS if i == gid)
        g.node(f"group:{gid}", "group", glabel)
        g.edge("inem", f"group:{gid}", "bisa")
        g.node(f"feat:{fid}", "skill", label, detail, name=fid, builtin=True)
        g.edge(f"group:{gid}", f"feat:{fid}", "termasuk")
    used: dict[str, list[tuple[str, str]]] = {}
    for t in tools:
        for pat, targets in USES:
            if re.search(pat, t["name"]):
                for tgt in targets:
                    used.setdefault(tgt, []).append((f"skill:{t['name']}", "mengubah" if t.get("action") else "membaca"))
    for fid, _l, _g, _d, uses, _a in builtin:
        for tgt in uses:
            used.setdefault(tgt, []).append((f"feat:{fid}", "memakai"))
    for tgt, users in used.items():
        if tgt.startswith("app:") and tgt[4:] in APPS:
            g.node(tgt, "app", APPS[tgt[4:]])
        for sid, rel in users:
            if tgt.startswith("src:"):
                g.edge(sid, tgt, rel)
            elif tgt == "self:project":
                pass  # linked below, once the projects exist
            else:
                g.edge(sid, tgt, "memakai" if tgt != "master" else "mengenali")

    # projects and what they are built with
    names = kb.project_names() if kb is not None else []
    if names:
        facts = project_facts(kb.index, names)
        for name in names:
            f = facts.get(name, {"files": 0, "tech": {}, "mentions": {}, "about": ""})
            pid = g.node(f"project:{name}", "project", name, f["about"], files=f["files"])
            g.edge("src:projects", pid, "berisi")
            for rel, found in (("memakai", f["tech"]), ("menyebut", f.get("mentions", {}))):
                for tech in sorted(found):
                    tid = TECH_IS.get(tech)
                    if tid is None or tid not in g.nodes:
                        tid = g.node(f"tech:{_slug(tech)}", "tech", tech)
                    g.edge(pid, tid, rel)
        if self_project and f"project:{self_project}" in g.nodes:
            g.edge(f"project:{self_project}", "inem", "kode Inem sendiri")
            for sid, _rel in used.get("self:project", []):
                g.edge(sid, f"project:{self_project}", "mengubah")

    # Notion: databases and their pages (the newest few of each, so the map stays readable)
    if kb is not None and "src:notion" in g.nodes:
        pages = sorted(kb.index.listing("notion"), key=lambda r: r[4], reverse=True)
        per: Counter = Counter()
        for doc_id, title, url, db, _stamp in pages:
            parent = "src:notion"
            if db:
                parent = g.node(f"db:{_slug(db)}", "database", db)
                g.edge("src:notion", parent, "berisi")
            per[parent] += 1
            if per[parent] <= (12 if db else 20):
                g.node(f"page:{doc_id.split(':', 1)[-1]}", "page", _short(title, 50), title, url=url)
                g.edge(parent, f"page:{doc_id.split(':', 1)[-1]}", "berisi")
        for nid, n in per.items():
            if nid != "src:notion" and n > 12:
                g.nodes[nid]["detail"] = f"{n} halaman (12 terbaru ditampilkan)"

    # hutang piutang: one node per person
    for p in (ledger or {}).get("people", []):
        pid = g.node(f"person:{_slug(p['key'])}", "person", p["name"],
                     p["text"] + (f", jatuh tempo {p['when']}" if p.get("when") else ""), balance=p["balance"],
                     late=p.get("late", False), name=p["key"])
        rel = "berhutang ke Master" if p["balance"] > 0 else "dihutangi Master" if p["balance"] < 0 else "lunas"
        g.edge("src:ledger", pid, "berisi")
        g.nodes[pid]["rel"] = rel

    # personal notes: memories, reminders, tasks; linked to what they name
    items: list[tuple[str, str]] = []
    for m in k.get("memories") or []:
        items.append((g.node(f"mem:{m['id']}", "memory", _short(m["content"]), m["content"], source=m.get("source")),
                      m["content"]))
        g.edge("src:memory", f"mem:{m['id']}", "berisi")
    for r in k.get("reminders") or []:
        items.append((g.node(f"rem:{r['id']}", "reminder", _short(r["text"]), f"{r['text']} ({r['when']})",
                             late=r.get("late", False)), r["text"]))
        g.edge("src:reminders", f"rem:{r['id']}", "berisi")
    for i, t in enumerate((k.get("tasks") or {}).get("items") or []):
        when = (t.get("when") or "") + (f" jam {t['time']}" if t.get("time") else "")
        items.append((g.node(f"task:{i}", "task", _short(t["text"]), t["text"] + (f" ({when})" if when else ""),
                             late=t.get("late", False)), t["text"]))
        g.edge("src:tasks", f"task:{i}", "berisi")
    for p in (ledger or {}).get("people", []):
        notes = " ".join(e["note"] for e in p.get("entries", []) if e.get("note"))
        if notes:
            items.append((f"person:{_slug(p['key'])}", notes))

    targets = [(n["id"], _norm(n["label"])) for n in g.nodes.values()
               if n["type"] in ("project", "tech", "app", "database") and len(_norm(n["label"])) >= 3]
    targets += [(n["id"], _norm(n.get("name") or n["label"])) for n in g.nodes.values() if n["type"] == "person"]
    targets += [(n["id"], _norm(n["detail"])) for n in g.nodes.values()
                if n["type"] == "page" and len(_norm(n["detail"])) >= 5]
    words: dict[str, set[str]] = {}
    for iid, text in items:
        t, named = _norm(text), set()
        for tid, label in targets:
            if tid != iid and _contains(t, label):
                g.edge(iid, tid, "menyebut")
                named |= set(label.split())  # "project shop" links to the project, not to a topic "shop"
        for w in terms(text, limit=40):
            if len(w) >= 4 and not w.isdigit() and w not in named:
                words.setdefault(w, set()).add(iid)
    for w, ids in sorted(words.items(), key=lambda x: -len(x[1]))[:25]:
        if len(ids) < 2:
            break
        tid = g.node(f"topic:{w}", "topic", w, f"disebut di {len(ids)} catatan")
        for iid in ids:
            g.edge(iid, tid, "tentang")
    return g
