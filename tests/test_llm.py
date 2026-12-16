import pytest
from inem.llm.base import LLMUnavailable
from inem.llm.openai_compat import OpenAICompatBackend, make_backend
from inem.llm.server import build_args


def test_server_down_is_reported(cfg):
    cfg.llm.port = 1  # nothing listens here
    b = OpenAICompatBackend(cfg)
    assert b.health() is False
    with pytest.raises(LLMUnavailable):
        b.chat([{"role": "user", "content": "halo"}])


def test_backend_swappable_by_config(cfg):
    cfg.llm.backend = "ollama"
    cfg.llm.port = None
    b = make_backend(cfg)
    assert b.base.endswith(":11434") and b._body([], None, 10, 0)["think"] is False


def test_server_binds_localhost_only(cfg):
    args = build_args(cfg.llm)
    assert args[args.index("--host") + 1] == "127.0.0.1"
    assert "--reasoning-budget" in args
