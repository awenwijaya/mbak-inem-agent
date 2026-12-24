import sys
from .base import Plan, Tool, ToolRegistry
from .policy import PathPolicy, ToolDenied


def build_registry(cfg, reminders=None, vault_clock=None, spotify=None, notion=None, llm=None) -> ToolRegistry | None:
    tcfg = getattr(cfg, "tools", None)
    if not tcfg or not getattr(tcfg, "enabled", False):
        return None
    from .apps import make_app_tools
    from .files import make_file_tools
    policy = PathPolicy(tcfg)
    reg = ToolRegistry()
    reg.add(*make_file_tools(policy, int(getattr(tcfg, "max_read_chars", 6000))), *make_app_tools(policy, tcfg))
    acfg = getattr(tcfg, "apps", None)
    reg.apps = None
    if acfg is None or getattr(acfg, "enabled", True):
        from .macapps import AppActions, make_macapp_tools
        reg.apps = AppActions(policy, acfg)
        reg.add(*make_macapp_tools(reg.apps))
    if reminders is not None:
        from .reminders import make_reminder_tools
        reg.add(*make_reminder_tools(reminders))
    lgcfg = getattr(cfg, "ledger", None)
    reg.ledger = None
    if lgcfg is not None and getattr(lgcfg, "enabled", False):  # hutang piutang, local SQLite
        from ..config import expand
        from .ledger import LedgerStore, make_ledger_tools
        reg.ledger = LedgerStore(expand(getattr(lgcfg, "db_path", "data/ledger.db")))
        reg.add(*make_ledger_tools(reg.ledger, reminders, str(getattr(lgcfg, "remind_time", "09:00") or "09:00")))
    napi, ntasks = notion if notion else (None, None)
    reg.notion_tasks = ntasks
    if ntasks is not None:  # Master's tasks + reminders live in Notion (replaces the Obsidian task tools)
        from .notion import make_notion_tools
        reg.add(*make_notion_tools(ntasks, reminders))
    ocfg = getattr(cfg, "obsidian", None)
    reg.vault = None
    if ntasks is None and ocfg and getattr(ocfg, "enabled", False):
        from .obsidian import Vault, find_vault, make_obsidian_tools
        root = find_vault(getattr(ocfg, "vault", "auto"))
        if root and not policy.is_cloud(root):  # a vault in iCloud stays off limits
            kw = {"clock": vault_clock} if vault_clock else {}
            reg.vault = Vault(root, policy, getattr(ocfg, "tasks_file", "Tugas.md"), **kw)
            reg.add(*make_obsidian_tools(reg.vault, reminders))
    ccfg = getattr(cfg, "code", None)
    reg.code = None
    if ccfg and getattr(ccfg, "enabled", False):
        from ..config import expand
        from .code import CodeWorkspace, make_code_tools
        reg.code = CodeWorkspace(ccfg, policy, expand(getattr(ccfg, "data_dir", "data/code_jobs")),
                                 list(getattr(tcfg, "secret_name_patterns", [])))
        reg.add(*make_code_tools(reg.code))
    reg.selfupdate = None
    sucfg = getattr(cfg, "self_update", None)
    if reg.code is not None and reg.code.claude_enabled and sucfg and getattr(sucfg, "enabled", False):
        from ..selfupdate import SelfUpdater, make_self_tools
        reg.selfupdate = SelfUpdater(reg.code, cfg)
        reg.add(*make_self_tools(reg.selfupdate))
    reg.spotify = None
    if spotify is not None:
        from .spotify import make_spotify_tools
        reg.spotify = spotify
        reg.add(*make_spotify_tools(spotify))
    wcfg = getattr(cfg, "web_search", None)
    reg.web = None
    if wcfg is not None and getattr(wcfg, "enabled", False):
        from .web import WebSearch, make_web_tools
        reg.web = WebSearch(wcfg)
        reg.add(*make_web_tools(reg.web))
    scfg = getattr(cfg, "screen", None)
    reg.screen = None
    if scfg is not None and getattr(scfg, "enabled", False):
        from .screen import ScreenReader, make_screen_tools
        reg.screen = ScreenReader(scfg)
        reg.add(*make_screen_tools(reg.screen))
    reg.ui = None
    if reg.screen is not None and getattr(scfg, "apps", True):  # any other app, by what its window shows
        from .onscreen import AppScreen, make_onscreen_tools
        reg.ui = AppScreen(reg.screen, reg.apps, policy, scfg)
        reg.add(*make_onscreen_tools(reg.ui))
    ncfg = getattr(cfg, "notifications", None)
    reg.notifs = None
    if ncfg is not None and getattr(ncfg, "enabled", False) and sys.platform == "darwin":
        from .notifications import NotificationReader, make_notification_tools  # messaging notifications, summed up
        reg.notifs = NotificationReader(snippet_words=int(getattr(ncfg, "snippet_words", 20)),
                                        max_items=int(getattr(ncfg, "max_items", 10)))
        reg.add(*make_notification_tools(reg.notifs))
    lcfg = getattr(cfg, "lyrics", None)
    reg.lyrics = None
    if lcfg is not None and getattr(lcfg, "enabled", False):  # the song playing + its lyrics, in a small window
        from ..music.lyrics import NowPlaying
        reg.lyrics = NowPlaying(auto_show=bool(getattr(lcfg, "auto_show", True)),
                                hide_after_pause_s=float(getattr(lcfg, "hide_after_pause_s", 8)))
    sgcfg = getattr(cfg, "sing", None)
    reg.singer = None
    if sgcfg is not None and getattr(sgcfg, "enabled", False):  # "nyanyi dong": her own voice, set to a melody
        from ..audio.sing import Singer
        from ..config import expand
        from .sing import make_sing_tools
        reg.singer = Singer(cfg.tts.voice, expand(getattr(sgcfg, "cache_dir", "data/songs")),
                            accompany=bool(getattr(sgcfg, "accompaniment", True)))
        reg.add(*make_sing_tools(reg.singer))
    kcfg = getattr(cfg, "knowledge", None)
    reg.knowledge = None
    if kcfg is not None and getattr(kcfg, "enabled", False):  # Notion pages + project files, searched locally
        from ..knowledge import Knowledge
        from .knowledge import make_knowledge_tools
        reg.knowledge = Knowledge(kcfg, policy, napi, getattr(cfg, "notion", None))
        reg.add(*make_knowledge_tools(reg.knowledge))
    vcfg = getattr(cfg, "vision", None)
    reg.vision = None
    if llm is not None and vcfg is not None and getattr(vcfg, "enabled", False) and sys.platform == "darwin" \
            and getattr(getattr(cfg, "llm", None), "mmproj", ""):  # Inem's eyes: a picture of the screen, local
        from .vision import ScreenLook, make_vision_tools
        reg.vision = ScreenLook(llm, getattr(reg.screen, "backend", None), int(getattr(vcfg, "max_side", 1280)),
                                blocked=tuple(getattr(scfg, "blocked_apps", None) or ()) if scfg else ())
        reg.add(*make_vision_tools(reg.vision))
    ccfg = getattr(cfg, "calendar", None)
    reg.calendar = None
    if ccfg is not None and getattr(ccfg, "enabled", False) and sys.platform == "darwin":
        from .mac_calendar import HelperCalendar, find_helper, make_calendar_tools  # macOS Calendar, via its helper
        reg.calendar = HelperCalendar(find_helper(getattr(ccfg, "helper_app", "") or None))
        reg.add(*make_calendar_tools(reg.calendar))
    bcfg = getattr(cfg, "briefing", None)
    reg.briefing = None
    if bcfg is not None and getattr(bcfg, "enabled", False):  # "selamat pagi": weather, calendar, tasks, messages
        from .briefing import Briefing, Weather
        city = str(getattr(bcfg, "city", "") or "").strip()
        reg.briefing = Briefing(
            weather=Weather(city, str(getattr(bcfg, "country", "ID") or "")) if city else None,
            calendar=reg.calendar, reminders=reminders,
            notion=ntasks if getattr(bcfg, "notion", True) else None,
            notifs=reg.notifs if getattr(bcfg, "messages", True) else None)
        reg.briefing_greeting = bool(getattr(bcfg, "on_morning_greeting", True))
    reg.policy = policy
    return reg
