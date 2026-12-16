"""Start at login with a per-user LaunchAgent (no sudo, no system settings). Off until Master turns it on."""
from __future__ import annotations

import plistlib
import sys
from pathlib import Path

from ..config import ROOT

LABEL = "local.mbakinem"


def agent_path(home: Path | None = None) -> Path:
    return Path(home or Path.home()) / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def program(app_path: str | None) -> list[str]:
    if app_path and Path(app_path).exists():
        return ["/usr/bin/open", "-a", str(app_path)]
    return [str(ROOT / ".venv" / "bin" / "python"), "-m", "inem", "--menubar"]


def is_enabled(home: Path | None = None) -> bool:
    return agent_path(home).exists()


def enable(app_path: str | None = None, home: Path | None = None) -> Path:
    p = agent_path(home)
    p.parent.mkdir(parents=True, exist_ok=True)
    data = {"Label": LABEL, "ProgramArguments": program(app_path), "RunAtLoad": True,
            "WorkingDirectory": str(ROOT), "ProcessType": "Interactive", "LimitLoadToSessionType": "Aqua"}
    with open(p, "wb") as f:
        plistlib.dump(data, f)
    return p


def disable(home: Path | None = None) -> None:
    agent_path(home).unlink(missing_ok=True)


if __name__ == "__main__":  # python -m inem.menubar.login on|off|status
    cmd = (sys.argv[1:] or ["status"])[0]
    if cmd == "on":
        print("enabled:", enable(sys.argv[2] if len(sys.argv) > 2 else None))
    elif cmd == "off":
        disable()
        print("disabled")
    else:
        print("enabled" if is_enabled() else "disabled", agent_path())
