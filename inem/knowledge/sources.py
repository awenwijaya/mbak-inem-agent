"""What goes into the knowledge index: Notion pages (with their database columns) and project files.

Both syncs are incremental: a page whose last edit time (a file whose mtime/size) is unchanged is not read
again, and what disappeared (unshared/deleted page, deleted file) is removed from the index.
"""
from __future__ import annotations

import logging
import os
import re
import subprocess
from pathlib import Path

from ..notion.api import NotionError, plain, title_of

log = logging.getLogger(__name__)

TEXT_EXT = {
    ".md", ".markdown", ".txt", ".rst", ".org", ".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".vue",
    ".svelte", ".json", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf", ".html", ".htm", ".css", ".scss", ".sql",
    ".sh", ".zsh", ".bash", ".csv", ".tsv", ".gs", ".php", ".rb", ".go", ".rs", ".java", ".kt", ".swift", ".c", ".h",
    ".cpp", ".cs", ".xml", ".graphql", ".prisma", ".liquid", ".ipynb",
}
TEXT_NAMES = {"Dockerfile", "Makefile", "Procfile", "README", "LICENSE", "TODO", "CHANGELOG"}
SKIP_DIRS = {
    ".git", "node_modules", ".venv", "venv", "env", "__pycache__", "dist", "build", ".next", ".nuxt", ".cache",
    "coverage", ".idea", ".vscode", "target", "vendor", ".pytest_cache", ".mypy_cache", "site-packages",
    "bower_components", ".turbo", "out", ".svelte-kit", ".parcel-cache", ".expo", "Pods", ".gradle",
}
SKIP_NAMES = re.compile(r"(?:^(?:package-lock\.json|yarn\.lock|pnpm-lock\.yaml|poetry\.lock|uv\.lock|"
                        r"Cargo\.lock|composer\.lock|Gemfile\.lock)$|\.min\.(?:js|css)$|\.map$)")
README_RE = re.compile(r"^readme(?:\.\w+)?$", re.I)


# ---- Notion -------------------------------------------------------------------------------------------------
def prop_text(p: dict) -> str:
    t = p.get("type")
    v = p.get(t)
    if v is None:
        return ""
    if t in ("title", "rich_text"):
        return plain(v)
    if t in ("select", "status"):
        return v.get("name", "") if isinstance(v, dict) else ""
    if t == "multi_select":
        return ", ".join(o.get("name", "") for o in v)
    if t == "date":
        return v.get("start", "") + (f" s/d {v['end']}" if v.get("end") else "")
    if t == "checkbox":
        return "ya" if v else "tidak"
    if t in ("number", "url", "email", "phone_number", "created_time", "last_edited_time"):
        return str(v)
    if t == "people":
        return ", ".join(str(x.get("name") or "") for x in v if x.get("name"))
    if t in ("created_by", "last_edited_by"):
        return str(v.get("name") or "")
    if t == "files":
        return ", ".join(f.get("name", "") for f in v)
    if t == "unique_id":
        return f"{v.get('prefix') or ''}{'-' if v.get('prefix') else ''}{v.get('number', '')}"
    if t == "formula":
        ft = v.get("type")
        x = v.get(ft)
        return (x.get("start", "") if isinstance(x, dict) else str(x)) if x is not None else ""
    if t == "relation":
        return f"{len(v)} tautan" if v else ""
    return ""


class NotionSource:
    def __init__(self, api, index, max_pages: int = 2000, max_chars: int = 60000):
        self.api = api
        self.index = index
        self.max_pages = max_pages
        self.max_chars = max_chars

    def _rows(self) -> tuple[dict[str, str], dict[str, str]]:
        """{page id: 'Column: value' lines} for rows of every shared database, {data source id: its name}."""
        rows, names = {}, {}
        for ds in self.api.iter_search(kind="data_source", limit=200):
            dsid = ds.get("id", "")
            try:
                full = self.api.data_source(dsid)
            except NotionError as e:
                log.info("Notion data source %s: %s", dsid, e)
                continue
            names[dsid] = title_of(full) or title_of(ds)
            props = [n for n, p in (full.get("properties") or {}).items()
                     if p.get("type") not in ("rollup", "button", "relation")][:25]
            try:
                for page in self.api.query(dsid, props=props, limit=self.max_pages):
                    lines = [f"{n}: {txt}" for n, p in (page.get("properties") or {}).items()
                             if p.get("type") != "title" and (txt := prop_text(p).strip())]
                    rows[page.get("id", "")] = "\n".join(lines)
            except NotionError as e:
                log.info("Notion rows of %s: %s", names[dsid], e)
        return rows, names

    def sync(self) -> dict:
        rows, names = self._rows()
        seen, read, failed = set(), 0, 0
        for page in self.api.iter_search(kind="page", limit=self.max_pages):
            if page.get("in_trash"):
                continue
            pid = page.get("id", "")
            doc_id = f"notion:{pid}"
            seen.add(doc_id)
            props = rows.get(pid, "")
            stamp = f"{page.get('last_edited_time', '')}|{hash(props) & 0xffffffff:x}"
            if self.index.stamp(doc_id) == stamp:
                continue
            parent = page.get("parent") or {}
            db = names.get(parent.get("data_source_id", ""), "")
            title = title_of(page) or "(tanpa judul)"
            try:
                body = self.api.markdown(pid)[:self.max_chars]
            except NotionError as e:
                failed += 1
                body = ""
                log.info("Notion page %s: %s", title, e)
            text = "\n\n".join(x for x in (props, body) if x.strip())
            self.index.put(doc_id, "notion", title, page.get("url", ""), db, stamp, text)
            read += 1
        gone = self.index.ids("notion") - seen
        self.index.remove(gone)
        return {"pages": len(seen), "read": read, "removed": len(gone), "failed": failed}


# ---- projects ----------------------------------------------------------------------------------------------
def _git(cwd: Path, *args: str, timeout: int = 20) -> str | None:
    try:
        r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout if r.returncode == 0 else None


def is_git(p: Path) -> bool:
    return (p / ".git").exists()


def project_files(root: Path, max_files: int = 4000) -> list[Path]:
    """Text files of a project: git's own list (tracked + new, not ignored) for a repo, else a walk."""
    out: list[Path] = []
    listed = _git(root, "ls-files", "-co", "--exclude-standard", "-z") if is_git(root) else None
    if listed is not None:
        cands = (root / f for f in listed.split("\0") if f)
    else:
        def walk():
            for dirpath, dirs, files in os.walk(root):
                dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.startswith("."))
                for f in sorted(files):
                    yield Path(dirpath) / f
        cands = walk()
    for p in cands:
        rel = p.relative_to(root).parts
        if any(part in SKIP_DIRS for part in rel[:-1]) or SKIP_NAMES.search(p.name):
            continue
        if p.suffix.lower() in TEXT_EXT or p.name in TEXT_NAMES:
            out.append(p)
            if len(out) >= max_files:
                break
    return out


def read_text(p: Path, max_bytes: int) -> str | None:
    try:
        with open(p, "rb") as f:
            raw = f.read(max_bytes)
    except OSError:
        return None
    if b"\0" in raw[:4096]:
        return None
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("latin-1") if p.suffix.lower() in (".csv", ".tsv", ".txt") else None


def project_overview(root: Path, readme_chars: int = 2500) -> str:
    """What a project is and where it stands: README, description, git branch, recent commits, open changes."""
    lines = [f"Project {root.name} ({root})"]
    for name in ("package.json", "pyproject.toml"):
        p = root / name
        txt = read_text(p, 20000) if p.is_file() else None
        if txt:
            m = re.search(r'"?description"?\s*[:=]\s*"([^"]{3,300})"', txt)
            if m:
                lines.append(f"Deskripsi ({name}): {m.group(1)}")
    readme = next((p for p in sorted(root.iterdir()) if p.is_file() and README_RE.match(p.name)), None) \
        if root.is_dir() else None
    if readme:
        txt = (read_text(readme, 200000) or "").strip()
        if txt:
            lines.append(f"README:\n{txt[:readme_chars]}" + (" …" if len(txt) > readme_chars else ""))
    if is_git(root):
        branch = (_git(root, "branch", "--show-current") or "").strip()
        log_ = (_git(root, "log", "-8", "--date=short", "--pretty=format:%ad %s") or "").strip()
        status = (_git(root, "status", "--porcelain") or "").strip()
        lines.append(f"Git: branch {branch or '?'}; " +
                     (f"{len(status.splitlines())} file berubah belum di-commit" if status else "tidak ada perubahan belum di-commit"))
        if log_:
            lines.append("Commit terakhir:\n" + log_)
    else:
        lines.append("Bukan repo git.")
    try:
        top = sorted(p.name + ("/" if p.is_dir() else "") for p in root.iterdir()
                     if not p.name.startswith(".") and p.name not in SKIP_DIRS)
        lines.append("Isi folder: " + ", ".join(top[:40]) + (" …" if len(top) > 40 else ""))
    except OSError:
        pass
    return "\n".join(lines)


class ProjectSource:
    def __init__(self, roots: list[Path], policy, index, max_file_kb: int = 300):
        self.roots = roots
        self.policy = policy
        self.index = index
        self.max_bytes = max_file_kb * 1024

    def projects(self) -> list[Path]:
        out = []
        for r in self.roots:
            try:
                out += sorted(p for p in r.iterdir() if p.is_dir() and not p.name.startswith("."))
            except OSError:
                pass
        return [p for p in out if not self.policy.is_cloud(p)]

    def _ok(self, p: Path) -> bool:
        return not self.policy.is_cloud(p) and not self.policy.is_secret(p)

    def sync(self) -> dict:
        seen, read = set(), 0
        for proj in self.projects():
            files = project_files(proj)
            for f in files:
                if not self._ok(f):
                    continue
                try:
                    st = f.stat()
                except OSError:
                    continue
                doc_id = f"file:{f}"
                seen.add(doc_id)
                stamp = f"{st.st_mtime_ns}:{st.st_size}"
                if self.index.stamp(doc_id) == stamp:
                    continue
                text = read_text(f, self.max_bytes)
                if text is None:
                    continue
                rel = f.relative_to(proj)
                self.index.put(doc_id, "project", f"{proj.name}/{rel}", str(f), proj.name, stamp, text)
                read += 1
            # one overview document per project (README + git), refreshed when anything in it changed
            head = proj / ".git" / "HEAD"
            marks = [p for p in [head, proj / ".git" / "index", *(proj / n for n in os.listdir(proj) if README_RE.match(n))]
                     if p.exists()] if proj.is_dir() else []
            stamp = ":".join(str(p.stat().st_mtime_ns) for p in marks) + f":{len(files)}"
            doc_id = f"project:{proj.name}"
            seen.add(doc_id)
            if self.index.stamp(doc_id) != stamp:
                self.index.put(doc_id, "project", f"Project {proj.name}", str(proj), proj.name, stamp,
                               project_overview(proj))
                read += 1
        for r in self.roots:  # loose files right in the Projects folder
            try:
                loose = sorted(p for p in r.iterdir() if p.is_file() and (p.suffix.lower() in TEXT_EXT))
            except OSError:
                loose = []
            for f in loose:
                if not self._ok(f):
                    continue
                st = f.stat()
                doc_id = f"file:{f}"
                seen.add(doc_id)
                stamp = f"{st.st_mtime_ns}:{st.st_size}"
                if self.index.stamp(doc_id) != stamp and (text := read_text(f, self.max_bytes)) is not None:
                    self.index.put(doc_id, "project", f.name, str(f), "", stamp, text)
                    read += 1
        gone = self.index.ids("project") - seen
        self.index.remove(gone)
        return {"docs": len(seen), "read": read, "removed": len(gone)}
