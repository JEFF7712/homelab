// Interface shell: mode switching, live accents and shortcuts. Reads the DOM
// the simulators update; never writes simulator state.
const root = document.documentElement;
const body = document.body;
const $ = (s) => document.querySelector(s);

document
  .querySelectorAll(".panel")
  .forEach((panel, i) => panel.style.setProperty("--i", i));

const current = () => $(body.dataset.mode === "live" ? "#play" : "#r-play");

// Live and Rehearse share the room. Switching modes keeps the page, its
// downloads and the compiled scene; /score stays a deep link.
const paths = { live: "/", rehearse: "/score" };
let rehearsal, shownMode;
function setMode(mode, push) {
  if (shownMode === mode) return;
  shownMode = body.dataset.mode = mode;
  document.title = (mode === "live" ? "Live" : "Rehearse") + " · Music Studio";
  for (const link of document.querySelectorAll(".modes a"))
    link.setAttribute("aria-selected", String(link.dataset.mode === mode));
  if (push && location.pathname !== paths[mode])
    history.pushState(null, "", paths[mode]);
  // Rehearsal code and its 80 KB of shows load on first use.
  if (mode === "rehearse") rehearsal ??= import("/rehearse.js");
  dispatchEvent(new CustomEvent("studio:mode", { detail: mode }));
  playing();
}
for (const link of document.querySelectorAll(".modes a"))
  link.onclick = (e) => {
    if (e.metaKey || e.ctrlKey || e.shiftKey) return;
    e.preventDefault();
    setMode(link.dataset.mode, true);
  };
addEventListener("popstate", () =>
  setMode(location.pathname === "/score" ? "rehearse" : "live"),
);
setMode(location.pathname === "/score" ? "rehearse" : "live", false);

// Slider fill. Simulator code assigns .value directly, which fires no event,
// so poll the visible sliders once per frame and write only changes.
const fills = new Map();
function track() {
  for (const range of document.querySelectorAll('input[type="range"]')) {
    if (!range.offsetParent) continue;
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
  /disconnect|unavailable|fail|cannot|couldn|error|retry|mismatch/i.test(text)
    ? "error"
    : /connecting|connects|waiting|loading|buffering|checking|searching/i.test(
          text,
        )
      ? "wait"
      : /ledfx \d|ready|playing|silent preview|audio|music assistant/i.test(
            text,
          )
        ? "live"
        : "";
const watch = (el, update) =>
  new MutationObserver(update).observe(el, {
    childList: true,
    characterData: true,
    subtree: true,
  });
for (const el of document.querySelectorAll(".status")) {
  const update = () => {
    const next = state(el.textContent);
    if (el.dataset.state !== next) el.dataset.state = next;
  };
  watch(el, update);
  update();
}

// Play state drives the logo equaliser and the transport icons.
function playing() {
  const button = current();
  root.toggleAttribute("data-playing", button?.textContent.trim() === "Pause");
}
for (const button of document.querySelectorAll("button.play")) {
  const update = () => {
    button.dataset.label = button.textContent.trim();
    playing();
  };
  watch(button, update);
  update();
}

// Mirror the LED palette into --live-1..3 a few times a second. Every write
// restyles the page, so per-frame updates would cost more than the room.
let pending = null,
  shown = "";
function paint(colors) {
  pending = colors;
}
setInterval(() => {
  if (!pending || document.hidden) return;
  const key = pending.join();
  pending = null;
  if (key === shown) return;
  shown = key;
  key
    .match(/rgb\([^)]*\)/g)
    .forEach((c, i) => root.style.setProperty("--live-" + (i + 1), c));
}, 250);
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
new MutationObserver(() => {
  if (body.dataset.mode !== "live") return;
  const colors = swatches.style.background.match(/rgb\([^)]*\)/g);
  if (colors?.length >= 3) paint(colors.slice(0, 3).map(lift));
}).observe(swatches, { attributes: true, attributeFilter: ["style"] });

// Rehearsal reports the most vivid LED in each third of the strip order.
addEventListener("studio:palette", ({ detail }) => {
  if (body.dataset.mode === "rehearse") paint(detail.map(lift));
});

// Full screen shows the room alone. Walk, orbit and the views keep working.
const full = $("#full");
full.hidden = !document.fullscreenEnabled;
full.onclick = () => {
  full.blur();
  if (document.fullscreenElement) document.exitFullscreen();
  else $("main").requestFullscreen({ navigationUI: "hide" });
};
document.addEventListener("fullscreenchange", () => {
  full.setAttribute("aria-pressed", String(!!document.fullscreenElement));
});

// F fills the screen; Space plays or pauses; "/" jumps to the active mode's search.
addEventListener("keydown", (e) => {
  const typing = e.target.closest?.(
    "input, textarea, select, [contenteditable]",
  );
  if (typing || e.metaKey || e.ctrlKey || e.altKey || $("dialog[open]")) return;
  const play = current();
  if (e.key.toLowerCase() === "f" && !full.hidden) {
    e.preventDefault();
    full.click();
  } else if (e.key === " " && play && !play.disabled) {
    e.preventDefault();
    play.click();
  } else if (e.key === "/") {
    const query = $(body.dataset.mode === "live" ? "#query" : "#r-query");
    e.preventDefault();
    const panel = query.closest("details");
    if (panel) panel.open = true;
    query.focus();
  }
});
