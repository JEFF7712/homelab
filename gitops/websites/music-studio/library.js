const $ = (s) => document.querySelector(s);
const names = {
  library: "Library",
  filesystem_local: "Local",
  spotify: "Spotify",
  ytmusic: "YouTube Music",
};
async function request(data, signal) {
  const response = await fetch("/library", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data),
    signal,
    redirect: "error",
    cache: "no-store",
  });
  if (!response.ok) throw new Error("Music Assistant unavailable");
  return response;
}

export function installLibrary(enqueue) {
  const panel = $("#library"),
    results = $("#results"),
    status = $("#found"),
    more = $("#more"),
    kind = $("#kind"),
    source = $("#provider"),
    q = $("#query"),
    back = $("#back"),
    all = $("#queueAll");
  let controller,
    page = 0,
    parent = null,
    items = [],
    query;
  const button = (name, click) => {
    const el = document.createElement("button");
    el.type = "button";
    el.textContent = name;
    el.onclick = click;
    return el;
  };
  async function show(collection = null, append = false) {
    controller?.abort();
    controller = new AbortController();
    const signal = controller.signal;
    if (!append) {
      if (!collection)
        query = { q: q.value.trim(), kind: kind.value, source: source.value };
      parent = collection;
      page = 0;
      items = [];
      results.replaceChildren();
      results.scrollTop = 0;
    }
    back.hidden = !parent;
    more.hidden = all.hidden = true;
    status.textContent = "Loading Music Assistant…";
    try {
      const r = await request(
        {
          action: "browse",
          ...(parent ? { id: parent.id } : query),
          offset: page * 50,
        },
        signal,
      );
      const data = await r.json();
      if (signal.aborted) return;
      for (const item of data.items) {
        const row = document.createElement("div"),
          track = item.kind === "track";
        const name = button(item.name, () =>
          track ? enqueue([item], true) : show(item),
        );
        name.title = track ? "Play now" : "Browse tracks";
        const detail = document.createElement("span");
        detail.textContent = [
          item.artist,
          names[item.source],
          item.duration
            ? Math.floor(item.duration / 60) +
              ":" +
              String(item.duration % 60).padStart(2, "0")
            : "",
        ]
          .filter(Boolean)
          .join(" · ");
        name.append(detail);
        row.append(name);
        if (track) {
          const add = button("+", () => {
            enqueue([item], false);
            status.textContent = "Queued " + item.name;
          });
          add.setAttribute("aria-label", "Queue " + item.name);
          row.append(add);
        }
        results.append(row);
        items.push(item);
      }
      status.textContent =
        (parent ? parent.name + " · " : "") +
        (items.length ? items.length + " results" : "No matches");
      page++;
      more.hidden = !data.more;
      all.hidden = !items.length || items[0].kind !== "track";
      all.textContent = "Play " + items.length + " shown";
    } catch {
      if (!signal.aborted) {
        status.textContent = "Couldn’t load music. Retry or change source.";
        more.hidden = false;
      }
    }
  }
  panel.ontoggle = () => {
    if (panel.open && !controller) show();
  };
  $("#search").onsubmit = (e) => {
    e.preventDefault();
    show();
  };
  kind.onchange = source.onchange = () => show();
  more.onclick = () => show(parent, true);
  back.onclick = () => show();
  all.onclick = () => enqueue(items, true);
}

// The MA stream is interleaved 48 kHz stereo signed PCM. Network chunks
// can end at any byte, including between the two bytes of a sample.
export async function* audioBlocks(id, at, signal) {
  const response = await request({ action: "audio", id, at }, signal);
  if (response.headers.get("content-type") !== "application/octet-stream")
    throw new Error("No audio");
  const reader = response.body.getReader();
  const bytes = new Uint8Array(48000 * 4);
  let used = 0;
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      let offset = 0;
      while (offset < value.length) {
        const n = Math.min(bytes.length - used, value.length - offset);
        bytes.set(value.subarray(offset, offset + n), used);
        used += n;
        offset += n;
        if (used === bytes.length) {
          yield new Int16Array(bytes.buffer);
          used = 0;
        }
      }
    }
    if (used % 4) throw new Error("Incomplete stereo sample");
    if (used) yield new Int16Array(bytes.buffer, 0, used / 2);
  } finally {
    await reader.cancel().catch(() => {});
  }
}
export function decodeBlock(ctx, pcm) {
  const count = pcm.length / 2;
  const audio = ctx.createBuffer(2, count, 48000);
  const l = audio.getChannelData(0),
    r = audio.getChannelData(1);
  for (let i = 0; i < count; i++) {
    l[i] = pcm[i * 2] / 32768;
    r[i] = pcm[i * 2 + 1] / 32768;
  }
  const mono = new Float32Array(Math.ceil((count * 5) / 8));
  for (let i = 0; i < mono.length; i++) {
    const x = (i * 8) / 5,
      a = Math.floor(x),
      b = Math.min(a + 1, count - 1);
    mono[i] = ((l[a] + r[a]) * (b - x) + (l[b] + r[b]) * (1 - b + x)) * 0.5;
  }
  return { audio, mono };
}

// Rehearsal keeps one short recording seekable across score changes.
// The tab buffers the whole recording: 48 kHz stereo s16le is about 115 MB
// for ten minutes, enough for long album cuts (Runaway is 9:08).
const MAX_SECONDS = 600;

// Wrap the bridge's stereo s16le samples without another lossy encode.
function wavHeader(size) {
  const bytes = new Uint8Array(44);
  const view = new DataView(bytes.buffer);
  const tag = (offset, text) =>
    bytes.set(new TextEncoder().encode(text), offset);
  tag(0, "RIFF");
  view.setUint32(4, size + 36, true);
  tag(8, "WAVEfmt ");
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true);
  view.setUint16(22, 2, true);
  view.setUint32(24, 48000, true);
  view.setUint32(28, 192000, true);
  view.setUint16(32, 4, true);
  view.setUint16(34, 16, true);
  tag(36, "data");
  view.setUint32(40, size, true);
  return bytes;
}

export async function rehearsalAudio(name, artist, duration, signal) {
  if (!(duration > 0 && duration <= MAX_SECONDS))
    throw new Error("Unsupported rehearsal duration");
  const response = await request(
    { action: "browse", q: name, kind: "track", source: "library", offset: 0 },
    signal,
  );
  const { items } = await response.json();
  // Catalog durations can be truncated to whole seconds.
  const match = items.find(
    (item) =>
      item.kind === "track" &&
      item.name === name &&
      item.artist === artist &&
      Math.abs(item.duration - duration) < 1,
  );
  if (!match) throw new Error("No matching recording in Music Assistant");
  return recordingAudio(match.id, duration, signal);
}

export async function findTracks(q, offset, signal) {
  return (
    await request(
      {
        action: "browse",
        q,
        kind: "track",
        source: "filesystem_local",
        offset,
      },
      signal,
    )
  ).json();
}

export async function trackTimeline(id, signal) {
  return (await request({ action: "timeline", id }, signal)).json();
}

export async function recordingAudio(id, duration, signal) {
  if (!(duration > 0 && duration <= MAX_SECONDS))
    throw new Error("Music Assistant rehearsal supports up to ten minutes");
  const blocks = [];
  let size = 0;
  for await (const pcm of audioBlocks(id, 0, signal)) {
    size += pcm.byteLength;
    if (size > (duration + 0.75) * 192000)
      throw new Error("Recording is too long");
    blocks.push(new Blob([pcm])); // audioBlocks reuses its backing buffer.
  }
  if (size < (duration - 0.75) * 192000)
    throw new Error("Recording ended early");
  return new Blob([wavHeader(size), ...blocks], { type: "audio/wav" });
}
