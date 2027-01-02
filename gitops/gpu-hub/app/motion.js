/* Scroll motion. Content is complete before any of this runs: each effect only
   covers and uncovers it, so a skipped animation never hides anything. */
import { $, el } from "/core.js";

const calm = matchMedia("(prefers-reduced-motion: reduce)");
const CELL = 14;
let seen = new WeakSet(), watcher = null, rail = null;

const wipe = (node, from, ms, steps, delay = 0) => node.animate([{ clipPath: from }, { clipPath: "inset(0)" }],
  { duration: ms, delay, easing: `steps(${Math.max(1, steps)})`, fill: "backwards" });

function count(node) {
  const text = node.textContent, goal = Number(text.replace(/[^\d.]/g, ""));
  if (!goal || !/^[\d.,]+$/.test(text)) return;
  const start = performance.now();
  let wrote = text;
  const frame = time => {
    if (node.textContent !== wrote) return;
    const part = Math.min(1, (time - start) / 700);
    wrote = part < 1 ? (goal * (1 - (1 - part) ** 3)).toLocaleString(undefined, { minimumFractionDigits: 1, maximumFractionDigits: 1 }) : text;
    node.textContent = wrote;
    if (part < 1) requestAnimationFrame(frame);
  };
  requestAnimationFrame(frame);
}

const effects = [
  ["h2", node => wipe(node, "inset(0 100% 0 0)", 26 * node.textContent.length, node.textContent.length)],
  [".board", node => {
    const order = [...node.parentNode.children].indexOf(node) * 70;
    wipe(node.querySelector(".meter i"), "inset(0 100% 0 0)", 800, 32, order);
    count(node.querySelector("span:nth-child(3) b"));
  }],
  [".hist", node => [...node.children].forEach((bar, i) => wipe(bar, "inset(100% 0 0 0)", 360, 9, i * (node.classList.contains("spark") ? 5 : 22)))],
  [".tbl", node => [...node.querySelectorAll("tr")].slice(0, 30).forEach((row, i) =>
    row.animate([{ opacity: 0 }, { opacity: 0 }], { duration: i * 32 }))],
];

// Called after every render: new elements are picked up, old ones left alone.
export function reveal(root) {
  if (!calm.matches && watcher) for (const [selector, run] of effects) for (const node of root.querySelectorAll(selector)) {
    if (seen.has(node) || node.closest("[hidden], [data-still]")) continue;
    seen.add(node); node.reveal = run; watcher.observe(node);
  }
  rail?.measure();
}

/* A bus runs down the page margin. A packet rides it with the scroll position
   and lights the tap of every section it passes. */
function bus(view) {
  const lit = el("i"), packet = el("b"), node = el("div", { id: "rail", "aria-hidden": "true" }, el("u"), lit, packet);
  const taps = new Map(), off = new AbortController();
  let height = 0, queued = false;
  const place = () => {
    queued = false;
    const room = document.documentElement.scrollHeight - innerHeight;
    const at = Math.round(Math.min(1, scrollY / Math.max(1, room)) * (height - CELL) / CELL) * CELL;
    lit.style.height = at + "px"; packet.style.transform = `translateY(${at}px)`;
    for (const tap of taps.values()) tap.node.classList.toggle("on", tap.y <= at + CELL);
  };
  const measure = () => {
    height = view.clientHeight - 60;
    node.style.height = height + "px";
    node.hidden = document.documentElement.scrollHeight < innerHeight * 1.25;
    const top = view.getBoundingClientRect().top, now = new Set(view.querySelectorAll(".sec h2"));
    for (const [head, tap] of taps) if (!now.has(head)) { tap.node.remove(); taps.delete(head); }
    for (const head of now) {
      if (!taps.has(head)) { const tap = { node: el("s") }; taps.set(head, tap); node.append(tap.node); }
      const tap = taps.get(head), box = head.getBoundingClientRect();
      // Side by side sections share one tap.
      tap.node.hidden = !box.height || box.left > view.getBoundingClientRect().left + 120;
      tap.y = Math.round(box.top - top + box.height / 2 - 28);
      tap.node.style.top = tap.y + "px";
    }
    place();
  };
  const later = () => { if (!queued) { queued = true; requestAnimationFrame(place); } };
  addEventListener("scroll", later, { passive: true, signal: off.signal });
  const size = new ResizeObserver(measure);
  size.observe(view);
  view.append(node);
  return { measure, destroy() { off.abort(); size.disconnect(); } };
}

export function enter(root) {
  leave();
  watcher = new IntersectionObserver(entries => {
    for (const { target, isIntersecting } of entries) if (isIntersecting) { watcher.unobserve(target); target.reveal(target); }
  }, { rootMargin: "0px 0px -44px" });
  rail = bus($("view"));
  reveal(root);
}
export function leave() {
  watcher?.disconnect(); watcher = null; seen = new WeakSet();
  rail?.destroy(); rail = null;
}
