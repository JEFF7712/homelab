# Music-to-light project plan

Create a show that feels written for a particular recording and room. A listener
should recognize the chorus when its visual motif returns, feel the build before
the drop and see the finale develop something introduced earlier.

Reviewed 2026-12-13 for shared strip geometry and the Strips camera.
Update this page when a milestone changes. Record the date, evidence and remaining
limitations. Keep operating procedures in the linked runbooks.

## Where we are

| Status | Capability | Evidence and limits |
| --- | --- | --- |
| Shipped | [Song timelines](../runbooks/song-timeline.md) | GPU analysis provides beats, downbeats, sections, builds, drops, onset strength and four stem loudness curves. |
| Shipped | [Shared Music Mode](../runbooks/shared-music-mode.md) | Home Assistant and LedFx drive real lights. Live audio matching aligns timeline cues. Reactive playback covers missing timelines. |
| Shipped | [Music Studio](https://music-studio.rupan.dev/) | Room simulation and Music Assistant playback. Browsing the library does not generate a score for each track. |
| Shipped in rehearsal | [AI score comparison](../runbooks/shared-music-mode.md#score-rehearsal) | [Try Stateside and Reminder](https://music-studio.rupan.dev/score). Switch between rules, local AI and layered AI at the same playhead. Edit JSON and preview in 3D with four or eight bars. Play either demo with Music Assistant or pair a local file. Both use the browser audio clock. |
| Shipped in rehearsal | [Codex production workflow](../runbooks/shared-music-mode.md#direct-a-show-with-codex) | A repository skill and local tools support inspection, rendering and targeted revision. Reminder has a 26-cue Codex score with an original echo effect. No hosted generation service is connected. |
| In rehearsal | [Blind A/B](../runbooks/shared-music-mode.md#blind-comparison) | One pair per demo. [Generation](../../gitops/websites/music-studio/pairs.mjs) holds the phrase grid and requested seed fixed. Listener preference remains unknown. |
| Shipped locally | [Imported shows](../runbooks/shared-music-mode.md#play-an-imported-show) | The player opens offline director bundles and checks a bound file in the browser. Verified with the Stateside FLAC and a one-byte change. Initial recording selection still requires confirmation by ear. |
| Tested on loopback | [Local dining strip player](../runbooks/shared-music-mode.md#dining-strip-score-player) | Browser audio clock, bounded RGB packets, playback controls and idle checks. The physical strip was off during verification. Optical timing, direction and release still need commissioning. |

The [director](../../gitops/websites/music-studio/director.mjs) condenses a
timeline into musical landmarks for a local model. The
[score renderer](../../gitops/websites/music-studio/score.js) uses the detailed
signals to animate the selected motifs and fixture accents. Preserve this
division so playback never waits for inference. Motifs and room-wide layers
evaluate each pixel's position in metres, and a layer `axis` chooses strip,
across, depth, height, radial or around motion. Origin, width and offset
shape each gesture, and wave and pulse join the effects. The rehearsal page
has a spatial playground for auditioning that vocabulary without a song.
*Arrivals*, the first show composed for it, is the default Stateside version.
Revisit custom shaders when a specific design cannot be expressed.

## Effect language (from 2026-12-14)

The motif-and-layer scores above gave every show the same few gestures:
three colours a song, one constant level a cue, eight layer shapes on fixed
beat cycles and no reaction to individual hits. The replacement gives the
frontier agent a programmable medium instead of a menu. Humans never edit
shows; the syntax serves agents. Earlier scores need not keep working.

- **Language** ([fx-lang.js](../../gitops/websites/music-studio/fx-lang.js)):
  a typed subset of JavaScript — `const`, arrow functions, ternaries,
  `if`/`return`, numbers, three-component vectors and gradients. A show is
  top-level definitions plus `clip(from, to, effect, { on, blend, fade, gain })`
  placed on beat numbers, `sec()`, `start(i)`, `drop(i)` and `END`. Effects
  read the pixel (metres, room-normalised and along-fixture positions), the
  frame (beat, bar and section phase), the clip (time, beats, progress) and the
  song (`env`, `since`, `until`, `count`, `strength`, `label`). `prev(k)`
  reads the room's previous frame `k` pixels along the fixture. `self(k)` inside
  a function reads that call's own previous result (each call site keeps its
  own memory), so `trail`, `smoke` and `fire` feed back only what they drew;
  written directly in a clip it reads the clip's output. Names are checked against
  allow-lists, there are no loops, assignment or globals, and errors give the
  line, column and a suggested fix.
- **Library** ([fx-lib.js](../../gitops/websites/music-studio/fx-lib.js)):
  32 effects written in the same language. An agent reads any definition and
  copies it under a new name to change it. Shows define their own motifs the
  same way and develop them on each return.
- **Baked frames** ([fx-show.js](../../gitops/websites/music-studio/fx-show.js)):
  every frame of the song is rendered once in order at the strips' 40 fps (about
  4 s and 23 MB for a typical four-minute show). Mean power is capped at 0.6 and
  room-wide swings of a tenth of full scale are held to three flashes (six
  swings) a second on the finished frames, so the limits never constrain the
  vocabulary; `motion.mjs` counts flashes the same way. The same frames feed
  the simulator and the room player.
- **Signals.** Today the four 10 Hz stem envelopes, the beat grid, sections and
  drops. The MusicIR event files (`scripts/musicir/events.py`) add 100 Hz
  envelopes (`drums.low`, `vocals.pitch`, …) and events (`kick`, `snare`,
  `hat`, `phrase`, `lyric`, `hit`, …) as optional `timeline.signals` and
  `timeline.events`; they do not change the room player's timeline key.

Remaining steps, in order:

1. **Done:** language, compiler, baking engine, output limits and
   `node --test check_fx.mjs` (run by `tests.test_music_studio`).
2. **Done:** Studio and room player play program scores (`{ title, program }`;
   cue scores still compile as before). The page's CSP forbids `eval`, so the
   browser bakes in `fx-worker.js`, served with its own policy (about 6 s for
   Stateside in Chromium). The room player bakes on a worker thread into a
   shared buffer at many times real time; `/show` answers at once and `/play`
   is refused until frames run three seconds past the playhead, inside Home
   Assistant's three refusals. *Arrivals II* (`stateside.fx`) is Stateside's
   default studio version and the room's show for that analysis.
3. **Done:** 32 library effects, ripples tuned to cross the room. Instead of
   static thumbnails, `production.mjs try` renders any expression over a
   passage as room-plan frames.
4. **Done:** agent tools — `ref`, `lib [words]`, `lib show NAME`, `inspect
   --events`, `try`, `build` (`.fx` and `--events`), `check` (with the
   limiter's report), `preview`, `clip` and `publish`, which writes
   `shows/<slug>.fx` with a `// timeline:` header and, beside it,
   `<slug>.data.json` with only the imported events and signals the program
   reads (signals resampled to 40 fps, keeping each frame's peak).
   `scripts.websites.studio` gzips them into `programs.json.gz` in the
   `studio-programs` ConfigMap, mounted in Studio and the room player, where
   it replaces cue scores for the same recording. The
   [director skill](../../skills/music-studio-director/SKILL.md) is rewritten
   for the language.
5. **First agent show (2026-12-14):** *Flashing Lights*
   (`shows/flashing-lights.fx`), composed with the song document, cover art and
   events file: the hook's sung "flashing lights" fire camera flashes with two
   echoes, snares launch rings up the bars, the strings paint the cover's sky
   by height, and the hook widens on every return. Review caught an inverted
   brightness arc, an invisible sky on the windows and flashes landing between
   fixtures; each was revised from `check` numbers and clips. It bakes in about
   9 s. An event-driven show adds about 30 KB to the 256 KiB programs
   ConfigMap, so roughly eight more fit; serving event files from the
   song-timeline service would lift that limit and give Studio events for
   every analysed song.
6. **Done:** song-timeline serves event files (GET /events, #2855) and the
   Music Assistant studio library attaches matching ones (version 1, same
   duration, allowed names only) to the library timelines Studio loads; a
   song whose events are still queued returns its timeline without them. Save
   show keeps them, and `production.mjs` keeps events already in a timeline
   file. Served files have no `lyric` events, so lyric-driven shows still
   publish theirs; published song data overrides served events of the same
   name, keeping each show's reviewed frames.

Shows directed with the tools (2026-12-14), each reviewed with `check`,
`preview` and `clip` and published with its goldens: *Nights* (the sun going
down: gold window light, blinks on every stop, a visible sunset before the
beat switch, then indigo night and a bass tide), *Redbone* (black light: the
cover's crown of rods as rays fanning from the bars across every wall with
the slap bass, a pitch-following falsetto, a shadow creeping round the room)
and *We Found Love* (newsprint-grey verses with a red heartbeat, builds where
colour seeps back as light climbs the bars, rave drops pumping against the
kick). Lessons fed back: locals may now shadow builtins (`length`, `count`,
`floor` kept colliding); broad voice glows flatten the bars into slabs; the
drop detector's `drop(i)` can miss real drops or count extra ones, so shows use
the document's beat numbers. Five published shows fill about 165 KB of the
256 KiB programs ConfigMap.

Instruments first (2026-12-15): rupan found the first shows repetitive and
loosely tied to the music (Nights' first half, Flashing Lights): slow
atmospheric fields carried the brightness and instruments were small accents.
The skill now builds every show from an instrument rig (kick `punch` on the
floor strips, snare `slap` on the bars, hats on the windows, `bassline` on the
counter moving note by note, `riff`/`melody` for guitar, keys and synth, a
pitch `band` for the voice), lets genre set energy and vocabulary, and keeps
narrative as dim background and a few big moments. Nights and Flashing
Lights were redone this way. The limit is instrument data: four stems lump
guitar, keys, strings and synth into `other`; a 6-stem separation and note
transcription (bass, guitar, piano, other pitch) were requested from the
MusicIR side. `on()` now takes several groups. Rehearsal plays recordings on
the Web Audio clock at the position leaving the speakers (output latency
included) with a frame-rate readout, instead of the media element's coarse
clock. A published show can cover other copies of the same recording
(`publish --also`), which play it on the show's own analysis; Redbone's album
copy uses this. The programs ConfigMap is at about 214 KB of 256 KiB: the next
event-heavy show needs programs split across ConfigMaps.

Engineering round (2026-12-14):

- **Frame regression.** `check_golden.mjs` (run by hand after an engine or
  library change; it takes minutes, so CI does not) renders every published show with an analysis in `goldens/`, Stateside on
  four bars and a sampler of all library effects, and compares a fingerprint
  (mean colour per fixture quarter every 0.37 s, off any beat grid) with
  `goldens/frames.json` within one level. A 2% change to one library default
  fails it. After an intended change, `UPDATE_GOLDENS=1 node --test
  check_golden.mjs` and review the diff.
- **Layout as data.** Fixtures live in
  [installation.js](../../gitops/websites/music-studio/installation.js), eight
  bar slots included; Studio always shows eight. The room player renders the
  bars wired in `room-layout.json` (four today), so assembling all eight is a
  wiring edit there and in `config/wled/controllers.json`. `production.mjs
  inspect` reports the installation to agents.
- **Revisions.** `check`, `preview` and `clip` share a disk cache of bakes keyed
  by the engine sources, program, song data, timeline, bar count and limits,
  so a revision bakes once (a Flashing Lights loop of the three commands went
  from three bakes to one; repeats take about 2 s). A hit returns identical
  frames by construction, which a test checks. Profiling Flashing Lights:
  noise 17%, garbage collection of vector temporaries 13%, per-pixel
  recomputation of values that only vary per frame (camera-flash positions)
  12%. Next, only if bakes still slow revisions: hoist frame-level work out of
  the pixel loop per call site. Clip-level partial re-bakes are deferred: an
  edit propagates through `prev()`, overlapping clips, `self()` memories and
  the stateful limiter, so it needs dependency tracking and checkpoints, and
  must reproduce a full bake exactly.

xLights (reviewed 2026-12-14): keep this engine and do not integrate xLights
now. It is GPL-3.0; upstream documents `xLights --headless`, an
`xlights_core` static library, ISF shaders with audio and timing inputs and an
experimental MCP/HTTP automation API. Borrow concepts, not code: the
pure/stateful effect split, regression renders, coordinate transforms and
noise primitives. FSEQ import/export is the cheap interoperability step and
enables a blind comparison against an xLights-authored show.

The nightly local model only arranges library effects and sets parameters;
frontier agents on the user's subscriptions get the full language. Next
optimisation if bakes grow slow: cache values that vary per frame but not per
pixel at each call site.

Stage pictures (2026-12-22): rupan found the published shows alike and
unimpressive. Measured, one rig ran through most of Flashing Lights with only
its palette changing, and the eight bars often moved as one. Two tool faults
hid it: `check` and `preview` rendered four bars while Studio shows eight, and
images showed raw values without the LEDs' 2.8 gamma, which removes most soft
layers. Both are fixed, and `sim.mjs` renders contact sheets of a show in the
real 3D room. *Flashing Lights* was rewritten from a treatment (one motif, one
picture per section, each developing) and is the reference for the skill. The
other six shows still use the old rig.

The band (2026-12-23): rupan found that rewrite "ambient": it read two sounds
and ran the rest off the beat grid. *Flashing Lights* now gives kick, clap,
bass, strings and voice one large move each. Its parts are cleaned from the
song's 32-beat loop (ten string hits a bar, identical in all nine repeats; six
bass notes with their lengths), and the voice uses amplitude rather than
decibels. `production.mjs react` measures the share of a part's hits the room
answers: for the strings, 0.45 at best in the first show, over 0.9 now.

The loop (2026-12-24): `watch.mjs` draws a whole song, an eighth note a picture,
in about 20 seconds, where the 3D room takes about six seconds a frame, and
adds hit-by-hit sheets, side-by-side auditions of candidate moves and a ranking
of weak passages. A critic agent that sees only blind pictures
(`skills/music-studio-director/critic.md`) scores each round. On *Flashing
Lights* it found what the author had missed: a white clap bleaching every other
colour, five sounds sharing one shape and a last hook weaker than the second.
Four rounds later it preferred the new version on all seven scores against the
round before. These are an agent's opinions of still pictures, not a listener's.

Room, signature, drops (2026-12-25): rupan asked for the colour and level of the
whole room to be composed, for the main synth of *We Found Love* to have an
iconic effect, and for builds that make the drops hit. Measured, that show's
average room colour was red or orange in every section, the bars answered a
third of the riff's hits in the drops, and the builds were twice as bright as
the drops after them. The rework gives the riff one signature throughout and
each section its own room colour; the light after a drop is now 1.4 to 1.6
times the build before it, from about half. `watch.mjs room` and `watch.mjs
drops` report both.

## Milestones and acceptance tests

1. **Next — commission the dining strip.** The [player](../../scripts/music_score/player.mjs)
   maps 119 pixels in ascending order. The controller count and LedFx segment
   were confirmed by read-only checks. [Loopback tests](../../scripts/music_score/check_player.mjs)
   cover both pairs, timing jumps and ownership changes. A local 16-second
   calibration sweep now pairs three tones with known LED positions. A browser
   trial with one injected 240 ms delay skipped that sample and completed all
   three markers. Injecting a 1.15 s delay released output. These tests measure
   software behaviour only. Test the idle handoff
   in person with the strip on. Measure first and last accent offsets, confirm
   left-to-right orientation and test release on pause, stop, override and
   disconnect. Polling cannot guarantee exclusive ownership. Expand beyond
   dining only after checking for overlapping senders and measuring drift.
2. **Listening tests ready — gather preferences.** Compare Codex and local
   Context AI on Reminder. This compares complete production workflows.
   Use the separate Timeline AI versus Context AI trial to isolate the effect
   of the supplied interpretations. Compare both songs without
   inspecting the named versions first. Record choices and reasons separately.
   Repeat across seeds and unfamiliar recordings before deciding whether to
   automate source collection.
3. **In progress — generate from the library.** The offline director can
   save and reopen a show with a recording digest added at binding time.
   [Score rehearsal](../runbooks/shared-music-mode.md#score-rehearsal) searches
   local Music Assistant tracks, requests their analysis, drafts section cues
   and exports a director brief. Speed Dial has a 14-cue Codex production
   keyed to its timeline. The director brief includes ordered 3D paths in metres for both opposing
   pairs. The browser can audition a returned score against
   the selected recording. Agent invocation is still manual.
   Next, carry a content digest from the analyzer
   through the cache and into score generation. Replacing audio at the same path must invalidate
   incompatible timings. Missing research must still produce a playable show.
4. **In progress — revise from previews.** The director can inspect
   rendered pixels over time, draw room plan clips of any passage and
   replace selected cue fields. The review flags dim phrases, more than three
   room-wide flashes a second and frozen phrases, and the local director
   feeds those warnings back before accepting a score. *Arrivals* was revised
   this way: the check found three phrases at the same brightness, so
   Touchdown and Circling were lowered to leave one climax. Next, repeat on
   more tracks and compare revisions with their originals by ear. These
   render heuristics cannot certify flash safety or judge physical brightness.
5. **Built, awaiting commissioning — room shows.** The
   [room-show player](../runbooks/shared-music-mode.md#room-shows) streams an
   authored score to all four shared strips while music_director holds its
   lease from the synced timeline, and hands the strips back to LedFx on
   pause, track change or lost sync. *Arrivals* is registered for the live
   Stateside analysis. Music Room Shows stays off until an in-room order test
   confirms bar order and direction and a filmed drop sets the light advance.
   Next, compare a room show against live LedFx on the same song, then
   register more shows.

## Frontier direction

Keep analysis, rendering and playback local. Use a frontier agent for creative
decisions and retain local generation as a baseline. The first agent is Codex
operating the [production tools](../../gitops/websites/music-studio/production.mjs)
directly through the [skill](../../skills/music-studio-director/SKILL.md).
This path works without a new API consumer or an external audio upload.

The first production, *Afterimage*, uses the same Reminder timeline and
attributed readings as Context AI. The lead gesture on the bars leaves two
trailing images. The bass inherits it as the vocal recedes. Reviewing the
render showed that the first chorus reached the channel ceiling early.
Revising the cue at beat 132 lowered its sampled mean channel value from 84
to 61 on the four-bar layout. The second entrance averages 88 and the last
drop averages 109. These values describe RGB samples, not listener preference.

Next, test more songs and collect blind judgments. For a controlled model
comparison hold the available effects, cue grid, revision budget and input
constant. If unattended generation becomes useful, wrap the same operations
in a provider-independent job interface with explicit cost and privacy limits.
Keep model execution outside the playback path.

## Analyzer decision — all-in-one-infer

Production [pins](../../services/song-timeline/requirements.in) `allin1==1.1.0`.
The [OpenMIRLab inference fork](https://github.com/openmirlab/all-in-one-infer/tree/c83bc00800fe5e6edf568ace427fd35587d7d567)
is a candidate. Its pure PyTorch attention removes the compiled NATTEN dependency.
The eight Harmonix checkpoint hashes match our [weight manifest](../../services/song-timeline/fetch_weights.py).
That makes dependency simplification plausible. Speed, memory and cue parity
on our T600 remain unmeasured.

- Pin the fork in an isolated worker with preloaded weights, network disabled
  and separate output. Include both demos, sparse intros, tempo ambiguities
  and alternate edits. Keep the production cache untouched.
- Compare beat and downbeat counts and offsets, section labels and boundaries,
  corrected tempo, drops and live sync. Retain Demucs byproducts and verify
  all four loudness curves through the existing [analyzer](../../services/song-timeline/analyzer.py).
  Render the same score and review any shifted accents.
- Measure cold and warm time, peak GPU memory, memory growth and failures.
  Compare one process per song with a reusable `AllInOneSession` over at
  least 150 songs. The [current worker](../../services/song-timeline/server.py)
  isolates songs after memory exhaustion around song 130.
- Switch only with compatible timeline output, reviewed differences, stable
  resource use and a demonstrated maintenance or performance gain. Keep the
  old image available for rollback. Session reuse is a separate decision.

## Song representation (MusicIR)

The [first adapter](../../gitops/websites/music-studio/musicir.mjs) validates
track-level readings for [Stateside](../../gitops/websites/music-studio/stateside.ir.json)
and [Reminder](../../gitops/websites/music-studio/reminder.ir.json). These local
documents bind to the director's timeline digest. Analyzer-side audio identity, range
queries and the rest of the proposed representation below remain open.
The director owns palettes,
effects, room geometry and cues. The song document should also make sense to
an editor choosing where to cut video.

| Resolution | What an agent can retrieve |
| --- | --- |
| Track | Edition identity, duration, overview, optional interpretations and evidence |
| Section | Stable IDs within an analysis revision, time ranges, repetition groups and changes |
| Phrase or bar | Build, release and changes in instrumental prominence |
| Event | Timestamped beats, downbeats, onsets and drop candidates |
| Signal | A requested window of dense onset or stem data, with time origin and sample rate |

Use a content digest and analysis version for timing. The existing
[job key](../../services/song-timeline/jobs.py) hashes a library path. Same
path or duration can hide a different edit. Use MusicBrainz recording IDs and
fingerprints as matching aids. A composition-level theme may transfer to a
cover. A listener's response to a remix and its beat grid may not.

Separate measurements, model predictions, reported human views and synthesized
interpretations. Record scope, method or source URL, model/version where
applicable, observation date, uncertainty, review status and reuse permissions
per claim. Attach a section only when supported. Keep dense arrays outside
the overview and test [JAMS](https://jams.readthedocs.io/en/stable/) interchange
for timed annotations before defining a public format.

## Public metadata (2026-12-13)

`python -m scripts.musicir.enrich OUT_DIR` gathers, for the research corpus
in `scripts/musicir/corpus.json`, the facts audio models get wrong:
line-synced lyrics (LRCLIB), credits with instruments, writers and samples
(MusicBrainz by ISRC, Discogs), meaning and per-line annotations (Genius)
and background and composition sections (Wikipedia). Matching
(`scripts/musicir/sources.py`) requires the title, a credited artist and
the duration within 2–3 s, so covers, live versions and other edits are
refused. Responses are cached under OUT_DIR, which stays outside Git
because it holds lyrics. Genius and Discogs tokens live in
`~/.config/musicir/tokens.env` on the agent VM. Last.fm is left out: every
method answers "Pro Required" (error 33) for the existing key, which also
leaves music_director's Last.fm genre fallback without data.

The first run matched all 13 corpus songs in every source except Wikipedia
for KAYTRANADA's 10%. LRCLIB's first hook line in Flashing Lights lands at
22.4 s against the analysed chorus at 21 s. MusicBrainz credits its string
section and Dwele, which Music Flamingo heard as synthesizers and a
female sample.

In the same session an audio lab (`docs/runbooks/inference.md`) ran Music
Flamingo (pre-2601, Q4_0) on homelab-05's T600 with CPU offload: about
6 minutes per whole-song pass and 35 s per 20 s section. Whole-song passes
gave plausible genre, mood and lyrics but invented timestamps. Section
passes described density and texture and found who sings when (Kali
Uchis's verse in Get You) but misnamed instruments and voices and
hallucinated hook lyrics. Use public metadata for facts and analysis for
timing; check any audio-model claim against the credits.

## Song documents (2026-12-13)

`scripts/musicir/extract.py` runs in the parked `media/musicir-lab`
Deployment (song-timeline image, homelab-05's T600): demucs again, then per
beat for the mix and each stem the loudness, onset density, brightness,
noisiness, chroma, MFCC, vocal pitch and stereo width, about 30-80 s a song.
`layers.py` turns them, the timeline and the public metadata into bar.beat
addresses, sections described against the song, repetition groups with what
each return changes and ranked moments; `document.py` renders the overview
(about 3.5k tokens) and drill-down views, and the director skill points to
them.

Reviewing all 13 corpus songs shaped the rules. Harmony alone groups a rap
verse with its hook because one loop runs through the song, so sections group
only within a role (hook, verse, edge) unless they share sung lines, and a
section singing a line the song repeats three times is a hook; 80% shared
lines makes the same part however re-arranged (We Found Love's chorus with
and without drums). Lyric lines count from half a bar before a section,
since verses often start on a pickup. Stem entries need a 10 dB gap between
the on and off levels held for two bars. Events on one beat merge into one
moment, so a section change with the drums and bass entering outranks each
alone. The documents then show the late band entrance in Bad Religion, the
beat switches in Nights and Stargazing, Runaway's drumless coda and the
drops in All Of The Lights. All-In-One's labels stay unreliable (verse
lyrics under "chorus", a beat switch called "intro"); the documents show
both the label and the evidence. The key estimate disagrees with sheet
music for Flashing Lights and is labelled an estimate.

The director chooses which moments to light; nobody labels songs by hand.
A Mark moments panel for listener answer keys was tried on 2026-12-13 and
removed: judging detector candidates one by one felt inconsistent. The
ranked moments are candidates with their evidence, not instructions.
Representations are compared on whole shows instead: blind A/B when
listening anyway, plus automatic proxies that need no labels, such as
whether two directors (Claude Code and Codex) pick the same moments from the
same document, whether shows catch moments several detectors agree on, and
what each layer costs in tokens.

## Event streams and review (2026-12-14)

The song-timeline service now writes event streams beside every timeline
(`docs/runbooks/song-timeline.md`, Event streams): drum hits, onsets, sung
phrases, structure and 100 Hz signals for the effect language, backfilled
across the playlists. `scripts/musicir/events.py` adds only lyric lines and
group-based section strengths; `extract.py` keeps the per-beat features and
records a manifest (audio, timeline and extractor hashes) so changed inputs
re-extract, and the document loader refuses features made against another
beat grid or timeline.

A review of the MusicIR code (relayed from rupan, 2026-12-14) found four
bugs, all fixed: unkeyed caches (the manifest above), section statistics
computed before overlapping boundaries were settled (boundaries now settle
first, and the detected boundary is kept), a final sung phrase dropped at
the end of a song, and separation bleed reading as singing or as a present
stem (phrases and stem labels now also need the stem near the mix and above
an absolute floor). Merged moments are a derived view over atomic events;
the song document names the cover art without telling the director how to
use it (that belongs in the director skill).

Next, from the same review: per-section audio-LM descriptions constrained to
texture, delivery and production (no timestamps), and separate tension
curves (harmonic, rhythmic, spectral, arrangement) instead of one energy
value. Evaluate in three parts: acoustic accuracy, representation quality
(objective questions about songs, including anonymised ones) and creative
usefulness (blind whole-show preference). Agreement between two models is
weak evidence on its own. The drum events are band-split transients; if a
drum-transcription model arrives, name its streams apart from these.

## Grooves, measurement and genre guides (2026-12-15)

Adopted from a comparison with Luma (an AGPL agent lighting app; ideas only,
no code or model weights): shows had flashed on hits that were not there,
because the drum events (now DrumSep, but still leaky) were used raw.
`scripts/musicir/groove.py` learns each part's recurring sixteenth-note
pattern per section and writes `kick_groove`, `snare_groove`, `hat_groove`,
`ride_groove` (fitting hits snapped to the grid) and the breaks:
`kick_missing`, `snare_missing`, `fill` and `drum_break`. They go into the
research events files and the song document's Groove breaks list. rupan
approved serving them: the rules now live in `services/song-timeline/groove.py`
(the research module re-exports them) and every song's served events carry
them, recomputed on read when `GROOVE_VERSION` changes.

`node production.mjs measure SHOW FROM TO [--without CLIP]` reports per
fixture group brightness, lit share, colour families and where the light
travels, and what a layer adds when left out. The director skill now loads
genre guides (`skills/music-studio-director/genres/`) by the song's styles.
Two timing complaints (We Found Love's drop a bar early, STARGAZING red three
seconds before its beat switch) had one root cause: big moments were placed
on detected section starts, which can sit a bar or more before the music
lands, and nothing checked timing against the audio. `scripts/musicir/arrivals.py`
now marks arrivals (the drop detector, drums or bass coming in, a 15 dB
jump in the low end) as `arrival` events and notes section starts near
them in the song document; `check` warns when a brightening or colour
change gives an arrival away or comes late; `preview` draws the stems and
arrivals under the fixtures; and the skill anchors drops, slams, dark beats
and palette changes on arrivals.

Still open from the comparison: motif search with embeddings under a
licence that allows commercial use, chord recognition, and modulation and
filter-sweep analysis.

## Human interpretation experiment

The first briefs summarize named critical readings. They contain no artist
statements or listener survey data. As evidence permits, capture what the
music expresses, what listeners report feeling,
what the lyrics describe, and imagery or cultural associations. Leave gaps
empty. Distinguish artist statements, criticism, individual listeners and the
model's reading. Preserve disagreement and keep personal direction private
and authoritative for that user's show.

For example, a bright groove and a story of loss can coexist. The director
could preserve fast movement while letting the same subdued motif linger
through each chorus, opening up only at the end. The brief records the
tension. The audio supplies every timestamp. This is a design example,
not a claim about either demo.

**First comparison.** Hold the recording, title visibility, timeline, model,
prompt template, effects, layout and brightness limits fixed. Vary only the
brief. Pair seeds where supported and repeat generations. Randomize anonymous
A/B order, switch at the same playhead and include a full-song listen. The
named selector is for debugging. Use Blind A/B for listening. Record ties,
preference, emotional fit, motif development, timing, distracting moments and
generation cost. Verify the underlying beat grid stays identical. Use the
demos to debug the test, then repeat on unfamiliar songs and alternate edits
before claiming an improvement.

**If the briefs help**, compare track tags alone with a sourced brief and
measure the extra benefit of research. Last.fm tags are unavailable (the key
answers "Pro Required"); use MusicBrainz and Deezer genres. Consider Genius annotations and a bounded read-only search for
interviews, reviews and listener accounts when evidence is sparse. Treat
retrieved text as untrusted data. Distinguish artist or album fallback from
track evidence. Cache permitted summaries independently of generated shows,
skip ambiguous matches and support offline use. Evaluate audio-language
descriptions separately so their contribution is measurable.

## When to expand beyond lighting

Prove a second use by answering a question such as “Where does the opening
motif return with stronger drums?” with time ranges and evidence, without
loading the lighting engine. Then consider extracting a package and exposing
read-only overview, range and evidence queries through MCP. Defer a public
catalog, training datasets and hosted APIs until reuse and demand are clear.

Keep contributions opt-in. An export would need an explicit allowlist of
redistributable fields, source review and a correction process. Exclude
unknown rights, raw audio, stems, lyrics, copied reviews, local paths and
personal notes. An open schema can be useful even if every library stays private.
