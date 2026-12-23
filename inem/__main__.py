"""Run Mbak Inem in the terminal:  .venv/bin/python -m inem [--text] [--no-tts]"""
import argparse
import os
import sys
import asyncio

from .config import load_config
from .ui.terminal import TerminalApp


SCREEN_PANE = "x-apple.systempreferences:com.apple.settings.PrivacySecurity.extension?Privacy_ScreenCapture"


def ask_screen_permission() -> int:
    """Put Mbak Inem in System Settings > Privacy & Security > Screen & System Audio Recording (macOS asks once),
    then open that page: only Master can switch it on."""
    import subprocess
    import time
    import Quartz
    if Quartz.CGPreflightScreenCaptureAccess():
        print("screen permission: already allowed")
        return 0
    Quartz.CGRequestScreenCaptureAccess()  # adds the app to the list (off) and shows macOS's prompt
    time.sleep(1.0)
    subprocess.run(["open", SCREEN_PANE], check=False)
    print("screen permission: asked; Settings opened")
    return 0


def main():
    ap = argparse.ArgumentParser(prog="inem", description="Mbak Inem — asisten suara lokal")
    ap.add_argument("--text", action="store_true", help="mulai di mode ketik")
    ap.add_argument("--voice", action="store_true", help="mulai di mode suara")
    ap.add_argument("--no-tts", action="store_true", help="matikan suara Inem")
    ap.add_argument("--web", action="store_true", help="buka antarmuka web (hanya localhost)")
    ap.add_argument("--no-browser", action="store_true", help="dengan --web: jangan buka browser otomatis")
    ap.add_argument("--menubar", action="store_true", help="jalan di menu bar macOS (plus web UI lokal)")
    ap.add_argument("--config", help="path ke config.yaml")
    ap.add_argument("--ask-screen-permission", action="store_true",
                    help="minta izin Screen Recording atas nama Mbak Inem, buka pengaturannya, lalu selesai "
                         "(open -n -a 'Mbak Inem' --args --ask-screen-permission)")
    a = ap.parse_args()
    if a.ask_screen_permission:
        return ask_screen_permission()
    cfg = load_config(a.config)
    mode = "text" if a.text else "voice" if a.voice else None
    tts = False if a.no_tts else None
    from .instance import AlreadyRunning, acquire
    try:
        # one Inem per Mac: one mic owner, one model server, one web port. INEM_LOCK: a separate lock for a
        # text-only test copy (own port, no mic, no model start) that runs next to Master's Inem
        acquire(os.environ.get("INEM_LOCK") or None)
    except AlreadyRunning as e:
        print(e, file=sys.stderr)
        return 3
    if a.menubar:
        from .menubar.app import main as menubar_main
        return menubar_main(cfg, mode=mode, tts=tts)
    if a.web:
        from .engine import Engine
        from .web.server import serve
        asyncio.run(serve(Engine(cfg, mode=mode, tts=tts), cfg, open_browser=False if a.no_browser else None))
    else:
        asyncio.run(TerminalApp(cfg, mode=mode, tts=tts).run())


if __name__ == "__main__":
    sys.exit(main())
