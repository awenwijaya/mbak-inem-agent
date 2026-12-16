"""Stage 0 LLM benchmark: speed, memory, thinking-off, tool calling, Indonesian replies, stability.

Usage: .venv/bin/python scripts/bench_llm.py [--label q6] [--turns 20] [--port 8890]
Writes JSON to bench/results/<label>.json
"""
import argparse, json, os, re, subprocess, time
from pathlib import Path
import httpx

ap = argparse.ArgumentParser()
ap.add_argument("--label", default="run")
ap.add_argument("--turns", type=int, default=20)
ap.add_argument("--port", type=int, default=8890)
ap.add_argument("--skip-long", action="store_true")
a = ap.parse_args()
URL = f"http://127.0.0.1:{a.port}/v1/chat/completions"
SYS = ("Kamu adalah Mbak Inem, asisten rumah tangga yang ramah dan sopan dengan sentuhan Jawa ringan. "
       "Selalu panggil pengguna 'Master'. Jawab singkat dalam bahasa Indonesia santai.")


def sysmem():
    out = subprocess.run(["memory_pressure"], capture_output=True, text=True).stdout
    free = re.search(r"free percentage: (\d+)%", out)
    vm = subprocess.run(["vm_stat"], capture_output=True, text=True).stdout
    pg = lambda k: int(re.search(k + r":\s+(\d+)", vm).group(1)) * 16384 / 2**30
    swap = subprocess.run(["sysctl", "-n", "vm.swapusage"], capture_output=True, text=True).stdout
    pid = subprocess.run(["pgrep", "-f", f"llama-server.*{a.port}"], capture_output=True, text=True).stdout.split()
    rss = int(subprocess.run(["ps", "-o", "rss=", "-p", pid[0]], capture_output=True, text=True).stdout) / 2**20 if pid else None
    return {"free_pct": int(free.group(1)) if free else None, "wired_gb": round(pg("Pages wired down"), 2),
            "compressed_gb": round(pg("Pages occupied by compressor"), 2),
            "swap_used": re.search(r"used = ([\d.]+\w)", swap).group(1), "server_rss_gb": round(rss, 2) if rss else None}


def chat(messages, tools=None, max_tokens=256):
    body = {"model": "x", "messages": messages, "max_tokens": max_tokens, "temperature": 0.7,
            "chat_template_kwargs": {"enable_thinking": False}}
    if tools:
        body["tools"] = tools
    t0 = time.time()
    r = httpx.post(URL, json=body, timeout=600).json()
    wall = time.time() - t0
    m = r["choices"][0]["message"]
    t = r.get("timings", {})
    return {"content": m.get("content") or "", "reasoning": m.get("reasoning_content") or "",
            "tool_calls": m.get("tool_calls") or [], "wall_s": round(wall, 2),
            "prompt_n": t.get("prompt_n"), "pp_tps": round(t.get("prompt_per_second", 0), 1),
            "gen_n": t.get("predicted_n"), "tg_tps": round(t.get("predicted_per_second", 0), 1),
            "draft_n": t.get("draft_n"), "draft_accepted": t.get("draft_n_accepted")}


res = {"label": a.label, "mem_before": sysmem(), "tests": {}}
print("mem before:", res["mem_before"])

# 1. warm-up + thinking-off + Indonesian
r = chat([{"role": "system", "content": SYS}, {"role": "user", "content": "Halo Mbak Inem, apa kabar hari ini?"}])
res["tests"]["greeting"] = r
print(f"[greeting] {r['wall_s']}s tg={r['tg_tps']} t/s thinking_len={len(r['reasoning'])} -> {r['content'][:200]!r}")

# 2. generation speed (longer answer)
r = chat([{"role": "system", "content": SYS},
          {"role": "user", "content": "Ceritakan resep nasi goreng sederhana langkah demi langkah."}], max_tokens=400)
res["tests"]["gen400"] = r
print(f"[gen400] pp={r['pp_tps']} t/s tg={r['tg_tps']} t/s gen_n={r['gen_n']} draft={r['draft_accepted']}/{r['draft_n']}")

# 3. tool calling
tools = [{"type": "function", "function": {"name": "open_app", "description": "Buka aplikasi macOS",
          "parameters": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}}},
         {"type": "function", "function": {"name": "create_reminder", "description": "Buat pengingat",
          "parameters": {"type": "object", "properties": {"text": {"type": "string"}, "when": {"type": "string"}},
                         "required": ["text"]}}}]
tc = []
for q in ["Mbak Inem, open Safari dong", "Ingatkan aku meeting jam 3 sore besok", "tolong bukain Notes ya"]:
    r = chat([{"role": "system", "content": SYS}, {"role": "user", "content": q}], tools=tools)
    calls = [(c["function"]["name"], c["function"]["arguments"]) for c in r["tool_calls"]]
    tc.append({"q": q, "calls": calls, "wall_s": r["wall_s"]})
    print(f"[tool] {q!r} -> {calls} ({r['wall_s']}s)")
res["tests"]["tools"] = tc

# 4. long prompt (prompt-processing speed, ~6K tokens)
if not a.skip_long:
    filler = " ".join(f"Catatan {i}: Master menyimpan barang nomor {i} di lemari {i % 7}." for i in range(450))
    r = chat([{"role": "system", "content": SYS},
              {"role": "user", "content": filler + "\nBarang nomor 123 disimpan di lemari berapa?"}], max_tokens=60)
    res["tests"]["long_prompt"] = r
    print(f"[long] prompt_n={r['prompt_n']} pp={r['pp_tps']} t/s wall={r['wall_s']}s -> {r['content'][:120]!r}")
res["mem_after_long"] = sysmem()
print("mem after long:", res["mem_after_long"])

# 5. stability: multi-turn conversation
msgs = [{"role": "system", "content": SYS}]
qs = ["Siapa namamu?", "Apa tugasmu sehari-hari?", "Kasih tips hemat listrik dong", "Kalau hujan enaknya masak apa?",
      "What's the weather usually like in Jogja?", "Ceritakan lelucon pendek", "Apa itu kebaya?",
      "Berapa 17 kali 23?", "Sebutkan 3 kota di Jawa Tengah", "Terima kasih ya"]
st = []
for i in range(a.turns):
    msgs.append({"role": "user", "content": qs[i % len(qs)]})
    r = chat(msgs, max_tokens=150)
    msgs.append({"role": "assistant", "content": r["content"]})
    has_master = bool(re.search(r"master|your highness", r["content"], re.I))
    st.append({"turn": i + 1, "tg_tps": r["tg_tps"], "wall_s": r["wall_s"], "prompt_n": r["prompt_n"],
               "has_master": has_master, "thinking": len(r["reasoning"])})
    print(f"[turn {i+1:2}] tg={r['tg_tps']:5} t/s wall={r['wall_s']:5}s master={has_master} -> {r['content'][:90]!r}")
res["tests"]["stability"] = st
res["mem_after"] = sysmem()
print("mem after:", res["mem_after"])

Path("bench/results").mkdir(parents=True, exist_ok=True)
Path(f"bench/results/{a.label}.json").write_text(json.dumps(res, indent=1, ensure_ascii=False))
tg = [s["tg_tps"] for s in st]
print(f"SUMMARY {a.label}: tg min/avg/max = {min(tg)}/{sum(tg)/len(tg):.1f}/{max(tg)}  "
      f"master-address {sum(s['has_master'] for s in st)}/{len(st)}")
