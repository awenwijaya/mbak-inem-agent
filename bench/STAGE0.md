# Stage 0 results (2026-12-16, M1 Max 64 GB, macOS 27.3)

Model: unsloth/Qwen4-35B-A3B-GGUF **UD-Q6_K_XL** (2 shards, ~48 GB on disk), Unsloth's llama-server build 13171 (Metal).

| Metric | Result |
|---|---|
| Load time | 23 s cold, 5 s warm; no sudo / iogpu change needed |
| Generation | 48-55 t/s (avg 51-54), stable over 20 turns + 25 diverse prompts |
| Prompt processing | ~600 t/s (8.9K-token prompt in 15.7 s) |
| Server memory (RSS) | 29 GB after load, levels off ~35-36 GB (macOS pages unused experts back to SSD) |
| Wired / swap | ~31-32 GB wired, swap 0, memory free 43-49% |
| 16K vs 32K context | +0.4-0.5 GB |
| Thinking off | reasoning_content empty in all tests |
| Tool calling | 3/3 correct (open_app x2, create_reminder) |
| "Master" address | 20/20 turns (model only, before code enforcement) |
| MTP (draft-mtp) | 48 t/s, ~47% acceptance -> no gain, off |
| DFlash draft | 43 t/s, missed 1 tool call -> off |
| Engram | not available in this llama.cpp build |
| Whisper large-v3-turbo (MLX) | 0.4 s per clip warm, peak 2.3 GB, "Mbak Inem" correct 4/4 (TTS-generated test audio) |

Raw data: bench/results/*.json (not committed). Notes for Stage 1: model uses markdown + emoji -> persona must ask for plain spoken text; TTS layer strips markdown/emoji.
