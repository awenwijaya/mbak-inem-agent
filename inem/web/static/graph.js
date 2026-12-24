"use strict";
// Inem's knowledge graph on a <canvas>: a small force layout, pan / zoom / drag, hover and click.
// No libraries (the page only loads its own files). Colours: a validated categorical set on the cream panel,
// each category also has its own shape, and every node has a text label and a list view, so colour is never alone.
(function () {
  const CATS = {
    skill:    { label: "Kemampuan", color: "#257de0", shape: "circle" },
    app:      { label: "Aplikasi & layanan", color: "#f47230", shape: "square" },
    project:  { label: "Project", color: "#00b894", shape: "hexagon" },
    tech:     { label: "Teknologi", color: "#f2a600", shape: "triangle" },
    personal: { label: "Catatan Master", color: "#ee7fac", shape: "circle" },
    money:    { label: "Hutang piutang", color: "#008a17", shape: "diamond" },
    notion:   { label: "Notion", color: "#6a4ce2", shape: "square" },
    source:   { label: "Sumber pengetahuan", color: "#8e2b3a", shape: "ring" },
    hub:      { label: "Inem & Master", color: "#8e2b3a", shape: "circle" },
  };
  const INK = "#2b1d1a", SURFACE = "#fffaf1", MUTED = "#8a7d74", BURGUNDY = "#8e2b3a", GOLD = "#c9a227";
  const BASE_R = { inem: 22, master: 18, source: 11, group: 9, project: 8, tech: 6.5, app: 6.5, skill: 4.5,
    database: 6, person: 6.5, page: 4, memory: 4.5, reminder: 4.5, task: 4.5, topic: 4 };
  const LINK_LEN = { "inem>master": 330, "inem>group": 70, "group>skill": 28, "master>source": 80, "source>project": 46,
    "project>tech": 70, "source>database": 40, "database>page": 24, "source>page": 30 };
  const ALWAYS_LABEL = new Set(["inem", "master", "source", "group", "project"]);
  const reduced = window.matchMedia && matchMedia("(prefers-reduced-motion: reduce)").matches;

  function hash(s) { let h = 2166136261; for (const c of s) h = Math.imul(h ^ c.charCodeAt(0), 16777619); return (h >>> 0) / 4294967295; }

  class GraphView {
    constructor(canvas, tip, opts = {}) {
      this.c = canvas; this.ctx = canvas.getContext("2d"); this.tip = tip; this.opts = opts;
      this.nodes = []; this.links = []; this.byId = new Map(); this.adj = new Map();
      this.hidden = new Set(); this.sel = null; this.hover = null; this.matches = new Set();
      this.view = { x: 0, y: 0, k: 1 }; this.alpha = 0; this.raf = 0; this.w = 300; this.h = 300;
      this.touched = false;  // until Master pans or zooms, a resize re-fits the whole map
      this.face = new Image(); this.face.onload = () => this.draw(); this.face.src = "/avatar/face_64.png";
      this._bind();
      new ResizeObserver(() => this.resize()).observe(canvas.parentElement);
    }

    // ---- data -----------------------------------------------------------------------------------
    setData(data) {
      const old = this.byId, fresh = !this.nodes.length;
      this.byId = new Map(); this.adj = new Map();
      this.nodes = data.nodes.map((n) => {
        const o = old.get(n.id);
        const node = Object.assign({}, n, o ? { x: o.x, y: o.y, vx: 0, vy: 0 } : {});
        node.r = (BASE_R[n.type] || 5) + Math.min(6, Math.sqrt(n.degree || 0) * (n.type === "tech" ? 1.1 : 0.5));
        this.byId.set(n.id, node); this.adj.set(n.id, []);
        return node;
      });
      this.links = data.edges.filter((e) => this.byId.has(e.source) && this.byId.has(e.target)).map((e) => {
        const a = this.byId.get(e.source), b = this.byId.get(e.target);
        this.adj.get(a.id).push({ node: b, rel: e.rel, out: true });
        this.adj.get(b.id).push({ node: a, rel: e.rel, out: false });
        return { a, b, rel: e.rel, len: LINK_LEN[`${a.type}>${b.type}`] || 50 };
      });
      let placed = 0;
      for (const n of this.nodes) {
        if (n.x !== undefined) continue;
        const near = (this.adj.get(n.id) || []).map((l) => l.node).find((m) => m.x !== undefined);
        const t = hash(n.id) * Math.PI * 2, rr = near ? 30 : 80 + hash(n.id + "r") * 260;
        const cx = near ? near.x : (n.cat === "skill" || n.cat === "app" || n.type === "inem" ? -200 : 200);
        n.x = cx + Math.cos(t) * rr; n.y = (near ? near.y : 0) + Math.sin(t) * rr; n.vx = n.vy = 0; placed++;
      }
      if (this.sel && !this.byId.has(this.sel.id)) this.sel = null;
      else if (this.sel) this.sel = this.byId.get(this.sel.id);
      this.data = data;
      if (fresh || placed > 0) {
        this.alpha = fresh ? 1 : 0.4;
        for (let i = 0; i < (fresh ? 260 : 80); i++) this.tick();  // settle before the first frame
        if (fresh) this.fit(false);
      }
      this.kick(0.15);
      this.opts.onSelect && this.opts.onSelect(this.sel);
    }

    visible(n) { return !this.hidden.has(n.cat) || n.cat === "hub"; }

    // ---- physics --------------------------------------------------------------------------------------
    tick() {
      const ns = this.nodes.filter((n) => this.visible(n)), a = this.alpha;
      for (let i = 0; i < ns.length; i++) {
        const p = ns[i];
        for (let j = i + 1; j < ns.length; j++) {
          const q = ns[j];
          let dx = q.x - p.x, dy = q.y - p.y, d2 = dx * dx + dy * dy;
          if (d2 > 90000) continue;
          if (d2 < 1) { dx = hash(p.id + q.id) - 0.5; dy = 0.5 - hash(q.id + p.id); d2 = 1; }
          const f = (Math.min(4, (p.r + q.r) / 6) * 260 * a) / d2;
          p.vx -= dx * f; p.vy -= dy * f; q.vx += dx * f; q.vy += dy * f;
        }
      }
      for (const l of this.links) {
        if (!this.visible(l.a) || !this.visible(l.b)) continue;
        const dx = l.b.x - l.a.x, dy = l.b.y - l.a.y, d = Math.sqrt(dx * dx + dy * dy) || 1;
        const f = ((d - l.len) / d) * 0.06 * a;
        l.a.vx += dx * f; l.a.vy += dy * f; l.b.vx -= dx * f; l.b.vy -= dy * f;
      }
      for (const n of ns) {
        // two halves: what Inem can do on the left, what she knows about Master on the right
        const hub = n.type === "inem" || n.type === "master";
        const left = n.type === "inem" || n.cat === "skill" || n.cat === "app";
        const ax = (left ? -1 : 1) * (hub ? 200 : 260), g = hub ? 0.12 : 0.012;
        n.vx += (ax - n.x) * g * a; n.vy += -n.y * (hub ? g : 0.006) * a;
        if (n.fx !== undefined) { n.x = n.fx; n.y = n.fy; n.vx = n.vy = 0; continue; }
        n.vx *= 0.6; n.vy *= 0.6;
        n.x += Math.max(-30, Math.min(30, n.vx)); n.y += Math.max(-30, Math.min(30, n.vy));
      }
      this.alpha *= 0.985;
    }

    kick(a = 0.3) {
      this.alpha = Math.max(this.alpha, a);
      if (reduced) { while (this.alpha > 0.02) this.tick(); return this.draw(); }
      if (!this.raf) this.raf = requestAnimationFrame(() => this._frame());
    }

    _frame() {
      this.raf = 0;
      if (this.alpha > 0.02) { this.tick(); this.raf = requestAnimationFrame(() => this._frame()); }
      this.draw();
    }

    // ---- drawing ------------------------------------------------------------------------------------
    resize() {
      const box = this.c.parentElement.getBoundingClientRect(), dpr = window.devicePixelRatio || 1;
      this.w = Math.max(200, box.width); this.h = Math.max(200, box.height);
      this.c.width = this.w * dpr; this.c.height = this.h * dpr;
      this.c.style.width = this.w + "px"; this.c.style.height = this.h + "px";
      this.ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      if (!this.touched && this.nodes.length) this.fit(false);
      this.draw();
    }

    toScreen(n) { return [n.x * this.view.k + this.view.x + this.w / 2, n.y * this.view.k + this.view.y + this.h / 2]; }
    toWorld(x, y) { return [(x - this.w / 2 - this.view.x) / this.view.k, (y - this.h / 2 - this.view.y) / this.view.k]; }

    fit(animate = true) {
      const ns = this.nodes.filter((n) => this.visible(n));
      if (!ns.length) return;
      let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
      for (const n of ns) { x0 = Math.min(x0, n.x); y0 = Math.min(y0, n.y); x1 = Math.max(x1, n.x); y1 = Math.max(y1, n.y); }
      const k = Math.min(2, 0.9 * Math.min(this.w / (x1 - x0 + 60), this.h / (y1 - y0 + 60)));
      this.view = { k, x: -((x0 + x1) / 2) * k, y: -((y0 + y1) / 2) * k };
      if (animate !== false) this.draw();
    }

    center(n) { this.view.x = -n.x * this.view.k; this.view.y = -n.y * this.view.k; }

    focusSet() {
      if (!this.sel) return null;
      const s = new Set([this.sel.id]);
      for (const l of this.adj.get(this.sel.id) || []) s.add(l.node.id);
      return s;
    }

    shape(ctx, n, x, y, r) {
      const kind = n.type === "topic" ? "ring" : (CATS[n.cat] || CATS.personal).shape;
      ctx.beginPath();
      if (kind === "square") ctx.roundRect(x - r * 0.9, y - r * 0.9, r * 1.8, r * 1.8, r * 0.35);
      else if (kind === "triangle") { ctx.moveTo(x, y - r * 1.15); ctx.lineTo(x + r * 1.05, y + r * 0.75); ctx.lineTo(x - r * 1.05, y + r * 0.75); ctx.closePath(); }
      else if (kind === "diamond") { ctx.moveTo(x, y - r * 1.2); ctx.lineTo(x + r * 1.2, y); ctx.lineTo(x, y + r * 1.2); ctx.lineTo(x - r * 1.2, y); ctx.closePath(); }
      else if (kind === "hexagon") { for (let i = 0; i < 6; i++) { const t = Math.PI / 6 + (i * Math.PI) / 3; ctx[i ? "lineTo" : "moveTo"](x + Math.cos(t) * r * 1.1, y + Math.sin(t) * r * 1.1); } ctx.closePath(); }
      else ctx.arc(x, y, r, 0, Math.PI * 2);
      return kind;
    }

    draw() {
      const ctx = this.ctx, k = this.view.k, focus = this.focusSet();
      ctx.clearRect(0, 0, this.w, this.h);
      ctx.lineCap = "round";
      for (const l of this.links) {  // links under the nodes, recessive unless they belong to the selection
        if (!this.visible(l.a) || !this.visible(l.b)) continue;
        const on = focus && this.sel && (l.a === this.sel || l.b === this.sel);
        const [x1, y1] = this.toScreen(l.a), [x2, y2] = this.toScreen(l.b);
        ctx.strokeStyle = on ? "rgba(142,43,58,.75)" : focus ? "rgba(43,29,26,.05)" : "rgba(43,29,26,.16)";
        ctx.lineWidth = on ? 1.6 : 1;
        if (l.rel === "menyebut") ctx.setLineDash([3, 3]);
        ctx.beginPath(); ctx.moveTo(x1, y1); ctx.lineTo(x2, y2); ctx.stroke();
        ctx.setLineDash([]);
      }
      const labels = [];
      const order = this.nodes.filter((n) => this.visible(n)).sort((a, b) => a.r - b.r);
      for (const n of order) {
        const [x, y] = this.toScreen(n), r = Math.max(2.5, n.r * Math.sqrt(k));
        if (x < -40 || y < -40 || x > this.w + 40 || y > this.h + 40) continue;
        const dim = (focus && !focus.has(n.id)) || (this.matches.size && !this.matches.has(n.id));
        ctx.globalAlpha = dim ? 0.18 : 1;
        const cat = CATS[n.cat] || CATS.personal;
        if (n.type === "inem" && this.face.complete && this.face.naturalWidth) {
          ctx.save(); ctx.beginPath(); ctx.arc(x, y, r, 0, Math.PI * 2); ctx.clip();
          ctx.drawImage(this.face, x - r, y - r, r * 2, r * 2); ctx.restore();
          ctx.beginPath(); ctx.arc(x, y, r, 0, Math.PI * 2); ctx.strokeStyle = GOLD; ctx.lineWidth = 3; ctx.stroke();
        } else {
          const kind = this.shape(ctx, n, x, y, r);
          if (kind === "ring") {
            ctx.fillStyle = SURFACE; ctx.fill(); ctx.strokeStyle = n.type === "source" ? BURGUNDY : cat.color;
            ctx.lineWidth = n.type === "source" ? 3.5 : 2.2; ctx.stroke();
            if (n.type === "source") { ctx.beginPath(); ctx.arc(x, y, r * 0.45, 0, Math.PI * 2); ctx.fillStyle = GOLD; ctx.fill(); }
          } else {
            ctx.fillStyle = cat.color; ctx.fill();
            ctx.strokeStyle = n.type === "master" ? GOLD : "rgba(43,29,26,.55)"; ctx.lineWidth = n.type === "master" ? 3 : 1.2; ctx.stroke();
          }
          if (n.late) { ctx.beginPath(); ctx.arc(x + r * 0.8, y - r * 0.8, 2.6, 0, Math.PI * 2); ctx.fillStyle = "#b0661a"; ctx.fill(); }
        }
        if (this.sel === n || this.hover === n) {
          ctx.beginPath(); ctx.arc(x, y, r + 4, 0, Math.PI * 2); ctx.strokeStyle = BURGUNDY; ctx.lineWidth = 2; ctx.stroke();
        }
        ctx.globalAlpha = 1;
        const show = this.sel === n || this.hover === n || this.matches.has(n.id) || (focus ? focus.has(n.id)
          : ALWAYS_LABEL.has(n.type) || (n.type === "tech" && n.degree >= 3) || n.cat === "app" || n.cat === "money" || k >= 1.7);
        if (show && !dim) labels.push({ n, x, y: y + r + 10, pri: (this.sel === n || this.hover === n ? 100 : 0) + n.r });
      }
      labels.sort((a, b) => b.pri - a.pri);
      const placed = [];
      ctx.textAlign = "center"; ctx.textBaseline = "middle"; ctx.lineJoin = "round";
      for (const L of labels) {  // greedy: important labels first, skip the ones that would overlap
        const big = ALWAYS_LABEL.has(L.n.type) && L.n.type !== "project";
        ctx.font = `${big ? 600 : 400} ${big ? 12 : 11}px -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif`;
        const text = L.n.label.length > 32 ? L.n.label.slice(0, 31) + "…" : L.n.label;
        const w = ctx.measureText(text).width + 6, box = [L.x - w / 2, L.y - 7, L.x + w / 2, L.y + 7];
        if (L.pri < 100 && placed.some((p) => box[0] < p[2] && box[2] > p[0] && box[1] < p[3] && box[3] > p[1])) continue;
        placed.push(box);
        ctx.strokeStyle = SURFACE; ctx.lineWidth = 3.5; ctx.strokeText(text, L.x, L.y);
        ctx.fillStyle = big ? BURGUNDY : INK; ctx.fillText(text, L.x, L.y);
      }
    }

    // ---- interaction -----------------------------------------------------------------------------------
    nodeAt(px, py) {
      let best = null, bd = Infinity;
      for (const n of this.nodes) {
        if (!this.visible(n)) continue;
        const [x, y] = this.toScreen(n), r = Math.max(2.5, n.r * Math.sqrt(this.view.k)) + 5;  // hit area > mark
        const d = (x - px) ** 2 + (y - py) ** 2;
        if (d < r * r && d < bd) { best = n; bd = d; }
      }
      return best;
    }

    _bind() {
      const c = this.c;
      let drag = null;
      const pos = (e) => { const b = c.getBoundingClientRect(); return [e.clientX - b.left, e.clientY - b.top]; };
      c.addEventListener("pointerdown", (e) => {
        const [x, y] = pos(e), n = this.nodeAt(x, y);
        drag = { n, x, y, vx: this.view.x, vy: this.view.y, moved: false };
        c.setPointerCapture(e.pointerId);
      });
      c.addEventListener("pointermove", (e) => {
        const [x, y] = pos(e);
        if (drag) {
          if (Math.abs(x - drag.x) + Math.abs(y - drag.y) > 3) drag.moved = true;
          if (!drag.moved) return;
          this.touched = true;
          if (drag.n) { const [wx, wy] = this.toWorld(x, y); drag.n.fx = wx; drag.n.fy = wy; this.kick(0.2); }
          else { this.view.x = drag.vx + x - drag.x; this.view.y = drag.vy + y - drag.y; this.draw(); }
          return;
        }
        const n = this.nodeAt(x, y);
        if (n !== this.hover) { this.hover = n; this.draw(); }
        c.style.cursor = n ? "pointer" : "grab";
        this._tip(n, x, y);
      });
      const end = (e) => {
        if (!drag) return;
        if (drag.n) { delete drag.n.fx; delete drag.n.fy; }
        if (!drag.moved) this.select(drag.n, false);
        drag = null;
      };
      c.addEventListener("pointerup", end);
      c.addEventListener("pointercancel", end);
      c.addEventListener("pointerleave", () => { if (!drag) { this.hover = null; this._tip(null); this.draw(); } });
      c.addEventListener("wheel", (e) => {
        e.preventDefault();
        this.touched = true;
        const [x, y] = pos(e), [wx, wy] = this.toWorld(x, y);
        const k = Math.max(0.2, Math.min(5, this.view.k * Math.exp(-e.deltaY * 0.0015)));
        this.view.k = k; this.view.x = x - this.w / 2 - wx * k; this.view.y = y - this.h / 2 - wy * k;
        this.draw();
      }, { passive: false });
      c.addEventListener("dblclick", (e) => { if (!this.nodeAt(...pos(e))) this.fit(); });
    }

    _tip(n, x, y) {
      if (!n) return this.tip.classList.add("hidden");
      const t = this.data.types[n.type] || n.type;
      let rel = "";
      if (this.sel && n !== this.sel) {
        const l = (this.adj.get(this.sel.id) || []).find((l) => l.node === n);
        if (l) rel = l.out ? `${this.sel.label} ${l.rel} ini` : `ini ${l.rel} ${this.sel.label}`;
      }
      this.tip.innerHTML = "";
      const b = document.createElement("b"); b.textContent = n.label;
      const s = document.createElement("small"); s.textContent = t + (n.degree ? ` · ${n.degree} hubungan` : "");
      this.tip.append(b, s);
      if (rel) { const r = document.createElement("small"); r.textContent = rel; this.tip.append(r); }
      this.tip.classList.remove("hidden");
      const tw = this.tip.offsetWidth, th = this.tip.offsetHeight;
      this.tip.style.left = Math.min(this.w - tw - 4, Math.max(4, x + 12)) + "px";
      this.tip.style.top = Math.min(this.h - th - 4, Math.max(4, y + 12)) + "px";
    }

    select(n, center = true) {
      this.sel = n || null;
      if (n && center) this.center(n);
      this.draw();
      this.opts.onSelect && this.opts.onSelect(this.sel);
    }

    selectId(id) { const n = this.byId.get(id); if (n) { if (!this.visible(n)) this.toggleCat(n.cat, true); this.select(n); } }

    search(q) {
      q = (q || "").trim().toLowerCase();
      this.matches = new Set(q ? this.nodes.filter((n) => this.visible(n) && (n.label.toLowerCase().includes(q)
        || (n.name || "").toLowerCase().includes(q))).map((n) => n.id) : []);
      this.draw();
      return [...this.matches].map((id) => this.byId.get(id)).sort((a, b) => b.degree - a.degree);
    }

    toggleCat(cat, on) {
      if (on === undefined) on = this.hidden.has(cat);
      if (on) this.hidden.delete(cat); else this.hidden.add(cat);
      if (this.sel && !this.visible(this.sel)) this.select(null);
      this.kick(0.3);
      return on;
    }

    neighbours(n) { return this.adj.get(n.id) || []; }
  }
  GraphView.CATS = CATS;
  window.GraphView = GraphView;
})();
