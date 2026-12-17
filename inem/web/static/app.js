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
  scroll();
}

function render(ev, live = true) {
  switch (ev.type) {
    case "reply":
      addMsg("inem", ev.text, { kind: ev.kind, live });
      if (ev.wave && live && ev.kind === "wake") showWave();
      break;
    case "user": addMsg("master", ev.text, { voice: ev.source === "voice" }); break;
    case "info": addSys(ev.text); break;
    case "hint": addSys("(" + ev.text + ")"); break;
    case "warn": addSys("⚠ " + ev.text, "warn"); break;
    case "tool": addSys(ev.text, "tool"); break;
    case "memory": addSys(`🧠 Inem mengingat #${ev.id}: ${ev.content}`, "memory"); if (live) loadMemories(); break;
    case "state": applyState(ev); break;
    case "speak": startSpeakAnim(ev.envelope, ev.frame); break;
    case "speak_end": stopSpeakAnim(); break;
    case "memories": renderMemories(ev.items); break;
  }
}

// ---- memory panel ----------------------------------------------------------------------------
function renderMemories(items) {
  const ul = $("memList");
  ul.innerHTML = "";
  if (!items.length) { ul.innerHTML = '<li class="note">Belum ada ingatan.</li>'; return; }
  for (const m of items) {
    const li = document.createElement("li");
    li.innerHTML = '<span class="id"></span><span class="txt"></span><button title="Hapus">✕</button>';
    li.querySelector(".id").textContent = "#" + m.id;
    li.querySelector(".txt").textContent = m.content;
    li.querySelector("button").onclick = () => send({ type: "forget", ids: [m.id] });
    ul.appendChild(li);
  }
}
function loadMemories() { if (!$("memPanel").classList.contains("hidden")) send({ type: "memories", q: $("memSearch").value }); }
$("memSearch").addEventListener("input", loadMemories);
$("memAll").onclick = () => send({ type: "forget", ids: "all" });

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
      loadMemories();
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
$("btnMem").onclick = () => { $("memPanel").classList.toggle("hidden"); loadMemories(); };
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") { send({ type: "stop" }); $("wave").classList.add("hidden"); }
  if (e.altKey && e.code === "KeyM") { e.preventDefault(); $("btnMute").click(); }
  if (e.altKey && e.code === "KeyT") { e.preventDefault(); $("btnMode").click(); }
});
if (location.hash === "#ingatan") $("memPanel").classList.remove("hidden");
input.focus();
