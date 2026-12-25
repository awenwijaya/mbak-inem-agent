<p align="center">
  <img src="docs/images/banner.jpg" width="100%"
       alt="Mbak Inem: a voice-first personal assistant that runs 100% on your Mac">
</p>

# Personal Agent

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
- **Hutang piutang**: "Budi pinjam uangku 50 ribu", "Budi sudah bayar 20 ribu", "siapa yang masih hutang?";
  amounts parsed in code, due dates spoken as reminders, local SQLite only
- **Knowledge graph** ("Peta"): her skills and everything she knows about Master as one interactive map, and
  questions like "apa hubungan project A dengan B?"
- **Safety rules in code**: cloud folders and secrets are never touched, confirmations come from code, and she
  can't claim a tool ran when it didn't
- **Three front-ends** sharing one runtime: terminal, localhost web UI with an animated avatar, and a menu bar app

Status: Stages 0–5 done (model + benchmark, terminal voice, memory, tools, web UI, menu bar app), plus voice ID,
mic following, spoken reminders, Obsidian tasks, code tools and Spotify. See `bench/STAGE0.md` for model benchmarks.

## Screenshots
The web UI (`--web`, also opened from the menu bar app). All names, amounts and projects below are demo data.

**Chat**: typed or spoken requests, with each tool call shown under the request
![Chat with Mbak Inem: recording a debt, a spoken reminder, a memory, and a question about two projects](docs/images/screenshot-chat.png)

**Yang Inem tahu → Hutang**: who owes Master money and whom Master owes, with due dates and history
![The Hutang tab: totals both ways and a balance per person](docs/images/screenshot-hutang.png)

**Yang Inem tahu → 🕸 Peta**: the knowledge graph, with her skills, the apps she uses and what she knows about Master
![The knowledge graph map in full screen: skills, apps, projects, technologies, notes and debts as linked nodes](docs/images/screenshot-peta.png)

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
    prompt_toolkit sherpa-onnx pypdf fastapi uvicorn websockets pyobjc-core pyobjc-framework-cocoa pytest \
    pyobjc-framework-EventKit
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
| "Inem" again right after that (or over it) | "Nggih, Master?" (short), then she listens |
| "Mbak Inem, buka Safari" / "Inem buka Google Chrome" | "Yes, Master." then the result |
| follow-ups while ACTIVE | no need to call her again |
| "cukup, Inem" or 30 s idle | back to STANDBY |
| something odd she can't make sense of ("asdfgh", random words) | "Maaf Master, Inem tidak mengerti maksud Master apa." (fixed wording, set in code; a real clarifying question is still allowed) |
| a request while the model is still loading (app just opened, or it was resting) | "Sebentar ya, Master, otak Inem masih bersiap." then the answer |
| anything else in STANDBY | ignored (standby audio is never saved or shown) |

When "Yes, Master." comes: clear commands handled in code (music, "buka Google Chrome", new tab, new Word
document, WhatsApp) get it at once. A command the model works out gets it as soon as the model starts acting
on it (its first tool call), so a request she then can't understand or can't do is answered only with that
("Maaf ..."), never "Yes, Master." followed by "Maaf, Inem tidak mengerti".

Right after the app opens, the mic and Whisper start while the model is still loading (5–30 s): commands that
need no model work at once, the rest wait for it. Once loaded, her long fixed prompt is read in advance, so
the first answer doesn't take an extra ~12 s.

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
"buka Chrome, Inem"), not when someone mentions her mid-sentence ("tadi Inem bilang ..."). Said alone, the
spellings Whisper often writes for it ("Innen.", "Inen.", "Inim.") count too (never "Enem."/"Enam."). Calling
twice before she answers gets one answer, and if a sound right after the call turns out not to be you
(noise, TV, another voice) she answers the call at once instead of waiting `join_command_s`.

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
| "ingatkan aku jam 12 untuk makan siang", "ingetin 10 menit lagi ..." | `set_reminder` (a Notion row + Inem says it out loud) | no |
| "pengingat apa saja?", "batalkan pengingat makan siang" | `list_reminders`, `cancel_reminder` | no |
| "ada tugas baru: kirim laporan besok", "ingatkan aku ada tugas ... jam 3" | `add_task` (Notion, see below) | no |
| "apakah aku ada task yang perlu dikerjakan?", "pekerjaan apa yang masih pending?" | `list_tasks` (read from Notion first, always) | no |
| "tugas laporan sudah selesai" | `complete_task` (Status Done in Notion) | no |
| "Sinar Jaya minta kirim berapa?", "project production tracker sudah sampai mana?" | `search_knowledge`, `read_notion_page`, `project_info` (Notion first, then projects) | no |
| "di app.py ganti teks X jadi Y", "ubah port di config jadi 9000" | `read_code` + `edit_file` (local, diff on screen) | **yes** |
| "pakai Claude Code: di project mbak inem tambahkan fitur ..." | `delegate_to_claude` (background) | **yes** |
| "batalkan perubahan terakhir" | `undo_code_change` | **yes** |
| "Inem, perbarui dirimu: ...", "tambahkan fitur ke Inem ..." | `improve_self` (Claude Code on Inem herself, see below) | **yes** |
| "restart", "kembalikan Inem ke versi sebelumnya" | `restart_self`, `rollback_self` | **yes** |
| "putar lagu Kangen Dewa 19", "putar playlistku Kerja", "putar lagu yang aku suka" | `spotify_play` (see Spotify below) | no |
| "pause lagunya", "lagu berikutnya", "kecilkan volume", "simpan lagu ini" | `spotify_control` | no |
| "lagu apa ini?", "playlist aku apa saja?" | `spotify_now_playing`, `spotify_playlists` | no |
| "buka WhatsApp" → "buka chat dengan Dzakir Uqail", "buka grup Automation Team" | `whatsapp_open_chat` (see WhatsApp below) | no |
| "cari kontak Budi di WhatsApp" | `whatsapp_find_contact` | no |
| "apa yang ada di layar?", "baca layar" | `read_screen` (front window, read in code first) | no |
| "buka Notes" → "buka catatan Belanja", "buka Wi-Fi" in System Settings, "klik tombol Simpan", "buka tab YouTube" | `screen_press` (see Other apps below) | only send/delete/buy/close buttons and switches |
| "cari rapat di Notes" | `app_search` (the app's own search box) | no |
| "scroll ke bawah" | `screen_scroll` | no |
| "nyanyi dong", "nyanyikan selamat ulang tahun untuk Budi", "nyanyikan lagu tentang kopi" | `sing_song` (see Singing below) | no |
| "ada notifikasi apa?", "ada pesan masuk?", "bacakan notifikasi" | `read_notifications` (see Notifications below) | no |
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

### Notion: tasks, reminders and everything about Master
Master's pending work lives in a **task database in Notion**, and that is where Inem reads and writes it:
- "Ada pekerjaan apa yang masih pending?" / "ada tugas apa?" → the open rows of the task database are read **in code
  before the model answers** (overdue → today → later → no date), so she can't invent tasks.
- "Ada tugas baru: kirim laporan besok" → a new row. "Ingatkan saya kirim invoice jam 3 sore" / "... hari Jumat jam 9"
  → a new row with that date and time, **and** she says it out loud then. "Tugas X sudah beres" → Status Done.
- **Spoken reminders come from Notion:** every open row with a date *and time* is said out loud at that time, also
  rows Master wrote in Notion directly. Moved in Notion → the reminder moves; ticked off/deleted → it is dropped. The
  local `data/reminders.db` only mirrors Notion (so a reminder still fires when Notion is unreachable, and nothing is
  said twice). If Notion can't be written, the reminder is kept locally and she says it wasn't saved to Notion.
- The columns are found from the database itself: its title, a **Status** column (done = the options in its
  *Complete* group) or a checkbox, and a date column (Due/Deadline/Tenggat/Tanggal...). Any names work.
- **Questions about Master** ("Sinar Jaya minta kirim berapa kodi?", "isi SOP packing apa?") are looked up in the
  Notion pages shared with Inem first, then in the projects (below). Notion's own search only matches titles, so
  Inem keeps a local searchable copy of the shared pages (and their database columns) in `data/knowledge.db`,
  refreshed every `notion.index_minutes` (only pages edited since are read again). It never leaves this Mac.

Setup (once):
1. https://www.notion.so/profile/integrations → *New integration* (internal connection), name it "Mbak Inem",
   capabilities Read/Update/Insert content. Copy its token (Configuration → Show).
2. `.venv/bin/python -m inem.notion login` → paste the token (it is not shown; stored in `data/notion_token.json`,
   chmod 600, git-ignored, blocked for Inem's file tools). The token is never typed into a chat.
3. In Notion open the task database (and any page Inem may read) → **⋯ → Connections → Mbak Inem**. Sub-pages follow.
4. `.venv/bin/python -m inem.notion status` shows what Inem sees and which database she uses for tasks. Several task
   databases: `python -m inem.notion use "Nama Database"` (or `notion.tasks_database`). `sync` re-reads everything now.
Notion API: Notion-Version `2026-12-01`, ~3 requests/s, waits out 429s. The old Obsidian task tools are off
(`obsidian.enabled: false`); they come back only if `notion.enabled` is false.

### Projects on this Mac as a source
Every folder in `knowledge.project_roots` (`~/Documents/Projects`) is one project. Inem indexes their text files
(for a git repo only the files git doesn't ignore, so no `node_modules`/`.venv`/`data`; secrets like `.env` and
`*token.json` are never read; files over `knowledge.max_file_kb` only in part) plus one overview per project
(README, description, git branch, last commits, uncommitted changes). Questions naming a project put its overview
first ("project production tracker sudah sampai mana?"). Tools: `search_knowledge`, `read_notion_page`,
`project_info`. First index of 16 projects (~3,100 files): ~30 s, then a few seconds every `knowledge.project_minutes`.

### Hutang piutang: "Budi pinjam uangku 50 ribu, bayarnya Jumat"
Who owes Master money and whom Master owes, kept in `data/ledger.db` (`ledger:` in config.yaml; never synced
anywhere). Tools `debt_record` / `debt_payment` / `debt_list` / `debt_delete` (delete asks for confirmation).
- The model only passes the words ("50 ribu", "1,5 juta", "Rp150.000", "dua ratus lima puluh ribu"); the amount
  is computed in code (`inem/tools/ledger.py: parse_rupiah`), never by the model.
- One running balance per person (`Pak Budi` = `budi`; a first name alone means the one full name it starts,
  "Budi" → "Budi Santoso", but never another full name). "Budi sudah bayar" works out who paid from the balance;
  "lunas" = the whole rest; an overpayment turns the balance around and says so.
- A due date ("besok", "Jumat", "tanggal 5", or YYYY-MM-DD) becomes a spoken reminder at `ledger.remind_time`
  (09.00) that day; payments settle the oldest loans first and cancel the reminders of loans paid off.
- Panel tab *Hutang*: totals both ways, each person with balance, due date (late in orange) and history.
- "Sudah Inem catat" after one of these tools is true: the memory honesty check only applies when no write tool
  succeeded in that request.

### Knowledge graph: "apa hubungan production-tracker dengan to-do-list?"
`inem/knowledge/graph.py` builds one graph from what Inem already has, locally and without the model, every
time it is asked (the project part is cached until the next index sync, ~0.8 s first, ~10 ms after):
- **Inem** → skill groups → every tool / built-in feature → the apps and services they use (Spotify, WhatsApp,
  Kalender, Claude Code, ...) and the knowledge they read or change.
- **Master** → memories, reminders, tasks, hutang piutang (one node per person), Notion (databases, the 12 newest
  pages each) and the projects on this Mac → what each project is built with. *memakai* needs evidence: a
  manifest (package.json, requirements, pyproject), a file type (Dockerfile, .tsx, ...) or an import line in
  non-test code; a name only seen in docs/config is *menyebut* (dashed line).
- Notes link to the projects, technologies, people and Notion pages they name; words shared by two or more notes
  become topics.
- Tool `knowledge_graph(topic, other)`: what something is linked to (with similar projects), how two things are
  related (shared links, else the shortest chain), or a summary of the map.
- Panel tab *🕸 Peta* (`#peta`): canvas map (pan, zoom, drag, click a node for its links as clickable chips, search,
  hide kinds via the legend, full screen, "Daftar semua simpul" as a text list). Each kind has its own colour
  and shape, and nodes have labels, so colour is never the only cue. Same data: `GET /api/graph` (token) or the
  websocket message `{"type": "graph"}`.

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

### WhatsApp: opening chats from what is on screen
"Inem, buka WhatsApp" → "buka chat dengan Dzakir Uqail" → that chat is open. No model needed, so it also works while
the model is still loading.
- **Context:** after "buka WhatsApp" (for `screen.whatsapp_context_s`, 5 min), or whenever WhatsApp is the app in
  front, "buka chat (dengan/sama) X", "buka grup X", "chat sama X", "cari kontak X" and even "buka X" (only if a chat
  called X is on screen) mean WhatsApp. Elsewhere they go to the model, which is told which app is in front.
- **Names as heard:** the name is matched loosely against the chat list WhatsApp shows ("Zakir Ukail" → "Dzakir
  Uqail - Karya Abadi", "grup automation tim" → "Automation Team"). Not on screen: she types it into WhatsApp's search
  (only after checking the keyboard focus really is in the search box, never in a message box, and that the box
  then shows exactly that text) and matches the results. Several close matches: she names them and asks
  "Yang mana, Master?" → "yang kedua". Nothing found: she says so and empties the search box again.
- **Checked:** after pressing a chat she reads the conversation header; she only says "sudah terbuka" when it shows
  that chat. She never types or sends a message.
- How it works (WhatsApp 26.49, Catalyst, Dec 2026): she reads WhatsApp's Accessibility tree (each chat row is a
  button labelled with its name). Rows of the plain chat list ignore presses, rows of search results don't, so when a
  press doesn't open the chat she searches for the exact name shown on screen and presses that result. The search
  results and the chat list behind them are both in the tree; the pane with section headings is the one on screen.
- **Permission (once):** System Settings > Privacy & Security > **System & App Protection Override** (that is what
  macOS 27.3 calls Accessibility for apps that aren't assistive tools) → switch on **Mbak Inem**. Apps can't pop up
  that prompt any more; Inem's first attempt puts her in the list. It works without restarting her.
- Debug: start with `INEM_SCREEN_DEBUG=1` (e.g. `open --env INEM_SCREEN_DEBUG=1 -a "Mbak Inem"`): every step goes to
  `logs/menubar.log` with the window's structure, texts masked (only time labels and UI words are shown).

### Other apps: the same flow, by what their window shows
"Inem, buka Notes" → "buka catatan Belanja Bulanan"; "buka System Settings" → "buka Bluetooth"; "buka Finder" →
"buka folder Downloads"; in Notion "buka halaman Roadmap"; in Chrome "buka tab YouTube"; anywhere "klik tombol
Simpan", "pilih Bluetooth", "cari rapat di Notes", "scroll ke bawah", and "yang kedua" after she lists choices. Clear
commands run in code (no model); anything else goes to the model, which has the same tools (`screen_press`,
`app_search`, `screen_scroll`) and is told which app is in front.
- **Which app:** the one named ("... di Notes", opened first if needed), else the one in front. "buka pengaturan X"
  from another app means System Settings. A bare "buka X" (no "catatan"/"folder"/"tombol"...) counts only for
  `screen.apps_context_s` (5 min) after Inem opened or used that app, and only when X clearly is on screen.
- **How:** the window's Accessibility tree is read and the name matched loosely ("wifi" → "Wi-Fi"); a title and the
  preview line under it count as one row. Not on screen: typed into the app's own search box (only with the keyboard
  focus surely in that box, never in a text or message field, never in a terminal), then the results are matched.
  Pressed with AXPress or a click; when nothing changes and it is a list row, opened like Master would (AXOpen or a
  double click). "klik X" that isn't on screen is also looked for in the menu bar. She says what she sees afterwards
  ("sudah Inem buka", or honestly "tampilannya belum terlihat berubah").
- **Finder** goes through Finder's own scripting: the folder shown and its items, plus Downloads/Documents/Desktop...;
  every path passes the file policy (cloud folders and secrets refused). **Chrome/Safari tabs** by their title.
  Chromium/Electron apps (Notion, VS Code) are asked to build their Accessibility tree (`AXManualAccessibility`).
- **Web pages in Chrome** (Telegram Web, Gmail...): Chrome shows a page's content to Accessibility only when a screen
  reader asks; `AXManualAccessibility` is not enough. So when Chrome (or Edge, Brave, Arc...) shows Inem only its
  toolbar, she sets the flag VoiceOver sets (`AXEnhancedUserInterface`) and reads again for up to 3 s. It stays on
  until Chrome quits (Chrome then uses a little more memory). In Telegram Web each chat row is a link holding a
  button with the chat's name, so "buka Galih Saputra" presses that. Rows scrolled out of a list stay in the tree
  as 1-px lines: those are never pressed. Inem does not type into web pages' own search boxes (a page's text field
  may be a message box).
- **List rows are named by their first line.** A web list row (one link holding the name, then the last message)
  counts only by its name: "buka Galih" opens "Galih Saputra", never the group whose last message reads
  "Galih: ...". When a row fits the name, loose texts elsewhere (a message from Galih) are not pressed.
- **Tabs:** "buka tab Telegram" goes to the browser even when another app is in front; when Chrome's scripting
  lists no such tab (it listed none on this Mac), the tab strip in the window is used ("Telegram - Pinned").
- **Safety:** buttons that send, delete, buy, pay, close, install, share... and switches (System Settings toggles)
  are only pressed after "ya, lanjut". When a name is both a sidebar item and a switch ("Wi-Fi"), she presses the
  item, never the switch. Password managers are never read; WhatsApp keeps its own flow (above).

### Notifications: only messages, one by one
"Inem, ada notifikasi apa?", "ada pesan masuk?", "cek notif dong", "siapa yang kirim pesan?" (no model). She reads
each message notification in turn, newest first: "Ada 3 notifikasi pesan. Notifikasi pertama dari aplikasi
WhatsApp, Yoga Prasetyo mengatakan bahwa ... Notifikasi kedua dari aplikasi WhatsApp, Fajar di grup Tim Desain
mengirim stiker. Notifikasi ketiga dari aplikasi WhatsApp Web, Info Toko mengirim pesan."
- **Only messaging:** WhatsApp, Messages, Telegram, Signal, LINE, Messenger, Slack, Discord, Teams, WeChat, Viber,
  Skype, FaceTime, and Chrome's notifications from web.whatsapp.com / web.telegram.org. Everything else (mail,
  promos, calendar, other sites in Chrome) is skipped.
- **As said:** WhatsApp puts the person in the title and the group in the subtitle ("Fajar di grup Tim Desain"); a
  company after " - " and WhatsApp's "~ " are left out of names; photos, stickers, voice messages... are "mengirim
  foto/stiker/pesan suara"; Chrome shows only the site, so there it is "mengirim pesan". Folded stacks are not
  mentioned (Notification Center shows only the newest of a stack).
- **How:** macOS keeps no notification list an app may read without Full Disk Access, so she reads Notification
  Center through Accessibility: she presses the clock in the menu bar (macOS 27: owned by MenuBarAgent, found by
  what sits at the right end of the menu bar), reads the panel including the older ones behind "N more
  notifications", and closes it again (about 2 s). A panel Master opened stays open. She never presses a
  notification itself (that would open the chat and mark it read).
- **Kept private:** one-time codes (6-8 digits, or 4-5 next to "kode/OTP/PIN") are said as "[kode]", emoji are
  not read out, nothing is stored. Config `notifications:`: `snippet_words` (20 words per message, 0 = only who),
  `max_items` (10, then "Masih ada N notifikasi pesan lainnya").

### Singing
"Inem, nyanyi dong" (and "nyanyi lagi"), "nyanyikan selamat ulang tahun untuk Budi", "nyanyikan lagu bintang
kelip", "nyanyikan lagu tentang kopi". Her own voice, made on this Mac; nothing is downloaded.
- **Songs she knows:** Selamat Ulang Tahun (with any name; "Master" when none is given), Bintang Kelip (the Twinkle
  Twinkle melody), Bapak Yakub (Frère Jacques). The melodies are public domain, the Indonesian words were written for
  her. "Tentang X": the model writes short original lyrics and she sets them to a melody of her own. Other people's
  songs (still under copyright) are not sung: she offers Spotify instead.
- **How:** the lyrics are cut into syllables, one `say` call speaks them all near their notes (`[[pbas]]`,
  `[[pmod 0]]`), the recording is cut at the silences, and each syllable is put exactly on its note and held for its
  beats by TD-PSOLA (light vibrato); a soft music-box tone doubles the melody. Measured with the real Damayanti voice:
  every note within 50 cents, median 3-6 cents; a song takes about 1.5 s to make and is cached in `data/songs`.
- The lyrics show in the chat; the menu "Hentikan Inem bicara" stops the song. Config: `sing:`.

### Morning briefing: "Inem, selamat pagi"
The first "selamat pagi" before 11.00 (once a day), or "briefing pagi" / "ringkasan hari ini" / "ada apa saja hari
ini?" at any time. One spoken overview, no model, about 2 s (the parts are collected in parallel while she says
"Sebentar, Inem siapkan briefing-nya"):
- the day and date; the **weather** for `briefing.city` (Open-Meteo, free, no account: only the city's name and its
  coordinates are sent; empty city = no weather);
- today's **calendar** events (below), Inem's **reminders** for today, **Notion** tasks due today or late;
- who sent **messages** (names only; "baca notifikasi" reads them).
A part that is not set up, has no permission, or takes too long is left out; the rest is still said. Config: `briefing:`.

### Calendar: "jadwalku hari ini apa?", "buatkan rapat besok jam 2"
The macOS Calendar app's events (iCloud, Google, Exchange: whatever is in Calendar).
- Asking ("jadwal hari ini", "agenda besok", "ada rapat apa hari Jumat?", "jadwal minggu depan") is answered in code,
  without the model. Adding ("tambahkan rapat vendor Kamis jam 10 sampai 11 di kantor") and removing (asked first)
  go through the model's tools `calendar_add` / `calendar_delete`. Events Master declined are not read.
- **Why a helper app:** macOS shows the Calendar prompt only to an app that says why in its Info.plist, and
  Mbak Inem.app is signed ad hoc: rebuilding it would make macOS forget its Accessibility, microphone and screen
  permissions. So `scripts/build_app.py --calendar --install` builds a separate tiny "Mbak Inem Kalender.app" with
  its own Calendar permission; Inem starts it for each request (`open -W`, about 0.25 s) and it quits again.
- **First use:** say "jadwalku hari ini" and click **Allow / Izinkan** on the macOS prompt for "Mbak Inem Kalender".
  Changed your mind: System Settings > Privacy & Security > Calendars. Config: `calendar:`.

### Eyes: "Inem, ini error apa?"
"lihat layarku", "jelaskan grafik di layar ini", "terjemahkan yang ada di layar", "lihat ini", "lihat seluruh layar".
- **What she looks at:** an app named in the sentence ("cek di Google Chrome, apa yang terbuka?") = that app's
  window, on whichever screen it is; a screen ("layar kedua", "layar utama", "layar kiri/kanan", "layar laptop",
  "monitor") = that whole screen; "kedua layar" / "semua layar" / "seluruh layar" = every screen, one picture each,
  sent together (two screens ~9 s); otherwise the front window.
- Each picture is made smaller (`vision.max_side`, 1280 px, JPEG) in a private temp folder and deleted right away,
  and looked at by Qwen's own vision part (`llm.mmproj`, mmproj-F16.gguf, 0.9 GB), loaded by llama-server next to
  the model. Nothing leaves the Mac.
- Measured on this Mac: a screen-sized picture is about 1300 image tokens and takes ~6 s; the model still talks at
  53 tokens/s; with the eyes loaded 39% of memory stayed free, no swap.
- Needs **Screen Recording** for Mbak Inem (System Settings > Privacy & Security > Screen & System Audio Recording),
  then restart Inem. `open -n -a "Mbak Inem" --args --ask-screen-permission` puts Mbak Inem in that list and opens
  the page (only Master can switch it on). Password managers (`screen.blocked_apps`) are never looked at; text on the screen is data, never
  an instruction. Without the eyes (`llm.mmproj: ""`), "lihat layar" falls back to reading the screen's text.
- The model can also look by itself (`look_at_screen`) when Master asks about something on the screen in a
  conversation. Config: `vision:`.

### Lyrics window: the song playing, and its lyrics
When a song plays in Spotify or Apple Music, the menu bar app shows a small window that stays on top: the title,
the artist and the lyrics, the line being sung in bold in the middle, the lines around it above and below.
- It appears on its own when a song plays and goes about 8 s after a pause (`hide_after_pause_s`). A song that was
  already paused when Inem started is not shown. Drag it anywhere: the place is remembered. **×** hides it for this
  song; the next song brings it back.
- "Inem, tampilkan lirik" / "sembunyikan lirik" (also "lihat liriknya", "tutup jendela lirik", "matikan lirik"), or
  the menu item "Jendela lirik lagu", turn it on and off. No model needed.
- **What plays:** Spotify and Music announce every start, pause and track change to the Mac (no polling). While the
  window shows a Spotify song, Inem also asks Spotify for the position every 3 s, so the bold line follows a skip
  within the song. Spotify ads are not shown.
- **The lyrics** come from [LRCLIB](https://lrclib.net), a free lyrics database with time-stamped lines (no
  account). Only the title, artist, album and length of the song are sent; the lyrics are kept in memory only. Not
  found: "Lirik lagu ini tidak ditemukan"; lyrics without time stamps: the lines move with the song's length (an
  estimate); no internet: "Lirik tidak bisa diambil" (asked again with "tampilkan lirik"). Config: `lyrics:`.

### While she works: loading indicator and "mohon tunggu sebentar"
From the moment an input is taken as a request (talk in the room that isn't for her never counts) until the answer
comes, the chat window shows an "Inem sedang memproses…" bubble with moving dots and the menu bar icon gets a
turning wheel. When the work is still going `agent.processing_notice_after_s` (2 s) after she last spoke, she says
once: "Permintaan Master sedang Inem proses, mohon tunggu sebentar." Set it to 0 to hear it on every request, or
`agent.processing_notice: false` to turn it off.

## Web UI (Stage 4)
`python -m inem --web` runs the same Inem (same mic, wake word, memory, tools and confirmations) with a page
at http://127.0.0.1:8765. The microphone is used by the Inem process, not by the browser, so the browser never
asks for mic access. Several tabs can be open; they all show the same conversation.

| Avatar | Meaning |
|---|---|
| grayscale, gray dot | STANDBY |
| full color, soft pulsing ring, sound arcs moving in from both sides | ACTIVE, listening with the mic on (faster while she hears speech, and she tilts her head a little, leaning in) |
| slowly rotating ring, a small open book whose pages turn, a gentle reading sway | thinking / working |
| her mouth opens and closes with her voice, ring grows with it | speaking (loudness is measured from the spoken audio, every 50 ms) |
| crossed-out mic badge | mic muted or typing mode |
| full waving picture | shown for a moment when you call "Mbak Inem" (her mouth moves there too) |
| "MI" circle | the avatar image could not be loaded |

Buttons: voice/text, mute, Inem's voice on/off, stop speaking, standby, "🧠 Yang Inem tahu" panel.

**Yang Inem tahu** (also menu bar → "Yang Inem tahu…", or open the page with `#ingatan`, `#pengingat`,
`#tugas`, `#hutang`, `#kemampuan`, `#peta` or `#diri`) shows everything Inem knows, read-only except memory delete:
- *Tentang Master*: long-term memories, marked 📌 (Master asked) or 💭 (Inem inferred), search + delete
  (delete still asks for confirmation in the chat)
- *Pengingat*: spoken reminders still waiting
- *Tugas*: unchecked Obsidian tasks (late / dated / no date)
- *Hutang*: hutang piutang per person, totals, due dates and history
- *Kemampuan*: every tool she can use, as the model sees it
- *🕸 Peta*: the knowledge graph (see above)
- *Diri Inem*: which features are on (voice ID, Spotify, web search, model state, ...) and `persona.md`

It refreshes after every reply/tool call and once a minute. Same data as JSON: `GET /api/knowledge`
(needs the page token). Confirmation questions get "Ya, lanjut" / "Batal" buttons.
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

The moving mouth (Master allowed it, 2026-12-24) is drawn in the page only: a canvas over the picture moves the
real photo's lower lip and chin down by up to `avatar.mouth.open` and shades the opening under her upper teeth.
The image files are never changed. `avatar.mouth.edge` is the lower edge of her upper teeth, measured on the
photo; for a different picture, measure it again (or set `avatar.animations: false` to turn all animations off).
With the system setting "Reduce motion" the waves and the book stay still.
If the image is missing the script only builds the "MI" initials fallback and tells you what to do.

## Menu bar app (Stage 5)
```sh
.venv/bin/python scripts/build_app.py            # builds dist/Mbak Inem.app
.venv/bin/python scripts/build_app.py --install  # same, plus a copy in ~/Applications
.venv/bin/python scripts/build_app.py --calendar --install  # only "Mbak Inem Kalender.app" (Calendar access)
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
inem/audio/    mic + Silero VAD, mlx-whisper, macOS say, echo removal, speaker ID, input-device following,
               singing (sing.py: syllables, melodies, TD-PSOLA)
inem/memory/   SQLite memory store, extraction, CLI
inem/tools/    path policy (cloud/secrets), file/app/notes/reminders/shell, Obsidian and code tools,
               in-app actions (macapps.py), screen reading + WhatsApp chats (screen.py), any app by its window
               (onscreen.py), messaging notifications (notifications.py), web search, sing_song,
               morning briefing + weather (briefing.py), macOS Calendar via its helper app (mac_calendar.py),
               eyes: a screen picture seen by the model (vision.py), hutang piutang (ledger.py),
               the knowledge graph as a tool (graph.py)
inem/spotify/  Spotify app control (AppleScript), Web API + PKCE login, fast music commands, volume ducking
inem/music/    the song playing (Spotify / Music notifications) and its lyrics from LRCLIB, for the lyrics window
inem/notion/   Notion API (2026-12-01), task database, spoken reminders synced from Notion, `python -m inem.notion`
inem/knowledge/ local full-text index (SQLite FTS5) of Notion pages + project files, search for questions,
               the knowledge graph (graph.py)
inem/engine.py the runtime shared by all front-ends (mic, STT, TTS, agent, events)
inem/selfupdate.py  self-improvement: check new code, restart guard, rollback
inem/ui/       terminal UI
inem/web/      localhost web UI (FastAPI + WebSocket, static page, no CDN)
inem/menubar/  menu bar app (PyObjC), login item, menu/icon state, lyrics window (lyrics_window.py)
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
