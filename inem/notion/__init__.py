"""Master's Notion: tasks, reminders and pages, through an internal connection token."""
from __future__ import annotations

from .api import NotionAPI, NotionError, NotSetUp


def build_notion(cfg, http=None):
    """(api, tasks) when notion.enabled, else (None, None). Works without a token too: tools then say how to
    connect Notion instead of failing silently."""
    ncfg = getattr(cfg, "notion", None)
    if ncfg is None or not getattr(ncfg, "enabled", False):
        return None, None
    from ..config import expand
    from .tasks import NotionTasks
    api = NotionAPI(expand(getattr(ncfg, "token_file", "data/notion_token.json")), http=http,
                    version=str(getattr(ncfg, "version", "") or "2026-12-01"))
    return api, NotionTasks(api, ncfg)


__all__ = ["NotionAPI", "NotionError", "NotSetUp", "build_notion"]
