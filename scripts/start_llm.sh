#!/bin/zsh
# Start llama-server for Mbak Inem in the foreground, bound to 127.0.0.1 (settings from config.yaml).
# Extra args are passed through, e.g.: scripts/start_llm.sh -c 16384
cd "$(dirname "$0")/.." && exec .venv/bin/python -m inem.llm.server "$@"
