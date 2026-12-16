"""Run Mbak Inem in the terminal:  .venv/bin/python -m inem [--text] [--no-tts]"""
import argparse
import sys
import asyncio

from .config import load_config
from .ui.terminal import TerminalApp


def main():
    ap = argparse.ArgumentParser(prog="inem", description="Mbak Inem — asisten suara lokal")
    ap.add_argument("--text", action="store_true", help="mulai di mode ketik")
    ap.add_argument("--voice", action="store_true", help="mulai di mode suara")
    ap.add_argument("--no-tts", action="store_true", help="matikan suara Inem")
    ap.add_argument("--web", action="store_true", help="buka antarmuka web (hanya localhost)")
    ap.add_argument("--no-browser", action="store_true", help="dengan --web: jangan buka browser otomatis")
    ap.add_argument("--menubar", action="store_true", help="jalan di menu bar macOS (plus web UI lokal)")
    ap.add_argument("--config", help="path ke config.yaml")
    a = ap.parse_args()
    cfg = load_config(a.config)
    mode = "text" if a.text else "voice" if a.voice else None
    tts = False if a.no_tts else None
    from .instance import AlreadyRunning, acquire
    try:
        acquire()  # one Inem per Mac: one mic owner, one model server, one web port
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
