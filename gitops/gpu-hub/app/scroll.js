/* Going back returns to where you were on the page, also after a reload. Each history
   entry has a number and its last scroll position. A new entry starts at the top. */
const STORE = "gpu-scroll", WAIT = 8000, MOVES = ["wheel", "touchstart", "pointerdown", "keydown"];
const spots = new Map(Object.entries(JSON.parse(sessionStorage.getItem(STORE) || "{}")));
let spot = null, settle = null, goal = 0;
history.scrollRestoration = "manual";

const keep = () => { if (spot) spots.set(spot, settle ? goal : Math.round(scrollY)); };
addEventListener("pagehide", () => { keep(); sessionStorage.setItem(STORE, JSON.stringify(Object.fromEntries([...spots].slice(-50)))); });

// Tables and charts arrive after the page does, so wait for it to be tall enough, unless the reader moves first.
function returnTo(y) {
  settle?.(); goal = y;
  scrollTo(0, y);
  if (!y) return;
  const grown = new ResizeObserver(() => { scrollTo(0, y); if (Math.abs(scrollY - y) < 2) settle?.(); }), stop = () => settle?.();
  const timer = setTimeout(stop, WAIT);
  settle = () => { settle = null; grown.disconnect(); clearTimeout(timer); for (const type of MOVES) removeEventListener(type, stop); };
  for (const type of MOVES) addEventListener(type, stop, { passive: true });
  grown.observe(document.getElementById("view"));
}

// Call when the address changes, before the page does. The result moves to the right place once the new page is in.
export function turn() {
  keep();
  const old = history.state?.spot;
  spot = old || Date.now().toString(36) + Math.random().toString(36).slice(2, 6);
  if (!old) history.replaceState({ spot }, "");
  return () => returnTo(spots.get(old) || 0);
}
