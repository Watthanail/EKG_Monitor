// Live connection to the device: one WebSocket shared by every page.
// Emits on the bus: "live:status" (1 Hz snapshot), "live:session" (measurement state changes),
// "live:peer" (linked device), "live:socket" (true/false), and the device's own data events
// ("live:waves"/"live:vitals" from the CMS6000, "live:radar"/"live:map" from the radar).
import { auth, bus } from "./core.js";

export const live = { status: null, socketUp: false };
let ws = null, retry = 0, timer = null, stopped = true;

export function connectLive() {
  stopped = false;
  if (ws) return;
  const proto = location.protocol === "https:" ? "wss" : "ws";
  ws = new WebSocket(`${proto}://${location.host}/ws`);
  ws.onopen = () => {
    ws.send(JSON.stringify({ token: auth.token }));   // token in the first message, never in the URL
    retry = 0;
  };
  ws.onmessage = m => {
    const e = JSON.parse(m.data);
    if (!live.socketUp) { live.socketUp = true; bus.emit("live:socket", true); }
    if (e.t === "status") live.status = e;
    bus.emit(`live:${e.t}`, e);   // status, session, connection, peer, and the device's data events
  };
  ws.onclose = e => {
    ws = null;
    if (live.socketUp) { live.socketUp = false; bus.emit("live:socket", false); }
    if (e.code === 4401) { bus.emit("signed-out", "Your session has ended. Please sign in again."); return; }
    if (stopped) return;
    clearTimeout(timer);
    timer = setTimeout(connectLive, Math.min(10000, 500 * 2 ** retry++));
  };
}

export function disconnectLive() {
  stopped = true;
  clearTimeout(timer);
  if (ws) ws.close();
  ws = null;
}
