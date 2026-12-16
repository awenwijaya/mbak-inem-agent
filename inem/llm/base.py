"""Backend-agnostic LLM interface. The rest of the agent only talks to LLMBackend."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field


class LLMUnavailable(RuntimeError):
    """The model server is down, unreachable, or returned an error."""


@dataclass
class LLMResult:
    content: str
    tool_calls: list = field(default_factory=list)
    timings: dict = field(default_factory=dict)


class LLMBackend(ABC):
    @abstractmethod
    def chat(self, messages: list[dict], tools: list | None = None, max_tokens: int = 400,
             temperature: float = 0.7, response_format: dict | None = None) -> LLMResult:
        """Return the assistant message. Raise LLMUnavailable if the server can't answer."""

    @abstractmethod
    def health(self) -> bool:
        """True if the server is up and the model is loaded."""

    def ensure_ready(self, on_status=None) -> bool:
        """Make sure the model is usable (may start a server). Default: just check health."""
        return self.health()

    def shutdown(self) -> None:
        """Release anything this backend started."""

    # ---- idle unload (only for servers this process started) ----
    @property
    def owns_server(self) -> bool:
        return False

    def idle_seconds(self) -> float:
        return 0.0

    def release(self) -> bool:
        """Stop the model server we started, to free memory. It restarts on the next request."""
        return False
