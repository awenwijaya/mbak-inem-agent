#!/bin/zsh
# Start llama-server for Mbak Inem, bound to localhost only.
# Usage: scripts/start_llm.sh [extra llama-server args...]
set -e
cd "$(dirname "$0")/.."
eval "$(.venv/bin/python - <<'PY'
import yaml, os, shlex
c = yaml.safe_load(open("config.yaml"))["llm"]
e = lambda p: os.path.expanduser(p)
args = [e(c["server_binary"]), "-m", e(c["model_path"]), "--host", "127.0.0.1", "--port", str(c["port"]),
        "-c", str(c["context_size"]), "-ngl", "999", "-fa", "on", "--jinja", "--no-webui",
        "-a", c["model_name"], "--metrics"]
if not c.get("thinking", False):
    args += ["--reasoning-budget", "0"]
s = c.get("speculative", {})
if s.get("enabled"):
    args += ["--spec-type", s["type"]]
    if s.get("draft_model"):
        args += ["-md", e(s["draft_model"]), "-ngld", "999"]
args += c.get("extra_args", [])
print("ARGS=(" + " ".join(shlex.quote(a) for a in args) + ")")
PY
)"
exec "${ARGS[@]}" "$@"
