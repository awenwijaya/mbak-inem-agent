"""OpenAI-compatible backend: llama.cpp llama-server, Unsloth Studio, Ollama."""
from __future__ import annotations

import httpx

from .base import LLMBackend, LLMResult, LLMUnavailable
from . import server as llama_server

DEFAULT_PORTS = {"llamacpp": 8890, "unsloth": 8888, "ollama": 11434}


class OpenAICompatBackend(LLMBackend):
    def __init__(self, cfg):
        self.cfg = cfg.llm
        self.kind = self.cfg.backend
        port = getattr(self.cfg, "port", None) or DEFAULT_PORTS.get(self.kind, 8890)
        host = getattr(self.cfg, "host", "127.0.0.1")
        self.base = f"http://{host}:{port}"
        self.model = getattr(self.cfg, "model_name", "local")
        self.timeout = getattr(self.cfg, "request_timeout_s", 120)
        key = getattr(self.cfg, "api_key", "") or ""
        self.headers = {"Authorization": f"Bearer {key}"} if key else {}
        self._proc = None  # llama-server we started ourselves

    # ---- requests -------------------------------------------------------
    def _body(self, messages, tools, max_tokens, temperature, response_format=None):
        body = {"model": self.model, "messages": messages, "max_tokens": max_tokens,
                "temperature": temperature, "stream": False}
        if tools:
            body["tools"] = tools
        if response_format:
            body["response_format"] = response_format
        thinking = bool(getattr(self.cfg, "thinking", False))
        if self.kind in ("llamacpp", "unsloth"):
            body["chat_template_kwargs"] = {"enable_thinking": thinking}
        elif self.kind == "ollama":
            body["think"] = thinking
        return body

    def chat(self, messages, tools=None, max_tokens=400, temperature=0.7, response_format=None) -> LLMResult:
        try:
            r = httpx.post(f"{self.base}/v1/chat/completions", headers=self.headers,
                           json=self._body(messages, tools, max_tokens, temperature, response_format), timeout=self.timeout)
        except httpx.HTTPError as e:
            raise LLMUnavailable(f"tidak bisa menghubungi server model ({type(e).__name__})") from e
        if r.status_code != 200:
            raise LLMUnavailable(f"server model menjawab error {r.status_code}")
        try:
            m = r.json()["choices"][0]["message"]
        except (ValueError, KeyError, IndexError) as e:
            raise LLMUnavailable("jawaban server model tidak bisa dibaca") from e
        return LLMResult(content=(m.get("content") or "").strip(), tool_calls=m.get("tool_calls") or [],
                         timings=r.json().get("timings", {}))

    def health(self) -> bool:
        path = "/health" if self.kind == "llamacpp" else "/v1/models"
        try:
            return httpx.get(self.base + path, headers=self.headers, timeout=2).status_code == 200
        except httpx.HTTPError:
            return False

    # ---- lifecycle ------------------------------------------------------
    def ensure_ready(self, on_status=None) -> bool:
        if self.health():
            return True
        if self.kind != "llamacpp" or not getattr(self.cfg, "auto_start", False):
            return False
        if on_status:
            on_status("Server model belum jalan, Inem nyalakan dulu (±5-30 detik)...")
        self._proc = llama_server.start(self.cfg, background=True)
        return llama_server.wait_healthy(self, self._proc, timeout_s=180)

    def shutdown(self) -> None:
        if self._proc and getattr(self.cfg, "stop_on_exit", True):
            llama_server.stop(self._proc)
            self._proc = None


def make_backend(cfg) -> LLMBackend:
    kind = cfg.llm.backend
    if kind in ("llamacpp", "unsloth", "ollama"):
        return OpenAICompatBackend(cfg)
    raise ValueError(f"Unknown llm.backend: {kind!r}")
