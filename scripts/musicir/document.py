"""The song document a frontier lighting director reads first, and the
drill-down views behind it.

    python -m scripts.musicir.document DATA TITLE            # overview
    python -m scripts.musicir.document DATA TITLE bars 17 32  # per-bar table
    python -m scripts.musicir.document DATA TITLE section S5  # one section
    python -m scripts.musicir.document DATA TITLE compare S3 S8
    python -m scripts.musicir.document DATA TITLE moments [MIN_SALIENCE]
    python -m scripts.musicir.document DATA TITLE lyrics [S5]

DATA holds <slug>.timeline.json, <slug>.features.npz and
<slug>.enrichment.json per corpus song (python -m scripts.musicir.fetch_data).
The overview stays around 3-6k tokens; the views answer follow-ups.
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from typing import Any

import numpy as np

from scripts.musicir import arrivals, cover, groove, instruments, layers, sources

MAX_MOMENTS = 30
MAX_BREAKS = 30
TEXT_CHARS = 700


def load(data: Path, title: str) -> dict[str, Any]:
    slug = "-".join(sources.normalize(title).split())
    timeline = json.loads((data / f"{slug}.timeline.json").read_text())
    npz = np.load(data / f"{slug}.features.npz")
    features = {k: npz[k].astype(np.float32) for k in npz.files}
    check_features(timeline, features, data / f"{slug}.manifest.json")
    enrichment_path = data / f"{slug}.enrichment.json"
    enrichment = (
        json.loads(enrichment_path.read_text()) if enrichment_path.exists() else {}
    )
    g = layers.grid(timeline)
    found = layers.sections(timeline, g, features, enrichment.get("lyrics"))
    image = data / f"{slug}.cover.jpg"
    service_path = data / f"{slug}.service-events.json"
    service = json.loads(service_path.read_text()) if service_path.exists() else {}
    return {
        "service": service,
        "cover": image.resolve() if image.exists() else None,
        "timeline": timeline,
        "features": features,
        "enrichment": enrichment,
        "grid": g,
        "sections": found,
        "atomic": (atomic := layers.atomic_moments(timeline, g, features, found)),
        "moments": layers.merge_moments(atomic, g),
        "lyrics": layers.lyric_lines(enrichment.get("lyrics"), g, found),
        "groove": groove.streams(found, g, service.get("events", {})),
        "arrivals": arrivals.find(atomic, g, features),
    }


def check_features(
    timeline: dict[str, Any], features: dict[str, np.ndarray], manifest: Path
) -> None:
    """Refuse features extracted against another beat grid or timeline: the
    store is keyed by library path, so a re-analysed song or new audio at the
    same path would otherwise pass silently."""
    beats = np.asarray(timeline["beats"], dtype=np.float32)
    stored = features.get("beats")
    if (
        stored is None
        or stored.shape != beats.shape
        or not np.allclose(stored, beats, atol=0.01)
    ):
        raise ValueError(
            "features were extracted against another beat grid; re-extract"
        )
    if manifest.exists():
        recorded = json.loads(manifest.read_text()).get("timeline_sha256")
        actual = hashlib.sha256(
            json.dumps(timeline, sort_keys=True).encode()
        ).hexdigest()
        if recorded != actual:
            raise ValueError(
                "features were extracted from another timeline; re-extract"
            )


def clock(seconds: float) -> str:
    return f"{int(seconds // 60)}:{seconds % 60:04.1f}"


def trim(text: str, limit: int = TEXT_CHARS) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rsplit(" ", 1)[0] + "…"


def overview(song: dict[str, Any]) -> str:
    e, g, found = song["enrichment"], song["grid"], song["sections"]
    meta = e.get("song", {})
    mb, gen, dis, wiki = (
        e.get(k) or {} for k in ("musicbrainz", "genius", "discogs", "wikipedia")
    )
    key, sure = layers.key_of(song["features"]["chroma"].mean(axis=1))
    out = [f"# {meta.get('title', '?')} — {meta.get('artist', '?')}", ""]
    out.append(
        f"{meta.get('album', '')} · {clock(song['timeline']['duration'])} · "
        f"{g.bpm:.0f} BPM{' (beat tracker doubled a half-time count)' if song['timeline'].get('tempo_doubled') else ''}"
        f" · {g.meter} beats/bar · {len(g.bars)} bars · key estimate {key}"
        + (" (low confidence)" if sure < 0.05 else "")
    )
    if g.beats and g.beats[0] > 1.0:
        out.append(
            f"0:00-{clock(g.beats[0])} has no tracked beat (free intro); "
            "address it by seconds."
        )
    if g.pickup_beats:
        out.append(f"Beat 0 is {g.pickup_beats} beats before bar 1.")
    if g.irregular:
        out.append(
            f"Bars with an unusual beat count: {', '.join(map(str, g.irregular[:12]))}."
        )
    out += [
        "",
        "Addresses: bar.beat (1-based). Score cue `beat` = the zero-based beat index in brackets.",
        "",
    ]

    out.append("## Identity and context (public sources)")
    if song.get("cover"):
        album = (e.get("cover") or {}).get("album") or meta.get("album", "")
        out.append(f"- Cover art ({album}): {song['cover']}")
        out += cover.lines(song["cover"])
    named = (dis.get("styles") or []) + (mb.get("genres") or [])[:4]
    styles = list({s.lower(): s for s in named}.values())
    if styles:
        out.append(f"- Styles: {', '.join(styles)}")
    performers = [
        c
        for c in mb.get("credits", [])
        if c["role"] in ("instrument", "vocal", "performer")
    ]
    if performers:
        played = {}
        for c in performers:
            what = (
                ", ".join(
                    a for a in c["attributes"] if a not in ("additional", "guest")
                )
                or c["role"]
            )
            played.setdefault(what, []).append(c["name"])
        out.append(
            "- Performed (MusicBrainz): "
            + "; ".join(
                f"{what}: {', '.join(sorted(set(names))[:3])}"
                for what, names in sorted(played.items())
            )
        )
    producers = sorted(
        {c["name"] for c in mb.get("credits", []) if c["role"] == "producer"}
        | set(gen.get("producers", []))
    )
    if producers:
        out.append(f"- Producers: {', '.join(producers[:8])}")
    borrowed = [
        f"{r['type']} {', '.join(r['songs'][:3])}" for r in gen.get("relationships", [])
    ]
    if borrowed:
        out.append(f"- Borrows: {'; '.join(borrowed)}")
    if gen.get("description"):
        # The first paragraphs carry the reading; later ones drift to trivia.
        meaning = "\n".join(gen["description"].split("\n\n")[:2])
        out.append(f"- Meaning (Genius, editorial): {trim(meaning, 450)}")
    for name, text in (wiki.get("sections") or {}).items():
        if any(
            w in name.lower()
            for w in ("composition", "music", "production", "recording")
        ):
            out.append(f"- Wikipedia, {name}: {trim(text, 500)}")

    out += ["", "## Form", ""]
    out.append(" ".join(f"{s.group}" for s in found))
    out.append("")
    out.append(
        f"Loudness arc per 4 bars (0-9, this song's range): `{layers.arc(g, song['features'])}`"
    )
    out += ["", "## Sections", ""]
    out.append(
        "| id | group | label | bars | time | beat | energy | density | brightness | width | vocals | drums | bass | other |"
    )
    out.append("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for s in found:
        vocals = s.stems["vocals"] + (
            f" ({s.vocal_register})"
            if s.vocal_register and s.stems["vocals"] != "absent"
            else ""
        )
        out.append(
            f"| {s.id} | {s.group} | {s.label}{' (hook)' if s.hook else ''} | {s.first_bar}-{s.last_bar} | {clock(s.start)} | "
            f"[{g.bars[s.first_bar - 1].first_beat}] | {s.words['energy']} | {s.words['density']} | "
            f"{s.words['brightness']} | {s.words['width']} | {vocals} | {s.stems['drums']} | "
            f"{s.stems['bass']} | {s.stems['other']} |"
        )
    if song.get("service", {}).get("version", 0) >= 2:
        out += [
            "",
            "## Instrumentation (event streams; rhythm on a 16th grid, notes 5th-95th percentile)",
            "",
        ]
        for s in found:
            parts = instruments.describe(s, g, song["service"])
            out.append(
                f"- {s.id} {s.group} {s.label}: {' · '.join(parts) or 'nothing clear'}"
            )
        breaks = groove.deviations(song["groove"])
        if breaks:
            out += [
                "",
                (
                    "## Groove breaks (events kick_groove, snare_groove, hat_groove,"
                    " ride_groove, kick_missing, snare_missing, fill, drum_break)"
                ),
                "",
            ]
            shown = breaks[:MAX_BREAKS]
            out.append(
                " · ".join(
                    f"{g.address(t)} [{g.beat_index(t)}] {kind}" for t, kind in shown
                )
                + (
                    f" · and {len(breaks) - len(shown)} more"
                    if len(breaks) > len(shown)
                    else ""
                )
            )
    landed = song.get("arrivals") or []
    if landed:
        out += [
            "",
            "## Arrivals (event arrival): where the music lands",
            "",
            (
                "Put drops, slams, dark beats and palette changes here, not on"
                " section starts; the bars before an arrival keep the old look."
            ),
            "",
        ]
        out.append(
            " · ".join(
                f"{a.bar}.1 [{g.bars[a.bar - 1].first_beat}] {clock(a.time)} {a.what}"
                for a in landed
            )
        )
        for note in arrivals.section_notes(landed, found, g):
            out.append(f"- {note}")
    returns = [s for s in found if s.changes]
    if returns:
        out += ["", "## How returns differ from their first appearance", ""]
        for s in returns:
            first = next(
                x
                for x in found
                if x.group.rstrip("'")[0] == s.group[0] and x.group.endswith("1")
            )
            out.append(f"- {s.id} {s.group} vs {first.id}: {'; '.join(s.changes)}")
    out += ["", f"## Moments (top {MAX_MOMENTS} by salience, then time)", ""]
    top = sorted(song["moments"][:MAX_MOMENTS], key=lambda m: m.time)
    for m in top:
        out.append(
            f"- {g.address(m.time)} [{g.beat_index(m.time)}] {clock(m.time)} · {m.kind}"
            + (f" · {m.detail}" if m.detail else "")
            + f" · {m.salience:.2f}"
        )
    sung = [(s, song["lyrics"].get(s.id) or []) for s in found]
    if any(lines for _, lines in sung):
        # Every line, where it is sung: what a section is about is the
        # strongest cue for what it should look like.
        out += ["", "## Lyrics (LRCLIB, line starts at bar.beat)", ""]
        for s, lines in sung:
            if lines:
                out.append(f"{s.id} {s.group} {s.label}:")
                out += [f"  {address} {line}" for address, line in lines]
    annotations = gen.get("annotations") or []
    if annotations:
        out += ["", "## Selected lyric annotations (Genius, community)", ""]
        for a in annotations[:6]:
            out.append(f'- "{trim(a["fragment"], 90)}": {trim(a["note"], 260)}')
    out += [
        "",
        "## Drill down",
        "",
        (
            "`bars A B`, `section Sn`, `compare Sa Sb`, `moments [min]` "
            "(python -m scripts.musicir.document DATA TITLE ...)."
        ),
    ]
    return "\n".join(out)


def bars_view(song: dict[str, Any], first: int, last: int) -> str:
    g, f = song["grid"], song["features"]
    rms = {s: layers.bar_means(f[f"{s}_rms_db"], g) for s in (*layers.STEMS, "mix")}
    dens = layers.bar_means(f["mix_onsets_per_beat"], g)
    bright = layers.bar_means(f["mix_centroid_hz"], g)
    width = layers.bar_means(f["mix_width"], g)
    chroma = layers.bar_means(f["chroma"], g)
    out = [
        "| bar | time | beat | mix dB | vocals | drums | bass | other | onsets/beat | centroid Hz | width | strongest pitch classes |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for b in range(max(1, first), min(len(g.bars), last) + 1):
        i = b - 1
        top = [layers.PITCHES[p] for p in np.argsort(chroma[:, i])[::-1][:3]]
        out.append(
            f"| {b} | {clock(g.bars[i].start)} | [{g.bars[i].first_beat}] | {rms['mix'][i]:.0f} | "
            + " | ".join(f"{rms[s][i]:.0f}" for s in layers.STEMS)
            + f" | {dens[i]:.1f} | {bright[i]:.0f} | {width[i]:.2f} | {' '.join(top)} |"
        )
    return "\n".join(out)


def section_view(song: dict[str, Any], sid: str) -> str:
    s = next(x for x in song["sections"] if x.id == sid)
    out = [
        f"## {s.id} {s.group} {s.label}, bars {s.first_bar}-{s.last_bar}, {clock(s.start)}-{clock(s.end)}, key {s.key}",
        "Ranks within the song (0-1): "
        + ", ".join(f"{k} {v}" for k, v in s.ranks.items()),
        "Stems: " + ", ".join(f"{k} {v}" for k, v in s.stems.items()),
    ]
    if song.get("service", {}).get("version", 0) >= 2:
        out.append(
            "Instrumentation: "
            + " · ".join(instruments.describe(s, song["grid"], song["service"]))
        )
    if s.changes:
        out.append("Changes from first appearance: " + "; ".join(s.changes))
    out.append("")
    out.append(bars_view(song, s.first_bar, s.last_bar))
    lines = song["lyrics"].get(s.id) or []
    if lines:
        out += ["", "Lyrics:"] + [f"- {a} {line}" for a, line in lines]
    inside = [m for m in song["moments"] if s.start <= m.time < s.end]
    if inside:
        out += ["", "Moments:"] + [
            f"- {song['grid'].address(m.time)} {m.kind} {m.detail} ({m.salience:.2f})"
            for m in sorted(inside, key=lambda m: m.time)
        ]
    return "\n".join(out)


def compare_view(song: dict[str, Any], a: str, b: str) -> str:
    x = next(s for s in song["sections"] if s.id == a)
    y = next(s for s in song["sections"] if s.id == b)
    out = [
        f"## {a} ({x.group} {x.label}) vs {b} ({y.group} {y.label})",
        "| | " + a + " | " + b + " |",
        "|---|---|---|",
    ]
    for k in ("energy", "density", "brightness", "width"):
        out.append(
            f"| {k} | {x.words[k]} ({x.ranks[k]}) | {y.words[k]} ({y.ranks[k]}) |"
        )
    for st in layers.STEMS:
        out.append(f"| {st} | {x.stems[st]} | {y.stems[st]} |")
    out.append(
        f"| bars | {x.last_bar - x.first_bar + 1} | {y.last_bar - y.first_bar + 1} |"
    )
    out.append(f"| key | {x.key} | {y.key} |")
    out.append(
        f"| vocal register | {x.vocal_register or '-'} | {y.vocal_register or '-'} |"
    )
    return "\n".join(out)


def main(argv: list[str]) -> int:
    data, title, *rest = argv
    song = load(Path(data), title)
    if not rest:
        print(overview(song))
    elif rest[0] == "bars":
        print(bars_view(song, int(rest[1]), int(rest[2])))
    elif rest[0] == "section":
        print(section_view(song, rest[1]))
    elif rest[0] == "compare":
        print(compare_view(song, rest[1], rest[2]))
    elif rest[0] == "moments":
        floor = float(rest[1]) if len(rest) > 1 else 0.0
        g = song["grid"]
        for m in sorted(
            (m for m in song["moments"] if m.salience >= floor), key=lambda m: m.time
        ):
            print(
                f"{g.address(m.time)} [{g.beat_index(m.time)}] {clock(m.time)} {m.kind} {m.detail} {m.salience:.2f}"
            )
    elif rest[0] == "lyrics":
        for sid, lines in song["lyrics"].items():
            if len(rest) > 1 and sid != rest[1]:
                continue
            for address, line in lines:
                print(f"{sid} {address} {line}")
    else:
        raise SystemExit(__doc__)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
