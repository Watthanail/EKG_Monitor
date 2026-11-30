// File Download: browse recordings by calendar day, search, and download one or many CSV files.
import { $, api, downloadFile, esc, fmtBytes, fmtDuration, fmtTime, statusBadge, toast } from "../core.js";
import { icon } from "../icons.js";
import { navigate } from "../app.js";

let root, month, day = null, files = [], selected = new Set(), filters = { q: "", from: "", to: "", status: "" };
const pad = n => String(n).padStart(2, "0");
const ymd = d => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;

export function init(el) {
  root = el;
  const today = new Date();
  month = `${today.getFullYear()}-${pad(today.getMonth() + 1)}`;
  day = ymd(today);
  root.innerHTML = `
  <div class="dl">
    <div class="card"><div class="card-body">
      <div class="cal-head">
        <button class="btn btn-ghost icon-btn" id="dl-prev" aria-label="Previous month">${icon("chevL")}</button>
        <b id="dl-month"></b>
        <button class="btn btn-ghost icon-btn" id="dl-next" aria-label="Next month">${icon("chevR")}</button>
      </div>
      <div class="cal-grid" id="dl-cal"></div>
      <div class="cal-legend"><span id="dl-month-total"></span><button class="btn btn-sm btn-ghost" id="dl-today">Today</button></div>
      <div class="dl-filters">
        <div class="search">${icon("search")}<input class="input" id="dl-q" placeholder="Search file, recipe or patient" autocomplete="off"></div>
        <div class="row"><label class="field" style="margin:0"><span>From</span><input class="input" type="date" id="dl-from"></label>
          <label class="field" style="margin:0"><span>To</span><input class="input" type="date" id="dl-to"></label></div>
        <select class="select" id="dl-status" aria-label="Status filter">
          <option value="">All statuses</option><option value="completed">Completed</option><option value="stopped_early">Stopped early</option>
          <option value="interrupted">Interrupted</option><option value="error">Error</option></select>
        <button class="btn btn-sm btn-ghost" id="dl-clear" hidden>${icon("x")}Clear search</button>
      </div>
    </div></div>
    <div class="card">
      <div class="card-head"><h2 id="dl-title"></h2>
        <div class="sel-bar"><span class="faint" id="dl-count"></span>
          <button class="btn btn-primary btn-sm" id="dl-many" disabled>${icon("download")}Download selected</button></div></div>
      <div class="card-body" style="padding-top:10px"><div class="table-wrap" id="dl-table"></div></div>
    </div>
  </div>`;
  $("#dl-prev", root).onclick = () => shiftMonth(-1);
  $("#dl-next", root).onclick = () => shiftMonth(1);
  $("#dl-today", root).onclick = () => { const t = new Date(); month = `${t.getFullYear()}-${pad(t.getMonth() + 1)}`; day = ymd(t); clearFilters(); };
  let timer;
  $("#dl-q", root).addEventListener("input", e => { clearTimeout(timer); timer = setTimeout(() => { filters.q = e.target.value.trim(); loadFiles(); }, 250); });
  $("#dl-from", root).onchange = e => { filters.from = e.target.value; loadFiles(); };
  $("#dl-to", root).onchange = e => { filters.to = e.target.value; loadFiles(); };
  $("#dl-status", root).onchange = e => { filters.status = e.target.value; loadFiles(); };
  $("#dl-clear", root).onclick = clearFilters;
  $("#dl-many", root).onclick = downloadSelected;
}

export function show() { loadCalendar(); loadFiles(); }

function searching() { return !!(filters.q || filters.from || filters.to || filters.status); }

function clearFilters() {
  filters = { q: "", from: "", to: "", status: "" };
  $("#dl-q", root).value = $("#dl-from", root).value = $("#dl-to", root).value = $("#dl-status", root).value = "";
  loadCalendar(); loadFiles();
}

function shiftMonth(delta) {
  const [y, m] = month.split("-").map(Number);
  const d = new Date(y, m - 1 + delta, 1);
  month = `${d.getFullYear()}-${pad(d.getMonth() + 1)}`;
  loadCalendar();
}

async function loadCalendar() {
  let data;
  try { data = await api(`/api/recordings/calendar?month=${month}`); } catch (e) { return; }
  const [y, m] = month.split("-").map(Number);
  $("#dl-month", root).textContent = new Date(y, m - 1, 1).toLocaleDateString([], { month: "long", year: "numeric" });
  const total = Object.values(data.days).reduce((a, b) => a + b, 0);
  $("#dl-month-total", root).textContent = `${total} recording${total === 1 ? "" : "s"} this month`;
  const first = new Date(y, m - 1, 1), start = new Date(first);
  start.setDate(1 - ((first.getDay() + 6) % 7));   // weeks start on Monday
  const today = ymd(new Date());
  const cells = ["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"].map(d => `<div class="cal-dow">${d}</div>`);
  for (let i = 0; i < 42; i++) {
    const d = new Date(start); d.setDate(start.getDate() + i);
    const key = ymd(d), n = data.days[key] || 0;
    const cls = ["cal-day", d.getMonth() !== m - 1 && "other", n && "has", key === today && "today", key === day && !searching() && "sel"].filter(Boolean).join(" ");
    cells.push(`<button class="${cls}" data-day="${key}" ${n ? `data-n="${n}"` : ""} aria-label="${key}${n ? `, ${n} recordings` : ""}">${d.getDate()}</button>`);
  }
  $("#dl-cal", root).innerHTML = cells.join("");
  root.querySelectorAll(".cal-day").forEach(b => b.onclick = () => {
    day = b.dataset.day;
    if (searching()) { filters = { q: "", from: "", to: "", status: "" }; ["#dl-q", "#dl-from", "#dl-to", "#dl-status"].forEach(s => $(s, root).value = ""); }
    if (!day.startsWith(month)) month = day.slice(0, 7);
    loadCalendar(); loadFiles();
  });
}

async function loadFiles() {
  const params = new URLSearchParams();
  if (searching()) {
    if (filters.q) params.set("q", filters.q);
    if (filters.from) params.set("date_from", filters.from);
    if (filters.to) params.set("date_to", filters.to);
    if (filters.status) params.set("status", filters.status);
  } else params.set("day", day);
  try { files = await api(`/api/recordings?${params}`); } catch (e) { return; }
  selected = new Set([...selected].filter(id => files.some(f => f.id === id)));
  $("#dl-clear", root).hidden = !searching();
  $("#dl-title", root).textContent = searching() ? "Search results"
    : new Date(day + "T00:00").toLocaleDateString([], { weekday: "long", day: "numeric", month: "long", year: "numeric" });
  root.querySelectorAll(".cal-day").forEach(b => b.classList.toggle("sel", b.dataset.day === day && !searching()));
  renderTable();
}

function renderTable() {
  const el = $("#dl-table", root);
  $("#dl-count", root).textContent = `${files.length} file${files.length === 1 ? "" : "s"}${selected.size ? ` · ${selected.size} selected` : ""}`;
  $("#dl-many", root).disabled = !selected.size;
  if (!files.length) {
    el.innerHTML = `<div class="empty">${icon("file")}<b>${searching() ? "No recordings match your search" : "No recordings on this day"}</b>
      <span>${searching() ? "Try a different name or date range." : "Days with recordings are highlighted in the calendar."}</span></div>`;
    return;
  }
  const all = files.every(f => selected.has(f.id));
  el.innerHTML = `<table class="table"><thead><tr>
      <th style="width:36px"><input type="checkbox" class="check" id="dl-all" ${all ? "checked" : ""} aria-label="Select all"></th>
      <th>File</th><th>Patient</th><th>${searching() ? "Date / time" : "Time"}</th><th>Duration</th><th class="right">Size</th><th>Status</th><th></th></tr></thead>
    <tbody>${files.map(f => `<tr data-id="${f.id}">
      <td><input type="checkbox" class="check" data-sel ${selected.has(f.id) ? "checked" : ""} aria-label="Select ${esc(f.file_name)}"></td>
      <td><div class="file-name">${esc(f.file_name)}.csv</div><div class="file-sub">${esc(f.recipe_name)}</div></td>
      <td>${esc(f.patient_name) || '<span class="faint">–</span>'}</td>
      <td class="num">${searching() ? esc(f.day) + " " : ""}${esc(fmtTime(f.started_at))}</td>
      <td class="num">${fmtDuration(f.actual_s)}${Math.abs(f.actual_s - f.planned_s) > 2 ? `<div class="file-sub">of ${fmtDuration(f.planned_s)}</div>` : ""}</td>
      <td class="right num">${fmtBytes(f.size_bytes)}</td>
      <td>${statusBadge(f.status)}</td>
      <td class="right" style="white-space:nowrap">
        <button class="btn btn-sm btn-ghost" data-an title="Open in File Analysis">${icon("analysis")}</button>
        <button class="btn btn-sm" data-dl>${icon("download")}CSV</button></td></tr>`).join("")}</tbody></table>`;
  $("#dl-all", el).onchange = e => { files.forEach(f => e.target.checked ? selected.add(f.id) : selected.delete(f.id)); renderTable(); };
  el.querySelectorAll("tbody tr").forEach(tr => {
    const id = +tr.dataset.id;
    tr.querySelector("[data-sel]").onchange = e => { e.target.checked ? selected.add(id) : selected.delete(id); renderTable(); };
    tr.querySelector("[data-dl]").onclick = () => downloadOne(id, tr.querySelector("[data-dl]"));
    tr.querySelector("[data-an]").onclick = () => navigate("analysis", `id=${id}`);
  });
}

async function downloadOne(id, btn) {
  btn.disabled = true;
  try {
    const r = await downloadFile(`/api/recordings/${id}/download`);
    if (r.integrity === "failed") toast("warn", "Integrity check failed", `${r.name} differs from the file that was recorded. It may have been altered or damaged.`, { timeout: 0 });
  } catch (e) { toast("bad", "Download failed", e.message); }
  btn.disabled = false;
}

async function downloadSelected() {
  const btn = $("#dl-many", root);
  btn.disabled = true;
  btn.innerHTML = `<span class="spinner"></span>Preparing…`;
  try {
    await downloadFile("/api/recordings/zip", { method: "POST", body: { ids: [...selected] } });
    toast("ok", "Download ready", `${selected.size} file${selected.size === 1 ? "" : "s"} in one ZIP, with a SHA256SUMS.txt checksum list.`);
  } catch (e) { toast("bad", "Download failed", e.message); }
  btn.innerHTML = `${icon("download")}Download selected`;
  btn.disabled = !selected.size;
}
