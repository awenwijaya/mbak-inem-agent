"""Only one Inem at a time may own the microphone, the model server and port 8765."""
from __future__ import annotations

import fcntl
import os
from pathlib import Path

from .config import ROOT

DEFAULT_LOCK = ROOT / "data" / "inem.lock"
_held: dict[str, int] = {}


class AlreadyRunning(RuntimeError):
    pass


def acquire(path: Path | None = None) -> int:
    path = Path(path or DEFAULT_LOCK)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        other = os.read(fd, 32).decode(errors="ignore").strip() or "?"
        os.close(fd)
        raise AlreadyRunning(f"Mbak Inem sudah jalan (pid {other}). Tutup dulu yang itu, atau pakai yang sudah jalan.")
    os.ftruncate(fd, 0)
    os.write(fd, str(os.getpid()).encode())
    _held[str(path)] = fd  # kept open (and locked) until the process exits
    return fd


def release(path: Path | None = None) -> None:
    fd = _held.pop(str(Path(path or DEFAULT_LOCK)), None)
    if fd is not None:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
