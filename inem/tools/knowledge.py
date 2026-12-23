"""Looking things up about Master: Notion first, then the projects on this Mac (local index, read-only)."""
from __future__ import annotations

from .base import Tool, params, s


def make_knowledge_tools(kb) -> list[Tool]:
    def search(a):
        src = str(a.get("source") or "all").lower()
        return kb.report(a.get("query") or "", None if src in ("all", "semua", "") else src)

    def read_page(a):
        return kb.read_notion(a.get("title") or "")

    def info(a):
        return kb.project_info(a.get("name") or "")

    return [
        Tool("search_knowledge",
             "Cari informasi tentang Master (pekerjaan, catatan, jadwal, klien, order, SOP, isi project) di Notion "
             "Master lalu di project-project di komputer Master. Pakai ini dulu untuk pertanyaan tentang Master; "
             "jangan mengarang.",
             params(["query"], query=s("kata kunci, mis. 'laporan produksi line 7' atau 'meeting klien Desember'"),
                    source={"type": "string", "enum": ["all", "notion", "projects"],
                            "description": "all (default) = Notion lalu project"}),
             search, action=False),
        Tool("read_notion_page", "Baca isi lengkap satu halaman Notion Master berdasarkan judulnya.",
             params(["title"], title=s("judul halaman Notion (boleh sebagian)")), read_page, action=False),
        Tool("project_info",
             "Ringkasan satu project di komputer Master: README, deskripsi, branch git, commit terakhir, perubahan "
             "yang belum di-commit, isi folder.",
             params(["name"], name=s("nama project, mis. 'production-tracker'")), info, action=False),
    ]
