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

// ---- her mouth while she speaks ---------------------------------------------------------------
// The real photo's lower lip and chin move down with the loudness of her voice and the opening under her
// upper teeth is shaded dark. Only this canvas changes; the image file never does (Master allowed the
// moving mouth on 2026-12-24). Where the mouth is: avatar.mouth in config.yaml (fractions of the original).
const smooth = (z) => (z <= 0 ? 0 : z >= 1 ? 1 : z * z * (3 - 2 * z));
class Mouth {
  constructor(img, crop) {
    this.img = img; this.crop = crop; this.ready = false; this.d = -1; this.open = 0;
    const go = () => { try { this.init(); } catch (e) { this.cv && this.cv.remove(); } };
    if (img.complete && img.naturalWidth) go(); else img.addEventListener("load", go, { once: true });
  }
  init() {
    const img = this.img, W = img.naturalWidth, H = img.naturalHeight, M = ov.mouth, [W0, H0] = ov.size;
    const c = this.crop(W0, H0);                 // the part of the original this picture shows (original px)
    const sx = W / c.w, sy = H / c.h;            // original px -> this picture's px
    this.cx = (M.cx * W0 - c.x) * sx; this.hw = M.w / 2 * W0 * sx;
    this.chin = M.chin * W0 * sy; this.fade = M.fade * W0 * sy; this.max = M.open * W0 * sy;
    const pts = M.edge.map(([fx, fy]) => [(fx * W0 - c.x) * sx, (fy * H0 - c.y) * sy]);
    const top = Math.min(...pts.map((p) => p[1])), low = Math.max(...pts.map((p) => p[1]));
    const x0 = Math.max(0, Math.floor(this.cx - this.hw * 1.7)), x1 = Math.min(W, Math.ceil(this.cx + this.hw * 1.7));
    const y0 = Math.max(0, Math.floor(top - 2)), y1 = Math.min(H, Math.ceil(low + this.chin + this.fade + 2));
    if (x1 <= x0 || y1 <= y0 || pts.length < 2) return;
    this.box = { x: x0, y: y0, w: x1 - x0, h: y1 - y0 };
    // the teeth edge for every column (between the measured points: a straight line; beyond them: the corners)
    this.edges = Float32Array.from({ length: this.box.w }, (_, i) => {
      const X = x0 + i + 0.5;
      if (X <= pts[0][0]) return pts[0][1];
      for (let k = 1; k < pts.length; k++)
        if (X <= pts[k][0]) return pts[k - 1][1] + (pts[k][1] - pts[k - 1][1]) * (X - pts[k - 1][0]) / (pts[k][0] - pts[k - 1][0]);
      return pts[pts.length - 1][1];
    });
    this.work = document.createElement("canvas"); this.work.width = W; this.work.height = H;
    this.wctx = this.work.getContext("2d", { willReadFrequently: true });
    this.wctx.drawImage(img, 0, 0);
    this.src = this.wctx.getImageData(x0, y0, this.box.w, this.box.h);
    this.out = this.wctx.createImageData(this.box.w, this.box.h);
    this.cv = document.createElement("canvas"); this.cv.className = "mouth"; this.cv.setAttribute("aria-hidden", "true");
    img.after(this.cv);
    this.ctx = this.cv.getContext("2d");
    this.ready = true;
    new ResizeObserver(() => this.layout()).observe(img);
    this.layout();
  }
  layout() {  // the canvas lies exactly over the picture's content box, at device pixels
    const img = this.img, dpr = window.devicePixelRatio || 1, w = img.clientWidth, h = img.clientHeight;
    if (!w || !h) return;
    Object.assign(this.cv.style, { left: img.offsetLeft + img.clientLeft + "px", top: img.offsetTop + img.clientTop + "px",
      width: w + "px", height: h + "px" });
    this.cv.width = Math.round(w * dpr); this.cv.height = Math.round(h * dpr);
    this.d = -1; this.paint(this.open);
  }
  paint(open) {  // open: 0 (closed, the photo as it is) .. 1 (widest)
    this.open = open;
    if (!this.ready || !this.cv.width) return;
    const d = this.max * Math.max(0, Math.min(1, open));
    if (Math.abs(d - this.d) < 0.04) return;
    this.d = d;
    this.warp(d);
    this.wctx.putImageData(this.out, this.box.x, this.box.y);
    this.ctx.imageSmoothingQuality = "high";
    this.ctx.clearRect(0, 0, this.cv.width, this.cv.height);
    this.ctx.drawImage(this.work, 0, 0, this.cv.width, this.cv.height);
  }
  warp(d) {
    const { box, cx, hw, chin, fade, edges } = this, s = this.src.data, o = this.out.data, w = box.w, h = box.h;
    if (d <= 0) { o.set(s); return; }
    const jaw = hw * 1.6;
    for (let x = 0; x < w; x++) {
      const dx = box.x + x + 0.5 - cx, u = dx / hw, v = dx / jaw;
      const lipW = Math.abs(u) < 1 ? 1 - u * u : 0;               // the opening: widest in the middle, shut at the corners
      const jawW = Math.abs(v) < 1 ? (1 - v * v) ** 2 : 0;        // the chin: wider and softer
      const e = edges[x];                                           // lower edge of the upper teeth
      for (let y = 0; y < h; y++) {
        const Y = box.y + y + 0.5, t = Y - e, i = (y * w + x) * 4;
        let D = 0;
        if (t > 0) {
          const g = t <= chin ? 1 : t >= chin + fade ? 0 : 0.5 + 0.5 * Math.cos(Math.PI * (t - chin) / fade);
          D = d * (lipW + (jawW - lipW) * smooth(t / chin)) * g;
        }
        if (D < 0.02) { o[i] = s[i]; o[i + 1] = s[i + 1]; o[i + 2] = s[i + 2]; o[i + 3] = s[i + 3]; continue; }
        const from = Y - D;                                         // where this pixel comes from in the photo
        const at = (yy, k) => {                                     // the photo at row yy (between pixels: mixed)
          const r = Math.min(h - 1, Math.max(0, yy - box.y - 0.5)), r0 = Math.floor(r), r1 = Math.min(h - 1, r0 + 1), f = r - r0;
          return s[(r0 * w + x) * 4 + k] * (1 - f) + s[(r1 * w + x) * 4 + k] * f;
        };
        if (from >= e) { for (let k = 0; k < 4; k++) o[i + k] = at(from, k); continue; }
        // inside the open mouth: dark under the teeth, a little warmer towards the lower lip and the middle
        const q = Math.min(1, t / D), shade = 0.7 + 0.3 * lipW;
        const dark = [(48 + 62 * q * q) * shade, (14 + 22 * q * q) * shade, (18 + 22 * q * q) * shade];
        const top = Math.min(1, t), bottom = Math.min(1, e - from);  // soft edges against the teeth and the lip
        const a = Math.min(top, bottom), edgeY = top < bottom ? Y : e + 0.5;
        for (let k = 0; k < 3; k++) o[i + k] = at(edgeY, k) * (1 - a) + dark[k] * a;
        o[i + 3] = 255;
      }
    }
  }
}
const mouths = [];
if (ov.animations) {
  document.body.classList.add("anim");
  const hc = ov.header;
  mouths.push(new Mouth($("avatarImg"), (W0, H0) => {
    const r = hc.r * Math.min(W0, H0);
    return { x: hc.cx * W0 - r, y: hc.cy * H0 - r, w: 2 * r, h: 2 * r };
  }));
  const wimg = $("wave").querySelector("img");
  if (wimg) mouths.push(new Mouth(wimg, (W0, H0) => ({ x: 0, y: 0, w: W0, h: H0 })));
}
const paintMouths = (open) => mouths.forEach((m) => m.paint(open));

function startSpeakAnim(env, frame) {
  stopSpeakAnim();
  const t0 = performance.now();
  let open = 0;
  const step = () => {
    const f = (performance.now() - t0) / (frame * 1000), i = Math.floor(f);
    root.setProperty("--level", i < env.length ? env[i] : 0);
    // between two 50 ms loudness values: mixed, then eased so the mouth opens quickly and closes a bit slower
    const a = env[i] ?? 0, b = env[i + 1] ?? 0, lv = i < env.length ? a + (b - a) * (f - i) : 0;
    const want = Math.min(1, Math.max(0, (lv - 0.06) / 0.75));
    open += (want - open) * (want > open ? 0.55 : 0.3);
    paintMouths(open);
    if (i < env.length + 5) speakAnim = requestAnimationFrame(step);
    else paintMouths(0);
  };
  speakAnim = requestAnimationFrame(step);
}
function stopSpeakAnim() {
  if (speakAnim) cancelAnimationFrame(speakAnim);
  speakAnim = null;
  root.setProperty("--level", 0);
  paintMouths(0);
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
    case "graph": renderGraph(ev); break;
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

function renderDebts(l) {
  const ul = $("debtList");
  ul.innerHTML = "";
  if (l === null || l === undefined) { $("dOwed").textContent = $("dOwe").textContent = "–";
    return emptyRow(ul, "Pencatatan hutang piutang dimatikan (ledger.enabled di config.yaml)."); }
  $("dOwed").textContent = l.owed_text;
  $("dOwe").textContent = l.owe_text;
  if (!l.people.length) return emptyRow(ul, "Belum ada catatan hutang piutang.");
  for (const p of l.people) {
    const li = el("li", p.late ? "late" : "");
    const row = el("div", "row");
    const dir = p.balance > 0 ? "berhutang ke Master" : p.balance < 0 ? "Master berhutang" : "lunas";
    row.append(el("span", "who", p.name), el("span", "dir", dir), el("span", "amt", p.balance ? p.amount : "✓"));
    li.append(row);
    if (p.due) li.append(el("small", "meta", `jatuh tempo ${p.when}` + (p.late ? " · terlambat" : "")));
    const det = el("details");
    det.append(el("summary", "", `Riwayat (${p.entries.length})`));
    const ol = el("ol");
    for (const e of p.entries) {
      ol.append(el("li", "", `#${e.id} · ${e.date} · ${e.what} ${e.amount}` + (e.note ? ` (${e.note})` : "")
        + (e.due ? ` · jatuh tempo ${e.due}` : "")));
    }
    det.append(ol);
    li.append(det);
    ul.appendChild(li);
  }
}

// ---- knowledge graph ("Peta") -------------------------------------------------------------------------
let graph = null, graphWanted = false;
const CAT_ORDER = ["skill", "app", "source", "project", "tech", "personal", "money", "notion"];
function shapeIcon(cat) {
  const c = GraphView.CATS[cat], ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", "0 0 12 12");
  const shapes = { circle: ["circle", { cx: 6, cy: 6, r: 5 }], ring: ["circle", { cx: 6, cy: 6, r: 4, fill: "#fffaf1", "stroke-width": 2.4 }],
    square: ["rect", { x: 1.5, y: 1.5, width: 9, height: 9, rx: 2 }], triangle: ["path", { d: "M6 1 L11 10.5 L1 10.5 Z" }],
    diamond: ["path", { d: "M6 0.5 L11.5 6 L6 11.5 L0.5 6 Z" }], hexagon: ["path", { d: "M6 0.5 L11 3.3 L11 8.7 L6 11.5 L1 8.7 L1 3.3 Z" }] };
  const [tag, attrs] = shapes[c.shape];
  const s = document.createElementNS(ns, tag);
  for (const [k, v] of Object.entries({ fill: c.color, stroke: c.shape === "ring" ? c.color : "rgba(43,29,26,.55)", "stroke-width": 1, ...attrs })) s.setAttribute(k, v);
  svg.append(s);
  return svg;
}
function ensureGraph() {
  if (graph) return graph;
  graph = new GraphView($("gCanvas"), $("gTip"), { onSelect: renderGraphInfo });
  const leg = $("gLegend");
  for (const cat of CAT_ORDER) {
    const b = el("button");
    b.dataset.cat = cat;
    b.title = "Sembunyikan / tampilkan";
    b.append(shapeIcon(cat), el("span", "", GraphView.CATS[cat].label), el("b", "n", ""));
    b.onclick = () => b.classList.toggle("off", !graph.toggleCat(cat));
    leg.append(b);
  }
  return graph;
}
function loadGraph() { graphWanted = true; send({ type: "graph" }); }
function renderGraph(g) {
  const v = ensureGraph();
  $("gEmpty").textContent = g.nodes.length > 2 ? "" : "Belum banyak yang Inem tahu.";
  v.setData(g);
  const per = {};
  for (const n of g.nodes) per[n.cat] = (per[n.cat] || 0) + 1;
  $("gLegend").querySelectorAll("button").forEach((b) => {
    b.querySelector(".n").textContent = per[b.dataset.cat] || 0;
    b.classList.toggle("hidden", !per[b.dataset.cat]);
  });
  const list = $("gList");  // the table view: every node, by kind, each one selectable
  list.innerHTML = "";
  for (const cat of ["hub", ...CAT_ORDER]) {
    const ns = g.nodes.filter((n) => n.cat === cat).sort((a, b) => a.label.localeCompare(b.label, "id"));
    if (!ns.length) continue;
    list.append(el("h5", "", `${GraphView.CATS[cat].label} (${ns.length})`));
    const box = el("div");
    for (const n of ns) { const b = el("button", "", n.label); b.onclick = () => graph.selectId(n.id); box.append(b); }
    list.append(box);
  }
}
function renderGraphInfo(n) {
  const box = $("gInfo");
  box.innerHTML = "";
  if (!graph || !graph.data) return;
  $("gLegend").querySelectorAll("button").forEach((b) => b.classList.toggle("off", graph.hidden.has(b.dataset.cat)));
  const d = graph.data;
  if (!n) {
    const c = d.counts, parts = [];
    for (const [t, label] of Object.entries(d.types)) if (c[t] && t !== "inem" && t !== "master") parts.push(`${c[t]} ${label.toLowerCase()}`);
    box.append(el("p", "note", `${d.nodes.length} simpul, ${d.edges.length} hubungan: ${parts.join(", ")}. Klik sebuah simpul untuk melihat hubungannya.`));
    return;
  }
  const head = el("div", "gtype");
  head.append(shapeIcon(n.cat === "hub" ? "source" : n.cat), el("span", "", d.types[n.type] || n.type));
  box.append(head, el("h4", "", n.label));
  const detail = n.type === "skill" && n.name && !n.builtin ? `${n.detail}` : n.detail;
  if (detail && detail !== n.label) box.append(el("p", "", detail));
  if (n.type === "skill" && n.name && !n.builtin) box.append(el("code", "meta", n.name));
  const groups = new Map();
  const INV = { bisa: "kemampuan milik", termasuk: "termasuk kelompok", memakai: "dipakai oleh", membaca: "dibaca oleh",
    mengubah: "diubah oleh", punya: "milik", berisi: "ada di", menyebut: "disebut di", tentang: "dibahas di",
    melayani: "dilayani oleh", "kode Inem sendiri": "kodenya ada di", mengenali: "dikenali oleh" };
  for (const l of graph.neighbours(n)) {
    const rel = l.out ? l.rel : (INV[l.rel] || l.rel);
    if (!groups.has(rel)) groups.set(rel, []);
    groups.get(rel).push(l.node);
  }
  for (const [rel, ns] of groups) {
    box.append(el("div", "rel", `${rel} (${ns.length})`));
    const chips = el("div", "chips");
    for (const m of ns.sort((a, b) => b.degree - a.degree).slice(0, 40)) {
      const b = el("button", "", m.label);
      b.title = d.types[m.type] || m.type;
      b.onclick = () => graph.selectId(m.id);
      chips.append(b);
    }
    if (ns.length > 40) chips.append(el("span", "note", `+${ns.length - 40} lainnya`));
    box.append(chips);
  }
  if (n.url) { const a = el("a", "", "Buka di Notion ↗"); a.href = n.url; a.target = "_blank"; a.rel = "noopener"; box.append(a); }
}
$("gSearch").addEventListener("input", () => { if (graph) graph.search($("gSearch").value); });
$("gSearch").addEventListener("keydown", (e) => {
  if (e.key === "Enter" && graph) { const hits = graph.search($("gSearch").value); if (hits.length) graph.select(hits[0]); }
  if (e.key === "Escape") { $("gSearch").value = ""; if (graph) graph.search(""); }
});
$("gFit").onclick = () => graph && graph.fit();
$("gFull").onclick = () => {
  const on = $("graphSec").classList.toggle("full");
  $("gFull").textContent = on ? "✕" : "⛶";
  $("gFull").title = on ? "Keluar dari layar penuh (Esc)" : "Layar penuh";
  setTimeout(() => graph && graph.fit(), 50);
};

function renderKnowledge(k) {
  if ($("memSearch").value) send({ type: "memories", q: $("memSearch").value });
  else renderMemories(k.memories);
  renderReminders(k.reminders);
  renderTasks(k.tasks);
  renderStatus(k.status);
  renderTools(k.tools);
  renderDebts(k.ledger);
  $("persona").textContent = k.persona || "(persona.md tidak ditemukan)";
  setCount("cMem", k.memories && k.memories.length);
  setCount("cRem", k.reminders && k.reminders.length);
  setCount("cTask", k.tasks && k.tasks.items.length);
  setCount("cTools", k.tools.length || null);
  setCount("cDebt", k.ledger ? k.ledger.people.filter((p) => p.balance).length || null : null);
  $("memAll").classList.toggle("hidden", !(k.memories && k.memories.length));
}

let kTimer = null;
function loadKnowledge(delay = 0) {  // debounced: a tool call often sends several events at once
  if (!panelOpen()) return;
  clearTimeout(kTimer);
  kTimer = setTimeout(() => {
    send({ type: "knowledge" });
    if (!$("graphSec").classList.contains("hidden")) loadGraph();
  }, delay);
}
const loadMemories = () => loadKnowledge(300);
function showTab(name) {
  panel.querySelectorAll(".tabs button").forEach((b) => b.classList.toggle("on", b.dataset.tab === name));
  panel.querySelectorAll("section[data-tab]").forEach((s) => s.classList.toggle("hidden", s.dataset.tab !== name));
  if (name === "graph") { ensureGraph().resize(); if (!graphWanted) loadGraph(); }
  else $("graphSec").classList.remove("full");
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
  ws.onclose = () => { $("status").textContent = "Terputus… menyambung ulang"; setTimeout(reconnect, 1500); };
}
// After Inem restarts it has a new token, so this page could never get back in: once the new Inem answers,
// reload the page (that also brings in any new page code, e.g. new animations).
async function reconnect() {
  try {
    const r = await fetch("/", { cache: "no-store" });
    if (r.ok && !(await r.text()).includes(JSON.stringify(BOOT.token))) { location.reload(); return; }
  } catch (e) { /* Inem is not back yet */ }
  connect();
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
  if (e.key === "Escape") {
    send({ type: "stop" }); $("wave").classList.add("hidden");
    if ($("graphSec").classList.contains("full")) $("gFull").click();
  }
  if (e.altKey && e.code === "KeyM") { e.preventDefault(); $("btnMute").click(); }
  if (e.altKey && e.code === "KeyT") { e.preventDefault(); $("btnMode").click(); }
});
const HASH_TAB = { "#ingatan": "mem", "#tahu": "mem", "#pengingat": "rem", "#tugas": "task", "#hutang": "debt",
  "#kemampuan": "tools", "#peta": "graph", "#diri": "self" };
if (HASH_TAB[location.hash]) { showTab(HASH_TAB[location.hash]); togglePanel(true); }
input.focus();
