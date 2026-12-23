"""OpenAI-compatible backend: llama.cpp llama-server, Unsloth Studio, Ollama."""
from __future__ import annotations

import threading
import time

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
        self._start_lock = threading.Lock()
        self.last_used = time.monotonic()
        self.on_status = None  # optional callback for "starting the model" messages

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

    def _post(self, body):
        return httpx.post(f"{self.base}/v1/chat/completions", headers=self.headers, json=body, timeout=self.timeout)

    def chat(self, messages, tools=None, max_tokens=400, temperature=0.7, response_format=None) -> LLMResult:
        self.last_used = time.monotonic()
        body = self._body(messages, tools, max_tokens, temperature, response_format)
        try:
            try:
                r = self._post(body)
            except httpx.ConnectError:
                # Server not running (e.g. unloaded after idle): start it once and retry.
                if not self._can_start() or not self.ensure_ready(self.on_status):
                    raise
                r = self._post(body)
            if r.status_code == 503 and self._wait_loaded():
                r = self._post(body)
        except httpx.HTTPError as e:
            raise LLMUnavailable(f"tidak bisa menghubungi server model ({type(e).__name__})") from e
        finally:
            self.last_used = time.monotonic()
        if r.status_code != 200:
            raise LLMUnavailable(f"server model menjawab error {r.status_code}")
        try:
            m = r.json()["choices"][0]["message"]
        except (ValueError, KeyError, IndexError) as e:
            raise LLMUnavailable("jawaban server model tidak bisa dibaca") from e
        return LLMResult(content=(m.get("content") or "").strip(), tool_calls=m.get("tool_calls") or [],
                         timings=r.json().get("timings", {}))

    def _wait_loaded(self, timeout_s: float = 180) -> bool:
        """llama-server answers 503 while it is still loading the model: wait for it instead of giving up."""
        if self.on_status:
            self.on_status("Otak Inem masih bersiap, sebentar ya, Master...")
        return llama_server.wait_healthy(self, self._proc, timeout_s=timeout_s)

    def health(self) -> bool:
        path = "/health" if self.kind == "llamacpp" else "/v1/models"
        try:
            return httpx.get(self.base + path, headers=self.headers, timeout=2).status_code == 200
        except httpx.HTTPError:
            return False

    def can_see(self) -> bool | None:
        """Does the running model have its eyes (llama-server --mmproj)? None: not running / cannot tell."""
        try:
            r = httpx.get(self.base + "/props", headers=self.headers, timeout=3)
            return bool(((r.json() or {}).get("modalities") or {}).get("vision")) if r.status_code == 200 else None
        except (httpx.HTTPError, ValueError):
            return None

    def restart(self) -> bool:
        """Start our own llama-server again (e.g. with new arguments). Only a server Inem started herself."""
        if not self.release():
            return False
        return self.ensure_ready(self.on_status)

    # ---- lifecycle ------------------------------------------------------
    def _can_start(self) -> bool:
        return self.kind == "llamacpp" and bool(getattr(self.cfg, "auto_start", False))

    def ensure_ready(self, on_status=None) -> bool:
        if self.health():
            return True
        if not self._can_start():
            return False
        with self._start_lock:  # one start at a time; others wait for it
            if self.health():
                return True
            if not (self._proc and self._proc.poll() is None):
                if on_status:
                    on_status("Server model belum jalan, Inem nyalakan dulu (±5-30 detik)...")
                self._proc = llama_server.start(self.cfg, background=True)
            ok = llama_server.wait_healthy(self, self._proc, timeout_s=180)
            self.last_used = time.monotonic()
            return ok

    @property
    def owns_server(self) -> bool:
        return bool(self._proc and self._proc.poll() is None)

    def idle_seconds(self) -> float:
        return time.monotonic() - self.last_used

    def release(self) -> bool:
        with self._start_lock:
            if not self.owns_server:
                return False
            llama_server.stop(self._proc)
            self._proc = None
            return True

    def shutdown(self) -> None:
        if self._proc and getattr(self.cfg, "stop_on_exit", True):
            self.release()


def make_backend(cfg) -> LLMBackend:
    kind = cfg.llm.backend
    if kind in ("llamacpp", "unsloth", "ollama"):
        return OpenAICompatBackend(cfg)
    raise ValueError(f"Unknown llm.backend: {kind!r}")
