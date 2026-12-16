from .base import Plan, Tool, ToolRegistry
from .policy import PathPolicy, ToolDenied


def build_registry(cfg) -> ToolRegistry | None:
    tcfg = getattr(cfg, "tools", None)
    if not tcfg or not getattr(tcfg, "enabled", False):
        return None
    from .apps import make_app_tools
    from .files import make_file_tools
    policy = PathPolicy(tcfg)
    reg = ToolRegistry()
    reg.add(*make_file_tools(policy, int(getattr(tcfg, "max_read_chars", 6000))), *make_app_tools(policy, tcfg))
    reg.policy = policy
    return reg
