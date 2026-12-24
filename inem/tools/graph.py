"""Inem's knowledge graph as a tool: what something is linked to, or how two things are related (read-only)."""
from __future__ import annotations

from .base import Tool, params, s


def make_graph_tools(get_graph) -> list[Tool]:
    """get_graph() builds the graph from what Inem has right now (Engine.knowledge_graph)."""
    def run(a):
        return get_graph().describe(str(a.get("topic") or ""), str(a.get("other") or ""))

    return [Tool(
        "knowledge_graph",
        "Peta pengetahuan Inem: apa saja yang terhubung dengan sesuatu (project, teknologi, aplikasi, kemampuan "
        "Inem, orang di catatan hutang, topik di ingatan/tugas), atau hubungan dua hal. Contoh: 'project mana yang "
        "pakai FastAPI?', 'apa hubungan production-tracker dengan to-do-list?', 'apa saja yang kamu tahu tentang "
        "Budi?', 'kamu bisa apa saja soal musik?'. Tanpa topic = ringkasan isi peta.",
        params([], topic=s("hal yang ditanyakan, mis. 'FastAPI', 'production-tracker', 'Spotify', 'Budi'"),
               other=s("hal kedua, HANYA untuk 'apa hubungan A dengan B'")),
        run, action=False)]
