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


class _Proc:
    def __init__(self):
        self.alive = True
    def poll(self):
        return None if self.alive else 0


def test_chat_restarts_unloaded_server_once(cfg, monkeypatch):
    import httpx
    from inem.llm import openai_compat as oc
    cfg.llm.auto_start = True
    b = OpenAICompatBackend(cfg)
    state = {"up": False, "starts": 0, "posts": 0}

    def fake_post(body):
        state["posts"] += 1
        if not state["up"]:
            raise httpx.ConnectError("refused")
        return httpx.Response(200, json={"choices": [{"message": {"content": "Halo, Master."}}]})

    def fake_start(c, background=True):
        state["starts"] += 1
        state["up"] = True
        return _Proc()

    monkeypatch.setattr(b, "_post", fake_post)
    monkeypatch.setattr(b, "health", lambda: state["up"])
    monkeypatch.setattr(oc.llama_server, "start", fake_start)
    monkeypatch.setattr(oc.llama_server, "stop", lambda p: setattr(p, "alive", False))
    msgs = []
    b.on_status = msgs.append
    assert b.chat([{"role": "user", "content": "halo"}]).content == "Halo, Master."
    assert state == {"up": True, "starts": 1, "posts": 2} and msgs and b.owns_server
    assert b.idle_seconds() < 1
    # release only stops a server we started, then it can come back
    assert b.release() is True and not b.owns_server and b.release() is False


def test_chat_waits_while_the_server_is_still_loading(cfg, monkeypatch):
    import httpx
    from inem.llm import openai_compat as oc
    b = OpenAICompatBackend(cfg)
    state = {"loaded": False, "posts": 0}

    def fake_post(body):
        state["posts"] += 1
        if not state["loaded"]:
            return httpx.Response(503, json={"error": {"message": "Loading model"}})
        return httpx.Response(200, json={"choices": [{"message": {"content": "Halo, Master."}}]})

    def fake_wait(backend, proc, timeout_s=180):
        state["loaded"] = True
        return True

    monkeypatch.setattr(b, "_post", fake_post)
    monkeypatch.setattr(oc.llama_server, "wait_healthy", fake_wait)
    msgs = []
    b.on_status = msgs.append
    assert b.chat([{"role": "user", "content": "halo"}]).content == "Halo, Master."
    assert state["posts"] == 2 and msgs


def test_chat_503_that_never_loads_is_reported(cfg, monkeypatch):
    import httpx
    from inem.llm import openai_compat as oc
    b = OpenAICompatBackend(cfg)
    monkeypatch.setattr(b, "_post", lambda body: httpx.Response(503))
    monkeypatch.setattr(oc.llama_server, "wait_healthy", lambda *a, **k: False)
    with pytest.raises(LLMUnavailable, match="503"):
        b.chat([{"role": "user", "content": "halo"}])


def test_no_auto_start_means_plain_error(cfg):
    cfg.llm.port = 1
    cfg.llm.auto_start = False
    with pytest.raises(LLMUnavailable):
        OpenAICompatBackend(cfg).chat([{"role": "user", "content": "halo"}])


def test_release_never_stops_a_server_we_did_not_start(cfg):
    b = OpenAICompatBackend(cfg)
    assert b.owns_server is False and b.release() is False


def test_engine_unloads_after_idle_and_wakes_on_call(cfg, tmp_path):
    import asyncio
    from conftest import FakeLLM
    from inem.engine import Engine

    class SleepyLLM(FakeLLM):
        def __init__(self):
            super().__init__(["Siap, Master."])
            self.loaded, self.idle, self.starts = True, 0.0, 0
        owns_server = property(lambda self: self.loaded)
        def idle_seconds(self):
            return self.idle
        def release(self):
            was, self.loaded = self.loaded, False
            return was
        def health(self):
            return self.loaded
        def ensure_ready(self, on_status=None):
            if not self.loaded:
                self.starts += 1
                self.loaded = True
            return True

    cfg.memory.db_path = str(tmp_path / "m.db")
    cfg.history.save = False
    cfg.llm.idle_unload_minutes = 30
    llm = SleepyLLM()
    eng = Engine(cfg, mode="text", tts=False, llm=llm)

    async def run():
        eng.loop = asyncio.get_running_loop()
        eng.model_state = "ready"
        llm.idle = 29 * 60
        assert await eng.check_idle_unload() is False and llm.loaded
        llm.idle = 31 * 60
        eng.agent.busy = True                      # never while she is working
        assert await eng.check_idle_unload() is False
        eng.agent.busy = False
        assert await eng.check_idle_unload() is True
        assert eng.model_state == "sleeping" and not llm.loaded
        worker = asyncio.create_task(eng.worker())
        await eng.submit("Mbak Inem")
        for _ in range(100):
            await asyncio.sleep(0.02)
            if eng.model_state == "ready":
                break
        worker.cancel()
        return eng.model_state

    try:
        assert asyncio.run(run()) == "ready" and llm.starts == 1
    finally:
        eng.shutdown()
