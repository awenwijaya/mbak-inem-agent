"""Run Mbak Inem in the terminal:  .venv/bin/python -m inem [--text] [--no-tts]"""
import argparse
import asyncio

from .config import load_config
from .ui.terminal import TerminalApp


def main():
    ap = argparse.ArgumentParser(prog="inem", description="Mbak Inem — asisten suara lokal")
    ap.add_argument("--text", action="store_true", help="mulai di mode ketik")
    ap.add_argument("--voice", action="store_true", help="mulai di mode suara")
    ap.add_argument("--no-tts", action="store_true", help="matikan suara Inem")
    ap.add_argument("--config", help="path ke config.yaml")
    a = ap.parse_args()
    cfg = load_config(a.config)
    mode = "text" if a.text else "voice" if a.voice else None
    asyncio.run(TerminalApp(cfg, mode=mode, tts=False if a.no_tts else None).run())


if __name__ == "__main__":
    main()
