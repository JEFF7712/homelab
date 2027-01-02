/* Motion, in one place. Times and the curve are the tokens at the top of
   index.html: quick answers the hand, move opens or switches something, settle
   takes data from its old value to its new one. Nothing here delays a change:
   the page is already in its final state and the eye is led to it. */
const css = getComputedStyle(document.documentElement), token = name => css.getPropertyValue("--" + name).trim();
const calm = matchMedia("(prefers-reduced-motion:reduce)"), curve = token("out");
const ms = name => { const text = token(name); return parseFloat(text) * (text.endsWith("ms") ? 1 : 1000); };
export const settle = ms("settle");

export const still = () => calm.matches || document.hidden;
const seen = node => { const r = node.getBoundingClientRect(); return r.height > 0 && r.bottom > 0 && r.top < innerHeight; };
export function play(node, frames, time = "move", more) {
  return still() || !node?.animate ? null : node.animate(frames, { duration: ms(time), easing: curve, ...more });
}
// Something the reader just opened.
export const arrive = (node, rise = 0) => play(node, { opacity: [0, 1], ...(rise && { translate: [`0 ${rise}px`, "0 0"] }) });

/* A line under the chosen tab that travels when another is chosen. It is the
   box's ::after, placed through --mark. find() returns the chosen tab. */
export function marker(box, find, height) {
  let now = "", last = null, run = null;
  const place = () => {
    const tab = find();
    if (!tab?.offsetWidth) { box.style.setProperty("--mark", "scaleX(0)"); now = ""; return; }
    const pad = getComputedStyle(tab), left = parseFloat(pad.paddingLeft), wide = tab.offsetWidth - left - parseFloat(pad.paddingRight);
    const next = `translate(${tab.offsetLeft + left}px,${height(tab)}px) scaleX(${wide})`;
    if (next === now) return;
    const from = now && tab !== last && getComputedStyle(box, "::after").transform;
    run?.cancel(); run = null;
    box.style.setProperty("--mark", next);
    if (from) run = play(box, { transform: [from, next] }, "move", { pseudoElement: "::after" });
    now = next; last = tab;
  };
  const size = new ResizeObserver(place);
  for (const node of [box, ...box.children]) size.observe(node);
  new MutationObserver(place).observe(box, { subtree: true, attributeFilter: ["aria-pressed", "aria-current"] });
}

/* A new page fades in. When a link with the page's own name was followed, the
   name travels from the link to the heading, so it is clear what was opened. */
let tapped = null;
addEventListener("click", event => {
  const link = event.target.closest?.("a[href^='#/']");
  tapped = link && { text: link.textContent, box: link.getBoundingClientRect(), size: parseFloat(getComputedStyle(link).fontSize), at: performance.now() };
}, true);
export function turnTo(root) {
  const title = root.querySelector("h1"), from = tapped;
  tapped = null;
  if (still()) return;
  if (!title || !from || title.textContent !== from.text || performance.now() - from.at > 600) { arrive(root); return; }
  const to = title.getBoundingClientRect(), head = title.parentNode;
  for (const node of [...root.children, ...head.children]) if (node !== head && node !== title) arrive(node);
  play(title, { transformOrigin: ["0 50%", "0 50%"], zIndex: [1, 1], backgroundColor: ["#000", "#000"],
    transform: [`translate(${from.box.left - to.left}px,${from.box.top + from.box.height / 2 - to.top - to.height / 2}px) scale(${from.size / parseFloat(getComputedStyle(title).fontSize)})`, "none"] });
}

/* Rows of a table that trade places. Call the result before the rows change and
   what it returns after. Rows slide from where they were and new ones fade in.
   When too much changes at once nobody could follow it, so it is instant. */
export function rows(body) {
  let running = [];
  const spots = () => { const top = body.getBoundingClientRect().top; return new Map([...body.children].map(row => [row, row.getBoundingClientRect().top - top])); };
  return () => {
    if (still() || !body.childElementCount || !seen(body)) return () => {};
    const was = spots();
    return () => {
      running.forEach(run => run?.cancel());
      running = [];
      const moved = [], fresh = [], top = body.getBoundingClientRect().top;
      let kept = 0;
      for (const [row, y] of spots()) {
        const old = was.get(row), near = at => top + at < innerHeight && top + at + row.offsetHeight > 0;
        if (old == null) fresh.push(row);
        else if (++kept && Math.abs(old - y) > 1 && (near(y) || near(old))) moved.push([row, old - y]);
      }
      if (fresh.length + was.size - kept > 3 || new Set(moved.map(([, by]) => Math.round(by / 4))).size > 6) return;
      // Rows that cross cover each other instead of mixing their text.
      const cross = moved.some(([, by]) => by > 0) && moved.some(([, by]) => by < 0);
      running = [...moved.map(([row, by]) => play(row, { transform: [`translateY(${by}px)`, "none"], ...(cross && { backgroundColor: ["#000", "#000"] }) }, "settle")), ...fresh.map(row => play(row, { opacity: [0, 1] }, "settle"))];
    };
  };
}

/* A cell that says something new. Bars move from the old value and a state
   lights up once. was is the bar's old value, from level(). */
export const level = cell => cell.querySelector(".meter i")?.style.getPropertyValue("--v");
export function retell(cell, was) {
  const bar = was && cell.querySelector(".meter i"), v = bar && bar.style.getPropertyValue("--v");
  if (bar && v !== was) play(bar, { transform: [`scaleX(${was})`, `scaleX(${v})`] }, "settle");
  cell.querySelector(".st")?.classList.add("fresh");
}

/* A chart whose time range changed. Ranges are {start, end}. Returns how the new
   drawing looks on the old axis, and the old one on the new, as [scale, shift]
   in chart widths, or null when the ranges don't overlap or hardly differ. */
export function rescale(from, to) {
  const s = (to.end - to.start) / (from.end - from.start), o = (to.start - from.start) / (from.end - from.start);
  return still() || !(s > 1.3 || s < .77) || !Number.isFinite(s) || to.start >= from.end || to.end <= from.start ? null : { next: [s, o], old: [1 / s, -o / s] };
}
