"""Load config.yaml into an attribute-accessible object."""
from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import yaml

ROOT = Path(__file__).resolve().parent.parent


def _ns(obj):
    if isinstance(obj, dict):
        return SimpleNamespace(**{k: _ns(v) for k, v in obj.items()})
    if isinstance(obj, list):
        return [_ns(v) for v in obj]
    return obj


def expand(path: str | None) -> Path | None:
    """Expand ~ and make relative paths relative to the project root."""
    if not path:
        return None
    p = Path(os.path.expanduser(str(path)))
    return p if p.is_absolute() else ROOT / p


def load_config(path: str | Path | None = None) -> SimpleNamespace:
    path = Path(path) if path else ROOT / "config.yaml"
    with open(path, encoding="utf-8") as f:
        return _ns(yaml.safe_load(f))


def load_persona(cfg) -> str:
    p = expand(getattr(cfg, "persona_file", "persona.md"))
    return p.read_text(encoding="utf-8")
