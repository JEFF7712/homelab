// The rehearsal page's "Mark moments" panel: a listener confirms detector
// candidates against the recording, adds missed moments and the climax.
// Reviews stay in this browser (per timeline) until saved as JSON.
import {
  candidates,
  timelineDigest,
  emptyReview,
  validReview,
  nearest,
  exportReview,
} from "./moments.js";

const stamp = (t) =>
  Math.floor(t / 60) + ":" + (t % 60).toFixed(1).padStart(4, "0");

export function createMarker({ $, time, jump, duration, playing }) {
  const canvas = $("#marks"),
    ctx = canvas.getContext("2d"),
    rows = $("#moments");
  let list = [],
    review = null,
    digest = null,
    history = [],
    near = null,
    loading = 0;

  function store() {
    try {
      localStorage.setItem("moments:" + digest, JSON.stringify(review));
    } catch {
      // Private windows and blocked storage: the review lives in the tab.
    }
  }
  function change(apply) {
    history.push(JSON.stringify(review));
    if (history.length > 200) history.shift();
    apply();
    store();
    render();
  }

  async function load(timeline, title) {
    const request = ++loading;
    const id = await timelineDigest(timeline);
    if (request !== loading) return;
    digest = id;
    list = candidates(timeline);
    history = [];
    review = emptyReview(title, digest, timeline);
    try {
      const saved = JSON.parse(localStorage.getItem("moments:" + digest));
      if (validReview(saved, digest)) review = saved;
    } catch {
      // Nothing saved for this timeline.
    }
    render();
  }

  function verdict(c, value) {
    change(() => {
      if (review.verdicts[c.id] === value) delete review.verdicts[c.id];
      else review.verdicts[c.id] = value;
    });
  }

  function render() {
    if (!review) return;
    const verdicts = Object.values(review.verdicts);
    $("#tally").textContent =
      list.length +
      " candidates · " +
      verdicts.filter((v) => v === "accept").length +
      " accepted · " +
      verdicts.filter((v) => v === "reject").length +
      " rejected · " +
      review.added.length +
      " added · climax " +
      (review.climax === null ? "not marked" : stamp(review.climax));
    const items = [
      ...list.map((c) => ({ c, time: c.time })),
      ...review.added.map((a, i) => ({ a, i, time: a.time })),
      ...(review.climax === null
        ? []
        : [{ climax: true, time: review.climax }]),
    ].sort((x, y) => x.time - y.time);
    rows.replaceChildren(
      ...items.map((item) => {
        const row = document.createElement("div");
        const at = document.createElement("button");
        at.textContent = stamp(item.time);
        at.title = "Play from two seconds before";
        at.onclick = () => jump(Math.max(0, item.time - 2));
        row.append(at);
        const text = document.createElement("span");
        if (item.c) {
          const v = review.verdicts[item.c.id];
          if (v) row.className = v;
          if (item.c === near) row.classList.add("near");
          text.textContent =
            item.c.labels.join(", ") +
            " · " +
            item.c.sources.length +
            (item.c.sources.length === 1 ? " detector" : " detectors");
          row.append(text);
          for (const [value, label] of [
            ["accept", "Yes"],
            ["reject", "No"],
          ]) {
            const b = document.createElement("button");
            b.textContent = label;
            b.setAttribute("aria-pressed", String(v === value));
            b.onclick = () => verdict(item.c, value);
            row.append(b);
          }
          if (v === "accept") row.append(note(review.verdicts, item.c.id));
        } else {
          row.className = "accept";
          text.textContent = item.climax ? "Climax" : "Added moment";
          row.append(text);
          if (item.a) row.append(note(item.a, "note"));
          const b = document.createElement("button");
          b.textContent = "Remove";
          b.onclick = () =>
            change(() => {
              if (item.climax) review.climax = null;
              else review.added.splice(item.i, 1);
            });
          row.append(b);
        }
        return row;
      }),
    );
    draw(time());
  }

  // Notes on accepted candidates live beside their verdicts.
  function note(holder, key) {
    const input = document.createElement("input");
    input.placeholder = "What happens (optional)";
    input.maxLength = 120;
    const notes = review.notes ?? (review.notes = {});
    if (holder === review.verdicts) input.value = notes[key] ?? "";
    else input.value = holder[key] ?? "";
    input.onchange = () =>
      change(() => {
        if (holder === review.verdicts) notes[key] = input.value;
        else holder[key] = input.value;
      });
    return input;
  }

  function draw(t) {
    if (!review) return;
    const total = duration() || 1;
    const X = (s) => (s / total) * canvas.width;
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    ctx.fillStyle = "#15161c";
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    for (const c of list) {
      const v = review.verdicts[c.id];
      ctx.fillStyle =
        v === "accept" ? "#3df5a0" : v === "reject" ? "#34363f" : "#a3a7b4";
      ctx.fillRect(X(c.time) - 1.5, 6, 3, 24 * (0.4 + 0.6 * c.strength));
    }
    ctx.fillStyle = "#ffb547";
    for (const a of review.added) ctx.fillRect(X(a.time) - 1.5, 0, 3, 36);
    if (review.climax !== null) {
      ctx.fillStyle = "#ff5468";
      ctx.fillRect(X(review.climax) - 3, 0, 6, 36);
    }
    ctx.fillStyle = "#ffffff";
    ctx.fillRect(X(t) - 1, 0, 2, 36);
  }
  canvas.onclick = (e) => {
    const box = canvas.getBoundingClientRect();
    jump(((e.clientX - box.left) / box.width) * duration());
  };

  // Called every frame: keep the candidate under the playhead highlighted.
  function paint(t) {
    if (!review) return;
    const next = nearest(list, t);
    if (next !== near) {
      near = next;
      render();
    } else draw(t);
  }

  function key(event) {
    if (!review || $("#mark").hidden || !$("#mark").open) return false;
    const t = time();
    switch (event.key.toLowerCase()) {
      case "y":
      case "n": {
        const c = nearest(list, t);
        if (c)
          verdict(c, event.key.toLowerCase() === "y" ? "accept" : "reject");
        return true;
      }
      case "m":
        change(() =>
          review.added.push({
            time: Math.round(t * 100) / 100,
            note: "",
            playing: playing(),
          }),
        );
        return true;
      case "c":
        change(() => (review.climax = Math.round(t * 100) / 100));
        return true;
      case "z":
        if (history.length) {
          review = JSON.parse(history.pop());
          store();
          render();
        }
        return true;
    }
    return false;
  }

  function file() {
    const data = exportReview(review, list);
    data.notes = review.notes ?? {};
    return JSON.stringify(data, null, 2);
  }

  return {
    load,
    paint,
    key,
    file,
    title: () => review?.title ?? "moments",
    reset() {
      if (!review || !confirm("Discard every verdict and added moment?"))
        return;
      change(() => {
        review.verdicts = {};
        review.added = [];
        review.climax = null;
        review.notes = {};
      });
    },
  };
}
