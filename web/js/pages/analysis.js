// File Analysis: open a recording read-only, review its patient/config details, statistics,
// trends and reconstructed waveforms. All charts share one time axis (zoom, pan, select).
import { $, api, bmi, downloadFile, esc, fmtBytes, fmtDateTime, fmtDuration, fmtNum, statusBadge, toast } from "../core.js";
import { ChartGroup, TimeChart, fmtAxisTime } from "../charts.js";
import { icon } from "../icons.js";

const TRENDS = [
  { title: "HR / PR", unit: "bpm", keys: [["hr", "--ecg", "HR"], ["pr", "--spo2", "PR"]], decimals: 0, minSpan: 10 },
  { title: "SpO₂", unit: "%", keys: [["spo2", "--spo2", ""]], decimals: 0, minSpan: 4 },
  { title: "Temperature", unit: "°C", keys: [["t1", "--temp", "T1"], ["t2", "--resp", "T2"], ["td", "--faint", "TD"]], decimals: 1, minSpan: 1 },
  { title: "ST", unit: "mV", keys: [["st1", "--st", "ST1"], ["st2", "--ecg", "ST2"], ["st3", "--spo2", "ST3"]], decimals: 2, minSpan: .2 },
];
const GROUP_COLOR = { ecg: "--ecg", spo2: "--spo2", resp: "--resp", other: "--accent" };
const color = v => getComputedStyle(document.documentElement).getPropertyValue(v).trim();

let root, app, data = null, currentId = null, group = null, charts = [], waveCharts = [], refreshTimer = null, allLeads = false;

export function init(el, application) {
  root = el; app = application;
  root.innerHTML = `
  <div class="an-pick">
    <select class="select" id="an-file" aria-label="Recording"></select>
    <button class="btn" id="an-download" disabled>${icon("download")}CSV</button>
  </div>
  <div id="an-body"><div class="card empty">${icon("analysis")}<b>Choose a recording</b><span>Pick a file above, or open one from File Download or after a measurement.</span></div></div>`;
  $("#an-file", root).onchange = e => { if (e.target.value) location.hash = `#/analysis?id=${e.target.value}`; };
  $("#an-download", root).onclick = async () => {
    try {
      const r = await downloadFile(`/api/recordings/${currentId}/download`);
      if (r.integrity === "failed") toast("warn", "Integrity check failed", "This file differs from the one that was recorded.", { timeout: 0 });
    } catch (e) { toast("bad", "Download failed", e.message); }
  };
}

export async function show(hash) {
  const id = +new URLSearchParams((hash || "").split("?")[1] || "").get("id") || currentId;
  await loadList(id);
  if (id && id !== currentId) open(id);
}

async function loadList(selectedId) {
  let files = [];
  try { files = await api("/api/recordings?limit=300"); } catch (e) { return; }
  const sel = $("#an-file", root);
  sel.innerHTML = `<option value="">${files.length ? "Select a recording…" : "No recordings yet"}</option>` +
    files.map(f => `<option value="${f.id}">${esc(f.day)} ${esc(f.started_at.slice(11, 16))} · ${esc(f.file_name)}${f.patient_name ? " · " + esc(f.patient_name) : ""}</option>`).join("");
  sel.value = selectedId || "";
}

async function open(id) {
  currentId = id;
  $("#an-download", root).disabled = false;
  const body = $("#an-body", root);
  body.innerHTML = `<div class="card empty"><span class="spinner"></span><span>Opening recording…</span></div>`;
  try { data = await api(`/api/analysis/${id}`); }
  catch (e) { body.innerHTML = `<div class="card empty">${icon("alert")}<b>Could not open the recording</b><span>${esc(e.message)}</span></div>`; return; }
  if (currentId !== id) return;
  render();
}

function render() {
  const r = data.recording, m = data.meta;
  const w = parseFloat(m.weight_kg) || null, h = parseFloat(m.height_cm) || null, b = bmi(w, h);
  const info = [
    ["Patient", m.patient_name || "–"], ["Recipe", m.recipe_name], ["Weight", w ? `${fmtNum(w, 1)} kg` : "–"], ["Height", h ? `${fmtNum(h, 0)} cm` : "–"],
    ["BMI", b ? b.toFixed(1) : "–"], ["Planned", fmtDuration(r.planned_s)], ["Recorded", fmtDuration(data.duration_s)],
    ["Started", fmtDateTime(m.started_at)], ["Operator", m.operator || "–"], ["Data source", m.data_source || "–"],
    ["Clock", `${m.clock_source || "?"}${m.clock_ok === "False" ? " (not set!)" : ""}`], ["Rows", r.rows.toLocaleString()], ["Size", fmtBytes(r.size_bytes)],
  ];
  if (m.monitor_patient_name || m.monitor_patient_id) info.push(["Monitor patient", [m.monitor_patient_name, m.monitor_patient_id].filter(Boolean).join(" · ")]);
  $("#an-body", root).innerHTML = `
  <div class="an-head">
    <div class="card"><div class="card-body">
      <div class="an-title"><h2>${esc(r.file_name)}.csv</h2>${statusBadge(r.status)}
        ${data.integrity ? `<span class="badge ok" title="SHA-256 matches the value stored when recording finished">${icon("shield")}Verified</span>`
                         : `<span class="badge bad" title="SHA-256 does not match: the file was altered or damaged">${icon("alert")}Integrity check failed</span>`}</div>
      ${m.description ? `<p class="muted" style="margin:8px 0 0">${esc(m.description)}</p>` : ""}
      ${r.note ? `<p class="faint" style="margin:6px 0 0;font-size:13px">${esc(r.note)}</p>` : ""}
      <div class="info-grid">${info.map(([k, v]) => `<div><small>${k}</small><b>${esc(v)}</b></div>`).join("")}</div>
    </div></div>
    <div class="card"><div class="card-head"><h3>Statistics</h3><span class="faint" id="an-stats-range" style="font-size:12.5px"></span></div>
      <div class="card-body" style="padding-top:8px" id="an-stats"></div></div>
  </div>
  <div class="an-toolbar">
    <button class="btn btn-sm" id="an-reset">${icon("zoomOut")}Whole recording</button>
    <button class="btn btn-sm" id="an-select" aria-pressed="false">${icon("scan")}Select range</button>
    <span class="an-range num" id="an-range"></span><span class="spacer" style="flex:1"></span>
    <span class="faint" style="font-size:12.5px">Scroll or pinch to zoom · drag to pan · double-click to reset</span>
    ${Object.values(data.channels).filter(c => c.group === "ecg").length > 3 ? `<div class="segmented" id="an-leads"><button data-v="3">3 leads</button><button data-v="7">All leads</button></div>` : ""}
  </div>
  <div class="an-charts" id="an-charts"></div>
  <div class="card" style="margin-top:18px"><div class="card-head"><h3>Alarms &amp; events</h3><span class="faint" style="font-size:12.5px">Click a row to jump to it</span></div>
    <div class="card-body"><div class="table-wrap" style="max-height:300px" id="an-events"></div></div></div>`;

  buildCharts();
  renderEvents();
  $("#an-reset", root).onclick = () => group.setView(group.min, group.max);
  const selBtn = $("#an-select", root);
  selBtn.onclick = () => {
    const on = selBtn.getAttribute("aria-pressed") !== "true";
    selBtn.setAttribute("aria-pressed", String(on));
    selBtn.classList.toggle("btn-primary", on);
    charts.forEach(c => c.selectMode = on);
  };
  root.querySelectorAll("#an-leads button").forEach(btn => {
    btn.classList.toggle("on", (btn.dataset.v === "7") === allLeads);
    btn.onclick = () => { allLeads = btn.dataset.v === "7"; buildCharts(); root.querySelectorAll("#an-leads button").forEach(x => x.classList.toggle("on", x === btn)); };
  });
}

function buildCharts() {
  charts.forEach(c => c.destroy());
  charts = []; waveCharts = [];
  group = new ChartGroup();
  const box = $("#an-charts", root);
  const markers = [
    ...data.alarms.map(a => ({ t: a.t, color: color("--warn") })),
    ...data.events.filter(e => !/started|completed/.test(e.note)).map(e => ({ t: e.t, color: color("--accent") })),
  ];
  for (const def of TRENDS) {
    const keys = def.keys.filter(([k]) => data.series[k]?.t.length);
    if (!keys.length) continue;
    const chart = new TimeChart(box, { title: `${def.title} (${def.unit})`, color: color(keys[0][1]), unit: def.unit, decimals: def.decimals, height: 150, minSpan: def.minSpan });
    group.add(chart);
    chart.setSeries(keys.map(([k, c, label]) => ({ t: data.series[k].t, v: data.series[k].v, color: color(c), label })));
    chart.setMarkers(markers);
    charts.push(chart);
  }
  const order = { ecg: 0, spo2: 1, resp: 2, other: 3 };
  const leads = data.meta.ecg_layout === "ecg3resp" ? null : ["ECG I", "ECG II", "ECG V"];
  const channels = Object.entries(data.channels)
    .filter(([name, c]) => c.group !== "ecg" || allLeads || !leads || leads.includes(name))
    .sort((a, b) => (order[a[1].group] ?? 9) - (order[b[1].group] ?? 9));
  for (const [name, ch] of channels) {
    const chart = new TimeChart(box, {
      title: `${name} · ${Math.round(ch.rate)} samples/s (raw 0–255)`, color: color(GROUP_COLOR[ch.group] || "--accent"), decimals: 0, height: 130, minSpan: 20,
      fetch: (t0, t1, points) => api(`/api/analysis/${currentId}/wave?ch=${encodeURIComponent(name)}&t0=${t0}&t1=${t1}&points=${points}`, { quiet: true }),
    });
    group.add(chart);
    chart.setMarkers(markers);
    charts.push(chart); waveCharts.push(chart);
  }
  if (!charts.length) box.innerHTML = `<div class="card empty">${icon("file")}<b>No measurement data in this file</b></div>`;
  group.onChange((x0, x1) => {
    $("#an-range", root).textContent = `${fmtAxisTime(x0)} – ${fmtAxisTime(x1)}  (${fmtDuration(x1 - x0)})`;
    renderStats(x0, x1);
    clearTimeout(refreshTimer);
    refreshTimer = setTimeout(() => waveCharts.forEach(c => c.refresh()), 120);
  });
  group.setExtent(0, Math.max(data.duration_s, 1));
}

function renderStats(x0, x1) {
  const full = x0 <= group.min + 0.01 && x1 >= group.max - 0.01;
  $("#an-stats-range", root).textContent = full ? "Whole recording" : `Visible range ${fmtAxisTime(x0)} – ${fmtAxisTime(x1)}`;
  const params = app.info.parameters;
  const rows = Object.keys(params).filter(k => data.series[k]?.t.length).map(k => {
    const s = data.series[k], vals = [];
    let total = 0;
    for (let i = 0; i < s.t.length; i++) {
      if (s.t[i] < x0 || s.t[i] > x1) continue;
      total++;
      if (s.v[i] != null) vals.push(s.v[i]);
    }
    const n = vals.length, mean = n ? vals.reduce((a, b) => a + b, 0) / n : null;
    const sd = n > 1 ? Math.sqrt(vals.reduce((a, b) => a + (b - mean) ** 2, 0) / n) : null;
    const p = params[k], d = p.decimals;
    const c = k.startsWith("st") ? "--st" : { ecg: "--ecg", spo2: "--spo2", temp: "--temp" }[p.group];
    return `<tr><td><span class="pname"><i class="swatch" style="background:var(${c})"></i>${esc(p.short)} <span class="faint">${esc(p.unit)}</span></span></td>
      <td class="right">${n ? fmtNum(Math.min(...vals), d) : "–"}</td><td class="right">${n ? fmtNum(Math.max(...vals), d) : "–"}</td>
      <td class="right">${fmtNum(mean, d + 1)}</td><td class="right">${fmtNum(sd, d + 1)}</td>
      <td class="right">${total ? Math.round(100 * n / total) + "%" : "–"}</td></tr>`;
  });
  $("#an-stats", root).innerHTML = rows.length
    ? `<table class="table stats"><thead><tr><th>Parameter</th><th class="right">Min</th><th class="right">Max</th><th class="right">Mean</th><th class="right">SD</th>
        <th class="right" title="Share of readings with a valid value">Valid</th></tr></thead><tbody>${rows.join("")}</tbody></table>`
    : `<p class="faint" style="margin:0">No numeric parameters in this recording.</p>`;
}

function renderEvents() {
  const list = [...data.alarms.map(a => ({ t: a.t, kind: "Alarm", text: a.text, cls: "warn" })),
                ...data.events.map(e => ({ t: e.t, kind: "Event", text: e.note, cls: "info" }))];
  // The monitor repeats active alarms every cycle; show each alarm run once.
  const shown = [], open = {};   // alarm text -> its current row in `shown`
  for (const e of list.sort((a, b) => a.t - b.t)) {
    const run = e.kind === "Alarm" ? open[e.text] : null;
    if (run && e.t - run.until < 5) { run.until = e.t; continue; }
    const row = { ...e, until: e.t };
    shown.push(row);
    if (e.kind === "Alarm") open[e.text] = row;
  }
  $("#an-events", root).innerHTML = shown.length
    ? `<table class="table"><thead><tr><th>Time</th><th>Type</th><th>Description</th></tr></thead><tbody>
      ${shown.map(e => `<tr data-t="${e.t}" style="cursor:pointer"><td class="num">${fmtAxisTime(+e.t.toFixed(1))}${e.until - e.t > 1 ? ` – ${fmtAxisTime(+e.until.toFixed(1))}` : ""}</td>
        <td><span class="badge ${e.cls}">${e.kind}</span></td><td>${esc(e.text)}</td></tr>`).join("")}</tbody></table>`
    : `<p class="faint" style="margin:0">No alarms or events were recorded.</p>`;
  $("#an-events", root).querySelectorAll("tr[data-t]").forEach(tr => tr.onclick = () => {
    const t = +tr.dataset.t;
    group.setView(t - 5, t + 10);
    $("#an-charts", root).scrollIntoView({ behavior: "smooth", block: "start" });
  });
}
