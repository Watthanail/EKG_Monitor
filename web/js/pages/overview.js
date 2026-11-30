// Overview: the measurement workflow.
// Select recipe -> tap the heart -> name the file -> countdown -> auto-stop -> saved CSV.
import { $, api, bus, confirmDialog, downloadFile, esc, fmtClock, fmtDuration, fmtNum, modal, toast } from "../core.js";
import { createHeart } from "../heart.js";
import { icon } from "../icons.js";
import { live } from "../live.js";
import { navigate } from "../app.js";
import { peer, startOption } from "../link.js";

let root, heart, recipes = [], selectedId = null;
let session = { state: "idle" }, linkOk = false, remainingAt = null, notified = new Set(), ackTimer = null;

export function init(el) {
  root = el;
  root.innerHTML = `
  <div class="overview">
    <div class="ov-state"><div class="label" id="ov-label">Connecting</div><div class="detail" id="ov-detail"></div></div>
    <div class="ov-stage">
      <div class="ov-side left" id="ov-left"></div>
      <div id="ov-heart"></div>
      <div class="ov-side" id="ov-right"></div>
    </div>
    <div class="ov-controls">
      <select class="select" id="ov-recipe" aria-label="Measurement recipe"></select>
      <div class="ov-recipe" id="ov-recipe-info"></div>
      <div class="ov-hint" id="ov-hint"></div>
    </div>
  </div>`;
  heart = createHeart($("#ov-heart", root), { onClick: onHeartClick });
  $("#ov-recipe", root).addEventListener("change", e => {
    selectedId = +e.target.value || null;
    localStorage.setItem("vs-recipe", selectedId || "");
    renderRecipeInfo();
    render();
  });
  bus.on("live:status", s => {
    linkOk = s.connection.state === "connected" && s.link.state === "ok";
    applySession(s.session);
    renderVitals(s);
    render();
  });
  bus.on("live:session", s => { applySession(s); render(); });
  bus.on("live:socket", () => render());
  bus.on("recipes:changed", loadRecipes);
  requestAnimationFrame(animate);
}

export function reset() { notified.clear(); }
export function show() { loadRecipes(); }

async function loadRecipes() {
  try { recipes = await api("/api/recipes"); } catch (e) { return; }
  const stored = +localStorage.getItem("vs-recipe") || null;
  if (!recipes.some(r => r.id === selectedId)) selectedId = recipes.some(r => r.id === stored) ? stored : null;
  const sel = $("#ov-recipe", root);
  sel.innerHTML = recipes.length
    ? `<option value="">Select a measurement recipe…</option>` + recipes.map(r => `<option value="${r.id}">${esc(r.name)}</option>`).join("")
    : `<option value="">No recipes yet — create one in File Config</option>`;
  sel.value = selectedId || "";
  renderRecipeInfo();
  render();
}

function recipe() { return recipes.find(r => r.id === selectedId); }

function renderRecipeInfo() {
  const r = recipe(), el = $("#ov-recipe-info", root);
  if (!r) { el.innerHTML = ""; return; }
  el.innerHTML = [
    r.patient_name && `<span class="badge">${icon("user")}${esc(r.patient_name)}</span>`,
    `<span class="badge info">${icon("clock")}${fmtDuration(r.duration_s)}</span>`,
    r.weight_kg && `<span class="badge">${fmtNum(r.weight_kg, 1)} kg</span>`,
    r.height_cm && `<span class="badge">${fmtNum(r.height_cm, 0)} cm</span>`,
  ].filter(Boolean).join("");
  el.querySelectorAll("svg").forEach(s => { s.style.width = "14px"; s.style.height = "14px"; });
}

function applySession(s) {
  const prev = session.state;
  session = s;
  if (s.state === "recording") remainingAt = { remaining: s.remaining_s, at: performance.now(), total: s.duration_s };
  if (s.state === "recording" && prev !== "recording" && s.sync?.role === "follower" && !notified.has("start:" + s.sync.id)) {
    notified.add("start:" + s.sync.id);
    toast("info", `Recording started from ${s.sync.device}`, `${s.file_name}.csv · ${fmtDuration(s.duration_s)}`, { timeout: 6000 });
  }
  if (s.state === "completed" && s.result && !notified.has(s.result.id)) {
    notified.add(s.result.id);
    if (prev === "recording" || prev === "idle") notifyCompleted(s.result);
    clearTimeout(ackTimer);
    ackTimer = setTimeout(() => api("/api/measurement/ack", { method: "POST", quiet: true }).catch(() => {}), 5000);
  }
  if (s.state === "error" && !notified.has("err:" + s.file_name + s.error)) {
    notified.add("err:" + s.file_name + s.error);
    toast("bad", "Measurement error", s.error, { timeout: 0 });
  }
}

function notifyCompleted(result) {
  const statusText = result.status === "completed" ? "Recording complete" : "Recording saved (stopped early)";
  toast("ok", statusText, `${result.file_name}.csv · ${fmtDuration(result.actual_s)} · ${result.rows.toLocaleString()} rows`, {
    timeout: 12000,
    actions: [
      { label: "Analyze", run: () => navigate("analysis", `id=${result.id}`) },
      { label: "Download", run: () => downloadFile(`/api/recordings/${result.id}/download`).catch(e => toast("bad", "Download failed", e.message)) },
    ],
  });
}

function renderVitals(s) {
  const v = s.values || {};
  const item = (key, label, unit, decimals) => v[key] ? `<div class="ov-vital"><small>${label}</small><b>${fmtNum(v[key].value, decimals)}</b><span>${unit}</span></div>` : "";
  $("#ov-left", root).innerHTML = item("hr", "Heart rate", "bpm", 0) + item("t1", "Temp", "°C", 1);
  $("#ov-right", root).innerHTML = item("spo2", "SpO₂", "%", 0) + item("pr", "Pulse", "bpm", 0);
  const hr = v.hr?.value ?? v.pr?.value;
  heart.setBeat(linkOk && session.state !== "error" ? hr : null);
}

function render() {
  const label = $("#ov-label", root), detail = $("#ov-detail", root), hint = $("#ov-hint", root);
  const sel = $("#ov-recipe", root);
  const r = recipe();
  sel.disabled = session.state === "recording";
  if (session.state === "recording") {
    heart.setState("recording");
    heart.setEnabled(true, "Stop measurement");
    label.textContent = "Recording";
    label.style.color = "var(--heart)";
    detail.textContent = `${session.file_name}.csv · ${session.recipe_name}`;
    const sync = session.sync;
    hint.textContent = (sync ? (sync.role === "follower" ? `Started from ${sync.device}; recording on both devices. ` : `Also recording on ${sync.device}. `) : "")
      + "Tap the heart to stop early. Recording continues even if you leave this page.";
    return;   // countdown is drawn by animate()
  }
  heart.setProgress(null);
  label.style.color = "";
  if (session.state === "completed") {
    heart.setState("completed");
    heart.setCenter({ icon: "check", small: "Saved" });
    label.textContent = "Recording saved";
    detail.textContent = session.result ? `${session.result.file_name}.csv` : "";
    hint.textContent = "";
    return;
  }
  if (session.state === "error") {
    heart.setState("error");
    heart.setCenter({ icon: "alert", small: "Error" });
    label.textContent = "Measurement error";
    detail.textContent = session.error;
    hint.textContent = "Tap the heart to dismiss.";
    return;
  }
  if (!live.socketUp || !linkOk) {
    heart.setState("offline");
    heart.setCenter({ icon: "pulse", small: live.socketUp ? "No signal" : "Offline" });
    heart.setEnabled(true, "Monitor not connected");
    label.textContent = live.socketUp ? "Waiting for monitor" : "Device offline";
    detail.textContent = live.socketUp ? "Connect the patient monitor to start measuring" : "Reconnecting…";
    hint.textContent = "";
    return;
  }
  heart.setState("idle");
  heart.setEnabled(true, "Start measurement");
  label.textContent = r ? "Ready" : "Select a recipe";
  detail.textContent = r ? `${r.name}${r.patient_name ? " · " + r.patient_name : ""}` : "Choose a measurement recipe below";
  heart.setCenter(r ? { icon: "touch", small: "Tap to start" } : { icon: "list", small: "Choose recipe" });
  hint.textContent = r ? `The recording stops automatically after ${fmtDuration(r.duration_s)}.` : "";
}

function animate() {
  if (session.state === "recording" && remainingAt) {
    const remaining = Math.max(0, remainingAt.remaining - (performance.now() - remainingAt.at) / 1000);
    const total = remainingAt.total || 1;
    heart.setProgress(1 - remaining / total);
    heart.setCenter({ big: fmtClock(remaining), small: "Recording" });
  }
  requestAnimationFrame(animate);
}

async function onHeartClick() {
  if (session.state === "recording") {
    if (await confirmDialog("Stop measurement?", `The recording <b>${esc(session.file_name)}.csv</b> will be saved with the data collected so far.`, { confirm: "Stop and save", danger: true })) {
      try { await api("/api/measurement/stop", { method: "POST" }); }
      catch (e) { toast("bad", "Could not stop", e.message); }
    }
    return;
  }
  if (session.state === "completed" || session.state === "error") {
    clearTimeout(ackTimer);
    session = await api("/api/measurement/ack", { method: "POST" }).catch(() => session);
    render();
    return;
  }
  if (!live.socketUp || !linkOk) {
    toast("warn", "No data from the monitor", "Check that the patient monitor is switched on and connected, then try again.");
    return;
  }
  const r = recipe();
  if (!r) {
    toast("info", "Select a recipe first", recipes.length ? "Choose a measurement recipe below the heart." : "Create a recipe in File Config.");
    $("#ov-recipe", root).focus();
    return;
  }
  const stamp = new Date();
  const pad = n => String(n).padStart(2, "0");
  const suggestion = `${r.name}_${stamp.getFullYear()}${pad(stamp.getMonth() + 1)}${pad(stamp.getDate())}-${pad(stamp.getHours())}${pad(stamp.getMinutes())}`
    .replace(/[\\/:*?"<>|]/g, "_");
  await modal({
    title: "Start measurement",
    subtitle: `${esc(r.name)}${r.patient_name ? " · " + esc(r.patient_name) : ""} · ${fmtDuration(r.duration_s)}`,
    body: `<label class="field"><span>File name</span>
        <div style="position:relative"><input name="file" maxlength="80" autocomplete="off" spellcheck="false" style="padding-right:52px" autofocus>
        <em style="position:absolute;right:14px;top:50%;transform:translateY(-50%);font-style:normal;color:var(--faint)">.csv</em></div>
        <small>Saved as a CSV file under today's date. Letters, numbers, spaces, - and _ are fine.</small></label>${startOption()}`,
    buttons: [{ label: "Cancel" }, { label: "Start recording", kind: "btn-primary", submit: true }],
    onOpen: f => { f.file.value = suggestion; f.file.select(); },
    onSubmit: async f => {
      const name = f.file.value.trim();
      if (!name) throw new Error("Enter a file name.");
      const linked = f.linked ? f.linked.checked : false;
      const btn = f.querySelector('[type="submit"]');
      if (linked) btn.innerHTML = `<span class="spinner"></span>Starting ${esc(peer.status?.name || "")}…`;
      const s = await api("/api/measurement/start", { method: "POST", body: { recipe_id: r.id, file_name: name, linked } })
        .finally(() => { btn.textContent = "Start recording"; });
      applySession(s);
      render();
      toast("info", "Recording started", `${s.file_name}.csv · ${fmtDuration(s.duration_s)}${s.sync ? ` · also on ${s.sync.device}` : ""}`, { timeout: 4000 });
    },
  });
}
