/* One tooltip for the whole page. Any element with data-tip has one, and text cut
   off by an ellipsis shows itself in full. Nothing here keeps a list of targets,
   so live updates can change, move or replace them while the tooltip is open. */
const FIRST = 350, WARM = 300, GAP = 8, EDGE = 8;
const CLIPPED = ".clip,.figures small,.long td.wrap>span";
const box = document.createElement("div");
box.id = "tip"; box.role = "tooltip"; box.hidden = true;
let target = null, mode = "", described = null, x = 0, y = 0, timer = 0, closed = 0, keyboard = false, press = null;

const cut = node => node.scrollWidth > node.clientWidth + 1 || node.scrollHeight > node.clientHeight + 1;
function read(node) {
  const text = node.dataset.tip || "", whole = node.matches(CLIPPED) && cut(node) ? node.textContent : "";
  return [whole, text].filter(Boolean).join("\n");
}
function find(node) {
  for (let at = node?.closest?.("[data-tip]," + CLIPPED); at; at = at.parentElement?.closest("[data-tip]," + CLIPPED)) if (read(at)) return at;
  return null;
}

function place() {
  const on = target.getBoundingClientRect(), { offsetWidth: w, offsetHeight: h } = box, { clientWidth: wide } = document.documentElement;
  if (on.bottom < 0 || on.top > innerHeight || on.right < 0 || on.left > wide || !on.width) return hide();
  // A long target, such as a day on the schedule, is pointed at where the pointer is.
  const at = mode === "pointer" && on.width > w ? Math.max(on.left, Math.min(on.right, x)) : on.left + on.width / 2;
  const top = on.top - h - GAP;
  box.style.left = Math.round(Math.max(EDGE, Math.min(wide - w - EDGE, at - w / 2))) + "px";
  box.style.top = Math.round(Math.max(EDGE, top >= EDGE ? top : Math.min(innerHeight - h - EDGE, on.bottom + GAP))) + "px";
}

const watch = new MutationObserver(() => {
  if (!target) return;
  if (!target.isConnected) {
    // A redraw put a new node where the old one was.
    const next = mode === "pointer" ? find(document.elementFromPoint(x, y)) : null;
    return next ? show(next, mode) : hide();
  }
  const text = read(target);
  if (!text) return hide();
  if (box.textContent !== text) box.textContent = text;
  place();
});

function describe(node) {
  if (described) {
    const rest = (described.getAttribute("aria-describedby") || "").split(" ").filter(id => id && id !== "tip").join(" ");
    rest ? described.setAttribute("aria-describedby", rest) : described.removeAttribute("aria-describedby");
  }
  described = node;
  node?.setAttribute("aria-describedby", [node.getAttribute("aria-describedby"), "tip"].filter(Boolean).join(" "));
}

function show(node, how, holder = node) {
  clearTimeout(timer);
  const text = read(node);
  if (!text) return hide();
  const quick = target || performance.now() - closed < WARM;
  target = node; mode = how;
  box.textContent = text; box.hidden = false; box.classList.toggle("quick", Boolean(quick));
  // A chart mark is already named by the same words.
  describe(node.getAttribute("aria-label") === text ? null : holder);
  place();
  if (target) watch.observe(document.body, { subtree: true, childList: true, characterData: true, attributes: true, attributeFilter: ["data-tip", "hidden"] });
}
function hide() {
  clearTimeout(timer);
  if (!target) return;
  watch.disconnect(); describe(null);
  target = null; box.hidden = true; closed = performance.now();
}

// For a control that moves through marks with the arrow keys.
export const point = node => node ? show(node, "focus") : hide();

export function startTips() {
  document.body.append(box);
  const on = (type, run) => document.addEventListener(type, run, { capture: true, passive: true });
  on("pointerover", event => {
    if (event.pointerType === "touch") return;
    x = event.clientX; y = event.clientY;
    const node = find(event.target);
    if (node === target && node) return;
    clearTimeout(timer);
    if (!node) { if (mode === "pointer") hide(); return; }
    if (target || performance.now() - closed < WARM) show(node, "pointer");
    else timer = setTimeout(() => node.isConnected ? show(node, "pointer") : find(document.elementFromPoint(x, y)) && show(find(document.elementFromPoint(x, y)), "pointer"), FIRST);
  });
  on("pointermove", event => {
    if (event.pointerType !== "touch") { x = event.clientX; y = event.clientY; return; }
    if (!press) return;
    if (press.chart) { const node = find(document.elementFromPoint(event.clientX, event.clientY)); if (node && press.chart.contains(node) && node !== target) show(node, "touch"); }
    else if (Math.hypot(event.clientX - press.x, event.clientY - press.y) > 10) press = null;
  });
  document.documentElement.addEventListener("pointerleave", event => { if (event.pointerType !== "touch" && mode === "pointer") hide(); clearTimeout(timer); });
  on("pointerdown", event => {
    keyboard = false; hide();
    if (event.pointerType !== "touch") return;
    press = { x: event.clientX, y: event.clientY, chart: event.target.closest?.(".hist,.spans") };
    const node = press.chart && find(event.target);
    if (node) show(node, "touch");
  });
  // A tap on something that does nothing else explains it.
  on("pointerup", event => {
    const held = press; press = null;
    if (event.pointerType !== "touch" || !held || held.chart || event.target.closest?.("a,button,input,select,textarea,label,summary")) return;
    const node = find(event.target);
    if (node) show(node, "touch");
  });
  on("pointercancel", () => { press = null; hide(); });
  on("keydown", event => {
    keyboard = true;
    if (event.key === "Escape") hide();
  });
  on("focusin", event => {
    if (!keyboard) return;
    const node = event.target.dataset?.tip ? event.target : event.target.labels?.[0]?.querySelector("[data-tip]");
    node ? show(node, "focus", event.target) : hide();
  });
  on("focusout", () => { if (mode === "focus") hide(); });
  on("scroll", () => { if (target) place(); });
  addEventListener("resize", hide); addEventListener("blur", hide); addEventListener("hashchange", hide);
}

// What the pool's own words mean, as the hub applies them.
export const TIPS = {
  credits: "The price of GPU time: a card’s credits an hour times the hours it was held.",
  price: "Set by the card’s benchmark speed, within half to twice its VRAM in GB. A card with no benchmark from the last 30 days costs its VRAM in GB.",
  balance: "Credits used on other people’s machines, divided by the member’s share, minus credits their own machines earned. Older use counts for half as much every week.",
  share: "Credits used are divided by this before they count toward the balance, so at ×2 the same use counts half.",
  guaranteed: "How many jobs can run on other people’s machines at the priority they asked for. Any more run at low priority.",
  place: "Highest priority first, then the member with the lowest balance, then the oldest job.",
  spent: "GPU time used in the last 7 days, priced in credits. Time on their own machines is counted here, but never charged.",
  earned: "Credits for work their machines did for other people in the last 7 days.",
  likely: "An estimate from how long finished jobs ran in the last 7 days. New jobs can change it.",
  compute: "Each card’s benchmark speed times the time it was held, so the most the jobs could have computed.",
  vramHours: "All the VRAM of each card held times the hours it was held, however much the job used.",
  wait: "Half of the jobs got their first card faster than this, counted from when they were submitted.",
  cardsBusy: "How much of their time online the cards spent on jobs, sampled every five minutes.",
  averageLoad: "Mean GPU utilization of the online cards that share readings.",
  speed: "Benchmark speed of the cards that have a job, not what the jobs reach.",
  typical: "The median length of a run: half were shorter, half longer.",
  online: "How often the hub could reach this machine, checked every five minutes over the last 7 days.",
  tflops: "Speed in a single precision matrix multiplication benchmark.",
  vram: "VRAM in use by any program out of the card’s total. Only the total when the lender shares no readings.",
  priority: "On other people’s machines, a job can interrupt one of lower priority but never an equal one.",
  attempt: "Each time the job was given a card counts as one try.",
  interrupted: "The card was taken back or lost before the job finished. The job goes back to the queue and its command starts again.",
  peak: "The highest reading during this try, counting every program on the card.",
  cuda: "The card’s CUDA compute capability. A job can ask for a minimum.",
  idle: "Online and ready for a job: not busy, paused or reserved.",
  sameHour: "How often the machine was idle during the current hour of the day, over the last 7 days.",
  needsVram: "Only cards with at least this much VRAM are considered. The job gets the whole card either way.",
  needsRam: "A hard limit. A job that needs more is stopped.",
  limit: "A job that runs longer than this is stopped. The clock starts again after an interruption.",
  after: "Starts only once that job has succeeded.",
  preferIdle: "Uses someone else’s free card, for credits, before interrupting a job on your own card.",
};
export const STATES = {
  paused: "Online but taking no jobs for now, because of its owner, a game or one of its limits.",
  offline: "The hub has not heard from this machine for more than 90 seconds.",
  reserved: "Booked for one member. Only their jobs can start here until the booking ends.",
  "in use by the lab": "Work outside the pool holds this card. Only a job with a higher priority can take it.",
  starting: "A card is assigned and is fetching the image and inputs.",
  uploading: "The command has ended and its results are still being saved.",
  interrupted: TIPS.interrupted,
};
