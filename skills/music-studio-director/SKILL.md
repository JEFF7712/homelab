---
name: music-studio-director
description: Compose, preview, critique or revise a song-specific LED show for Music Studio in the effect language, using song timelines, MusicIR song documents and event files. Use when asked to direct a light show for the shared room.
---

# Music Studio director

You write a program, not a cue list. A show is a `.fx` file in the effect
language (a typed subset of JavaScript): palettes and your own effect
functions at the top, then `clip(...)` placements on the song. Every pixel of
every frame is computed from what you write, so you can invent effects, not
only choose them. Work in `gitops/websites/music-studio` with Node 24 and set
`work=$(mktemp -d)` for drafts. Background: `docs/architecture/music-to-light.md`.

## Learn the song

- Corpus songs: read the song document first (`python -m scripts.musicir.document
  DATA "<title>"` from the repository root; drill into `section S5` or
  `moments 0.5`). It gives bar-addressed sections, what each return changes,
  ranked moments, credits and lyrics. Bracketed numbers are beat indices.
  Its `DATA/<slug>.events.json` adds events (kick, snare, hat, bass, vocal,
  phrase, phrase_end, lyric, hit, stop, surge, …) and 100 Hz signals
  (`drums.low`, `drums.high`, `vocals.pitch`, `other.bright`, …); pass it
  with `--events` to every command below. Choose the moments yourself.
- Any timeline: `node production.mjs inspect TIMELINE [--events FILE]` gives
  the installation (fixture names, groups, pixel counts, centres in metres),
  sections, drops, eight-beat stem means and the names the language accepts.
  `stateside` and `reminder` name the bundled demos. The fixtures come from
  `installation.js`; never hard-code positions in a show, use `centre(...)`,
  `rx/ry/rz` and `u` so the show adapts when bars are added.

## Learn the language

- `node production.mjs ref`: context names (pixel `p x y z rx ry rz u i n f`,
  frame `t beat ph bar bph sec sp`, clip `ct cb cp cl`), built-ins and the
  `clip` signature.
- `node production.mjs lib [words]` lists library effects; `lib show NAME`
  prints one's source. Copy a definition into your show under a new name to
  change it.
- Essentials: vectors `[r, g, b]` and `hex("#rrggbb")`; operators broadcast;
  `gradient(...)`/`cyclic(...)` give palettes called like `pal(x)`;
  `since/until/count/strength("event")`, `env("signal")`, `label("chorus")`;
  `noise`, `fbm`, `hash`; `sum/maxOf(n, (k) => ...)` for repetition;
  `prev(k)` reads the room's last frame and `self(k)` inside a function reads
  that call's own last result (trails, smoke, fire, feedback). Clip times are
  beat numbers or `sec(s)`, `start(i)`, `end(i)`, `drop(i)`, `build(i)`, `END`,
  with arithmetic. Options: `on` (group, fixture or list), `blend` (screen,
  add, max, multiply, replace), `fade` beats, `gain`, `name`.
- Try ideas in isolation before placing them:
  `node production.mjs try TIMELINE 'EXPR' FROM TO [--on bars] [--defs show.fx] > try.png`.

## Compose

- Start from the music: what the song is about, where it turns, which part
  carries it. Give the show one visual idea and develop it: a motif you
  define once, recognisable on each return and changed by what the music
  changed (more drums, a new voice, the last chorus). Keep a coherent palette
  and change it on purpose. The cover art, when the song document names it, is
  one source for palette and imagery beside the lyrics, the meaning and the
  sound; look at it, but let the music decide.
- Contrast makes peaks: let verses and breaks be sparse or dark, save full
  room brightness for one climax, light builds with anticipation (`gather`,
  rising level, darkness) and hit drops on the beat.
- Use space. Bars, windows, dining and counter face each other across the
  room; `rx/ry/rz`, `dist(centre(...))` and `u` move light through it.
  Give instruments places (voice on the bars, drums travelling, bass broad).
- React to the right events: individual hits for accents, `env` for swells,
  phrase and lyric times for the voice. Not every beat needs a flash.
- Keep the voice a moving band, not a wash: a broad, steady glow turns the
  bars into one slab for the whole song. Narrow it (`bell(... * 4)` or more),
  ride `env("vocals.pitch")` and pulse it on `vocal` or `phrase` events.
- Place clips on the beat numbers in the song document. `drop(i)` and
  `build(i)` come from the timeline's drop detector, which can disagree with
  the document: in Nights it finds an extra drop at 2:54, so `drop(0)` is not
  the 3:56 switch; in We Found Love it finds none.
- Mean power and room-wide flashes are limited automatically on the final
  frames, so write freely; `check` reports when the limiter had to act.

## Review and deliver

```sh
node production.mjs build TIMELINE "$work/show.fx" [--events FILE] > "$work/show.json"
node production.mjs check "$work/show.json"
node production.mjs preview "$work/show.json" > "$work/overview.png"
node production.mjs clip "$work/show.json" FROM_S TO_S 12 8 > "$work/drop.png"
```

`check` bakes the show and reports warnings (dim passages, a low peak, more
than three room-wide flashes a second, frozen passages), `output` (frames
limited for power or flashes) and per-clip peak and mean. Treat warnings and
any limiting as revision targets. In `preview`, time runs left to right and
rows are the fixtures (windows, bars, dining, counter). `clip` draws room-plan
frames, lounge left and kitchen right, bars rising at the bottom left; clip
every drop, build and spatial gesture. Edit the `.fx` and rebuild until the
passages read as intended.

Publish the chosen show, regenerate the manifests and ship:

```sh
node production.mjs publish "$work/show.json" SLUG --concept "One sentence."
python -m scripts.websites.studio   # from the repository root
```

This writes `shows/SLUG.fx` with a `// timeline:` header, the events and
signals it reads (`SLUG.data.json`) and the analysis the regression test
renders (`goldens/SLUG.timeline.json`). Approve its frames with
`UPDATE_GOLDENS=1 node --test check_golden.mjs` and check that only your
show's entry in `goldens/frames.json` changed. Studio plays the show as the
recording's production and the room player uses it for that analysis.
Repeated `check`, `preview` and `clip` runs on one revision reuse a cached
bake.
Report the concept, how the motif develops, what review changed and the
limits: the renderer previews colour and timing, not physical brightness,
and the simulator shows eight couch bars while the room player renders the
wired layout.
