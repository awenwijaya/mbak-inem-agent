"use strict";
const BOOT = JSON.parse(document.getElementById("boot").textContent);
const $ = (id) => document.getElementById(id);
const chat = $("chat"), avatar = $("avatar"), input = $("input");
let ws, state = {}, speakAnim = null, waveTimer = null;

// ---- configurable overlays -------------------------------------------------------
const ov = BOOT.overlays, root = document.documentElement.style;
root.setProperty("--standby-filter", ov.standby_filter);
root.setProperty("--ring", ov.ring_color);
root.setProperty("--think", ov.thinking_color);
root.setProperty("--pulse", ov.pulse_seconds + "s");

// ---- avatar with "MI" fallback ----------------------------------------------------------
function withFallback(img, box) {
  img.addEventListener("error", () => box.classList.add("noimg"));
  if (img.complete && img.naturalWidth === 0 && img.src) box.classList.add("noimg");
}
withFallback($("avatarImg"), avatar);
$("wave").querySelector("img").addEventListener("error", (e) => e.target.remove());

function smallAvatar() {
  const box = document.createElement("div");
  box.className = "avatar";
  box.innerHTML = '<img src="/avatar/medium.png" alt=""><div class="initials">MI</div>';
  withFallback(box.querySelector("img"), box);
  return box;
}

// ---- state → overlays -------------------------------------------------------------------
const STATUS = { standby: 'STANDBY · panggil "Mbak Inem"', listening: "Mendengarkan…", thinking: "Berpikir…",
  working: "Mengerjakan…", speaking: "Bicara…" };
function applyState(s) {
  state = s;
  const vis = ["thinking", "working", "speaking"].includes(s.activity) ? s.activity
    : (s.mode === "ACTIVE" ? "listening" : "standby");
  avatar.dataset.state = vis;
  avatar.classList.toggle("muted", s.muted || s.input_mode === "text");
  avatar.classList.toggle("hearing", !!s.hearing);
  let st = STATUS[vis];
  if (s.processing && vis === "speaking") st = "Bicara… · masih memproses";
  if (vis === "listening" && s.hearing) st = "Mendengarkan… 🎙";
  if (s.pending) st += " · menunggu konfirmasi";
  if (s.input_mode === "text") st += " · mode ketik";
  $("status").textContent = st;
  const mic = $("micInd");
  mic.textContent = s.mic_open ? "MIC ON" : (s.muted ? "mic di-mute" : "mic off");
  mic.title = s.mic_name || "";
  mic.classList.toggle("on", !!s.mic_open);
  $("modelInd").classList.toggle("hidden", !!s.model_ok);
  $("btnMode").textContent = s.input_mode === "voice" ? "⌨ Ketik" : "🎤 Suara";
  $("btnMute").textContent = s.muted ? "🎤 Unmute" : "🔇 Mute";
  $("btnMute").classList.toggle("active", !!s.muted);
  $("btnTts").textContent = s.tts ? "🔊 Suara on" : "🔈 Suara off";
  const VID = { on: "🎙 hanya suara Master", not_enrolled: "🎙 semua suara (belum dikenali)", enrolling: "🎙 mengenali suara…", off: "" };
  $("voiceInd").textContent = VID[s.voice_id] || "";
  $("voiceInd").classList.toggle("hidden", !VID[s.voice_id]);
  $("voiceInd").title = s.ignored ? `${s.ignored} suara lain diabaikan` : "";
  $("btnVoice").textContent = s.voice_id === "enrolling" ? "✖ Batal kenali" : (s.voice_id === "on" ? "🎙 Kenali ulang" : "🎙 Kenali suara");
  if (vis !== "speaking") stopSpeakAnim();
  setLoading(!!s.processing);
}

// ---- "Inem sedang memproses…" bubble while a request is being worked on ------------------------------
let loadingEl = null;
function setLoading(on) {
  if (!on) { if (loadingEl) { loadingEl.remove(); loadingEl = null; } return; }
  if (!loadingEl) {
    loadingEl = document.createElement("div");
    loadingEl.className = "msg inem loading";
    loadingEl.setAttribute("role", "status");
    const b = document.createElement("div");
    b.className = "bubble";
    b.innerHTML = '<span class="dots"><i></i><i></i><i></i></span> Inem sedang memproses…';
    loadingEl.append(smallAvatar(), b);
  }
  if (chat.lastElementChild !== loadingEl) { chat.appendChild(loadingEl); scroll(); }  // always the last line
}

function startSpeakAnim(env, frame) {
  stopSpeakAnim();
  const t0 = performance.now();
  const step = () => {
    const i = Math.floor((performance.now() - t0) / (frame * 1000));
    root.setProperty("--level", i < env.length ? env[i] : 0);
    if (i < env.length + 5) speakAnim = requestAnimationFrame(step);
  };
  speakAnim = requestAnimationFrame(step);
}
function stopSpeakAnim() {
  if (speakAnim) cancelAnimationFrame(speakAnim);
  speakAnim = null;
  root.setProperty("--level", 0);
}

function showWave() {
  const w = $("wave");
  w.classList.remove("hidden");
  clearTimeout(waveTimer);
  waveTimer = setTimeout(() => w.classList.add("hidden"), ov.wave_seconds * 1000);
}
$("wave").addEventListener("click", () => $("wave").classList.add("hidden"));

// ---- chat rendering --------------------------------------------------------------------------
function scroll() { chat.scrollTop = chat.scrollHeight; }
function addSys(text, cls = "") {
  const d = document.createElement("div");
  d.className = "sys " + cls;
  d.textContent = text;
  chat.appendChild(d);
  scroll();
}
function addMsg(who, text, opts = {}) {
  const m = document.createElement("div");
  m.className = `msg ${who}` + (opts.voice ? " voice" : "") + (opts.kind === "confirm" ? " confirm" : "");
  const b = document.createElement("div");
  b.className = "bubble";
  b.textContent = text;
  if (who === "inem") m.appendChild(smallAvatar());
  m.appendChild(b);
  if (opts.kind === "confirm" && opts.live) {
    const c = document.createElement("div");
    c.className = "choices";
    const yes = document.createElement("button"); yes.textContent = "Ya, lanjut";
    const no = document.createElement("button"); no.textContent = "Batal"; no.className = "no";
    yes.onclick = () => { send({ type: "text", text: "ya, lanjut" }); c.remove(); };
    no.onclick = () => { send({ type: "text", text: "batal" }); c.remove(); };
    c.append(yes, no);
    b.appendChild(c);
  }
  chat.appendChild(m);
  if (loadingEl) chat.appendChild(loadingEl);  // new lines go above the loading bubble
  scroll();
}

function render(ev, live = true) {
  switch (ev.type) {
    case "reply":
      addMsg("inem", ev.text, { kind: ev.kind, live });
      if (live) loadKnowledge(800);
      if (ev.wave && live && ev.kind === "wake") showWave();
      break;
    case "user": addMsg("master", ev.text, { voice: ev.source === "voice" }); break;
    case "info": addSys(ev.text); break;
    case "hint": addSys("(" + ev.text + ")"); break;
    case "warn": addSys("⚠ " + ev.text, "warn"); break;
    case "tool": addSys(ev.text, "tool"); if (live) loadKnowledge(800); break;
    case "memory": addSys(`🧠 Inem mengingat #${ev.id}: ${ev.content}`, "memory"); if (live) loadMemories(); break;
    case "state": applyState(ev); break;
    case "speak": startSpeakAnim(ev.envelope, ev.frame); break;
    case "speak_end": stopSpeakAnim(); break;
    case "memories": renderMemories(ev.items); break;
    case "knowledge": renderKnowledge(ev); break;
  }
}

// ---- "Yang Inem tahu" panel -------------------------------------------------------------------
const panel = $("memPanel");
const panelOpen = () => !panel.classList.contains("hidden");
const SOURCE = { explicit: ["📌", "Master minta diingat"], auto: ["💭", "Inem simpulkan dari obrolan"],
  manual: ["✍", "ditambahkan manual"] };
function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text;
  return e;
}
function fmtDate(iso) {
  const d = new Date(iso);
  return isNaN(d) ? "" : d.toLocaleDateString("id-ID", { day: "numeric", month: "short", year: "numeric" });
}
function setCount(id, n) { $(id).textContent = n === null || n === undefined ? "" : n; }
function emptyRow(ul, text) { ul.appendChild(el("li", "note", text)); }

function renderMemories(items) {
  const ul = $("memList");
  ul.innerHTML = "";
  if (items === null) return emptyRow(ul, "Fitur ingatan dimatikan (memory.enabled di config.yaml).");
  if (!items.length) return emptyRow(ul, $("memSearch").value ? "Tidak ada yang cocok." : "Belum ada ingatan.");
  for (const m of items) {
    const li = el("li");
    const [icon, label] = SOURCE[m.source] || ["•", m.source];
    li.append(el("span", "id", "#" + m.id));
    const body = el("span", "txt");
    body.append(el("span", "", m.content), el("small", "meta", `${icon} ${label} · ${fmtDate(m.updated_at)}`));
    const del = el("button", "", "✕");
    del.title = "Hapus (Inem minta konfirmasi dulu)";
    del.onclick = () => send({ type: "forget", ids: [m.id] });
    li.append(body, del);
    ul.appendChild(li);
  }
}

const REPEAT = { daily: "setiap hari", none: "" };
function renderReminders(items) {
  const ul = $("remList");
  ul.innerHTML = "";
  if (items === null) return emptyRow(ul, "Pengingat suara dimatikan (reminders.enabled di config.yaml).");
  if (!items.length) return emptyRow(ul, "Tidak ada pengingat yang menunggu.");
  for (const r of items) {
    const li = el("li", r.late ? "late" : "");
    li.append(el("span", "id", "⏰"));
    const body = el("span", "txt");
    const rep = REPEAT[r.repeat] ?? r.repeat;
    body.append(el("span", "", r.text), el("small", "meta", r.when + (rep ? ` · ${rep}` : "") + (r.late ? " · terlewat" : "")));
    li.append(body);
    ul.appendChild(li);
  }
}

function renderTasks(t) {
  const box = $("taskList");
  box.innerHTML = "";
  const ul = el("ul", "klist");
  if (t === null) { emptyRow(ul, "Daftar tugas belum tersambung (notion.enabled di config.yaml)."); return box.append(ul); }
  if (t.error) box.append(el("p", "note warn", "Gagal membaca daftar tugas: " + t.error));
  box.append(el("p", "note", `Sumber: ${t.vault}`));
  if (!t.items.length) { emptyRow(ul, "Semua tugas sudah beres. 🎉"); return box.append(ul); }
  const groups = [["Terlambat", (x) => x.late], ["Ada tanggal", (x) => x.due && !x.late], ["Tanpa tanggal", (x) => !x.due]];
  for (const [title, test] of groups) {
    const items = t.items.filter(test);
    if (!items.length) continue;
    box.append(el("h3", "", `${title} (${items.length})`));
    const list = el("ul", "klist");
    for (const x of items) {
      const li = el("li", x.late ? "late" : "");
      li.append(el("span", "id", "☐"));
      const body = el("span", "txt");
      const when = x.due ? x.when + (x.time ? ` jam ${x.time.replace(":", ".")}` : "") : "";
      body.append(el("span", "", x.text), el("small", "meta", [when, x.where].filter(Boolean).join(" · ")));
      li.append(body);
      list.appendChild(li);
    }
    box.append(list);
  }
}

function renderStatus(s) {
  const ul = $("statusList");
  ul.innerHTML = "";
  const VID = { on: "hanya mendengar suara Master", not_enrolled: "belum mengenali suara Master (semua suara didengar)",
    enrolling: "sedang mengenali suara Master", off: "pengenal suara tidak tersedia" };
  const MODEL = { ready: "siap", starting: "sedang dinyalakan", sleeping: "tidur (hemat memori)", down: "tidak menyala" };
  const rows = [
    ["🧠", "Ingatan", s.memory ? (s.memory_auto ? "aktif, juga mencatat sendiri dari obrolan" : "aktif, hanya jika diminta") : "mati"],
    ["🎙", "Suara", VID[s.voice_id] || s.voice_id],
    ["⏰", "Pengingat suara", s.reminders ? "aktif" : "mati"],
    ["📒", "Notion", s.notion || "mati"],
    ["🗂", "Cari di Notion + project", s.knowledge || "mati"],
    ["🎵", "Spotify", s.spotify === "web" ? "aktif, akun tersambung" : s.spotify === "app" ? "aktif (aplikasi saja, belum login Web API)" : "mati"],
    ["🌐", "Cari di internet", s.web_search ? "aktif (DuckDuckGo + Wikipedia)" : "mati"],
    ["💻", "Kode / Claude Code", s.code ? "aktif" : "mati"],
    ["🔧", "Memperbaiki diri", s.self_update ? "aktif" : "mati"],
    ["🤖", "Model lokal", MODEL[s.model] || s.model],
  ];
  for (const [icon, name, val] of rows) {
    const li = el("li");
    li.append(el("span", "id", icon));
    const body = el("span", "txt");
    body.append(el("span", "", name), el("small", "meta", val));
    li.append(body);
    ul.appendChild(li);
  }
}

function renderTools(tools) {
  const box = $("toolList");
  box.innerHTML = "";
  if (!tools.length) return box.append(el("p", "note", "Tools dimatikan (tools.enabled di config.yaml)."));
  for (const [title, test] of [["Bisa melakukan", (t) => t.action], ["Bisa melihat / mencari", (t) => !t.action]]) {
    const items = tools.filter(test);
    if (!items.length) continue;
    box.append(el("h3", "", `${title} (${items.length})`));
    const ul = el("ul", "klist tools");
    for (const t of items) {
      const li = el("li");
      const body = el("span", "txt");
      body.append(el("span", "", t.description), el("code", "meta", t.name));
      li.append(body);
      ul.appendChild(li);
    }
    box.append(ul);
  }
}

function renderKnowledge(k) {
  if ($("memSearch").value) send({ type: "memories", q: $("memSearch").value });
  else renderMemories(k.memories);
  renderReminders(k.reminders);
  renderTasks(k.tasks);
  renderStatus(k.status);
  renderTools(k.tools);
  $("persona").textContent = k.persona || "(persona.md tidak ditemukan)";
  setCount("cMem", k.memories && k.memories.length);
  setCount("cRem", k.reminders && k.reminders.length);
  setCount("cTask", k.tasks && k.tasks.items.length);
  setCount("cTools", k.tools.length || null);
  $("memAll").classList.toggle("hidden", !(k.memories && k.memories.length));
}

let kTimer = null;
function loadKnowledge(delay = 0) {  // debounced: a tool call often sends several events at once
  if (!panelOpen()) return;
  clearTimeout(kTimer);
  kTimer = setTimeout(() => send({ type: "knowledge" }), delay);
}
const loadMemories = () => loadKnowledge(300);
function showTab(name) {
  panel.querySelectorAll(".tabs button").forEach((b) => b.classList.toggle("on", b.dataset.tab === name));
  panel.querySelectorAll("section[data-tab]").forEach((s) => s.classList.toggle("hidden", s.dataset.tab !== name));
}
panel.querySelectorAll(".tabs button").forEach((b) => (b.onclick = () => showTab(b.dataset.tab)));
function togglePanel(open = !panelOpen()) {
  panel.classList.toggle("hidden", !open);
  $("btnMem").classList.toggle("active", open);
  loadKnowledge();
}
$("memSearch").addEventListener("input", () => {
  const q = $("memSearch").value;
  if (q) send({ type: "memories", q }); else loadKnowledge();
});
$("memAll").onclick = () => send({ type: "forget", ids: "all" });
$("kRefresh").onclick = () => loadKnowledge();
$("kClose").onclick = () => togglePanel(false);
setInterval(() => loadKnowledge(), 60000);  // "hari ini / besok" labels and reminders that fired

// ---- connection -------------------------------------------------------------------------------
function send(obj) { if (ws && ws.readyState === 1) ws.send(JSON.stringify(obj)); }
function connect() {
  ws = new WebSocket(`ws://${location.host}/ws?token=${encodeURIComponent(BOOT.token)}`);
  ws.onmessage = (m) => {
    const ev = JSON.parse(m.data);
    if (ev.type === "hello") {
      chat.innerHTML = "";
      // Confirm buttons only for the question still waiting for an answer.
      const lastConfirm = ev.state.pending ? ev.log.map((e) => e.type === "reply" && e.kind === "confirm").lastIndexOf(true) : -1;
      ev.log.forEach((e, i) => render(e, i === lastConfirm));
      applyState(ev.state);
      addSys("Tersambung ke Inem (lokal).");
      loadKnowledge();
    } else render(ev);
  };
  ws.onclose = () => { $("status").textContent = "Terputus… menyambung ulang"; setTimeout(connect, 1500); };
}
connect();

// ---- controls ----------------------------------------------------------------------------------
function submit() {
  const t = input.value.trim();
  if (!t) return;
  send({ type: "text", text: t });
  input.value = "";
  send({ type: "typing", value: false });
}
$("send").onclick = submit;
let typingTimer = null;
input.addEventListener("keydown", (e) => { if (e.key === "Enter") submit(); });
input.addEventListener("input", () => {
  send({ type: "typing", value: input.value.length > 0 });
  clearTimeout(typingTimer);
  typingTimer = setTimeout(() => send({ type: "typing", value: false }), 4000);
});
$("btnMode").onclick = () => send({ type: "mode", value: state.input_mode === "voice" ? "text" : "voice" });
$("btnMute").onclick = () => send({ type: "mute", value: !state.muted });
$("btnTts").onclick = () => send({ type: "tts", value: !state.tts });
$("btnStop").onclick = () => send({ type: "stop" });
$("btnStandby").onclick = () => send({ type: "standby" });
$("btnVoice").onclick = () => send({ type: state.voice_id === "enrolling" ? "enroll_cancel" : "enroll" });
$("btnMem").onclick = () => togglePanel();
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") { send({ type: "stop" }); $("wave").classList.add("hidden"); }
  if (e.altKey && e.code === "KeyM") { e.preventDefault(); $("btnMute").click(); }
  if (e.altKey && e.code === "KeyT") { e.preventDefault(); $("btnMode").click(); }
});
const HASH_TAB = { "#ingatan": "mem", "#tahu": "mem", "#pengingat": "rem", "#tugas": "task", "#kemampuan": "tools", "#diri": "self" };
if (HASH_TAB[location.hash]) { showTab(HASH_TAB[location.hash]); togglePanel(true); }
input.focus();
