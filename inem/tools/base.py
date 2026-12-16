"""Tool definitions and the registry the agent talks to."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Callable

from .policy import ToolDenied


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict
    run: Callable[[dict], str]
    # returns a confirmation question (Indonesian) if Master must approve first, else None
    confirm: Callable[[dict], str | None] = lambda a: None
    # raises ToolDenied if the arguments touch something forbidden (cloud, secrets, system)
    validate: Callable[[dict], None] = lambda a: None
    action: bool = True  # changes something / has a visible effect (vs. read-only lookup)

    def schema(self) -> dict:
        return {"type": "function", "function": {"name": self.name, "description": self.description,
                                                 "parameters": self.parameters}}


def params(required: list[str] | None = None, **props) -> dict:
    return {"type": "object", "properties": props, "required": required or []}


def s(desc: str) -> dict:
    return {"type": "string", "description": desc}


@dataclass
class Plan:
    kind: str  # run | confirm | deny | error
    text: str = ""


@dataclass
class ToolRegistry:
    tools: dict[str, Tool] = field(default_factory=dict)

    def add(self, *tools: Tool):
        for t in tools:
            self.tools[t.name] = t

    @property
    def schemas(self) -> list[dict]:
        return [t.schema() for t in self.tools.values()]

    def names(self) -> str:
        return ", ".join(self.tools) or "tidak ada"

    @staticmethod
    def parse_args(raw) -> dict:
        if isinstance(raw, dict):
            return raw
        try:
            v = json.loads(raw or "{}")
            return v if isinstance(v, dict) else {}
        except json.JSONDecodeError:
            return {}

    def plan(self, name: str, args: dict) -> Plan:
        t = self.tools.get(name)
        if not t:
            return Plan("error", f"ERROR: tool '{name}' tidak ada")
        try:
            t.validate(args)
        except ToolDenied as e:
            return Plan("deny", f"DITOLAK: {e}")
        except (KeyError, TypeError, ValueError) as e:
            return Plan("error", f"ERROR: argumen tidak valid ({e})")
        q = t.confirm(args)
        return Plan("confirm", q) if q else Plan("run")

    def execute(self, name: str, args: dict) -> str:
        t = self.tools[name]
        try:
            t.validate(args)  # re-check right before acting
            return t.run(args)
        except ToolDenied as e:
            return f"DITOLAK: {e}"
        except Exception as e:  # report, never crash the agent
            return f"ERROR: {type(e).__name__}: {e}"
