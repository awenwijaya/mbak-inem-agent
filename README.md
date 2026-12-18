# Mbak Inem

A voice-first personal assistant that runs **100% on your Mac**: a local LLM (llama.cpp), local speech
recognition (mlx-whisper + Silero VAD), local speaker verification (sherpa-onnx) and macOS text-to-speech.
No paid APIs, no cloud services: nothing leaves the Mac (the only exception is the optional
"delegate to Claude Code" tool, which always asks first).

She speaks Indonesian, answers to "Mbak Inem" / "Inem", and calls you "Master".

## Features
- **Voice conversation** with a wake word, STANDBY/ACTIVE states, barge-in, and typing as a fallback
- **Only your voice**: enroll once and other people, the TV and her own voice are ignored
- **Follows the macOS input device** live (e.g. AirPods on/off)
- **Long-term memory** in local SQLite, with automatic fact extraction and voice-confirmed deletion
- **Tools**: files (Spotlight search, read PDF/Word/text), apps, Apple Notes/Reminders (On My Mac only),
  spoken reminders, Obsidian tasks, small code edits, shell commands, **Spotify**; destructive actions always need confirmation
- **Safety rules in code**: cloud folders and secrets are never touched, confirmations come from code, and she
  can't claim a tool ran when it didn't
- **Three front-ends** sharing one runtime: terminal, localhost web UI with an animated avatar, and a menu bar app

Status: Stages 0–5 done (model + benchmark, terminal voice, memory, tools, web UI, menu bar app), plus voice ID,
mic following, spoken reminders, Obsidian tasks, code tools and Spotify. See `bench/STAGE0.md` for model benchmarks.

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
uv pip install --python .venv/bin/python numpy pyyaml httpx psutil mlx mlx-whisper onnxruntime sounddevice \
    prompt_toolkit sherpa-onnx pypdf fastapi uvicorn websockets pyobjc-core pyobjc-framework-cocoa pytest
mkdir -p data/models
curl -L -o data/models/silero_vad.onnx https://github.com/snakers4/silero-vad/raw/master/src/silero_vad/data/silero_vad.onnx
curl -L -o data/models/speaker_resnet34_LM.onnx \
    https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/wespeaker_en_voxceleb_resnet34_LM.onnx
.venv/bin/python scripts/build_avatar.py   # needs your own picture at assets/avatar/original/inem.png
```
`data/`, `logs/` and `dist/` are git-ignored: memory, reminders, voiceprints, history and models stay on your Mac.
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
| "Mbak Inem" or "Inem" | "Yes Master, ada yang bisa Inem bantu?" → ACTIVE |
| "Mbak Inem, buka Safari" / "Inem buka Google Chrome" | "Yes, Master." then the result |
| follow-ups while ACTIVE | no need to call her again |
| "cukup, Inem" or 30 s idle | back to STANDBY |
| something odd she can't make sense of ("asdfgh", random words) | "Maaf Master, Inem tidak mengerti maksud Master apa." (fixed wording, set in code; a real clarifying question is still allowed) |
| anything else in STANDBY | ignored (standby audio is never saved or shown) |

Shortcuts: **Ctrl-T** voice/typing · **Ctrl-G** mute mic · **Ctrl-X** stop her talking · **Ctrl-D** quit.
Commands: `/voice /text /mute /unmute /tts on|off /standby /status /restart /quit`.

If there is no microphone, permission is denied, or speech recognition fails, she switches to typing,
says why, and offers to go back to voice when the mic is back.

### Calling her, then pausing
You can say "Mbak Inem", wait, and then give the command:
- if you are still talking right after the call, call + command count as one request ("Yes, Master." and do it);
- while she says "Yes Master, ada yang bisa Inem bantu?" the mic stays open: her own voice is removed
  from what is heard, and if you talk over her she stops and listens (most reliable with headphones);
- she never starts talking while you are still speaking (up to `vad.wait_for_user_s`), and speech that is cut
  off when she does start is still handed to Whisper, not thrown away.
Settings: `vad.listen_during_wake_reply`, `join_grace_s`, `join_command_s`, `wait_for_user_s` in `config.yaml`.

A bare "Inem" wakes her when you address her (start or end of the sentence: "Inem, buka Chrome",
"buka Chrome, Inem"), not when someone mentions her mid-sentence ("tadi Inem bilang ...").

### Which microphone
She uses **the mic macOS is using** (`input.device: system`) and switches live: put on AirPods and macOS
switches its input → within ~2 s Inem listens through the AirPods; take them off → back to the MacBook mic. She
waits for a quiet moment (nobody talking) before switching, and shows "🎤 Mic pindah: … → …". Choose the mic in
Control Center > Sound or System Settings > Sound > Input. To always use one mic, set `input.device` to part of its
name (e.g. `"MacBook Pro Microphone"`).
Note: while a Bluetooth headset's mic is open, macOS plays its audio in lower "call" quality; that's macOS.

### Only Master's voice (ignore other people, TV, noise)
Teach her your voice once: `/enroll` (terminal), "🎙 Kenali suara" (web) or "Kenali suara Master…" (menu bar),
then read the 5 sentences she asks for. After that:
- other people's voices, a TV or radio, and her own voice from the speakers are ignored;
- sounds that are too quiet or far away (`speaker.min_level_db`, `max_below_master_db`) are ignored;
- short noises (clicks, coughs) are dropped by stricter speech detection (`vad.threshold`, `min_speech_ms`).
Only 256 numbers are stored (`data/voiceprint.npz`), never the recording. `/enroll lupa` forgets it,
`/enroll batal` cancels. If she ignores you, lower `speaker.threshold`; if others get through, raise it.
The model (`data/models/speaker_resnet34_LM.onnx`, WeSpeaker ResNet34 via sherpa-onnx) runs locally.
**One voiceprint per mic:** AirPods sound different from the MacBook mic. If she ignores you on AirPods, do
"Kenali suara Master" once while wearing them; the MacBook voiceprint is kept, and either one may match.
On a mic without its own voiceprint, the loudness rule (`max_below_master_db`) is skipped.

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
| "ingatkan aku jam 12 untuk makan siang", "ingetin 10 menit lagi ..." | `set_reminder` (Inem says it out loud, see below) | no |
| "pengingat apa saja?", "batalkan pengingat makan siang" | `list_reminders`, `cancel_reminder` | no |
| "ada tugas baru: kirim laporan besok", "ingatkan aku ada tugas ... jam 3" | `add_task` (Obsidian, see below) | no |
| "apakah aku ada task yang perlu dikerjakan?" | `list_tasks` (read from Obsidian first, always) | no |
| "tugas laporan sudah selesai" | `complete_task` (ticks it in Obsidian) | no |
| "di app.py ganti teks X jadi Y", "ubah port di config jadi 9000" | `read_code` + `edit_file` (local, diff on screen) | **yes** |
| "pakai Claude Code: di project mbak inem tambahkan fitur ..." | `delegate_to_claude` (background) | **yes** |
| "batalkan perubahan terakhir" | `undo_code_change` | **yes** |
| "Inem, perbarui dirimu: ...", "tambahkan fitur ke Inem ..." | `improve_self` (Claude Code on Inem herself, see below) | **yes** |
| "restart", "kembalikan Inem ke versi sebelumnya" | `restart_self`, `rollback_self` | **yes** |
| "putar lagu Kangen Dewa 19", "putar playlistku Kerja", "putar lagu yang aku suka" | `spotify_play` (see Spotify below) | no |
| "pause lagunya", "lagu berikutnya", "kecilkan volume", "simpan lagu ini" | `spotify_control` | no |
| "lagu apa ini?", "playlist aku apa saja?" | `spotify_now_playing`, `spotify_playlists` | no |
| "buat pengingat di aplikasi Reminders ..." | `create_reminder` (Apple Reminders, **On My Mac** only) | no |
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

### Spoken reminders
"Inem, ingatkan aku jam 12 untuk makan siang" → at 12.00 she says *"Permisi, Master, sudah jam 12.00. Inem
mengingatkan: makan siang."*, shows it in the web UI / menu bar bubble, and posts a macOS notification
(`reminders.notify`). Afterwards she is ACTIVE for a moment, so you can answer without the wake word.
- The time is resolved in code: "jam 12" = the next 12.00 (if it's already past 12.00, tomorrow). "Setiap hari"
  repeats daily. It works in STANDBY and while the model is unloaded (no model needed to deliver it).
- Saved in `data/reminders.db` (local SQLite), so reminders survive a restart. **Inem must be running** at that
  time (menu bar app + "Mulai saat login" recommended). If the Mac was asleep or Inem was off, she tells you as
  soon as she is back ("Maaf, Inem telat ..."), up to `reminders.missed_max_hours` late; older ones are only
  listed as missed.
- She waits until Master has finished talking and she has finished her current answer before speaking.

### Tasks in Obsidian
Master's tasks live in the Obsidian vault (`obsidian.vault`, now `~/Documents/Obsidian Vault`; a vault inside
iCloud is refused). Plain Markdown files are edited directly, so no plugin is needed and Obsidian updates live.
- New tasks are appended to `Tugas.md` as checkboxes: `- [ ] kirim laporan 📅 2026-12-17 ⏰ 15:00 ➕ 2026-12-16`
  (Tasks-plugin compatible). If Master says a time, a spoken reminder is set too. The same task is not written twice.
- "Ada tugas apa?" scans **every note** in the vault for open `- [ ]` items (also ones Master wrote by hand,
  `.obsidian`/`.trash` skipped) and answers overdue → today → later → no date. The vault is read **in code before
  the model answers**, so she can't invent tasks.
- "Tugas X sudah selesai" ticks it: `- [x] ... ✅ 2026-12-16`.

### Code changes
Two ways, the model picks (or Master says "pakai Claude Code"):
- **Small, local** (nothing leaves the Mac): `read_code` shows numbered lines, `edit_file` replaces ONE exact,
  unique snippet. The diff appears on screen, she always asks "ya, lanjut" first, and the old content is backed up.
- **Big jobs → Claude Code** (`claude -p` in the project folder, background): only projects under
  `code.project_roots` (`~/Documents/Projects`), only git repos with at least one commit. She always asks first,
  because **the project's code is sent to Anthropic and uses Master's Claude quota**. Before starting she takes a
  git snapshot (incl. uncommitted work) and backs up untracked files. Claude Code may edit files in the project and
  run git status/diff/log and the test commands in `code.claude_allowed_tools`; it may **not** commit/push/add,
  `rm`, browse the web, or read secret files (`tools.secret_name_patterns`). When it's done she says the result,
  shows the changed files, and prints `claude --resume <id>` to continue in the terminal.
- "Batalkan perubahan terakhir" undoes the last edit, or the whole Claude Code job (tracked files back to the
  snapshot, untracked files restored, new files moved to `data/code_jobs/.../removed-new-files`, nothing deleted).
- Turn Claude Code off with `code.claude_enabled: false` (local edits keep working).

### Improving herself
Master can tell Inem to change **her own code**: "Inem, perbarui dirimu: kalau aku bilang 'mode fokus', pause
Spotify dan matikan notifikasi", "tambahkan fitur ke Inem ...", "perbaiki dirimu supaya ...".
1. `improve_self` hands it to Claude Code (the same as "pakai Claude Code" above: always asks first, because Inem's
   code is sent to Anthropic and uses Master's Claude quota; git snapshot first). Claude Code gets extra rules for
   working on Inem: run the tests, don't weaken the safety rules unless Master asked, don't touch `data/`.
2. When it is done, Inem checks the new code **in code**: every module must import and the whole pytest suite must
   pass. She says what changed (and names safety files that changed, e.g. `policy.py`) and asks *"Mau Inem restart
   sekarang?"*. Nothing new runs before Master says **"ya, lanjut"**. If the check fails she says so; "batalkan
   perubahan terakhir" undoes it.
3. **Restart** ("ya, lanjut", "Inem, restart", `/restart`): she checks again, shuts down cleanly and replaces her
   process (same PID: the menu bar app, terminal and mic permission stay) with a small guard that comes from the
   old code. It starts the new version and waits until it is fully up (`self_update.health_timeout_s`). If the new
   version crashes or hangs, the guard **puts the old code back and starts it**, and Inem tells Master. Nothing is
   deleted: the replaced version is kept in a git ref `refs/inem/replaced-*` and in `data/code_jobs/.../replaced-*`.
4. "Kembalikan Inem ke versi sebelumnya" (`rollback_self`) undoes the last update that is already in use, then
   restarts.
After a restart the model is loaded again (a few seconds to ~30 s) and an open web UI tab needs a reload. Turn it
off with `self_update.enabled: false`.

### Spotify
Two parts:
- **Control (local, no setup):** play/pause, next/previous, replay, volume, shuffle/repeat and "lagu apa ini?" drive
  the Spotify app on this Mac through AppleScript. macOS asks once to let Terminal / "Mbak Inem" control Spotify.
- **Finding music (Spotify Web API, one-time setup):** search and play a song/artist/album/playlist, Master's own
  playlists, Liked Songs, the queue, and "simpan lagu ini" (like). Without it, "putar lagu X" only opens Spotify's
  search page for X. Search words go to Spotify; the token stays in `data/spotify_token.json` (chmod 600, git-ignored,
  blocked for Inem's file tools). No client secret is used (PKCE).

Setup (once, needs Spotify Premium for the app owner, which is Spotify's rule for personal apps):
1. Go to https://developer.spotify.com/dashboard → *Create app*. Any name/description. Redirect URI exactly
   `http://127.0.0.1:8898/callback` (Spotify no longer accepts `localhost`). API: *Web API*. Save.
2. Copy the app's **Client ID** into `config.yaml` → `spotify.client_id` (or pass `--client-id`).
3. `.venv/bin/python -m inem.spotify login` → the browser opens, log in, *Agree*. Done.
   Also: `python -m inem.spotify status | devices | logout`.

How it behaves:
- **Instant commands:** clear music phrases ("pause lagunya", "lagu berikutnya", "volume 40", "lagu apa ini?",
  "putar lagu Dan Sheila on 7", "tambahkan lagu X ke antrean") are recognised in code and run at once, without the
  model, even while the model is unloaded. Vague requests ("putar lagu yang enak buat kerja") go to the model,
  which picks a search. Turn off with `spotify.fast_commands: false`.
- **Music turns down while Inem is ACTIVE** (`spotify.duck_volume`, default 25%), so she hears Master's command
  over the music, also a song she just started. It goes back to Master's volume when she returns to STANDBY. If
  Master changed the volume meanwhile, she leaves it. `0` turns this off. Quitting Inem always puts the volume back.
- **Follow-up commands:** after a music command she keeps listening for `spotify.follow_up_s` (default 10 s) with
  the music down, so Master can go on without the wake word ("putar lagu Kangen" → "lagu berikutnya" → "buka
  Chrome"). Then she goes to STANDBY and the music comes back up. A volume command ("kecilkan volume") is applied
  right away so Master hears it. Calling twice ("Mbak Inem. Mbak Inem.") counts as one call.
- Songs play on this Mac's Spotify app (started in the background if closed). A song plays within its album, so
  music continues afterwards; "lagu-lagu Tulus" plays the artist.
- Spotify's personal-app API in 2026: search returns at most 10 results and "artist top tracks" no longer exists,
  so artists are played as the artist itself.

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
inem/audio/    mic + Silero VAD, mlx-whisper, macOS say, echo removal, speaker ID, input-device following
inem/memory/   SQLite memory store, extraction, CLI
inem/tools/    path policy (cloud/secrets), file/app/notes/reminders/shell, Obsidian and code tools
inem/spotify/  Spotify app control (AppleScript), Web API + PKCE login, fast music commands, volume ducking
inem/engine.py the runtime shared by all front-ends (mic, STT, TTS, agent, events)
inem/selfupdate.py  self-improvement: check new code, restart guard, rollback
inem/ui/       terminal UI
inem/web/      localhost web UI (FastAPI + WebSocket, static page, no CDN)
inem/menubar/  menu bar app (PyObjC), login item, menu/icon state
assets/avatar/ original picture (read-only) + generated sizes
scripts/       start_llm.sh, bench_llm.py, build_avatar.py, build_app.py, e2e_stage1..3.py, e2e_voice_*.py
tests/         pytest (no mic, model server down, wake/standby, long conversations, ...)
```

## Tests
```sh
.venv/bin/python -m pytest -q          # fast, no model needed
.venv/bin/python scripts/e2e_stage1.py # with the real model: voice pipeline + 25-turn conversation
.venv/bin/python scripts/e2e_stage2.py # with the real model: memory across a restart + delete by voice
.venv/bin/python scripts/e2e_stage3.py # with the real model: file tools, confirmations, cloud/secret/injection checks
.venv/bin/python scripts/e2e_voice_timing.py [--no-echo]  # "Mbak Inem" … pause … command, real VAD+Whisper, simulated mic
.venv/bin/python scripts/e2e_voice_id.py   # voice ID: enroll a voice, others/TV ignored (simulated room)
```

## Privacy
- STANDBY audio stays in memory, is only checked for "Mbak Inem", and is discarded.
- Conversations while ACTIVE are saved to `data/history/` (set `history.save: false` to disable).
- The model server and every future service listen on 127.0.0.1 only.
