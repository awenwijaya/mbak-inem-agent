# Mbak Inem

A voice-first personal assistant that runs 100% on this Mac: local LLM (llama.cpp), local speech
recognition (mlx-whisper + Silero VAD), macOS text-to-speech. No paid APIs, no data leaves the Mac.

Status: **Stage 2** (terminal voice conversation + long-term memory). See `bench/STAGE0.md` for model benchmarks.

## Requirements
- Apple Silicon Mac (built on M1 Max, 64 GB), macOS with the **Damayanti** (id_ID) voice
- The model already downloaded by Unsloth: `unsloth/Qwen4-35B-A3B-GGUF` (UD-Q6_K_XL), path in `config.yaml`
- Unsloth's Metal build of `llama-server` (`~/.unsloth/llama.cpp/build/bin/llama-server`)
- [uv](https://docs.astral.sh/uv/), Homebrew `ffmpeg` (only for the test scripts)

## Setup (one time)
```sh
cd mbak-inem
uv python install 3.12
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python numpy pyyaml httpx psutil mlx mlx-whisper onnxruntime sounddevice prompt_toolkit pytest
mkdir -p data/models
curl -L -o data/models/silero_vad.onnx https://github.com/snakers4/silero-vad/raw/master/src/silero_vad/data/silero_vad.onnx
```
The first voice start downloads `mlx-community/whisper-large-v3-turbo` (~1.6 GB) into the Hugging Face cache;
after that everything works offline.

## Run
```sh
.venv/bin/python -m inem            # voice mode (default), typing always works too
.venv/bin/python -m inem --text     # start in typing mode
.venv/bin/python -m inem --no-tts   # replies as text only
```
The model server starts automatically if it isn't running (and stops on quit). To keep it running
between sessions instead: `scripts/start_llm.sh` in another terminal (it binds to 127.0.0.1 only).

The first time you use voice, macOS asks to allow the **terminal app** to use the microphone.

### How to talk to her
| You | Inem |
|---|---|
| "Mbak Inem" | "Nggih, Master. Inem siap menerima perintah." → ACTIVE |
| "Mbak Inem, buka Safari" | "Yes, Master." then the result |
| follow-ups while ACTIVE | no need to call her again |
| "cukup, Inem" or 30 s idle | back to STANDBY |
| anything else in STANDBY | ignored (standby audio is never saved or shown) |

Shortcuts: **Ctrl-T** voice/typing · **Ctrl-G** mute mic · **Ctrl-X** stop her talking · **Ctrl-D** quit.
Commands: `/voice /text /mute /unmute /tts on|off /standby /status /quit`.

If there is no microphone, permission is denied, or speech recognition fails, she switches to typing,
says why, and offers to go back to voice when the mic is back.

## Long-term memory
Stored only in `data/memory.db` (SQLite, full-text search).
- **Tell her:** "ingat ya, aku alergi udang" → "Yes, Master. Sudah Inem ingat: Master alergi udang."
- **Automatic:** when you mention lasting personal facts (family, preferences, work...), she stores them and
  the terminal shows `🧠 Inem mengingat #N: ...`. Turn off with `memory.auto_extract: false`.
- **View:** `/memory`, `/memory kopi`, or ask "apa saja yang kamu ingat tentang aku?"
- **Delete:** "lupakan soal kucing", `/forget 3`, `/forget all`. She always asks first; by voice only a clear
  **"ya, lanjut"** confirms (typed "ya" also works). Anything else cancels. Forgetting also removes it from
  the current conversation.
- She refuses to store passwords, PINs and card numbers.
- From the shell:
  ```sh
  .venv/bin/python -m inem.memory list | search <words> | delete <id...> | clear | export
  ```
- Saved conversation transcripts (`data/history/`) are separate; delete that folder to remove them.

## Configuration
Everything is in `config.yaml`: backend (`llamacpp` / `unsloth` / `ollama`), model path, context size,
thinking, voice, input mode and device, VAD/Whisper settings, standby timeout, history saving.
The character lives in `persona.md`.

## Layout
```
inem/llm/      LLMBackend interface, OpenAI-compatible client, llama-server start/stop
inem/agent/    state machine, wake word, command/question rules, "Yes, Master" enforcement
inem/audio/    mic + Silero VAD, mlx-whisper, macOS say
inem/memory/   SQLite memory store, extraction, CLI
inem/ui/       terminal UI
scripts/       start_llm.sh, bench_llm.py, e2e_stage1.py, e2e_stage2.py
tests/         pytest (no mic, model server down, wake/standby, long conversations, ...)
```

## Tests
```sh
.venv/bin/python -m pytest -q          # fast, no model needed
.venv/bin/python scripts/e2e_stage1.py # with the real model: voice pipeline + 25-turn conversation
.venv/bin/python scripts/e2e_stage2.py # with the real model: memory across a restart + delete by voice
```

## Privacy
- STANDBY audio stays in memory, is only checked for "Mbak Inem", and is discarded.
- Conversations while ACTIVE are saved to `data/history/` (set `history.save: false` to disable).
- The model server and every future service listen on 127.0.0.1 only.
