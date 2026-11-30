// The plasma heart: the product's visual identity and the Overview start button.
// Technique from the reference app's plasma orb (C:\v3.14 index.html): blurred gradient
// blobs drifting on prime-length CSS timelines plus an feTurbulence displacement, so
// the interior never visibly loops; animated with transform/opacity only (cheap on a Pi).
// Here it is clipped to a heart, beats at the live heart rate, and traces the countdown
// along its own outline.
import { icon } from "./icons.js";

// Starts at the top notch so the countdown ring begins at 12 o'clock and runs clockwise.
const HEART = "M100 38C108 24 122 12 142 12C168 12 192 32 192 62C192 96 160 130 100 178C40 130 8 96 8 62C8 32 32 12 58 12C78 12 92 24 100 38Z";

let registered = false;
function registerColorProperties() {
  // Lets the palette cross-fade between states instead of jumping.
  if (registered || !window.CSS?.registerProperty) return;
  registered = true;
  const initial = { "--c1": "#fb3b64", "--c2": "#a855f7", "--c3": "#38bdf8", "--c4": "#f472b6" };
  for (const [name, value] of Object.entries(initial)) {
    try { CSS.registerProperty({ name, syntax: "<color>", inherits: true, initialValue: value }); } catch (e) { /* already registered */ }
  }
  const style = document.createElement("style");
  style.textContent = ".heart{transition:--c1 .9s,--c2 .9s,--c3 .9s,--c4 .9s}";
  document.head.appendChild(style);
}

export function createHeart(container, { onClick } = {}) {
  registerColorProperties();
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "heart offline";
  btn.setAttribute("aria-label", "Start measurement");
  const stop = (id, color, opacity = 1) => `<stop offset="${id}" style="stop-color:${color};stop-opacity:${opacity}"/>`;
  btn.innerHTML = `
  <svg viewBox="-16 -16 232 232" aria-hidden="true">
    <defs>
      <clipPath id="hClip"><path d="${HEART}"/></clipPath>
      <filter id="hGlowF" x="-60%" y="-60%" width="220%" height="220%"><feGaussianBlur stdDeviation="16"/></filter>
      <filter id="hPlasma" x="-20%" y="-20%" width="140%" height="140%">
        <feTurbulence type="fractalNoise" baseFrequency="0.011" numOctaves="2" seed="7">
          <animate attributeName="baseFrequency" dur="23s" values="0.009;0.016;0.011;0.009" repeatCount="indefinite"/>
        </feTurbulence>
        <feDisplacementMap in="SourceGraphic" scale="34" xChannelSelector="R" yChannelSelector="G"/>
        <feGaussianBlur stdDeviation="5"/>
      </filter>
      <filter id="hSoft"><feGaussianBlur stdDeviation="6"/></filter>
      <radialGradient id="hBase" cx="50%" cy="38%" r="70%">${stop(0, "#1b0f2e")}${stop(.7, "#0a0716")}${stop(1, "#05040c")}</radialGradient>
      <radialGradient id="g1">${stop(0, "var(--c1)", .95)}${stop(.6, "var(--c1)", .35)}${stop(1, "var(--c1)", 0)}</radialGradient>
      <radialGradient id="g2">${stop(0, "var(--c2)", .9)}${stop(.6, "var(--c2)", .3)}${stop(1, "var(--c2)", 0)}</radialGradient>
      <radialGradient id="g3">${stop(0, "var(--c3)", .85)}${stop(.6, "var(--c3)", .3)}${stop(1, "var(--c3)", 0)}</radialGradient>
      <radialGradient id="g4">${stop(0, "#ffffff", .7)}${stop(.4, "var(--c4)", .4)}${stop(1, "var(--c4)", 0)}</radialGradient>
      <linearGradient id="hRing" x1="0" y1="0" x2="1" y2="1">${stop(0, "#ffffff")}${stop(.5, "var(--c4)")}${stop(1, "var(--c1)")}</linearGradient>
    </defs>
    <g class="h-beat">
      <path class="h-glow" d="${HEART}" style="fill:var(--c1)" filter="url(#hGlowF)"/>
      <g clip-path="url(#hClip)">
        <rect x="0" y="0" width="200" height="200" fill="url(#hBase)"/>
        <g filter="url(#hPlasma)">
          <circle class="blob b1" cx="64" cy="66" r="66" fill="url(#g1)"/>
          <circle class="blob b2" cx="140" cy="76" r="62" fill="url(#g2)"/>
          <circle class="blob b3" cx="100" cy="128" r="58" fill="url(#g3)"/>
          <circle class="blob b4" cx="104" cy="70" r="38" fill="url(#g4)"/>
        </g>
        <ellipse class="h-gloss" cx="66" cy="50" rx="34" ry="18" fill="#fff" opacity=".16" filter="url(#hSoft)"/>
      </g>
      <path d="${HEART}" fill="none" stroke="rgba(255,255,255,.28)" stroke-width="1.2"/>
      <g transform="translate(100 96) scale(1.09) translate(-100 -96)">
        <path class="h-ring-bg" d="${HEART}" fill="none" stroke-width="3.5" opacity="0"/>
        <path class="h-ring" d="${HEART}" fill="none" stroke-width="3.5" stroke-linecap="round" pathLength="100" stroke-dasharray="100" stroke-dashoffset="100" opacity="0"/>
      </g>
    </g>
  </svg>
  <div class="heart-center"><div class="hc-icon"></div><div class="big"></div><div class="small"></div></div>`;
  container.appendChild(btn);
  if (onClick) btn.addEventListener("click", onClick);

  const ring = btn.querySelector(".h-ring"), ringBg = btn.querySelector(".h-ring-bg");
  const big = btn.querySelector(".big"), small = btn.querySelector(".small"), iconEl = btn.querySelector(".hc-icon");

  return {
    el: btn,
    setState(state) {
      btn.className = `heart ${state}`;
    },
    setProgress(p) {   // null hides the ring; 0..1 shows elapsed fraction of the countdown
      const show = p != null;
      ring.style.opacity = ringBg.style.opacity = show ? 1 : 0;
      ring.style.strokeDashoffset = show ? String(100 - Math.min(1, Math.max(0, p)) * 100) : "100";
    },
    setCenter({ big: b = "", small: s = "", icon: i = "" } = {}) {
      if (big.textContent !== b) big.textContent = b;
      if (small.textContent !== s) small.textContent = s;
      const html = i ? icon(i) : "";
      if (iconEl.dataset.i !== i) { iconEl.innerHTML = html; iconEl.dataset.i = i; }
    },
    setBeat(hr) {   // beat at the measured heart rate when there is one
      const seconds = hr && hr > 20 && hr < 250 ? 60 / hr : null;
      btn.style.setProperty("--beat", seconds ? `${seconds.toFixed(3)}s` : "");
    },
    setEnabled(on, label) {
      btn.disabled = !on;
      if (label) btn.setAttribute("aria-label", label);
    },
  };
}
