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
  change it. Library names (`voice`, `fire`, `rise`, `pass`, ...) and built-ins
  are taken at the top level: check `lib` before naming a definition (locals
  and parameters may shadow them).
- `clip(...)` is top-level only; a motif placed many times is one function
  for its look, with one `clip` line per placement.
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

Aim for a show someone would describe to a friend. The first eight shows gave
every instrument a fixture and let it flash there; rupan found them
interchangeable and unimpressive (2026-12-22), the voice drawn as a line on
the bars most of all. `shows/flashing-lights.fx` is the reference for the
method that replaced them. Copy the method, never its pictures.

**A. The room is the band.** rupan's verdict on the first rewrite, which told
the lyrics as pictures over the beat grid (2026-12-23): it must "react to the
music and make it feel like the lights are a part of the music", not "some
ambient narrative". Before any code:

- Pick the four to six sounds a listener would hum or tap. Give each one big
  move with its own place, direction, colour and decay, so hearing it and
  seeing it are one event (kick up from the floor, clap down from the ceiling,
  a riff striking whole bars like keys, the bass owning the room's colour).
- Keep the rules all song. Sections change who plays, in which colours and how
  large, never which move a sound owns. Leave darkness between hits.
- Watch for moves fighting on the same fixture. rupan (2026-12-24) saw the
  voice's waveform and the clap's diagonal clash on the bars. When one part
  clearly leads (a voice, an exposed riff), let the others play elsewhere in
  the room, dim behind it, or fill its pauses and give way when it returns.
  This is a judgement, not a rule: when the song itself is stacking up, stack
  the bars too, as long as each move can still be picked out.
- One motif for the most recognisable sung line, returning with it.
- Design moves for this song's sounds. Do not reuse another show's set.

- Find the sound everybody would hum (the riff, the hook line, one famous
  sample) and give it the best move in the show: one signature that a viewer
  could name, kept from the first bar to the last. It may change size, colour
  and silhouette (small, in a diamond, in a heart, wall high), never its motion.
  Audition at least six. rupan missed exactly this in the first We Found Love
  (2026-12-25), where the riff wore a new effect in every section and the bars
  ignored two thirds of its hits in the drops.

**Plan the room before the bars.** rupan (2026-12-25): the bars have an effect,
but the light also fills the room, and how lit it is and in what colour matters
as much. The ceiling rails and the counter carry it.

- One room colour per section, written in the plan, with a clear change at the
  arrivals. Set the bars against it (a red heart in a blue room). Colours that
  are close together (red, pink, gold) add up to the same warm glow on the
  walls; large areas of yellow turn brown. Add a colour the cover lacks when
  the song needs contrast.
- Plan the light level too: low verses, rising builds, flooded drops.
- `node watch.mjs room SHOW.json --parts riff` lists the room's colour and light
  per clip and whether the bars answer the signature part.

**Drops hit by contrast.** Keep the build at about half the light of the drop
and without white; make it tighter, not only fuller (faster, narrower, then
everything sucked into a point), hold real darkness until the first beat, and
change the room's colour with the hit. Never hit with the whole room white: the
power limit cuts it to a quarter of its light and it looks grey. White bars in a
saturated room are far brighter. `node watch.mjs drops SHOW.json 144,240` gives
the light before and after; `lift` should be at least 1.4.

Get the parts right first; raw detector events are too leaky to play:

- Most songs loop. Find the loop, average events over its repeats and keep the
  steps nearly every repeat has; a median spectrum across repeats removes the
  voice and shows notes and lengths. Give each part its own event stream.
- Envelopes (`env("vocals")`) are in decibels and sit near 0.8 whenever a part
  plays, so lights on them hardly move. Pass amplitudes scaled to the passage
  (Flashing Lights' `voice.punch`), or use `pow(10, 3 * (env("vocals") - 1))`.
- Prove it: `node production.mjs react SHOW FROM TO boom,clap,riff` reports, per
  part, the share of its hits the room `answered` and the group that did. Aim
  for 0.9 on the bars, windows or dining rail; the counter is hardly seen from
  the lounge.

**B. Compose for a room, not a screen.**

- Walls and ceiling lit by the strips are most of what is seen. Whole bars,
  whole fixtures and solid fields read; lines a few pixels wide, sparkles and
  soft beds vanish. Eight bars side by side make a coarse picture: horizons,
  skylines, blocks and columns work.
- Give facing walls different, saturated colours. Many layers screened
  together turn to pastel: at a climax use one bold field, not every layer.
- LEDs emit value^2.8, so 0.5 gives 14% of the light. Compose in linear light
  and encode once per clip:
  `const led = (c) => pow(clamp(c), 1 / 2.8);`, with colours written as
  linear RGB (`[1, 0.13, 0]` orange, `[0.24, 0.01, 1]` violet).
- Do not use `contour` for the voice. Let singing breathe through a whole
  shape (a figure, a colour, the width of a gap), or let the words place
  events on the beat grid.

**C. Look at it in the 3D room** (`sim.mjs`, below) before judging it.

The numbered notes below are further craft.

1. **Know what plays.** For each section, list what plays
   (the document's stem columns and events: kick, snare, hat, bass, vocal,
   other, plus guitar, piano and note events when present) and choose which
   of them move the section's picture. Library gestures to borrow from (do not
   assemble a show out of them):
   - kick: `punch` on the counter and dining strip (the floor)
   - snare or clap: `slap` on the bars
   - hats: `sparkle` on the windows
   - bass: `bassline` along the counter
   - guitar, keys, synth riffs: `riff` (or `melody` with a pitch signal) on
     the window and dining rails, `trail(...)` for tails
   When the arrangement changes (an instrument enters, drops out, switches
   pattern) the picture should answer.
   Events version 2 separate guitar, piano and `remainder` (strings, synths,
   pads) from `other`, and add note starts (`bass_note`, `guitar_note`,
   `piano_note`, `other_note`) and pitch signals (`bass.pitch`,
   `guitar.pitch`, `piano.pitch`, `other.pitch`, `vocals.pitch`; MIDI 24 to 96
   as 0 to 1; the engine holds the last sounded pitch through silences and
   glides between notes, so use the part's loudness or note events for when it sounds). The song document's Instrumentation section says
   who plays what in each section, with rhythms and note ranges. Draw melodic
   parts at their pitch: map the instrument's own range across a fixture,
   `clamp(((env("guitar.pitch") * 72 + 24) - lo) / (hi - lo))`, and light each
   note there (`*_note` strength and `since`), with `trail(..., 0, 0.8)` so the
   riff's shape stays visible. Dense note streams (`other_note`) are accents;
   follow the pitch signal for the line.
   Drums: the detectors behind `kick`, `snare` and `hat` miss hits and invent
   others (a synth stab in the kick, consonants in the snare). Prefer
   `kick_groove`, `snare_groove`, `hat_groove` and `ride_groove`: the hits
   that fit the section's recurring pattern, snapped to the grid. Where the
   groove breaks is often the best moment in a section: `kick_missing` and
   `snare_missing` (an expected hit skipped), `fill` (a snare or tom run) and
   `drum_break` (the drums stop for a beat). The document lists them under
   Groove breaks. Crashes (`crash`) mark accents and section starts.
2. **Genre sets the energy and vocabulary.** Read the styles and BPM, then
   read only the matching guides beside this file (`genres/`), more than one
   when a song mixes them:
   - `genres/party.md`: dance, EDM, house, electropop, club pop, disco
   - `genres/hip-hop.md`: hip hop, trap, rap, drill
   - `genres/rnb-soul.md`: R&B, soul, funk, ballads
   - `genres/psychedelic.md`: psychedelic, dream pop, shoegaze, ambient, or
     a section that sounds like a trip
   Genre decides decay times, speeds, saturation and how much of the room
   moves. Other genres: reason from the closest guide.
3. **The palette comes from the cover.** The document's Cover colours line
   gives the cover's colours (deep, main and bright shades) and how many to
   use, by the same rules as the room's lights: a one-colour cover makes a
   show in that colour's shades (plus white for hits); related colours give
   those; a colourful cover gives each of its colours, one or two per
   section; a cover with little colour gives a nearly monochrome show (whites
   and one accent). Look at the cover image too. Do not add colours the cover
   does not have; a song's own big moment (a beat switch) may change colour.
   Song meaning and the long arc set one or two big moments (a beat switch,
   the last chorus). Keep atmospheric fields dim (a base level of about 0.2
   to 0.35) so they never mask the rig.
4. **Contrast and peaks.** Lighting designers' habits that rupan agreed on
   (2026-12-15):
   - **Big moments land on arrivals, not section starts.** The document's
     Arrivals list (event `arrival`) gives the downbeats where the music
     lands: the drop detector, drums or bass coming in, the low end jumping.
     A detected section often starts a bar or more before it (We Found
     Love's first drop section starts four beats before the bass; STARGAZING's
     beat switch section starts where the voice leaves, three seconds before
     the drums). Put the drop, the slam, the dark beat before it and the
     palette change on the arrival; the bars between the section start and
     the arrival keep the old look and may only build. Both of rupan's timing
     complaints came from anchoring on section starts.
   - Darkness is the strongest tool. Before the biggest moment (a drop, a beat
     switch, the last chorus) cut the room to near black for a beat or a bar
     (`clip(a, b, BLACK, { blend: "replace" })`), then hit.
   - Scale energy across the song. Keep good light in every section, but hold
     verses lower than choruses and the last chorus highest, so big moments
     feel bigger. Sparse sections stay sparse because their instruments are.
   - Two or three colour families per section, and change palette where the
     music lands (the arrival, or the section start when no arrival is near)
     so a new part reads as new. Saturated colour carries the mood; keep
     white for hits and peaks.
   - Builds and drops: `buildup` over the build (every other hit at partial
     level, every hit in the last quarter), a dark beat, then `slam` on the
     drop's first beat settling lower. Strobe speed follows the song: slow in
     builds, fast only at climaxes; not every drop needs a strobe.
   - On the eight bars, timing offsets make a look new cheaply (`cascade`
     fires them one after another); sometimes a plain colour on the bars is
     stronger than a pixel pattern.
   - Layer instruments freely (several gestures at once is fine in this
     room), but vary the looks from section to section.
   - Sweeps through the whole room (`pass` for one band crossing every
     fixture, `wipe`, `burst`, `lighthouse`) are striking; use them sparingly,
     at arrivals, and more in psychedelic songs.
5. **Make each show its own.** The effect space is huge and shows that reuse
   one rig look alike (rupan's verdict on the first eight). Before composing,
   read the published shows' headers (`head -3 shows/*.fx`) and choose a
   different signature: which fixture each instrument lives on, which motion
   language (strobing blocks, flowing lines, rings, sweeps, stillness), which
   textures, and how much of the room is lit at once. Name the signature in
   the concept.

Details that matter:

- Use space. Bars, windows, dining and counter face each other across the
  room; `rx/ry/rz`, `dist(centre(...))` and `u` move light through it.
- Keep the voice a shape, not a wash: a broad, steady glow turns the bars
  into one slab for the whole song. `env(signal, ago)` reads a signal some
  seconds earlier, per pixel, for drawing any line's recent history.
- Gate weak onsets (`strength(...)` already scales them) and prefer events
  over envelopes for anything percussive; envelopes are for swells.
- When the document says the beat tracker doubled a half-time count (eight
  beats a bar), a beat number is an eighth note: "a beat" of darkness is two
  of them, and backbeats sit on beats 3 and 7. Drop and build markers may be
  absent; find the arrivals in the sections and moments instead.
- `*.pitch` signals read 0 (MIDI 24 in the mapping) before a part first
  sounds, and stem bleed can show a part as "sung" or pitched where it is
  absent; trust a part's range only where its loudness says it plays, and
  treat notes near the bottom of the range (around MIDI 24 to 40 for voices)
  as artefacts.
- Place clips on the beat numbers in the song document, big moments on its
  arrivals. `drop(i)` and `build(i)` come from the timeline's drop detector
  alone, which can disagree with the document: in Nights it finds an extra
  drop at 2:54, so `drop(0)` is not the 3:56 switch; in We Found Love it
  finds none. The arrivals combine it with stems entering.
- Mean power and room-wide flashes are limited automatically on the final
  frames, so write freely; `check` reports when the limiter had to act.

## The loop: look at everything, at least four times

You can see the whole show; do not judge it from the code or a few chosen
frames. Run at least four rounds before rupan sees anything, and keep the
better version of each comparison. The first idea for a move is rarely the
best one.

1. **Audition moves.** Before composing, write four to six candidates for each
   sound as functions of no arguments, wrapped in `led(...)`, with different
   shapes (an arch, a slash, a waveform, a key), not one shape in new colours.
   `node watch.mjs variants TIMELINE defs.fx out.png boom 40 52 k1,k2,k3 --events FILE`
   draws each through the same hits. Pick by eye. Moves that share a shape
   (every bar lit at once) read as one move.
2. **Film the song.** `node watch.mjs film SHOW.json DIR --parts boom,clap,bassline,riff --signals voice.punch`
   draws every eighth note in about 20 seconds, eight bars a page, over lanes of
   what plays. Open every page. Look for hits the light ignores, white that
   bleaches colour, moves hidden under others, sections that swap only hue,
   and opposite colours (cyan with amber) mixing to grey.
3. **Slow down.** `node watch.mjs gesture SHOW.json out.png EVENT FROM TO` follows
   hits from 25 ms before to 450 ms after: is the attack sharp, does it travel,
   is it gone before the next?
4. **Rank the weak passages.** `node watch.mjs weak SHOW.json --parts ...` lists eight
   beats at a time, worst first: parts ignored, low contrast, looks repeated.
5. **Ask a critic who does not know your intentions.** Make a packet with
   `film --blind` (lanes named A, B, C) and gesture sheets named by letter, and
   give a fresh agent only those files and [critic.md](critic.md). From the
   second round give it both versions as X and Y, in an order you vary. If it
   cannot tell which move follows which part, neither will a listener. Do this
   only when the person has allowed subagents; otherwise answer the brief
   yourself from the blind pages.
6. **Check the exact room** with `sim.mjs` for the final candidates (`watch.mjs shots`
   suggests a moment per clip). The fast view flattens the room onto one wall
   and is a sketch: trust `sim.mjs` for brightness, and check the Lounge view,
   where a climax can look dark.

Tell rupan what the loop cannot judge: nobody has heard it with the music.

## Review and deliver

```sh
node production.mjs build TIMELINE "$work/show.fx" [--events FILE] > "$work/show.json"
node production.mjs check "$work/show.json"
node production.mjs preview "$work/show.json" > "$work/overview.png"
node production.mjs clip "$work/show.json" FROM_S TO_S 12 8 > "$work/drop.png"
node production.mjs measure "$work/show.json" FROM_S TO_S [--without "Clip name"]
```

Then render the moments that matter in the real 3D room, as rupan sees them:

```sh
ROOM=~/music-studio/room.json PLAYWRIGHT=... CHROME=... \
  node sim.mjs "$work/show.json" "$work/room.jpg" Bars,Lounge 12,22.6,57,168 0 0 4 480
```

It takes about six seconds a frame. Step through one bar hit by hit:
each sound should be recognisable from the frame alone.

`check` bakes the show and reports warnings (dim passages, a low peak, no dark
moment, peaks barely brighter than the rest, too much white, more than three
colour families in a section, more than three room-wide flashes a second, frozen passages, and
timing: a brightening or colour change that gives an arrival away before it
lands, or follows late when the arrival itself passed unmarked), `output` (frames
limited for power or flashes, with `limitedAt` runs of [from, to, kind] in
seconds) and per-clip peak and mean. Treat warnings and
any limiting as revision targets. In `preview`, time runs left to right and
rows are the fixtures (windows, bars, dining, counter); under them, on the
same axis, the room's brightness and the drums, bass, vocals and other
stems' loudness. White ticks mark clip starts, red ticks and the red line
through the music rows mark arrivals: a change in the light should sit on a
red line, where the music rows change too. `clip` draws room-plan
frames, lounge left and kitchen right, bars rising at the bottom left; clip
every drop, build and spatial gesture. `measure` gives numbers for a passage
per fixture group: mean and peak brightness, the lit share, colour families,
and how the light's centre travels (`across` lounge to kitchen and `up`:
speed, and `oneWay` near 1 or -1 when it keeps one direction). The windows,
dining rail and counter each sit at one height, so motion up or down the
room reads clearly only on the bars; judge a vertical gesture with `clip`. With
`--without` it bakes the show without the named clips (every clip with that
name) and reports what they add per group: brightness added and the share of
pixel-frames they visibly change. Use it to check that a drop is brighter
than its build, that a sweep travels, and that every layer earns its place:
a layer that changes almost nothing is hidden under another. Edit the `.fx`
and rebuild until the passages read as intended.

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
