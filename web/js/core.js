// Shared helpers: API client, auth state, event bus, formatting, modals and toasts.
import { icon } from "./icons.js";

export const $ = (sel, root = document) => root.querySelector(sel);
export const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

// Escape every piece of user or device data before it goes into innerHTML.
export function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

// ── event bus ───────────────────────────────────────────────────────────────
const handlers = new Map();
export const bus = {
  on(name, fn) { (handlers.get(name) || handlers.set(name, new Set()).get(name)).add(fn); return () => handlers.get(name).delete(fn); },
  emit(name, data) { (handlers.get(name) || []).forEach(fn => { try { fn(data); } catch (e) { console.error(e); } }); },
};

// ── auth state ──────────────────────────────────────────────────────────────
export const auth = {
  get token() { return sessionStorage.getItem("vs-token") || ""; },
  set token(v) { v ? sessionStorage.setItem("vs-token", v) : sessionStorage.removeItem("vs-token"); },
  user: null,
  get isAdmin() { return this.user?.role === "admin"; },
};

export class ApiError extends Error {
  constructor(status, message) { super(message); this.status = status; }
}

function detailText(detail) {
  if (Array.isArray(detail)) {   // pydantic validation errors
    return detail.map(d => `${(d.loc || []).slice(-1)[0] || "value"}: ${d.msg}`).join("; ");
  }
  return detail || "";
}

export async function api(path, { method = "GET", body, raw = false, quiet = false } = {}) {
  const headers = {};
  if (auth.token) headers.Authorization = `Bearer ${auth.token}`;
  if (body !== undefined) headers["Content-Type"] = "application/json";
  let res;
  try {
    res = await fetch(path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) });
  } catch (e) {
    const err = new ApiError(0, "Cannot reach the device. Check the connection.");
    if (!quiet) toast("bad", "Connection problem", err.message);
    throw err;
  }
  if (res.status === 401 && path !== "/api/auth/login") {
    bus.emit("signed-out", "Your session has ended. Please sign in again.");
    throw new ApiError(401, "Please sign in.");
  }
  if (!res.ok) {
    let message = res.statusText;
    try { message = detailText((await res.json()).detail) || message; } catch (e) { /* not JSON */ }
    throw new ApiError(res.status, message);
  }
  if (raw) return res;
  return res.status === 204 ? null : res.json();
}

// Save a server file through fetch (keeps the token out of the URL).
export async function downloadFile(path, options = {}) {
  const res = await api(path, { ...options, raw: true });
  const disposition = res.headers.get("Content-Disposition") || "";
  let name = "download";
  const star = /filename\*=UTF-8''([^;]+)/i.exec(disposition);
  const plain = /filename="?([^";]+)"?/i.exec(disposition);
  if (star) name = decodeURIComponent(star[1]); else if (plain) name = plain[1];
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const a = Object.assign(document.createElement("a"), { href: url, download: name });
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 10000);
  return { name, integrity: res.headers.get("X-Integrity") };
}

// ── formatting ──────────────────────────────────────────────────────────────
export function fmtDuration(seconds) {
  seconds = Math.max(0, Math.round(seconds || 0));
  const h = Math.floor(seconds / 3600), m = Math.floor(seconds % 3600 / 60), s = seconds % 60;
  if (h) return `${h} h ${m} min`;
  if (m) return s ? `${m} min ${s} s` : `${m} min`;
  return `${s} s`;
}
export function fmtClock(seconds) {
  seconds = Math.max(0, Math.ceil(seconds || 0));
  const h = Math.floor(seconds / 3600), m = Math.floor(seconds % 3600 / 60), s = seconds % 60;
  const mm = String(m).padStart(2, "0"), ss = String(s).padStart(2, "0");
  return h ? `${h}:${mm}:${ss}` : `${mm}:${ss}`;
}
export function fmtBytes(n) {
  if (n == null) return "–";
  if (n < 1024) return `${n} B`;
  if (n < 1048576) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / 1048576).toFixed(1)} MB`;
}
export function fmtNum(v, decimals = 0) {
  return v === null || v === undefined || Number.isNaN(v) ? "--" : Number(v).toFixed(decimals);
}
export function fmtTime(iso) {
  if (!iso) return "–";
  const d = new Date(iso.replace(" ", "T"));
  return isNaN(d) ? iso : d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}
export function fmtDateTime(iso) {
  if (!iso) return "–";
  const d = new Date(iso.replace(" ", "T"));
  return isNaN(d) ? iso : d.toLocaleString([], { year: "numeric", month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
}
export function bmi(weight, height) {
  if (!weight || !height) return null;
  return weight / Math.pow(height / 100, 2);
}
export const STATUS_BADGE = {
  completed: ["ok", "Completed"], stopped_early: ["warn", "Stopped early"],
  interrupted: ["warn", "Interrupted"], error: ["bad", "Error"],
};
export function statusBadge(status) {
  const [cls, text] = STATUS_BADGE[status] || ["", status];
  return `<span class="badge ${cls}">${esc(text)}</span>`;
}

// ── toasts ──────────────────────────────────────────────────────────────────
const TOAST_ICON = { ok: "checkCircle", bad: "alert", warn: "alert", info: "info" };
export function toast(kind, title, text = "", { actions = [], timeout = 6000 } = {}) {
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  el.innerHTML = `${icon(TOAST_ICON[kind] || "info")}<div style="flex:1;min-width:0"><b>${esc(title)}</b>${text ? `<p>${esc(text)}</p>` : ""}
    ${actions.length ? `<div class="toast-actions">${actions.map((a, i) => `<button class="btn btn-sm" data-i="${i}">${esc(a.label)}</button>`).join("")}</div>` : ""}</div>
    <button class="btn btn-ghost icon-btn btn-sm" aria-label="Close">${icon("x")}</button>`;
  const close = () => { el.classList.add("out"); setTimeout(() => el.remove(), 250); };
  el.querySelector('[aria-label="Close"]').onclick = close;
  el.querySelectorAll("[data-i]").forEach(b => b.onclick = () => { actions[+b.dataset.i].run(); close(); });
  $("#toasts").appendChild(el);
  if (timeout) setTimeout(close, timeout);
  return close;
}

// ── modals ──────────────────────────────────────────────────────────────────
// modal({title, subtitle, body (html), buttons:[{label, kind, value}], wide, onOpen(el), onSubmit(el) -> value|throw})
export function modal({ title, subtitle = "", body = "", buttons = [], wide = false, onOpen, onSubmit, dismissable = true }) {
  return new Promise(resolve => {
    const backdrop = document.createElement("div");
    backdrop.className = "modal-backdrop";
    backdrop.innerHTML = `<form class="modal${wide ? " wide" : ""}" novalidate role="dialog" aria-modal="true">
      <div class="modal-head"><div><h2>${esc(title)}</h2>${subtitle ? `<p>${subtitle}</p>` : ""}</div>
        ${dismissable ? `<button type="button" class="btn btn-ghost icon-btn" data-close aria-label="Close">${icon("x")}</button>` : ""}</div>
      <div class="modal-body">${body}<p class="form-error" data-error role="alert"></p></div>
      <div class="modal-foot">${buttons.map((b, i) => `<button type="${b.submit ? "submit" : "button"}" class="btn ${b.kind || ""}" data-b="${i}">${esc(b.label)}</button>`).join("")}</div>
    </form>`;
    const form = backdrop.querySelector("form");
    const errorEl = backdrop.querySelector("[data-error]");
    const prevFocus = document.activeElement;
    const close = value => {
      document.removeEventListener("keydown", onKey);
      backdrop.remove();
      prevFocus?.focus?.();
      resolve(value);
    };
    const onKey = e => { if (e.key === "Escape" && dismissable) close(undefined); };
    document.addEventListener("keydown", onKey);
    backdrop.addEventListener("mousedown", e => { if (e.target === backdrop && dismissable) close(undefined); });
    backdrop.querySelector("[data-close]")?.addEventListener("click", () => close(undefined));
    const submitBtn = buttons.find(b => b.submit);
    form.addEventListener("submit", async e => {
      e.preventDefault();
      errorEl.textContent = "";
      const btn = form.querySelector('button[type="submit"]');
      if (btn) btn.disabled = true;
      try {
        const value = onSubmit ? await onSubmit(form) : submitBtn?.value ?? true;
        close(value);
      } catch (err) {
        errorEl.textContent = err.message || String(err);
      } finally {
        if (btn) btn.disabled = false;
      }
    });
    buttons.forEach((b, i) => {
      if (!b.submit) form.querySelector(`[data-b="${i}"]`).onclick = () => close(b.value);
    });
    $("#modal-root").appendChild(backdrop);
    onOpen?.(form, close);
    (form.querySelector("[autofocus]") || form.querySelector("input, select, textarea") || form.querySelector(".btn-primary"))?.focus();
  });
}

export function confirmDialog(title, text, { confirm = "Confirm", danger = false } = {}) {
  return modal({
    title, body: `<p style="margin:0;color:var(--muted)">${text}</p>`,
    buttons: [{ label: "Cancel", value: false }, { label: confirm, kind: danger ? "btn-danger" : "btn-primary", submit: true, value: true }],
  }).then(v => v === true);
}
