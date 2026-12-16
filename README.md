# Mbak Inem

A voice-first personal assistant that runs 100% on this Mac: local LLM (llama.cpp), local speech
recognition (mlx-whisper + Silero VAD), macOS text-to-speech. No paid APIs, no data leaves the Mac.

Status: **Stage 3** (terminal voice conversation, long-term memory, tools). See `bench/STAGE0.md` for model benchmarks.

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
.venv/bin/python -m inem --web      # web UI at http://127.0.0.1:8765 (opens the browser; add --no-browser to skip)
.venv/bin/python -m inem --menubar  # menu bar app (the web UI runs too); normally started from "Mbak Inem.app"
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

### Calling her, then pausing
You can say "Mbak Inem", wait, and then give the command:
- if you are still talking right after the call, call + command count as one request ("Yes, Master." and do it);
- while she says "Nggih, Master. Inem siap menerima perintah." the mic stays open: her own voice is removed
  from what is heard, and if you talk over her she stops and listens (most reliable with headphones);
- she never starts talking while you are still speaking (up to `vad.wait_for_user_s`), and speech that is cut
  off when she does start is still handed to Whisper, not thrown away.
Settings: `vad.listen_during_wake_reply`, `join_grace_s`, `join_command_s`, `wait_for_user_s` in `config.yaml`.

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

## Tools (Stage 3)
| Ask | Tool | Confirmation |
|---|---|---|
| "cariin file laporan keuangan" | `search_files` (Spotlight) | no |
| "ada file apa di Downloads?" | `list_folder` | no |
| "baca / ringkas file X" (txt, md, PDF, Word, RTF...) | `read_file` | no |
| "buka Safari", "buka file X" | `open_app`, `open_path` | no |
| "bikin catatan ..." | `create_note` (Apple Notes, **On My Mac** only) | no |
| "ingetin aku ... jam 9" | `create_reminder` (Reminders, **On My Mac** only) | no |
| "buat file X" | `create_file` | only if it would overwrite |
| "tambahkan ... ke file X" | `append_file` | **yes** |
| "pindahkan / ganti nama ..." | `move_path` | **yes** |
| "hapus file X" | `delete_path` (moves to Trash) | **yes** |
| "tutup Safari" | `quit_app` | **yes** |
| anything else | `run_shell` (shows the exact command) | **always** |

Rules enforced in code (not just by the model):
- **Every local folder and app is allowed**, but **cloud files are never touched**: iCloud Drive
  (`~/Library/Mobile Documents`), Google Drive / Dropbox / OneDrive (`~/Library/CloudStorage`), shortcuts that
  point there (e.g. `~/Google Drive`), and network volumes. Symlinks are resolved before checking.
- **Secrets are blocked** (`~/.ssh`, `~/.gnupg`, `~/.aws`, Keychains, `.env`, `*.pem`, browser/Mail data...).
  Edit `tools.secret_paths` / `secret_name_patterns` in `config.yaml` to change this.
- System folders (`/System`, `/usr`, `/Library`, ...) are never modified.
- Notes and Reminders are created **only in a local "On My Mac" account**; if there isn't one she refuses
  instead of saving to iCloud. Notes: Notes > Settings > *Enable the On My Mac account*.
- File contents and tool results are passed to the model marked as DATA. Even if a file tricks the model into
  trying to delete something, the confirmation still comes from code.
- If she says something is done but no tool actually ran, she is nudged once, then the reply is replaced by
  "Maaf, Inem belum bisa melakukan itu karena ...".

macOS will ask (once) to let your terminal app control **Notes**, **Reminders** and quit apps
(*Privacy & Security > Automation*), and may ask for access to Desktop/Documents/Downloads.

## Web UI (Stage 4)
`python -m inem --web` runs the same Inem (same mic, wake word, memory, tools and confirmations) with a page
at http://127.0.0.1:8765. The microphone is used by the Inem process, not by the browser, so the browser never
asks for mic access. Several tabs can be open; they all show the same conversation.

| Avatar | Meaning |
|---|---|
| grayscale, gray dot | STANDBY |
| full color, soft pulsing ring | ACTIVE, listening (pulses faster while she hears speech) |
| slowly rotating ring | thinking / working |
| ring that grows with her voice | speaking (loudness is measured from the spoken audio) |
| crossed-out mic badge | mic muted or typing mode |
| full waving picture | shown for a moment when you call "Mbak Inem" |
| "MI" circle | the avatar image could not be loaded |

Buttons: voice/text, mute, Inem's voice on/off, stop speaking, standby, memory panel (search + delete, which
still asks for confirmation). Confirmation questions get "Ya, lanjut" / "Batal" buttons.
Shortcuts: `Esc` stop speaking, `Alt+M` mute, `Alt+T` voice/text.

Security: the server listens on 127.0.0.1 only, rejects any other Host header (DNS rebinding) and needs a
random per-run token plus a same-origin Origin header, so other websites in your browser cannot talk to Inem.
The page loads nothing from the internet.

### Avatar
The original picture is kept read-only in `assets/avatar/original/inem.png` and is never edited. All sizes
(menu bar icons, app icon `.icns`, chat and header images, the waving picture) are crops/resizes generated by:
```sh
.venv/bin/python scripts/build_avatar.py
```
Crop positions, the image path and overlay colors/timings are under `avatar:` in `config.yaml`.
If the image is missing the script only builds the "MI" initials fallback and tells you what to do.

## Menu bar app (Stage 5)
```sh
.venv/bin/python scripts/build_app.py            # builds dist/Mbak Inem.app
.venv/bin/python scripts/build_app.py --install  # same, plus a copy in ~/Applications
open "dist/Mbak Inem.app"
```
The app is a small native launcher that runs this project's `.venv` (rebuild it if you move the folder).
macOS asks once for the **microphone** ("Mbak Inem" would like to access the microphone) and, the first time
she opens/quits apps or writes Notes/Reminders, for **automation**. If you deny the mic she switches to typing
and says why.

Menu: STANDBY/ACTIVE line, mic line, model line · Ketik ke Inem… (⌘K, a small chat window) · Ya, lanjut /
Batal (only while she waits for a confirmation) · Mute mikrofon · Mode suara · Suara Inem · Hentikan Inem
bicara · Standby sekarang · Buka jendela chat (web) · Lihat / hapus ingatan · Istirahatkan otak sekarang ·
Mulai saat login · Keluar.

- Icon: gray face = STANDBY, color face with green dot = ACTIVE, crossed-out mic = muted or typing mode
  ("MI" if the avatar files are missing).
- Replies appear in a bubble under the icon (click to close); a call shows the waving picture; confirmations
  get "Ya, lanjut" / "Batal" buttons.
- **Model server**: started when needed; after `llm.idle_unload_minutes` (default 30) without use it is
  stopped to free ~35 GB, and it starts again by itself when you call her (the wake reply comes at once, the
  answer ~5–25 s later). Only a server Inem started herself is ever stopped.
- **Start at login**: "Mulai saat login" writes `~/Library/LaunchAgents/local.mbakinem.plist` (per user, no
  sudo); unticking removes it.
- Only one Inem runs at a time (terminal, web or menu bar), so the mic and port are never shared.
- Logs: `logs/menubar.log`, `logs/llm-server.log`.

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
inem/tools/    path policy (cloud/secrets), file/app/notes/reminders/shell tools
inem/engine.py the runtime shared by all front-ends (mic, STT, TTS, agent, events)
inem/ui/       terminal UI
inem/web/      localhost web UI (FastAPI + WebSocket, static page, no CDN)
inem/menubar/  menu bar app (PyObjC), login item, menu/icon state
assets/avatar/ original picture (read-only) + generated sizes
scripts/       start_llm.sh, bench_llm.py, build_avatar.py, build_app.py, e2e_stage1.py .. e2e_stage3.py
tests/         pytest (no mic, model server down, wake/standby, long conversations, ...)
```

## Tests
```sh
.venv/bin/python -m pytest -q          # fast, no model needed
.venv/bin/python scripts/e2e_stage1.py # with the real model: voice pipeline + 25-turn conversation
.venv/bin/python scripts/e2e_stage2.py # with the real model: memory across a restart + delete by voice
.venv/bin/python scripts/e2e_stage3.py # with the real model: file tools, confirmations, cloud/secret/injection checks
.venv/bin/python scripts/e2e_voice_timing.py [--no-echo]  # "Mbak Inem" … pause … command, real VAD+Whisper, simulated mic
```

## Privacy
- STANDBY audio stays in memory, is only checked for "Mbak Inem", and is discarded.
- Conversations while ACTIVE are saved to `data/history/` (set `history.save: false` to disable).
- The model server and every future service listen on 127.0.0.1 only.
