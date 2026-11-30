// Linked device: the other Raspberry Pi of the system (radar <-> CMS6000), see vitals/link.py.
// Shared by the top bar chip, the Overview start dialog and the Network page.
// This file is identical in both apps.
import { $, api, auth, bus, esc, fmtDateTime, modal, toast } from "./core.js";
import { icon } from "./icons.js";

export const peer = { status: null };

bus.on("live:status", s => { if (s.peer) setPeer(s.peer); });
bus.on("live:peer", p => setPeer(p));

function setPeer(p) {
  peer.status = p;
  bus.emit("peer", p);
}

// {cls, text} for a status chip, or null when no linked device is set up.
export function peerSummary(p = peer.status) {
  if (!p || !p.configured) return null;
  const name = p.name || "Linked device";
  if (!p.enabled) return { cls: "", text: `${name} · link off` };
  if (p.reachable === null) return { cls: "warn", text: `${name} · checking…` };
  if (!p.reachable) return { cls: "bad", text: `${name} offline` };
  if (p.session?.state === "recording") return { cls: "rec", text: `${name} recording` };
  if (!p.ready) return { cls: "warn", text: `${name} · no data` };
  return { cls: "ok", text: `${name} ready` };
}

// Checkbox for the start dialog; "" when no linked device is set up.
export function startOption(p = peer.status) {
  if (!p || !p.configured || !p.enabled) return "";
  const sum = peerSummary(p);
  const note = !p.reachable ? "Not reachable now: starting will fail unless you untick this."
    : !p.ready ? "It is reachable but not receiving data yet."
    : p.clock_warning ? `The clocks differ by ${Math.abs(p.clock_offset_s).toFixed(1)} s; set the time on both devices.`
    : "Starts first; if it cannot start, nothing is recorded.";
  return `<label class="link-opt"><input type="checkbox" name="linked" checked>
    <span><b>Also record on ${esc(p.name)}</b><small><span class="badge ${sum.cls === "rec" ? "warn" : sum.cls}">${esc(sum.text)}</span> ${esc(note)}</small></span></label>`;
}

// ── Network page card ───────────────────────────────────────────────────────
export async function renderLinkCard(box, app) {
  let s;
  try { s = await api("/api/link", { quiet: true }); } catch (e) { box.innerHTML = ""; return; }
  const admin = auth.isAdmin, sum = peerSummary(s);
  const other = app.info.device_kind === "radar" ? "CMS6000 (Raspberry Pi 4)" : "radar (Raspberry Pi 5)";
  const example = app.info.device_kind === "radar" ? "http://192.168.2.25:8000" : "http://192.168.2.20:8000";
  const off = s.clock_offset_s;
  box.innerHTML = `
  <div class="card"><div class="card-head"><h2>Linked device</h2>${sum ? `<span class="badge ${sum.cls === "rec" ? "warn" : sum.cls}">${esc(sum.text)}</span>` : '<span class="badge">Not set up</span>'}</div>
  <div class="card-body">
    <p class="muted" style="margin:0 0 14px;font-size:14px">This device is <b>${esc(app.info.device_name)}</b>. Link it to the ${other} so a measurement started on either one records on both,
      with the same file name and patient details.</p>
    <div class="net-status ${s.reachable ? "on" : ""}"><div class="ico">${icon("link")}</div>
      <div style="flex:1;min-width:0"><b>${s.configured ? esc(s.name) : "No linked device"}</b>
        <small>${s.configured ? esc(s.url) + (s.version ? ` · ${esc(s.app)} v${esc(s.version)}` : "") : "Enter the other device's address and the shared pairing key."}</small></div>
      ${s.configured && s.enabled ? `<button class="btn btn-sm" data-test>${icon("refresh")}Test</button>` : ""}</div>
    ${s.configured ? `<dl class="kv" style="margin-bottom:18px">
      <dt>Status</dt><dd>${s.reachable ? (s.ready ? "Connected, receiving data" : "Connected, no data yet") : s.reachable === false ? "Not reachable" : s.enabled ? "Checking…" : "Link turned off"}</dd>
      <dt>Its measurement</dt><dd>${esc(s.session?.state ? s.session.state + (s.session.file_name ? ` · ${s.session.file_name}` : "") : "–")}</dd>
      <dt>Clock difference</dt><dd>${off == null ? "–" : `${off >= 0 ? "+" : ""}${off.toFixed(2)} s`}${s.clock_warning ? ' <span class="badge warn">set the time</span>' : ""}</dd>
      <dt>Round trip</dt><dd>${s.rtt_ms == null ? "–" : `${s.rtt_ms} ms`}</dd>
      <dt>Last check</dt><dd>${s.checked_at ? esc(fmtDateTime(new Date(s.checked_at * 1000).toISOString())) : "–"}</dd>
    </dl>${s.error ? `<div class="notice">${icon("alert")}<span>${esc(s.error)}</span></div>` : ""}` : ""}
    ${admin ? `<form data-form novalidate>
      <label class="field"><span>Address of the ${other}</span><input name="url" placeholder="${example}" autocomplete="off" spellcheck="false"></label>
      <label class="field"><span>Pairing key</span><input name="key" type="password" autocomplete="new-password" placeholder="${s.key_set ? "•••••••• (unchanged)" : "at least 12 characters"}">
        <small>Type the same key on both devices. It is never sent over the network.</small></label>
      <label class="link-opt" style="margin-bottom:16px"><input type="checkbox" name="enabled"><span><b>Record together</b><small>Start and stop measurements on both devices at the same time.</small></span></label>
      <div style="display:flex;gap:10px;flex-wrap:wrap"><button class="btn btn-primary" type="submit">Save link settings</button>
        <button class="btn" type="button" data-gen>${icon("key")}Generate key</button></div>
    </form>` : `<div class="notice info">${icon("lock")}<span>Only administrators can change the link settings.</span></div>`}
  </div></div>`;

  box.querySelector("[data-test]")?.addEventListener("click", async e => {
    e.target.disabled = true;
    try {
      const r = await api("/api/link/test", { method: "POST" });
      r.reachable ? toast("ok", `${r.name} answered`, `Round trip ${r.rtt_ms} ms, clock difference ${r.clock_offset_s.toFixed(2)} s.`)
                  : toast("bad", "No answer", r.error);
    } catch (ex) { toast("bad", "Test failed", ex.message); }
    renderLinkCard(box, app);
  });
  const form = box.querySelector("[data-form]");
  if (!form) return;
  form.url.value = s.url || "";
  form.enabled.checked = s.configured ? s.enabled : true;
  form.querySelector("[data-gen]").onclick = async () => {
    const bytes = crypto.getRandomValues(new Uint8Array(12));
    const key = [...bytes].map(b => b.toString(16).padStart(2, "0")).join("").match(/.{4}/g).join("-");
    await modal({ title: "New pairing key", subtitle: "Type this key on the other device too, then save on both.",
      body: `<p class="mono" style="font-size:22px;text-align:center;letter-spacing:.06em;margin:8px 0">${key}</p>`,
      buttons: [{ label: "Use this key", kind: "btn-primary", submit: true }] });
    form.key.type = "text";
    form.key.value = key;
  };
  form.onsubmit = async ev => {
    ev.preventDefault();
    const btn = form.querySelector('[type="submit"]');
    btn.disabled = true;
    try {
      const r = await api("/api/link", { method: "PUT", body: { url: form.url.value.trim(), key: form.key.value, enabled: form.enabled.checked } });
      toast(r.reachable === false ? "warn" : "ok", "Link settings saved", r.reachable === false ? r.error : r.reachable ? `${r.name} answered.` : "");
      renderLinkCard(box, app);
    } catch (ex) { toast("bad", "Could not save", ex.message); btn.disabled = false; }
  };
}
