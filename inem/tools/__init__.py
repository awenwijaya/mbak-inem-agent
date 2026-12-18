from .base import Plan, Tool, ToolRegistry
from .policy import PathPolicy, ToolDenied


def build_registry(cfg, reminders=None, vault_clock=None, spotify=None) -> ToolRegistry | None:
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
    ocfg = getattr(cfg, "obsidian", None)
    reg.vault = None
    if ocfg and getattr(ocfg, "enabled", False):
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
    reg.policy = policy
    return reg
