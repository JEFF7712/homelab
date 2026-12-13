// Interface polish shared by both pages. Reads the DOM the simulator already
// updates; never writes simulator state.
const root = document.documentElement;
const $ = (s) => document.querySelector(s);

document
  .querySelectorAll(".panel")
  .forEach((panel, i) => panel.style.setProperty("--i", i));

// Slider fill. Simulator code assigns .value directly, which fires no event.
const fills = new Map();
function track() {
  for (const range of document.querySelectorAll('input[type="range"]')) {
    const span = range.max - range.min || 1;
    const p = (((range.value - range.min) / span) * 100).toFixed(1);
    if (fills.get(range) === p) continue;
    fills.set(range, p);
    range.style.setProperty("--p", p + "%");
  }
  requestAnimationFrame(track);
}
requestAnimationFrame(track);

// Status dots: live, waiting or error, from the status wording.
const state = (text) =>
  /disconnect|unavailable|fail|cannot|couldn|error|retry/i.test(text)
    ? "error"
    : /connecting|waiting|loading|buffering|checking|searching/i.test(text)
      ? "wait"
      : /ledfx \d|ready|playing|silent preview|audio/i.test(text)
        ? "live"
        : "";
for (const el of document.querySelectorAll(".status")) {
  const update = () => (el.dataset.state = state(el.textContent));
  new MutationObserver(update).observe(el, {
    childList: true,
    characterData: true,
    subtree: true,
  });
  update();
}

// Play state drives the logo equaliser and the deck icon.
const play = $("#play");
if (play) {
  const update = () => {
    const label = play.textContent.trim();
    play.dataset.label = label;
    root.toggleAttribute("data-playing", label === "Pause");
  };
  new MutationObserver(update).observe(play, {
    childList: true,
    characterData: true,
    subtree: true,
  });
  update();
}

// Mirror the LED palette into --live-1..3.
function paint(colors) {
  colors.forEach((c, i) => root.style.setProperty("--live-" + (i + 1), c));
}
// Very dark LED colours would erase the accents; keep their hue but lift them.
function lift(rgb) {
  const [r, g, b] = rgb.match(/\d+/g).map(Number);
  const max = Math.max(r, g, b);
  if (max >= 90) return rgb;
  if (max < 8) return "rgb(70,72,84)";
  const k = 90 / max;
  return `rgb(${Math.round(r * k)},${Math.round(g * k)},${Math.round(b * k)})`;
}
const swatches = $("#swatches");
if (swatches) {
  new MutationObserver(() => {
    const colors = swatches.style.background.match(/rgb\([^)]*\)/g);
    if (colors?.length >= 3) paint(colors.slice(0, 3).map(lift));
  }).observe(swatches, { attributes: true, attributeFilter: ["style"] });
}
// The rehearsal schematic is a canvas; sample its most vivid pixel per third.
const map = $("#map");
if (map) {
  const probe = document.createElement("canvas");
  probe.width = 48;
  probe.height = 16;
  const c = probe.getContext("2d", { willReadFrequently: true });
  setInterval(() => {
    if (map.hidden || document.hidden) return;
    c.clearRect(0, 0, 48, 16);
    c.drawImage(map, 0, 0, 48, 16);
    const data = c.getImageData(0, 0, 48, 16).data;
    const best = [0, 0, 0].map(() => ({ v: 0, rgb: null }));
    for (let i = 0; i < data.length; i += 4) {
      const [r, g, b] = [data[i], data[i + 1], data[i + 2]];
      // Saturation outweighs brightness so grey labels never win.
      const v = Math.max(r, g, b) - Math.min(r, g, b) + Math.max(r, g, b) / 4;
      const third = Math.min(2, Math.floor(((i / 4) % 48) / 16));
      if (v > best[third].v) best[third] = { v, rgb: [r, g, b] };
    }
    const found = best
      .filter((x) => x.v >= 30)
      .map((x) => "rgb(" + x.rgb.join(",") + ")");
    if (found.length)
      paint([0, 1, 2].map((i) => lift(found[i % found.length])));
  }, 140);
}

// Space plays or pauses; "/" jumps to search.
window.addEventListener("keydown", (e) => {
  const typing = e.target.closest?.(
    "input, textarea, select, [contenteditable]",
  );
  if (typing || e.metaKey || e.ctrlKey || e.altKey) return;
  if (e.key === " " && play && !play.disabled && !$("#walk.active")) {
    e.preventDefault();
    play.click();
  } else if (e.key === "/") {
    const query = $("#query");
    if (!query) return;
    e.preventDefault();
    const panel = query.closest("details");
    if (panel) panel.open = true;
    query.focus();
  }
});
