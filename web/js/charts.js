// Chart components drawn on <canvas>, with no external libraries so the device works offline.
//   Sweep      - live patient-monitor style waveform (erase bar sweeping left to right)
//   TimeChart  - time-series chart with zoom (wheel / pinch), pan (drag), range select
//                (shift-drag or "select" mode) and a hover read-out; charts in one
//                ChartGroup share their time axis.

function cssVar(name) { return getComputedStyle(document.documentElement).getPropertyValue(name).trim(); }

function fitCanvas(canvas, ctx) {
  const dpr = window.devicePixelRatio || 1, r = canvas.getBoundingClientRect();
  const w = Math.round(r.width * dpr), h = Math.round(r.height * dpr);
  if (canvas.width !== w || canvas.height !== h) {
    canvas.width = w; canvas.height = h;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    return { w: r.width, h: r.height, resized: true };
  }
  return { w: r.width, h: r.height, resized: false };
}

// ── Sweep (from the original monitor.html, now a shared component) ──────────
export class Sweep {
  constructor(canvas, color, seconds = 6) {
    this.canvas = canvas; this.ctx = canvas.getContext("2d"); this.color = color; this.seconds = seconds;
    this.rate = 128; this.queue = []; this.carry = 0; this.x = 0; this.prevY = null; this.lastArrival = 0;
    this.lo = 0; this.hi = 255; this.curLo = 255; this.curHi = 0; this.w = 0; this.h = 0;
  }
  push(samples) {
    const now = performance.now();
    if (this.lastArrival) {
      const dt = (now - this.lastArrival) / 1000;
      if (dt > 0.05 && dt < 5) this.rate = this.rate * 0.7 + (samples.length / dt) * 0.3;
    }
    this.lastArrival = now;
    this.queue.push(...samples);
    const maxQ = Math.ceil(this.rate * 2);
    if (this.queue.length > maxQ) this.queue.splice(0, this.queue.length - maxQ);
  }
  y(v) {
    const pad = 16, span = Math.max(this.hi - this.lo, 40), mid = (this.hi + this.lo) / 2;
    return this.h / 2 - ((v - mid) / span) * (this.h - 2 * pad);
  }
  step(dt) {
    const fit = fitCanvas(this.canvas, this.ctx);
    this.w = fit.w; this.h = fit.h;
    if (fit.resized) { this.x = 0; this.prevY = null; }
    if (!this.w || !this.h) { this.queue.length = 0; return; }
    this.carry += this.rate * dt;
    let n = Math.min(Math.floor(this.carry), this.queue.length);
    this.carry -= Math.floor(this.carry);
    if (!this.queue.length) this.carry = 0;
    const ctx = this.ctx, dx = this.w / (this.rate * this.seconds);
    ctx.strokeStyle = this.color; ctx.lineWidth = 2; ctx.lineJoin = "round"; ctx.lineCap = "round";
    ctx.shadowColor = this.color; ctx.shadowBlur = 6;
    while (n-- > 0) {
      const v = this.queue.shift();
      this.curLo = Math.min(this.curLo, v); this.curHi = Math.max(this.curHi, v);
      const nx = this.x + dx, ny = this.y(v);
      ctx.clearRect(this.x, 0, dx + 14, this.h);
      if (this.prevY !== null) { ctx.beginPath(); ctx.moveTo(this.x, this.prevY); ctx.lineTo(nx, ny); ctx.stroke(); }
      this.x = nx; this.prevY = ny;
      if (this.x >= this.w) {
        this.x = 0; this.prevY = null;
        this.lo = this.curLo; this.hi = this.curHi; this.curLo = 255; this.curHi = 0;
      }
    }
    ctx.shadowBlur = 0;
  }
}

// ── TimeChart ───────────────────────────────────────────────────────────────
export function fmtAxisTime(s) {
  const neg = s < 0; s = Math.abs(s);
  const m = Math.floor(s / 60), sec = s - m * 60;
  const txt = m ? `${m}:${sec.toFixed(sec % 1 ? 1 : 0).padStart(sec % 1 ? 4 : 2, "0")}` : `${sec.toFixed(sec % 1 ? 1 : 0)}s`;
  return (neg ? "-" : "") + txt;
}

function niceStep(span, target) {
  const raw = span / Math.max(1, target), mag = 10 ** Math.floor(Math.log10(raw)), n = raw / mag;
  return (n < 1.5 ? 1 : n < 3 ? 2 : n < 7 ? 5 : 10) * mag;
}

export class ChartGroup {
  constructor() { this.charts = new Set(); this.x0 = 0; this.x1 = 1; this.min = 0; this.max = 1; this.listeners = new Set(); }
  add(chart) { this.charts.add(chart); chart.group = this; }
  remove(chart) { this.charts.delete(chart); }
  setExtent(min, max) { this.min = min; this.max = Math.max(max, min + 0.001); this.setView(min, this.max); }
  setView(x0, x1, source) {
    const minSpan = 0.25, full = this.max - this.min;
    let span = Math.min(Math.max(x1 - x0, minSpan), full);
    x0 = Math.max(this.min, Math.min(x0, this.max - span));
    this.x0 = x0; this.x1 = x0 + span;
    this.charts.forEach(c => c.draw());
    this.listeners.forEach(fn => fn(this.x0, this.x1, source));
  }
  onChange(fn) { this.listeners.add(fn); }
}

export class TimeChart {
  // opts: {title, color, unit, decimals, height, yMin, yMax, fetch(x0,x1,px) -> {t,v}|{t,min,max}, markers}
  constructor(container, opts) {
    this.opts = { height: 150, decimals: 1, ...opts };
    this.box = document.createElement("div");
    this.box.className = "chart-box";
    this.box.innerHTML = `<canvas style="height:${this.opts.height}px"></canvas><span class="c-title"></span><span class="c-loading"></span>`;
    this.box.querySelector(".c-title").textContent = opts.title || "";
    this.box.querySelector(".c-title").style.color = opts.color;
    container.appendChild(this.box);
    this.canvas = this.box.querySelector("canvas");
    this.ctx = this.canvas.getContext("2d");
    this.series = [];        // [{t, v, color, label}] static data
    this.remote = null;      // fetched window for waveform charts
    this.markers = [];       // [{t, label, color}]
    this.hover = null;
    this.selectMode = false;
    this._bind();
    this._ro = new ResizeObserver(() => this.draw());
    this._ro.observe(this.box);
  }

  destroy() { this._ro.disconnect(); this.group?.remove(this); this.box.remove(); }
  setSeries(series) { this.series = series; this.draw(); }
  setMarkers(markers) { this.markers = markers; this.draw(); }

  async refresh() {   // fetch the visible window for remote (waveform) charts
    if (!this.opts.fetch || !this.group) return;
    const { x0, x1 } = this.group, px = Math.max(200, Math.round(this.canvas.getBoundingClientRect().width));
    const token = (this._req = (this._req || 0) + 1);
    this.box.querySelector(".c-loading").textContent = "loading…";
    try {
      const data = await this.opts.fetch(x0, x1, px * 2);
      if (token !== this._req) return;
      this.remote = data;
      this.box.querySelector(".c-loading").textContent = data.mode === "envelope" ? "overview" : "";
      this.draw();
    } catch (e) {
      if (token === this._req) this.box.querySelector(".c-loading").textContent = "unavailable";
    }
  }

  _visibleRange() {
    const { x0, x1 } = this.group;
    let lo = Infinity, hi = -Infinity;
    const scan = (t, arrays) => {
      for (let i = 0; i < t.length; i++) {
        if (t[i] < x0 || t[i] > x1) continue;
        for (const a of arrays) { const v = a[i]; if (v != null) { if (v < lo) lo = v; if (v > hi) hi = v; } }
      }
    };
    this.series.forEach(s => scan(s.t, [s.v]));
    if (this.remote) scan(this.remote.t, this.remote.mode === "envelope" ? [this.remote.min, this.remote.max] : [this.remote.v]);
    if (this.opts.yMin != null) lo = Math.min(lo, this.opts.yMin);
    if (this.opts.yMax != null) hi = Math.max(hi, this.opts.yMax);
    if (!isFinite(lo)) { lo = 0; hi = 1; }
    if (hi - lo < (this.opts.minSpan || 1e-6)) { const m = (hi + lo) / 2, h = (this.opts.minSpan || 1) / 2; lo = m - h; hi = m + h; }
    const pad = (hi - lo) * 0.1;
    return [lo - pad, hi + pad];
  }

  draw() {
    if (!this.group) return;
    const { w, h } = fitCanvas(this.canvas, this.ctx);
    if (!w || !h) return;
    const ctx = this.ctx, L = 52, R = 10, T = 26, B = 22, pw = w - L - R, ph = h - T - B;
    const { x0, x1 } = this.group;
    const [y0, y1] = this._visibleRange();
    const X = t => L + (t - x0) / (x1 - x0) * pw;
    const Y = v => T + ph - (v - y0) / (y1 - y0) * ph;
    this._geom = { L, R, T, B, pw, ph, X, x0, x1 };
    ctx.clearRect(0, 0, w, h);

    // grid + axes
    const grid = cssVar("--grid"), faint = cssVar("--faint");
    ctx.font = "11px " + cssVar("--font");
    ctx.fillStyle = faint; ctx.strokeStyle = grid; ctx.lineWidth = 1;
    const xs = niceStep(x1 - x0, Math.max(2, pw / (this.opts.fmtX ? 150 : 110)));
    ctx.textAlign = "center"; ctx.textBaseline = "top";
    for (let t = Math.ceil(x0 / xs) * xs; t <= x1; t += xs) {
      const x = Math.round(X(t)) + .5;
      ctx.beginPath(); ctx.moveTo(x, T); ctx.lineTo(x, T + ph); ctx.stroke();
      ctx.fillText((this.opts.fmtX || fmtAxisTime)(+t.toFixed(3)), x, T + ph + 5);
    }
    const ys = niceStep(y1 - y0, Math.max(2, ph / 34));
    ctx.textAlign = "right"; ctx.textBaseline = "middle";
    const yd = Math.max(0, -Math.floor(Math.log10(ys)));
    for (let v = Math.ceil(y0 / ys) * ys; v <= y1; v += ys) {
      const y = Math.round(Y(v)) + .5;
      ctx.beginPath(); ctx.moveTo(L, y); ctx.lineTo(L + pw, y); ctx.stroke();
      ctx.fillText(v.toFixed(Math.min(yd, 3)), L - 8, y);
    }

    ctx.save();
    ctx.beginPath(); ctx.rect(L, T - 2, pw, ph + 4); ctx.clip();

    // markers (alarms / events)
    for (const m of this.markers) {
      if (m.t < x0 || m.t > x1) continue;
      const x = Math.round(X(m.t)) + .5;
      ctx.strokeStyle = m.color || cssVar("--warn"); ctx.globalAlpha = .55; ctx.setLineDash([3, 3]);
      ctx.beginPath(); ctx.moveTo(x, T); ctx.lineTo(x, T + ph); ctx.stroke();
      ctx.setLineDash([]); ctx.globalAlpha = 1;
    }

    // data
    ctx.lineWidth = 1.6; ctx.lineJoin = "round";
    for (const s of this.series) this._line(s.t, s.v, s.color || this.opts.color, X, Y, x0, x1);
    if (this.remote) {
      if (this.remote.mode === "envelope") {
        ctx.fillStyle = this.opts.color; ctx.globalAlpha = .85;
        const t = this.remote.t;
        for (let i = 0; i < t.length; i++) {
          const x = X(t[i]), ya = Y(this.remote.max[i]), yb = Y(this.remote.min[i]);
          ctx.fillRect(x - .6, ya, 1.2, Math.max(1, yb - ya));
        }
        ctx.globalAlpha = 1;
      } else {
        this._line(this.remote.t, this.remote.v, this.opts.color, X, Y, x0, x1);
      }
    }

    // selection rectangle
    if (this._sel) {
      const a = Math.min(this._sel.a, this._sel.b), b = Math.max(this._sel.a, this._sel.b);
      ctx.fillStyle = cssVar("--accent"); ctx.globalAlpha = .15; ctx.fillRect(a, T, b - a, ph); ctx.globalAlpha = 1;
    }
    ctx.restore();

    // hover read-out
    if (this.hover != null && this.hover >= L && this.hover <= L + pw) {
      const t = x0 + (this.hover - L) / pw * (x1 - x0);
      ctx.strokeStyle = cssVar("--muted"); ctx.globalAlpha = .5;
      ctx.beginPath(); ctx.moveTo(this.hover + .5, T); ctx.lineTo(this.hover + .5, T + ph); ctx.stroke(); ctx.globalAlpha = 1;
      const parts = [(this.opts.fmtX || fmtAxisTime)(+t.toFixed(2))];
      for (const s of this.series) {
        const v = nearest(s.t, s.v, t);
        if (v !== undefined) parts.push(`${s.label ? s.label + " " : ""}${v == null ? "--" : v.toFixed(this.opts.decimals)}${this.opts.unit ? " " + this.opts.unit : ""}`);
      }
      if (this.remote?.mode === "raw") {
        const v = nearest(this.remote.t, this.remote.v, t);
        if (v !== undefined) parts.push(String(v));
      }
      const text = parts.join("   ");
      ctx.font = "600 12px " + cssVar("--font");
      const tw = ctx.measureText(text).width + 16;
      const bx = Math.min(Math.max(this.hover + 10, L), L + pw - tw);
      ctx.fillStyle = cssVar("--panel-3"); ctx.globalAlpha = .95;
      roundRect(ctx, bx, T + 2, tw, 22, 6); ctx.fill(); ctx.globalAlpha = 1;
      ctx.fillStyle = cssVar("--text"); ctx.textAlign = "left"; ctx.textBaseline = "middle";
      ctx.fillText(text, bx + 8, T + 13);
    }
  }

  _line(t, v, color, X, Y, x0, x1) {
    const ctx = this.ctx;
    ctx.strokeStyle = color; ctx.beginPath();
    let pen = false;
    let start = lowerBound(t, x0) - 1, end = lowerBound(t, x1) + 1;
    start = Math.max(0, start); end = Math.min(t.length, end + 1);
    const step = Math.max(1, Math.floor((end - start) / 4000));
    for (let i = start; i < end; i += step) {
      if (v[i] == null) { pen = false; continue; }
      const x = X(t[i]), y = Y(v[i]);
      pen ? ctx.lineTo(x, y) : ctx.moveTo(x, y);
      pen = true;
    }
    ctx.stroke();
  }

  _bind() {
    const c = this.canvas, pointers = new Map();
    let drag = null, pinch = null;
    const localX = e => e.clientX - c.getBoundingClientRect().left;
    const timeAt = x => { const g = this._geom; return g.x0 + (x - g.L) / g.pw * (g.x1 - g.x0); };

    c.addEventListener("wheel", e => {
      if (!this._geom) return;
      e.preventDefault();
      const g = this.group, t = timeAt(localX(e)), k = Math.exp(e.deltaY * 0.0015);
      g.setView(t - (t - g.x0) * k, t + (g.x1 - t) * k, this);
    }, { passive: false });

    c.addEventListener("pointerdown", e => {
      c.setPointerCapture(e.pointerId);
      pointers.set(e.pointerId, localX(e));
      if (pointers.size === 2) {
        const [a, b] = [...pointers.values()];
        pinch = { d: Math.abs(a - b), x0: this.group.x0, x1: this.group.x1, mid: timeAt((a + b) / 2) };
        drag = null; this._sel = null;
      } else if (e.shiftKey || this.selectMode) {
        this._sel = { a: localX(e), b: localX(e) };
      } else {
        drag = { x: localX(e), x0: this.group.x0, x1: this.group.x1 };
      }
    });
    c.addEventListener("pointermove", e => {
      const x = localX(e);
      if (pointers.has(e.pointerId)) pointers.set(e.pointerId, x);
      if (pinch && pointers.size === 2) {
        const [a, b] = [...pointers.values()];
        const k = pinch.d / Math.max(10, Math.abs(a - b));
        this.group.setView(pinch.mid - (pinch.mid - pinch.x0) * k, pinch.mid + (pinch.x1 - pinch.mid) * k, this);
        return;
      }
      if (this._sel) { this._sel.b = x; this.draw(); return; }
      if (drag) {
        const g = this._geom, dt = (x - drag.x) / g.pw * (drag.x1 - drag.x0);
        this.group.setView(drag.x0 - dt, drag.x1 - dt, this);
        return;
      }
      this.group.charts.forEach(ch => { ch.hover = x; ch.draw(); });
    });
    const end = e => {
      pointers.delete(e.pointerId);
      if (pointers.size < 2) pinch = null;
      if (this._sel) {
        const a = Math.min(this._sel.a, this._sel.b), b = Math.max(this._sel.a, this._sel.b);
        this._sel = null;
        if (b - a > 6) this.group.setView(timeAt(a), timeAt(b), this); else this.draw();
      }
      drag = null;
    };
    c.addEventListener("pointerup", end);
    c.addEventListener("pointercancel", end);
    c.addEventListener("pointerleave", () => this.group?.charts.forEach(ch => { ch.hover = null; ch.draw(); }));
    c.addEventListener("dblclick", () => this.group.setView(this.group.min, this.group.max, this));
  }
}

function lowerBound(arr, x) {
  let lo = 0, hi = arr.length;
  while (lo < hi) { const m = (lo + hi) >> 1; if (arr[m] < x) lo = m + 1; else hi = m; }
  return lo;
}

function nearest(t, v, x) {
  if (!t.length) return undefined;
  let i = lowerBound(t, x);
  if (i >= t.length) i = t.length - 1;
  if (i > 0 && Math.abs(t[i - 1] - x) < Math.abs(t[i] - x)) i--;
  return v[i];
}

function roundRect(ctx, x, y, w, h, r) {
  ctx.beginPath();
  ctx.moveTo(x + r, y); ctx.arcTo(x + w, y, x + w, y + h, r); ctx.arcTo(x + w, y + h, x, y + h, r);
  ctx.arcTo(x, y + h, x, y, r); ctx.arcTo(x, y, x + w, y, r); ctx.closePath();
}
