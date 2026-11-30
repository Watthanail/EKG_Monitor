// Monitor: every parameter the connected monitor provides, live.
// Tiles, waveforms and trends appear only for data the hardware actually sends.
import { $, bus, esc, fmtNum } from "../core.js";
import { ChartGroup, Sweep, TimeChart } from "../charts.js";
import { icon } from "../icons.js";

const GROUP_COLOR = { ecg: "--ecg", spo2: "--spo2", resp: "--resp", temp: "--temp", st: "--st", other: "--accent" };
const TREND_WINDOW_S = 300, KEEP_S = 3600;
const TRENDS = [
  { id: "hr", title: "HR / PR", unit: "bpm", keys: [["hr", "--ecg", "HR"], ["pr", "--spo2", "PR"]], decimals: 0, minSpan: 10 },
  { id: "spo2", title: "SpO₂", unit: "%", keys: [["spo2", "--spo2", ""]], decimals: 0, minSpan: 4 },
  { id: "temp", title: "Temperature", unit: "°C", keys: [["t1", "--temp", "T1"], ["t2", "--resp", "T2"]], decimals: 1, minSpan: 1 },
  { id: "st", title: "ST", unit: "mV", keys: [["st1", "--st", "ST1"], ["st2", "--ecg", "ST2"], ["st3", "--spo2", "ST3"]], decimals: 2, minSpan: .2 },
];

let root, app, active = false, raf = 0, last = 0;
let ecgView = localStorage.getItem("vs-ecg-view") || "3";
const rows = new Map();            // channel -> {el, sweep, group}
let selectedLeads = [];
const history = {};                // key -> {t:[], v:[]}
let group = null, trendCharts = [], following = true;

const color = v => getComputedStyle(document.documentElement).getPropertyValue(v).trim();
const wallClock = t => new Date(t * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });

export function init(el, application) {
  root = el; app = application;
  root.innerHTML = `
  <div class="alarm-bar" id="mon-alarms"></div>
  <div class="mon">
    <div>
      <div class="tiles" id="mon-tiles"></div>
      <div class="toolbar">
        <b style="font-size:15px">Waveforms</b><span class="spacer"></span>
        <div class="segmented" id="mon-ecg-view" role="group" aria-label="ECG leads shown">
          <button data-v="3">3 leads</button><button data-v="7">All leads</button></div>
      </div>
      <div class="waves" id="mon-waves"></div>
      <div class="empty waiting" id="mon-waiting">${icon("pulse")}<b>Waiting for data</b><span>Parameters appear here as soon as the monitor sends them.</span></div>
      <div class="toolbar" style="margin-top:22px">
        <b style="font-size:15px">Trends</b><span class="faint" style="font-size:13px">Scroll to zoom · drag to pan · shift-drag to select</span>
        <span class="spacer"></span><button class="btn btn-sm" id="mon-live" hidden>${icon("play")}Back to live</button>
      </div>
      <div class="an-charts" id="mon-trends"></div>
      <p class="mon-foot">Values are decoded from the connected patient monitor and shown for information. Always rely on the monitor's own display and alarms for clinical decisions.
        <span class="unverified"></span> marks a field whose decoding has not yet been verified on this monitor model.</p>
    </div>
    <div class="side-stack">
      <div class="card"><div class="card-head"><h3>Connection</h3><span id="mon-link-badge"></span></div><div class="card-body"><dl class="kv" id="mon-conn"></dl></div></div>
      <div class="card"><div class="card-head"><h3>Sensor status</h3></div><div class="card-body"><div class="sensor-list" id="mon-sensors"><span class="faint">No sensor information yet.</span></div></div></div>
      <div class="card"><div class="card-head"><h3>Monitor patient</h3></div><div class="card-body"><dl class="kv" id="mon-patient"><dt>—</dt><dd></dd></dl></div></div>
    </div>
  </div>`;
  root.querySelectorAll("#mon-ecg-view button").forEach(b => b.onclick = () => { ecgView = b.dataset.v; localStorage.setItem("vs-ecg-view", ecgView); layoutWaves(); });
  $("#mon-live", root).onclick = () => { following = true; $("#mon-live", root).hidden = true; followNow(); };

  group = new ChartGroup();
  group.onChange((x0, x1, source) => { if (source) { following = false; $("#mon-live", root).hidden = false; } });

  bus.on("live:waves", e => { if (active) e.waves.forEach(w => row(w.ch, w.group).sweep.push(w.samples)); });
  bus.on("live:vitals", e => {
    const t = Date.parse(e.ts) / 1000;
    for (const [k, v] of Object.entries(e.values)) {
      const h = history[k] || (history[k] = { t: [], v: [] });
      h.t.push(t); h.v.push(v);
      while (h.t.length && h.t[0] < t - KEEP_S) { h.t.shift(); h.v.shift(); }
    }
    if (active) updateTrends();
  });
  bus.on("live:status", s => { if (active) renderStatus(s); });
  bus.on("theme", () => { trendCharts.forEach(c => c.chart.draw()); rows.forEach(r => r.sweep.color = color(GROUP_COLOR[r.group] || "--accent")); });
}

export function show() {
  active = true;
  root.querySelectorAll("#mon-ecg-view button").forEach(b => b.classList.toggle("on", b.dataset.v === ecgView));
  last = performance.now();
  raf = requestAnimationFrame(frame);
  updateTrends();
}
export function hide() { active = false; cancelAnimationFrame(raf); }

function frame(now) {
  const dt = Math.min((now - last) / 1000, 0.25); last = now;
  for (const r of rows.values()) if (!r.el.hidden) r.sweep.step(dt);
  if (active) raf = requestAnimationFrame(frame);
}

// ── waveforms ───────────────────────────────────────────────────────────────
function row(channel, grp) {
  if (rows.has(channel)) return rows.get(channel);
  const el = document.createElement("div");
  el.className = "wave";
  const c = color(GROUP_COLOR[grp] || "--accent");
  el.innerHTML = `<span class="w-label" style="color:${c}">${esc(channel)}</span><span class="w-rate"></span><canvas></canvas>`;
  const r = { el, group: grp, sweep: new Sweep(el.querySelector("canvas"), c, 6) };
  rows.set(channel, r);
  layoutWaves();
  return r;
}

function layoutWaves() {
  const waves = $("#mon-waves", root);
  const order = { ecg: 0, spo2: 1, resp: 2, other: 3 };
  const list = [...rows.entries()].sort((a, b) => (order[a[1].group] ?? 9) - (order[b[1].group] ?? 9));
  const ecgNames = list.filter(([, r]) => r.group === "ecg").map(([c]) => c);
  const shownEcg = ecgView === "7" || !selectedLeads.length ? ecgNames : selectedLeads.filter(c => ecgNames.includes(c));
  for (const [channel, r] of list) {
    r.el.hidden = r.group === "ecg" && !shownEcg.includes(channel);
    const pos = selectedLeads.indexOf(channel);
    r.el.querySelector(".w-label").textContent = pos >= 0 && ecgView === "3" ? `ECG${pos + 1} · ${channel.replace("ECG ", "")}` : channel;
    waves.appendChild(r.el);
  }
  $("#mon-waiting", root).hidden = rows.size > 0;
  $("#mon-ecg-view", root).parentElement.hidden = rows.size === 0;
  root.querySelectorAll("#mon-ecg-view button").forEach(b => b.classList.toggle("on", b.dataset.v === ecgView));
}

// ── tiles & status ──────────────────────────────────────────────────────────
function limitText(key, limits) {
  const map = { hr: "hr", spo2: "spo2", pr: "pr", t1: "t1" };
  const l = limits[map[key]];
  return l ? `${l[1]}–${l[0]}` : "";
}

function renderStatus(s) {
  const params = app.info.parameters;
  const tiles = $("#mon-tiles", root);
  const keys = Object.keys(params).filter(k => s.values[k]);
  if (tiles.dataset.keys !== keys.join()) {
    tiles.dataset.keys = keys.join();
    tiles.innerHTML = keys.map(k => {
      const p = params[k], grp = k.startsWith("st") ? "st" : p.group;
      return `<div class="tile${k === "hr" ? " big" : ""}" data-k="${k}" style="--c:var(${GROUP_COLOR[grp]})">
        <div class="t-label"><span>${esc(p.label)}</span>${p.verified ? "" : '<span class="unverified" title="Decoding of this field is not yet verified on this monitor model"></span>'}</div>
        <div><span class="t-value num">--</span><span class="t-unit">${esc(p.unit)}</span></div>
        <div class="t-foot"><span class="t-lim"></span><span class="t-flag"></span></div></div>`;
    }).join("");
  }
  for (const k of keys) {
    const tile = tiles.querySelector(`[data-k="${k}"]`), v = s.values[k], p = params[k];
    tile.querySelector(".t-value").textContent = fmtNum(v.value, p.decimals);
    tile.querySelector(".t-lim").textContent = limitText(k, s.limits) ? `Limits ${limitText(k, s.limits)}` : "";
    tile.querySelector(".t-flag").innerHTML = v.sensor_off ? '<span class="t-off">Sensor off</span>' : v.value == null ? "No value" : "";
    tile.classList.toggle("stale", v.age_s > 10 || v.value == null);
  }

  $("#mon-alarms", root).innerHTML = s.alarms.map(a => `<span class="alarm">${icon("alert")}${esc(a.text)}</span>`).join("");

  const ch = Object.entries(s.channels).map(([c, i]) => `${c.replace("ECG ", "")} ${Math.round(i.rate)}/s`);
  for (const [c, i] of Object.entries(s.channels)) {
    const r = rows.get(c);
    if (r) r.el.querySelector(".w-rate").textContent = `${Math.round(i.rate)} samples/s`;
  }
  if (s.selected_leads.join() !== selectedLeads.join()) { selectedLeads = s.selected_leads; layoutWaves(); }

  const c = s.connection, l = s.link;
  const linkBadge = { ok: '<span class="badge ok">Receiving</span>', stalled: '<span class="badge warn">Stalled</span>',
                      "no-data": '<span class="badge">No data</span>', disconnected: '<span class="badge bad">Disconnected</span>' }[l.state] || "";
  $("#mon-link-badge", root).innerHTML = linkBadge;
  const source = { cms6000: "CMS6000 monitor (TCP)", demo: "Demo signals", replay: "Recorded replay" }[c.source] || c.source;
  $("#mon-conn", root).innerHTML = [
    ["Source", source], ["State", c.state + (c.detail ? ` · ${c.detail}` : "")], ["Monitor address", c.peer || "—"],
    ["Packets / s", l.packets_per_s], ["Last packet", l.last_rx_age_s == null ? "—" : `${l.last_rx_age_s} s ago`],
    ["Messages", l.messages.toLocaleString()], ["Waveforms", ch.length ? ch.join(", ") : "—"],
  ].map(([k, v]) => `<dt>${k}</dt><dd>${esc(v)}</dd>`).join("");

  const sensors = Object.entries(s.sensors);
  $("#mon-sensors", root).innerHTML = sensors.length
    ? sensors.map(([k, st]) => `<div class="sensor-row"><span>${esc(app.info.sensors[k] || k)}</span>${st === "ok" ? '<span class="badge ok">Connected</span>' : '<span class="badge warn">Off / not attached</span>'}</div>`).join("")
    : '<span class="faint">No sensor information yet.</span>';
  const mp = s.monitor_patient;
  $("#mon-patient", root).innerHTML = mp && (mp.id || mp.name)
    ? `<dt>Name</dt><dd>${esc(mp.name || "—")}</dd><dt>ID</dt><dd>${esc(mp.id || "—")}</dd>`
    : `<dt class="faint">Not provided by the monitor</dt><dd></dd>`;
}

// ── trends ──────────────────────────────────────────────────────────────────
function updateTrends() {
  const container = $("#mon-trends", root);
  for (const def of TRENDS) {
    const has = def.keys.some(([k]) => history[k]?.t.length);
    let entry = trendCharts.find(c => c.def.id === def.id);
    if (has && !entry) {
      const chart = new TimeChart(container, { title: `${def.title} (${def.unit})`, color: color(def.keys[0][1]), unit: def.unit,
        decimals: def.decimals, height: 150, minSpan: def.minSpan, fmtX: wallClock });
      group.add(chart);
      entry = { def, chart };
      trendCharts.push(entry);
    }
    if (entry) entry.chart.setSeries(def.keys.filter(([k]) => history[k]).map(([k, c, label]) => ({ t: history[k].t, v: history[k].v, color: color(c), label })));
  }
  if (following) followNow();
}

function followNow() {
  const all = Object.values(history).flatMap(h => h.t.length ? [h.t[0], h.t[h.t.length - 1]] : []);
  if (!all.length) return;
  const min = Math.min(...all), max = Math.max(...all);
  group.min = min; group.max = Math.max(max, min + 1);
  group.setView(Math.max(min, max - TREND_WINDOW_S), max);
}
