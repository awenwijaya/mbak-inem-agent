"""Start/stop llama-server from config. Also: `python -m inem.llm.server` runs it in the foreground."""
from __future__ import annotations

import os
import subprocess
import sys
import time

from ..config import ROOT, expand, load_config


def build_args(c) -> list[str]:
    args = [str(expand(c.server_binary)), "-m", str(expand(c.model_path)),
            "--host", "127.0.0.1",  # localhost only, never 0.0.0.0
            "--port", str(c.port), "-c", str(c.context_size), "-ngl", "999", "-fa", "on",
            "--jinja", "--no-webui", "-a", c.model_name, "--metrics", "--parallel", "1"]
    if not getattr(c, "thinking", False):
        args += ["--reasoning-budget", "0"]
    s = getattr(c, "speculative", None)
    if s and getattr(s, "enabled", False):
        args += ["--spec-type", s.type]
        if getattr(s, "draft_model", None) and s.type != "draft-mtp":
            args += ["-md", str(expand(s.draft_model)), "-ngld", "999"]
    mm = getattr(c, "mmproj", "") or ""
    if mm and expand(mm).exists():  # Inem's eyes (vision): 0.9 GB more, "Inem, ini error apa?"
        args += ["--mmproj", str(expand(mm))]
    args += [str(a) for a in (getattr(c, "extra_args", None) or [])]
    return args


def start(c, background=True) -> subprocess.Popen:
    binary = expand(c.server_binary)
    if not binary or not binary.exists():
        raise FileNotFoundError(f"llama-server tidak ditemukan: {binary}")
    if not expand(c.model_path).exists():
        raise FileNotFoundError(f"file model tidak ditemukan: {expand(c.model_path)}")
    (ROOT / "logs").mkdir(exist_ok=True)
    log = open(ROOT / "logs" / "llm-server.log", "ab")
    return subprocess.Popen(build_args(c), stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                            start_new_session=background)


def wait_healthy(backend, proc, timeout_s=180) -> bool:
    t0 = time.time()
    while time.time() - t0 < timeout_s:
        if backend.health():
            return True
        if proc is not None and proc.poll() is not None:
            return False  # crashed
        time.sleep(1)
    return False


def stop(proc: subprocess.Popen, timeout_s=10) -> None:
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout_s)
        except subprocess.TimeoutExpired:
            proc.kill()


if __name__ == "__main__":
    cfg = load_config().llm
    args = build_args(cfg) + sys.argv[1:]
    print(" ".join(args), flush=True)
    os.execv(args[0], args)
