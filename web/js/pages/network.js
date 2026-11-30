// Network: Wi-Fi and Ethernet settings (NetworkManager on the device).
// Everyone can see the status; only administrators can change settings.
import { $, api, auth, confirmDialog, esc, modal, toast } from "../core.js";
import { icon } from "../icons.js";
import { renderLinkCard } from "../link.js";

let root, app, status = null, networks = [], scanning = false, pollTimer = null;

export function init(el, application) { root = el; app = application; }

export function show() { load(); clearInterval(pollTimer); pollTimer = setInterval(() => load(true), 10000); }

// The linked-device card is drawn into its own box so the 10 s refresh never wipes a half-typed form.
function linkBox() {
  let box = root.querySelector("#net-link");
  if (!box) {
    box = document.createElement("div");
    box.id = "net-link";
    box.className = "net-link";
  }
  return box;
}
export function hide() { clearInterval(pollTimer); }

async function load(quiet = false) {
  try { status = await api("/api/network", { quiet }); } catch (e) { return; }
  render();
}

const bars = signal => `<span class="bars s${signal >= 75 ? 4 : signal >= 50 ? 3 : signal >= 25 ? 2 : 1}"><i></i><i></i><i></i><i></i></span>`;

function render() {
  const box = linkBox(), fresh = !box.isConnected;
  if (!status.available) {
    root.innerHTML = `<div class="card empty">${icon("network")}<b>Network settings are managed on the device</b>
      <span>This page works when the app runs on the Raspberry Pi (NetworkManager). Nothing to configure on this computer.</span></div>`;
    root.appendChild(box);
    if (fresh || !box.querySelector("[data-form]")) renderLinkCard(box, app);
    return;
  }
  const admin = auth.isAdmin, w = status.wifi, e = status.ethernet;
  // Keep a half-typed Ethernet form when the 10 s refresh redraws the page.
  const draft = root.querySelector("#eth-form") ? Object.fromEntries(new FormData(root.querySelector("#eth-form"))) : null;
  const ethMethod = draft?.method || e.method || "dhcp";
  root.innerHTML = `
  ${admin ? "" : `<div class="notice info">${icon("lock")}<span>Only administrators can change network settings.</span></div>`}
  <div class="net">
    <div class="card"><div class="card-head"><h2>Wi-Fi</h2>${w.radio === "disabled" ? '<span class="badge warn">Radio off</span>' : ""}</div><div class="card-body">
      <div class="net-status ${w.connected ? "on" : ""}"><div class="ico">${icon("network")}</div>
        <div style="flex:1;min-width:0"><b>${w.connected ? esc(w.ssid || w.connection) : "Not connected"}</b>
          <small>${w.connected ? `IP ${esc(w.ip)}${w.signal != null ? ` · signal ${w.signal}%` : ""}` : esc(w.state)}</small></div>
        ${w.connected && w.signal != null ? bars(w.signal) : ""}
        ${admin && w.connected ? `<button class="btn btn-sm" id="wifi-off">Disconnect</button>` : ""}</div>
      ${admin ? `<div class="toolbar"><b style="font-size:14px">Available networks</b><span class="spacer"></span>
        <button class="btn btn-sm" id="wifi-scan" ${scanning ? "disabled" : ""}>${scanning ? '<span class="spinner"></span>Scanning…' : icon("refresh") + "Scan"}</button></div>
        <div class="wifi-list" id="wifi-list">${networks.length ? networks.map((n, i) => `
          <button class="wifi-item ${n.active ? "active" : ""}" data-i="${i}">${bars(n.signal)}<span class="ssid">${esc(n.ssid)}</span>
            ${n.active ? '<span class="badge ok">Connected</span>' : n.saved ? '<span class="badge">Saved</span>' : ""}${n.secured ? icon("lock") : ""}</button>`).join("")
          : `<div class="faint" style="padding:12px 4px;font-size:14px">Press Scan to find networks.</div>`}</div>` : ""}
    </div></div>

    <div class="card"><div class="card-head"><h2>Ethernet</h2>${e.connected ? '<span class="badge ok">Connected</span>' : '<span class="badge">No link</span>'}</div><div class="card-body">
      <div class="net-status ${e.connected ? "on" : ""}"><div class="ico">${icon("ethernet")}</div>
        <div style="flex:1;min-width:0"><b>${e.ip ? esc(e.ip) : "No IP address"}</b>
          <small>${e.connected ? `${e.method === "static" ? "Static" : "DHCP"} · mask ${esc(e.mask)}${e.gateway ? ` · gateway ${esc(e.gateway)}` : ""}` : esc(e.state)}</small></div></div>
      <dl class="kv" style="margin-bottom:18px"><dt>DNS</dt><dd>${esc((e.dns || []).join(", ") || "–")}</dd><dt>MAC address</dt><dd class="mono">${esc(e.mac || "–")}</dd>
        <dt>Data input</dt><dd>${esc(status.data_port)}</dd></dl>
      ${admin ? `<form id="eth-form" novalidate>
        <div class="segmented" style="margin-bottom:16px" role="radiogroup" aria-label="Address method">
          <button type="button" data-m="dhcp" class="${ethMethod === "dhcp" ? "on" : ""}">Automatic (DHCP)</button>
          <button type="button" data-m="static" class="${ethMethod === "static" ? "on" : ""}">Static IP</button></div>
        <input type="hidden" name="method" value="${ethMethod}">
        <div id="eth-static" ${ethMethod === "static" ? "" : "hidden"}>
          <div class="row"><label class="field"><span>IP address</span><input name="ip" inputmode="decimal" placeholder="192.168.1.100"></label>
            <label class="field"><span>Subnet mask</span><input name="mask" inputmode="decimal" placeholder="255.255.255.0"></label></div>
          <div class="row"><label class="field"><span>Gateway</span><input name="gateway" inputmode="decimal" placeholder="optional"></label>
            <label class="field"><span>DNS servers</span><input name="dns" placeholder="optional, e.g. 8.8.8.8, 1.1.1.1"></label></div>
        </div>
        <div class="notice">${icon("alert")}<span>${app.info.device_kind === "radar" ? "The linked CMS6000 device reaches this one at its Ethernet address. If you change it, update the address on the Network page of the CMS6000 too."
          : "The patient monitor sends its data to this device's Ethernet address. If you change it, update the server IP on the monitor too."} Your browser may lose the connection if it uses this port.</span></div>
        <button class="btn btn-primary" type="submit">Apply Ethernet settings</button>
      </form>` : ""}
    </div></div>
  </div>`;
  root.appendChild(box);
  if (fresh || !box.querySelector("[data-form]")) renderLinkCard(box, app);
  if (!admin) return;

  $("#wifi-scan", root).onclick = scan;
  $("#wifi-off", root)?.addEventListener("click", async () => {
    if (!await confirmDialog("Disconnect Wi-Fi?", `Disconnect from <b>${esc(w.ssid)}</b>?`, { confirm: "Disconnect" })) return;
    try { await api("/api/network/wifi/disconnect", { method: "POST" }); toast("ok", "Wi-Fi disconnected"); load(); }
    catch (ex) { toast("bad", "Could not disconnect", ex.message); }
  });
  root.querySelectorAll(".wifi-item").forEach(b => b.onclick = () => connect(networks[+b.dataset.i]));

  const form = $("#eth-form", root);
  const fill = (name, value) => { form[name].value = draft ? draft[name] ?? "" : value || ""; };
  fill("ip", e.config_ip || (e.method === "static" ? e.ip : ""));
  fill("mask", e.config_mask || (e.method === "static" ? e.mask : "255.255.255.0"));
  fill("gateway", e.config_gateway || "");
  fill("dns", e.config_dns || "");
  form.querySelectorAll("[data-m]").forEach(b => b.onclick = () => {
    form.method.value = b.dataset.m;
    form.querySelectorAll("[data-m]").forEach(x => x.classList.toggle("on", x === b));
    $("#eth-static", form).hidden = b.dataset.m !== "static";
  });
  form.onsubmit = async ev => {
    ev.preventDefault();
    const body = Object.fromEntries(new FormData(form));
    const text = body.method === "dhcp" ? "Ethernet will get its address automatically (DHCP)." : `Ethernet will use the static address <b>${esc(body.ip)}</b>.`;
    if (!await confirmDialog("Apply Ethernet settings?", text + " The connection restarts briefly.", { confirm: "Apply" })) return;
    const btn = form.querySelector('[type="submit"]');
    btn.disabled = true; btn.innerHTML = '<span class="spinner"></span>Applying…';
    try {
      await api("/api/network/ethernet", { method: "POST", body });
      toast("ok", "Ethernet updated");
      form.remove();
      load();
    } catch (ex) { toast("bad", "Could not apply", ex.message); btn.disabled = false; btn.textContent = "Apply Ethernet settings"; }
  };
}

async function scan() {
  scanning = true; render();
  try { networks = await api("/api/network/wifi/scan"); }
  catch (e) { toast("bad", "Scan failed", e.message); }
  scanning = false; render();
}

async function connect(n) {
  if (n.active) {
    if (await confirmDialog("Forget this network?", `Remove the saved password for <b>${esc(n.ssid)}</b>? The device disconnects from it.`, { confirm: "Forget", danger: true })) {
      try { await api("/api/network/wifi/forget", { method: "POST", body: { ssid: n.ssid } }); toast("ok", "Network forgotten"); scan(); }
      catch (e) { toast("bad", "Could not forget", e.message); }
    }
    return;
  }
  const needsPassword = n.secured && !n.saved;
  await modal({
    title: `Connect to ${n.ssid}`,
    subtitle: n.secured ? (n.saved ? "A password is saved. Leave blank to use it, or type a new one." : "Enter the Wi-Fi password.") : "This network is open (no password).",
    body: n.secured ? `<label class="field"><span>Password</span><input name="password" type="password" autocomplete="off" minlength="8" maxlength="63"></label>` : "",
    buttons: [{ label: "Cancel" }, { label: "Connect", kind: "btn-primary", submit: true }],
    onSubmit: async f => {
      const password = f.password?.value || "";
      if (needsPassword && password.length < 8) throw new Error("Wi-Fi passwords are at least 8 characters.");
      await api("/api/network/wifi/connect", { method: "POST", body: { ssid: n.ssid, password } });
      toast("ok", "Connected", `The device is now on ${n.ssid}.`);
      load();
      scan();
    },
  });
}
