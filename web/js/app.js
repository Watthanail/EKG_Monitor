// Application shell: sign-in, navigation, top bar, user menu, inactivity sign-out.
import { $, $$, api, auth, bus, esc, fmtClock, modal, toast, confirmDialog } from "./core.js";
import { icon } from "./icons.js";
import { connectLive, disconnectLive, live } from "./live.js";
import { peerSummary } from "./link.js";
import * as overview from "./pages/overview.js";
import * as monitor from "./pages/monitor.js";
import * as recipes from "./pages/config.js";
import * as download from "./pages/download.js";
import * as analysis from "./pages/analysis.js";
import * as network from "./pages/network.js";

const PAGES = [
  { id: "overview", title: "Overview", icon: "overview", mod: overview },
  { id: "monitor", title: "Monitor", icon: "monitor", mod: monitor },
  { id: "config", title: "File Config", icon: "config", mod: recipes },
  { id: "download", title: "File Download", icon: "download", mod: download },
  { id: "analysis", title: "File Analysis", icon: "analysis", mod: analysis },
  { id: "network", title: "Network", icon: "network", mod: network },
];
// Pages only one kind of device has, loaded on demand (this file is the same in both apps).
const DEVICE_PAGES = {
  radar: [{ id: "radar", title: "Radar Setup", icon: "radar", src: "./pages/radar.js", after: "monitor" }],
};
const IDLE_SIGN_OUT_MS = 30 * 60 * 1000;
export const app = { info: null, current: null };
let initialised = false;

// ── theme ───────────────────────────────────────────────────────────────────
function applyTheme(theme) {
  document.documentElement.dataset.theme = theme;
  localStorage.setItem("vs-theme", theme);
}
applyTheme(localStorage.getItem("vs-theme") || "dark");

// ── sign-in ─────────────────────────────────────────────────────────────────
async function boot() {
  try {
    const pub = await api("/api/public", { quiet: true });
    $$("[data-app-name]").forEach(el => el.textContent = pub.app_name);
    document.title = pub.app_name;
    $("#login-version").textContent = `v${pub.version}`;
  } catch (e) { /* offline: keep defaults */ }
  if (auth.token) {
    try {
      auth.user = await api("/api/auth/me", { quiet: true });
      return auth.user.must_change ? showLogin(true) : enter();
    } catch (e) { auth.token = ""; }
  }
  showLogin(false);
}

function showLogin(mustChange) {
  $("#shell").hidden = true;
  $("#login").hidden = false;
  $("#login-form").hidden = mustChange;
  $("#first-password-form").hidden = !mustChange;
  (mustChange ? $("#first-password-form [name=current]") : $("#login-form [name=username]")).focus();
}

$("#login-form").addEventListener("submit", async e => {
  e.preventDefault();
  const f = e.target, err = $("#login-error"), btn = f.querySelector("button");
  err.textContent = "";
  if (!f.username.value.trim() || !f.password.value) { err.textContent = "Enter your username and password."; return; }
  btn.disabled = true;
  try {
    const r = await api("/api/auth/login", { method: "POST", body: { username: f.username.value.trim(), password: f.password.value }, quiet: true });
    auth.token = r.token; auth.user = r.user;
    f.password.value = "";
    if (r.user.must_change) { showLogin(true); $("#first-password-form [name=current]").value = ""; }
    else enter();
  } catch (ex) {
    err.textContent = ex.message;
  } finally { btn.disabled = false; }
});

$("#first-password-form").addEventListener("submit", async e => {
  e.preventDefault();
  const f = e.target, err = $("#first-password-error");
  err.textContent = "";
  if (f.new.value !== f.confirm.value) { err.textContent = "The new passwords do not match."; return; }
  try {
    const r = await api("/api/auth/password", { method: "POST", body: { current: f.current.value, new: f.new.value }, quiet: true });
    auth.token = r.token; auth.user = r.user;
    f.reset();
    toast("ok", "Password saved", "Use your new password next time you sign in.");
    enter();
  } catch (ex) { err.textContent = ex.message; }
});

function signOut(message) {
  if (!auth.token && $("#shell").hidden) return;
  auth.token = ""; auth.user = null;
  disconnectLive();
  document.querySelectorAll(".modal-backdrop").forEach(m => m.remove());
  showLogin(false);
  if (message) $("#login-error").textContent = message;
}
bus.on("signed-out", signOut);

// ── shell ───────────────────────────────────────────────────────────────────
async function enter() {
  $("#login").hidden = true;
  $("#login-error").textContent = "";
  $("#shell").hidden = false;
  try { app.info = await api("/api/info"); } catch (e) { return; }
  $("#demo-chip").hidden = app.info.source !== "demo";
  renderUser();
  if (!initialised) {
    initialised = true;
    for (const extra of DEVICE_PAGES[app.info.device_kind] || []) {
      const mod = await import(extra.src);
      PAGES.splice(PAGES.findIndex(p => p.id === extra.after) + 1, 0, { ...extra, mod });
      const section = Object.assign(document.createElement("section"), { className: "page", id: `page-${extra.id}` });
      section.dataset.page = extra.id;
      $(`#page-${extra.after}`).after(section);
    }
    $("#nav").innerHTML = PAGES.map(p => `<li><a href="#/${p.id}" data-page="${p.id}">${icon(p.icon)}<span>${p.title}</span></a></li>`).join("");
    PAGES.forEach(p => p.mod.init($(`#page-${p.id}`), app));
    window.addEventListener("hashchange", route);
    setInterval(tickClock, 1000);
  }
  PAGES.forEach(p => p.mod.reset?.());
  connectLive();
  route();
  tickClock();
}

function route() {
  if ($("#shell").hidden) return;
  const id = location.hash.replace(/^#\/?/, "").split("?")[0] || "overview";
  const page = PAGES.find(p => p.id === id) || PAGES[0];
  if (app.current === page.id) { page.mod.show?.(location.hash); return; }
  const previous = PAGES.find(p => p.id === app.current);
  previous?.mod.hide?.();
  app.current = page.id;
  $$("#nav a").forEach(a => a.classList.toggle("active", a.dataset.page === page.id));
  $$(".page").forEach(s => s.classList.toggle("active", s.dataset.page === page.id));
  $("#page-title").textContent = page.title;
  page.mod.show?.(location.hash);
}
export function navigate(id, query = "") { location.hash = `#/${id}${query ? "?" + query : ""}`; }

function tickClock() {
  const now = new Date();
  $("#clock").textContent = now.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

// Connection chip + global recording pill (visible on every page).
bus.on("live:status", s => {
  const chip = $("#conn-chip"), conn = s.connection, link = s.link;
  const radar = app.info?.device_kind === "radar", dev = radar ? "Radar" : "Monitor";
  let cls = "warn", text = `Waiting for ${dev.toLowerCase()}`;
  if (conn.state === "connected" && link.state === "ok") {
    cls = "ok"; text = app.info?.source === "demo" ? "Demo source" : app.info?.source === "replay" ? "Replay"
      : radar ? `Radar · ${Math.round(link.packets_per_s)} fps` : `Monitor ${conn.peer}`;
  } else if (conn.state === "connected" && link.state === "stalled") { cls = "warn"; text = `${dev} not sending`; }
  else if (conn.state === "error") { cls = "bad"; text = radar ? "Radar error" : "Data source error"; }
  else if (conn.state === "disconnected") { cls = "bad"; text = `${dev} disconnected`; }
  chip.className = `conn ${cls}`;
  chip.querySelector(".conn-text").textContent = text;
  chip.title = conn.detail || "";

  const ses = s.session, pill = $("#rec-pill");
  pill.hidden = ses.state !== "recording";
  if (ses.state === "recording") $("#rec-pill-text").textContent = `REC ${fmtClock(ses.remaining_s)}`;
  const ovLink = $('#nav a[data-page="overview"]');
  if (ovLink) {
    let dot = ovLink.querySelector(".nav-rec");
    if (ses.state === "recording" && !dot) ovLink.insertAdjacentHTML("beforeend", '<i class="nav-rec"></i>');
    if (ses.state !== "recording" && dot) dot.remove();
  }
});
bus.on("live:socket", up => {
  if (!up) {
    const chip = $("#conn-chip");
    chip.className = "conn bad";
    chip.querySelector(".conn-text").textContent = "Device offline";
  }
});
$("#rec-pill").onclick = () => navigate("overview");
bus.on("peer", p => {
  const chip = $("#peer-chip"), sum = peerSummary(p);
  chip.hidden = !sum;
  if (!sum) return;
  chip.className = `conn ${sum.cls === "rec" ? "warn rec" : sum.cls}`;
  chip.querySelector(".conn-text").textContent = sum.text;
  chip.title = p.error || p.url || "";
});

// ── user menu ───────────────────────────────────────────────────────────────
function renderUser() {
  $("#user-avatar").textContent = (auth.user.username[0] || "?").toUpperCase();
  $("#user-name").textContent = auth.user.username;
  $("#user-role").textContent = auth.user.role === "admin" ? "Administrator" : "Operator";
}

$("#user-chip").addEventListener("click", e => {
  e.stopPropagation();
  const menu = $("#user-menu");
  if (!menu.hidden) { menu.hidden = true; return; }
  const dark = document.documentElement.dataset.theme === "dark";
  menu.innerHTML = `
    <div class="menu-meta">${esc(app.info?.app_name || "")} v${esc(app.info?.version || "")}</div>
    <button data-a="theme">${icon(dark ? "sun" : "moon")}${dark ? "Light theme" : "Dark theme"}</button>
    <button data-a="password">${icon("key")}Change password</button>
    ${auth.isAdmin ? `<button data-a="users">${icon("users")}Manage users</button><button data-a="audit">${icon("list")}Activity log</button>` : ""}
    <hr><button data-a="logout">${icon("logout")}Sign out</button>`;
  menu.hidden = false;
  $("#user-chip").setAttribute("aria-expanded", "true");
  menu.querySelectorAll("button").forEach(b => b.onclick = () => {
    menu.hidden = true;
    ({ theme: () => { applyTheme(dark ? "light" : "dark"); bus.emit("theme"); }, password: changePassword, users: manageUsers, audit: showAudit,
       logout: async () => { if (await confirmDialog("Sign out?", "Any running measurement keeps recording.", { confirm: "Sign out" })) signOut(); } })[b.dataset.a]();
  });
});
document.addEventListener("click", () => { $("#user-menu").hidden = true; $("#user-chip").setAttribute("aria-expanded", "false"); });

function changePassword() {
  modal({
    title: "Change password",
    body: `<label class="field"><span>Current password</span><input name="current" type="password" autocomplete="current-password"></label>
      <label class="field"><span>New password</span><input name="new" type="password" autocomplete="new-password"><small>At least 8 characters.</small></label>
      <label class="field"><span>Confirm new password</span><input name="confirm" type="password" autocomplete="new-password"></label>`,
    buttons: [{ label: "Cancel" }, { label: "Save", kind: "btn-primary", submit: true }],
    onSubmit: async f => {
      if (f.new.value !== f.confirm.value) throw new Error("The new passwords do not match.");
      const r = await api("/api/auth/password", { method: "POST", body: { current: f.current.value, new: f.new.value } });
      auth.token = r.token; auth.user = r.user;
      connectLive();
      toast("ok", "Password changed", "Other sessions of this account have been signed out.");
    },
  });
}

async function manageUsers() {
  const users = await api("/api/users");
  const reopen = close => { close(); manageUsers(); };
  modal({
    title: "Users", subtitle: "Administrators can change network settings and manage users.", wide: true,
    body: `
    <table class="table"><thead><tr><th>User</th><th>Role</th><th></th></tr></thead><tbody>
    ${users.map(u => `<tr><td><b>${esc(u.username)}</b>${u.must_change ? ' <span class="badge warn">must change password</span>' : ""}</td>
      <td>${u.role === "admin" ? "Administrator" : "Operator"}</td>
      <td class="right"><button type="button" class="btn btn-sm" data-reset="${esc(u.username)}">Reset password</button>
      ${u.username !== auth.user.username ? `<button type="button" class="btn btn-sm btn-danger" data-del="${esc(u.username)}" aria-label="Delete user">${icon("trash")}</button>` : ""}</td></tr>`).join("")}
    </tbody></table>
    <h3 style="margin:22px 0 12px;font-size:15px">Add user</h3>
    <div class="row"><label class="field"><span>Username</span><input name="username" autocomplete="off"></label>
      <label class="field"><span>Role</span><select name="role"><option value="operator">Operator</option><option value="admin">Administrator</option></select></label></div>
    <label class="field"><span>Temporary password</span><input name="password" type="password" autocomplete="new-password"><small>The user sets their own password at first sign-in.</small></label>`,
    buttons: [{ label: "Close" }, { label: "Add user", kind: "btn-primary", submit: true }],
    onOpen: (form, close) => {
      form.querySelectorAll("[data-reset]").forEach(b => b.onclick = async () => {
        const done = await modal({ title: `Reset password for ${b.dataset.reset}`,
          body: `<label class="field"><span>Temporary password</span><input name="pw" type="password" autocomplete="new-password"></label>`,
          buttons: [{ label: "Cancel" }, { label: "Reset", kind: "btn-primary", submit: true }],
          onSubmit: async f => { await api(`/api/users/${encodeURIComponent(b.dataset.reset)}/reset`, { method: "POST", body: { password: f.pw.value } }); return true; } });
        if (done) { toast("ok", "Password reset", `${b.dataset.reset} must choose a new password at next sign-in.`); reopen(close); }
      });
      form.querySelectorAll("[data-del]").forEach(b => b.onclick = async () => {
        if (!await confirmDialog("Delete user?", `Delete the account <b>${esc(b.dataset.del)}</b>? Their recordings are kept.`, { confirm: "Delete", danger: true })) return;
        try {
          await api(`/api/users/${encodeURIComponent(b.dataset.del)}`, { method: "DELETE" });
          toast("ok", "User deleted");
          reopen(close);
        } catch (e) { toast("bad", "Could not delete", e.message); }
      });
    },
    onSubmit: async f => {
      await api("/api/users", { method: "POST", body: { username: f.username.value.trim(), password: f.password.value, role: f.role.value } });
      toast("ok", "User added", `${f.username.value.trim()} can now sign in.`);
      setTimeout(manageUsers, 50);
    },
  });
}

async function showAudit() {
  const rows = await api("/api/audit");
  const label = a => a.replace(/[._]/g, " ");
  modal({
    title: "Activity log", subtitle: "Sign-ins, recordings, downloads and setting changes (latest first).", wide: true,
    body: `<div class="table-wrap" style="max-height:60vh"><table class="table"><thead><tr><th>Time</th><th>User</th><th>Action</th><th>Detail</th></tr></thead><tbody>
      ${rows.map(r => { const { time, user, action, ...rest } = r; return `<tr><td class="num" style="white-space:nowrap">${esc(time.replace("T", " ").slice(0, 19))}</td>
        <td>${esc(user)}</td><td>${esc(label(action))}</td><td class="faint">${esc(Object.entries(rest).map(([k, v]) => `${k}: ${v}`).join(", "))}</td></tr>`; }).join("")
        || '<tr><td colspan="4" class="faint">No activity yet.</td></tr>'}
      </tbody></table></div>`,
    buttons: [{ label: "Close", kind: "btn-primary" }],
  });
}

// ── inactivity sign-out (not while recording: the recording continues anyway) ─
let lastActivity = Date.now();
["pointerdown", "keydown", "wheel"].forEach(ev => document.addEventListener(ev, () => lastActivity = Date.now(), { passive: true }));
setInterval(() => {
  if (!auth.token || $("#shell").hidden) return;
  if (live.status?.session?.state === "recording") { lastActivity = Date.now(); return; }
  if (Date.now() - lastActivity > IDLE_SIGN_OUT_MS) signOut("Signed out after 30 minutes of inactivity.");
}, 15000);

boot();
