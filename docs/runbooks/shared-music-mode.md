# Shared music mode

See the [music-to-light project plan](../architecture/music-to-light.md) for milestones and experiments.

Music Mode (`input_boolean.shared_music_mode`) lights the shared spaces from
the track playing on the soundbar
(`media_player.homelab_05_speaker`). Once per track it
picks a palette from the album art and a LedFx effect from the song's genre,
tempo and energy.

## Participants

Each area has its own toggle next to Music Mode on the Shared Spaces
dashboard. The toggles keep their last values between sessions.

| Toggle | Lights | While taking part |
| --- | --- | --- |
| `input_boolean.music_mode_led_strip` | Living Room Window Strips | LedFx effect and colours |
| `input_boolean.music_mode_living_room_8_bar_strip` | Living Room 8-Bar Strip | LedFx effect and colours |
| `input_boolean.music_mode_dining_room_strip` | Dining Room Strip | LedFx effect and colours |
| `input_boolean.music_mode_kitchen_counter_strip` | kitchen counter WLED strip | LedFx effect and colours |
| `input_boolean.music_mode_kitchen_ceiling` | kitchen ceiling 1, 2 | one shade |
| `input_boolean.music_mode_dining_table` | dining table 1, 2 | one shade |
| `input_boolean.music_mode_floor_lamp` | floor lamp | one shade |
| `input_boolean.music_mode_tulip_lamp` | tulip lamp | one shade |
| `input_boolean.music_mode_ceiling_strip` | Apollo ceiling strip | one shade |
| `input_boolean.music_mode_good_vibes_sign` | Good Vibes sign (neon pink) | on for blue, purple and pink songs |

The mushroom lamp (on/off only) has no toggle: Music Mode always switches it
off on entry (snapshot `scene.pre_music_mushroom_lamp`) and restores it on
exit. Switching it on by hand during Music Mode sticks.

### Good Vibes sign

The Good Vibes sign is neon pink on a smart plug
(`switch.living_room_good_vibes_sign`), so it takes part by colour, not
shade. While `input_boolean.music_mode_good_vibes_sign` is on and Guest Mode
is off, `script.shared_music_sign` lights it for songs whose strip colour
(`palette.solid_colour`) has an OKLCH hue from 200° to 360°: light blue,
deep blue, violet, purple, magenta and hot pink (`palette.NEON_SIGN_HUES`).
Teals, greens, yellows, oranges, reds and white switch it off.
`sensor.music_director` publishes the choice as `neon_sign`, decided on the
colour actually shown, so steering (sky blue into deep blue on intense
tracks), pins and the manual colour all count. The plug is switched only
when its state has to change.

Music Mode snapshots the sign to `scene.pre_music_good_vibes_sign` when it
starts and restores it when it ends. Turning the toggle off mid-session
restores the snapshot at once. The Lighting Director's sunset and arrival
switch-on can still land during a session; the next song puts the sign
back under Music Mode, and the end of the session restores the earlier
snapshot.

While Music Mode is on, only selected lights are lit. Starting it snapshots
every area to `scene.pre_music_<area>` and the shared WLED strips to
`scene.pre_music_led_strip`, then locks Adaptive Lighting for every area's
lights. Selected areas are painted (`script.shared_music_area` step
`join`). The other areas are switched off (`standby`) with no fade because
the Zigbee bulbs fade to off slowly and unreliably. Each WLED strip also
switches off when its toggle is off. Toggling an area or strip mid-session
updates it immediately and keeps the snapshot. Turning Music Mode off
restores every area and strip
and hands the areas back to Adaptive Lighting (`leave`). Bulbs change once
per track, and on colour or brightness changes, at
`number.music_mode_brightness` (default 70%), scaled by the song section
(see Song sections).

The kitchen controller has a DHCP reservation at `10.0.20.113`
(`wled-kitchen-counter`) and uses the native Home Assistant WLED light
`light.kitchen_counter_led_strip` in the Kitchen area with the
`shared_space` label. Its single segment covers LEDs 0–178. The LedFx WLED
device and virtual both use ID `kitchen-counter-led-strip` and have 179 pixels,
with DDP and one virtual segment `["kitchen-counter-led-strip", 0, 178, false]`.
LedFx stores the device and virtual on its `ledfx-data` volume. WLED has one 179-LED
WS2815 output on GPIO 16 (12 V 6 A supply); its settings are under WLED
controller settings below. Each strip has its own virtual and can leave
Music Mode independently.

The Living Room 8-Bar Strip exposes one WLED light per output.
`light.living_room_8_bar_strip` groups the four outputs for on/off,
brightness and colour controls. The LedFx device and virtual
`living-room-8-bar-strip` send 241 pixels over DDP across all four outputs. Each strip has its own
effect selector and participation toggle. The dining room virtual `dining-room-strip` uses DDP
for 119 pixels. Home Assistant places `light.dining_room_strip` in the Kitchen
area with the dining table lights.

### Ending a session

Music Mode ends on its own after the soundbar has not been `playing` for
15 minutes (trigger `idle`). A template trigger that is already true when
Home Assistant starts does not fire, so after a restart the 15 minutes start
at the next soundbar or Music Mode change.

`script.shared_music_mode_end` turns Music Mode off and waits (up to a
minute) until `automation.lighting_shared_music_mode` has no runs left, so
the restore is finished. Everything that snapshots or switches the shared
lights runs it first: `script.shared_lights_off`, `script.shared_lights_on`
and `shared_spaces_empty_lights_off` (last person leaving, and a restart
with nobody home). Their snapshots therefore hold the lights as they were
before Music Mode, and the restore can never relight an empty house.

`sensor.music_director` changes attributes for many reasons (next song
ready, LedFx status). The automation's top-level condition lets a `palette`
trigger through only when `area_colors`, `brightness_pct` or
`area_brightness_pct` changed, so the rest never queue a run.

## Components

- `home-assistant/custom_components/music_director/`: watches the player,
  gathers metadata, decides the palette and effect, sets each participating strip through its
  `POST /api/virtuals/<id>/effects` endpoint and publishes
  `sensor.music_director`. Configured under `music_director:` in
  `home-assistant/core/configuration.yaml`. Service `music_director.refresh`
  re-decides the current track.
- `home-assistant/automations/shared_music_mode.yaml` and
  `home-assistant/scripts/shared_music_area.yaml`: area join, leave and
  paint from `sensor.music_director` attribute `area_colors`.
- `navidrome-lookup` sidecar (`gitops/media/music.yaml`, source
  `scripts/navidrome_lookup.py`, copied byte for byte to
  `gitops/media/navidrome-lookup/lookup.py` for the ConfigMap generator;
  `tests/test_navidrome_lookup.py` keeps them equal): read-only lookup into the Navidrome
  database at `http://navidrome-lookup.media.svc.cluster.local:4534/lookup`.
  It answers from an in-memory index of the database, read at startup and
  again at most every 30 minutes when the file changed; `/healthz` reports
  the indexed track count. Querying the 770 MB file on NFS per request took
  17-35 s, past the director's 8 s timeout, so until 2026-12-13 no song got
  library genres, BPM or paths. Indexed, a lookup takes 6-25 ms. The index
  of 125,814 tracks holds about 150 MiB; building it peaked at 494 MiB with
  the database's page cache, and a reload briefly holds two indexes, hence
  the 512 MiB limit (128 MiB was OOM-killed on the first build). A change to
  `lookup.py` restarts the sidecar through the pod annotation
  `homelab.rupan.dev/lookup-script`, because the ConfigMap has no name hash.
- MusicBrainz and Deezer: keyless public APIs for genres the library does
  not know (Metadata order).

## Metadata order

1. Spotify track ID from `media_player.spotify_rupan` when its title matches
   the soundbar. The soundbar plays through Spotify Connect into Music
   Assistant and reports no track ID, so this is the only source. The Web
   API quota is shared with Home Assistant's own polling: the director asks
   for at most one refresh per track change, none within 30 s of the last
   (`SPOTIFY_REFRESH_GAP`) and none while the entity is unavailable (Spotify
   rate limiting, `429 QUOTA_EXCEEDED`). `sensor.music_director` reports
   `spotify_status` (`ok`, `other track` or `unavailable`), and the preview
   card warns when Spotify is unavailable, since energy and tempo are then
   estimated from the library.
2. ReccoBeats `audio-features` by Spotify ID: tempo, energy, danceability,
   acousticness and ISRC. No key is needed.
3. Local library by ISRC, else by artist, cleaned title and duration: genres
   and BPM.
4. When no genre is known yet, the credited artist's MusicBrainz genres, most
   voted first: the recording by ISRC, else a search hit scoring at least
   90 for the same title and artist. MusicBrainz has almost no
   recording-level genres. Calls are spaced 1.1 s apart across both zones,
   and artist genres are remembered (up to 4,000 artists).
5. Still none: the Deezer album's genres (`Rap/Hip Hop`, `R&B`) for the
   track by ISRC or search. A sample of 40 playlist songs without library
   genres on 2026-12-13 got genres for 24 from MusicBrainz and 10 more from
   Deezer.

Last.fm was the fallback until 2026-12-13. Its API answered "Pro Required"
(error 33) for every method, so for the whole of the track cache's life no
song took genres from it and 2,449 of 7,113 playlist songs had none.

Cover art comes from Spotify's media player when it reports the same
track (its art changes with the title), else from the speaker's player. When
no art can be downloaded the director retries twice, 2 s apart
(`COVER_ATTEMPTS`), and a track whose cover was missed is retried on replay
rather than cached; the log says `No cover art` or `No usable cover colour`. A
track that fell back to the vibe palette checks its cover again 8 s and
25 s in (`COVER_RECHECK_SECONDS`) and switches to it if the art arrived
late (log: `Late cover colour`).

### Track cache and next-song lookahead

Looked-up info and cover palettes for the last 10,000 tracks are kept in
`.storage/music_director.tracks` (`trackcache.py`), so replays skip every
lookup, also after a restart. The stored cache carries a hash of
`palette.py` and `metadata.py`; a deploy that changes either starts from an
empty cache, so colour changes apply to every song straight away. To clear
it by hand, stop Home Assistant and delete that file.

15 s into each song (`PREPARE_DELAY_SECONDS`) the director reads Spotify's
queue (`GET /v1/me/player/queue`, one call per song, signed in through the
Spotify integration's own config entry) and looks up the next song: info by
its Spotify ID and the cover from Spotify's 300 px art. When it plays, the
director finds it in the cache and only updates LedFx. The queue is ignored
unless it belongs to the playing song, and a skip or shuffle that plays a
different song falls back to the normal lookup. `sensor.music_director`
reports `next_ready` ("Artist - Title"), shown on the preview card; the log
says `Prepared next track`.

`music_director.prepare_playlists` fills the cache from every Spotify
playlist in the Music Assistant library (about 7,400 songs in 2026-11), or
only the playlists named in `playlists`. It reads the playlists through
Music Assistant, whose Spotify sign-in is separate from the Spotify
integration's rate-limited Web API quota, takes art straight from Spotify's
image CDN, and batches ReccoBeats 40 songs a call. Songs already cached are
skipped, so reruns only do new songs. It runs in the background, logs
`Prepared N of M playlist songs` per batch and shows a notification at the
start and end (`notify: false` turns that off). The automation
`music_director_prepare_playlists` runs it quietly at 04:30 each night,
which also refills the cache after a colour change emptied it. A full run
takes roughly 2.5 hours, mostly MusicBrainz genre lookups for songs missing from
the local library. A cover that downloads and decodes but has no usable
colour is stored as checked and not looked up again; only failed downloads
are retried.

### Music Colours panel

The **Music Colours** sidebar panel (`panel.py`, `panel.js`, served by the
integration at `/music_director_static/panel.js`) reviews prepared
playlists. Each run of `prepare_playlists` stores playlist membership in
`.storage/music_director.playlists`. For each song the panel shows the LED
strip gradient, the room light colours, the source (cover, genre and mood,
pinned, or not prepared yet), genres and intensity, with filters and
search. The colour picker pins that colour to the song's album, the same pin
the dashboard's Music Mode Pin sets; **Unpin colour** returns the album to
automatic colours. The effect menu shows the automatic effect as "Auto
(Melt)" and pins another effect to the album; choosing Auto unpins it. The panel uses the websocket commands
`music_director/playlists`, `music_director/playlist` and
`music_director/pin`.

The cover palette merges colour clusters within 20° of hue (so a cover-wide
tint such as Dawn FM's muted blue counts as one colour), then takes the most
vivid well-represented group. Skin tones, browns and olives (`palette.muddy`)
are judged per cluster, never merge with clean colours (so Whole Lotta Red's
dark drips cannot turn its red lettering brown), and count for 0.15 of their
score, so portrait covers do not turn the room amber. Light, soft coral
groups (hue 15-45°, lightness ≥ 0.68, chroma < 0.16; `palette.pastel_pink`)
read as pink on a cover but saturate to red-orange, so they take a hot pink
hue instead (Funk Wav Bounces).

How far the lights spread in hue follows the cover (`extract_palette`,
`shade_hues`). Groups holding at least 10% of the cover's clean colour count:

- One-colour cover (the primary holds 75% or more, or nothing else counts):
  every light takes that hue (channel ORANGE, Dawn FM, Whole Lotta Red).
- Related colours (every other group within 60° of the primary): the lights
  alternate between the cover's own hues.
- Unrelated colours, and the vibe fallback: ±10° around the primary.

Intensity narrows any spread toward the primary, so intense tracks show one
sharp colour on every light and across the strip gradient. Lights sharing a
hue still differ slightly in brightness. When no group scores at least
`MIN_COVER_SCORE`, the palette comes from the song's vibe
(`palette.vibe_palette`): valence picks a point on a deep blue (sad) to
purple to deep red (happy) axis, the genre pulls it 30% toward its own hue,
and energy (or tempo) raises saturation and brightness, after Palmer et
al. (PNAS 2013). For intense tracks the hue is then pulled toward
the nearer of deep red and deep blue (`palette.polarize`, by
`boost(intensity)`), so intense rap is red or blue rather than the magenta
between them.

Each track gets an intensity from 0 (calm) to 1 (intense)
(`rules.intensity`): the family prior (calm 0.15, smooth 0.3, default 0.5,
bass 0.75, rock 0.8, drive 0.85) of the genre, else of the chosen effect
family, blended with ReccoBeats energy, or with tempo when there is no
energy. Mellow rap that plays a smooth effect therefore still rates fairly
intense (Graduation's I Wonder: about 0.6). Intensity sets how vivid the output is
(`palette._led`):

- Intense tracks (rap, house, rock, high energy) are steered toward vivid reds
  and deep blues (`palette.steer`: oranges and yellows into reds, yellow-greens
  into green, sky blues into deep blue) and, at full intensity, the most
  saturated version of the colour the LEDs can show.
- Calm tracks (R&B, soul, acoustic) keep their cover's own hue, so an
  orange cover stays orange, saturated to at least `CALM_MIN_CHROMA` (0.17)
  because softer colours read as white or pastel on bulbs.
- At every intensity, yellows lean at least partly toward orange, blues and
  reds keep a lightness ceiling so they stay deep, and the yellow-green band
  keeps a lightness floor so nothing renders as mustard or olive.

In the vibe fallback the genre pulls the mood-axis hue toward its own colour
by 95% for calm tracks and 30% for intense ones, so calm R&B stays warm
orange (genre hue) and intense rap follows mood between deep blue and red.
`sensor.music_director` attributes `metadata_sources`, `palette_source`
(`cover`, `vibe`, `default`, `override` or `manual`), `auto_palette_source`
and `intensity` show what each decision used; `palette_spread`
(`palette.spread_label`) says how the lights spread. While Music Mode is on,
the dashboard's preview card under the toggle shows the strip gradient, each
area's colour, where the colour came from, its spread and the intensity.

## Song sections

While Music Mode is on, the director follows LedFx's live loudness (the
`graph_update` melbank feed on LedFx's websocket, about 60 per second) and
turns sustained changes into sections (`sections.py`): a 6 s average is
compared with the song's 40 s baseline; 1.3× or more is `loud`, 0.65× or
less is `quiet`, with hysteresis, a 20 s warm-up per track and at least 16 s
per section, so beats, fills and gaps between phrases do not flip it.

| Section | Strip brightness (× Music Mode Brightness) | Bulb brightness (×) | Colour intensity | Effect drive |
| --- | --- | --- | --- | --- |
| quiet | 0.8 | 0.8 | −0.1 | −0.15 |
| normal | 0.9 | 1.0 | ±0 | ±0 |
| loud | 1.0 | 1.15 (max 100%) | +0.15 | +0.25 |

Bulbs follow sections too. `sensor.music_director` publishes
`area_brightness_pct` (`sections.bulb_brightness_pct`), which bulbs take when
they join or are relit. On a section change the automation runs
`script.shared_music_area` step `section` with `from_pct` = the old
`area_brightness_pct`. Every lit bulb is recoloured over 2 s; those still
within 3/255 of the old level (or reporting none) move to the new level, and
a level set by hand holds. One switched off stays off. A new track returns to
normal the same way. Until 2026-11-20 every lit bulb was multiplied by the
new / old ratio instead. A bulb set near full brightness was cut off at 255 in
loud parts and came back lower (250 settled at 222), so hand-set levels now
sit out sections.

The section intensity nudge applies only to the published palette. The
decision keeps the un-nudged cover or vibe palette, so recomposing (a section
change, a brightness or colour change) never stacks the nudge. Before
2026-11-20 it did, and long songs drifted to fully vivid or fully muted
colours. The section and drop trackers restart as soon as a new title shows,
so the previous song's audio cannot set the section while the new one is
looked up.

### Drop flash

`sections.DropDetector` watches the audio feed for a one-second average
rising to at least 1.4× the last few seconds and 1.2× the song baseline for
0.6 s. A 20 s warm-up, 12 s guard after near-silence and 45 s cooldown limit
flashes to sustained jumps. LedFx blends one accent over the running pixels
through `POST /api/virtuals_tools/<id>` with `tool: oneshot`. The window
accent fades quickly and the counter fades more gently. The effect keeps
rendering throughout and the participating strips resume their original
appearance as the accent fades. This avoids a LedFx crossfade for each
color update, which previously obscured the flash.

**Flash on drops** persists across restarts. **Test drop flash** plays the
same accent on the participating strips while Music Mode and the flash
switch are on. `sensor.music_director` exposes `drop_flash_count` for
automatically detected flashes that LedFx accepted since HA started.

Effect drive shifts the 0–1 tempo and energy levels behind the effect's
speed and reactivity (`rules.dynamics`), so choruses and drops move faster
and react harder, and breakdowns calm down. A song with no known tempo or
energy starts from the middle when the section is not normal.

The director tracks LedFx state separately for each virtual. An effect
switch uses `POST …/effects`, while updates to a running effect send only the
changed keys through `PUT …/effects`. LedFx may crossfade color updates.
An unchanged output receives no request when the other selector changes.
The director resends effects after a reconnect and skips decisions
superseded by a newer track.

Bulbs change at most once per section. Pins and the manual colour are not
changed. `sensor.music_director` reports `section`; the preview card shows
loud and quiet parts. Settings were tuned on live recordings on 2026-11-14:
hip-hop with gaps between phrases flipped every few seconds at shorter
averages.

### Choreography from song timelines

Library songs with a timeline from the song-timeline service
(`music_director.timeline_url`, `docs/runbooks/song-timeline.md`) follow the
song's structure instead of the reactive trackers above (`choreo.py`):

| Timeline | Lights |
| --- | --- |
| chorus, inst, solo | loud |
| verse | normal |
| intro, bridge, outro | quiet |
| break | near dark (`blackout`: strips 8%, bulbs 10%) |
| the section after a break | its own section, hit on its downbeat with the strip flash |
| a drop's build-up bar (strength ≥ 0.3) | quiet; in neon songs the Good Vibes sign goes dark |
| the drop (strength ≥ 0.2) | loud, the strip flash, the sign back on |

Drops the service marks below strength 0.2 (a jump in drums and bass under
about 2.2×) get no cue: in calm songs they are a fuller bar, not a drop.

Timelines from schema 2 (`docs/runbooks/song-timeline.md`) add, from the
demucs stems and labels (`choreo.py`, including `section_variant`):

- **Section colours.** A chorus takes the cover's second colour (or the
  primary +40°), a bridge a contrasting hue (+150°), an outro leans halfway
  to warm orange; verses and the rest keep the song's colour. Pins, album
  colours and the manual colour hold. `sensor.music_director` reports
  `section_label`.
- **Bulbs follow the vocals.** The vocal stem's 2 s average against its own
  90th percentile switches singing on (≥ 0.35) and off (< 0.2), held at
  least 8 s; without singing the bulbs sit at 0.8× their section level.
  Instrumental songs (vocals never above 20 of 255) get no vocal cues.
  `vocals` on the sensor is true, false or null (unknown).
- **Strips swell with their stems.** Each strip profile's `stems`
  (`configuration.yaml`: windows `[vocals, other]`, counter `[drums,
  bass]`) sets its LedFx brightness between 0.55× and 1× of the section
  level, each stem against its own range in the song, at most every 0.5 s
  and only on a change of 0.04 or more. These are brightness-only PUTs sent
  straight to LedFx; the sensor does not change.
- **Song changes blend.** 8 s before a song ends, when the next song's
  cover colours are cached (the next-song lookahead), the lights take them
  on, so the change of title does not jump.

Section starts within 0.25 s of a downbeat move onto it, so bulbs change on
the first beat of a bar. The lookup returns each song's library `path`
(`scripts/navidrome_lookup.py`), the director asks the service for its
timeline when the song becomes audible (a 202 means it was queued first in
line; it asks again every 30 s), and the next-song lookahead asks for the
next one. The nightly `prepare_playlists` posts every prepared library song
to the service's batch queue.

Sync (`sync.py`): the director keeps the last 16 s of LedFx's melbank level,
turns it into onsets (the rise in log level, 50 frames a second) and slides
that window along the timeline's onset envelope. The best normalised
correlation, at least 0.35 and clearly ahead of any other match more than
0.5 s away, places the song; it searches ±8 s around "seconds since the song
became audible" first, then the whole song (a resumed or skipped-into
song). It needs 10 s of the song, tries again every 5 s until it matches,
then re-checks every 30 s; three failed re-checks in a row (a pause, a seek)
hand back to the reactive trackers until it matches again.

`sensor.music_director` reports `timeline` (`off`, `none`, `analysing`,
`syncing`, `synced`, `not in library`, `unavailable`) and `sync_confidence`;
the preview card shows it as Choreography. Adding `path` to `metadata.py`
cleared the track cache once (its version covers that file); the 04:30
playlist run refills it with paths.

## Effects

In **Auto**, the windows use Blade Power+ with the beat band, a dim shared
palette accent between hits, and opposite directions on the window
segments. The counter runs LedFx's audio-reactive Power effect (the palette
pulsing with the bass, with sparks on the beat; its bass decay follows the
song's energy) at 55% of the window brightness setting; until 2026-12-06 it
ran a slow Gradient, still available from its effect menu. Both use the same
track palette. Choose **Track Auto** on either strip to use the
genre-based effects below.

| Family | Chosen when | LedFx effects |
| --- | --- | --- |
| calm | ambient, classical, acoustic, folk, soundtrack; energy < 0.35 | melt, lava_lamp |
| smooth | R&B, soul, funk, jazz, reggae; hip-hop with energy < 0.5 | melt |
| bass | hip-hop, rap, trap, drill, reggaeton | power, energy |
| drive | electronic, house, dance; energetic danceable 110-140 BPM | scroll, bands, strobe |
| rock | rock, metal, punk | wavelength, bands |
| default | nothing known | energy |

Within a family the effect is a stable hash of the track, and consecutive
tracks avoid repeating the same effect. A manual change made in LedFx itself
holds until the next track.

Besides colours, the director sets tempo and energy dynamics inside each
LedFx schema range (`rules.dynamics`): speed scales from 70 BPM (slowest) to
160 BPM (fastest) for `melt`, `lava_lamp` and `scroll`; energy raises
`reactivity` (melt, lava_lamp), `sensitivity` (energy), `bass_decay_rate`
(power) and shortens `decay` (scroll). Unknown tempo or energy keeps the
LedFx default. After the first decision is out it sets the strip
virtual's `transition_time` (crossfade between effects) to
`music_director.transition_time` (1.5 s), so a slow LedFx never holds back
the first colours.

The player's title changes when Spotify starts decoding the next song, but the
soundbar plays it later (the Spotify Connect pipeline's buffering, see
`docs/runbooks/spotify-connect.md`). `music_director.audio_delay` (seconds,
default 0) holds a new song's colours, effect and loudness baseline for that
long after the title change, so the lights change with the music. A newer
track or Music Mode turning off cancels the hold. Re-measure and retune it
whenever the audio path changes.

## Manual colour and per-song overrides

`light.music_mode_colour` ("Colour" on the dashboard) is a virtual light
created by the integration (`light.py`); it drives no bulb. Off means Auto
(cover and vibe colours). Turning it on, or picking a colour on its hue
slider or colour wheel, applies that colour at once to the strip and every
taking-part area and holds it across tracks until it is switched off (the
"Auto colour" card does that). Chosen colours keep their hue
(`palette.chosen_palette`) and are never steered or narrowed by intensity.
The light restores its colour and on/off state after a restart.

`number.music_mode_brightness` ("Brightness", 10-100%, default 70%;
`number.py`) sets the brightness of the painted areas (`brightness_pct` on
`sensor.music_director`) and of the strip effect (LedFx `brightness`), in
Auto and manual colour alike. The colour light's brightness slider is the
same value. Areas take it when they join or are switched on, and moving it
relights every taking-part area (`relight`). New tracks and colour changes
only recolour lights that are on (`paint`), so a bulb's own brightness slider
holds across tracks and a bulb switched off by hand stays off until Music
Mode next starts.

The strips always show the palette as a gradient. **LedFx Manual**
(`switch.music_mode_ledfx_manual`, `switch.py`) hands LedFx to you: while it
is on, the director sends no effects, colour updates, drop flashes or
clears, so whatever you set in the LedFx UI stays. Bulbs keep following the
music, and turning Music Mode off leaves the LedFx effect running. Turning
the switch off resends the current track's look to every participating
strip as a full effect, not a diff. It holds across restarts, and
`sensor.music_director` reports it as `ledfx_manual`. Whites and pastels
look poor on the strip, so every strip colour (`palette._strip`) keeps at
least `STRIP_MIN_CHROMA` saturation and mid lightness (0.58-0.68), and the
gradient stays within `STRIP_HUE_SPREAD` (8°) of the primary: a slight shift,
not the bulbs' spread. The primary is steered once and the stops keep their
offsets, so a steering boundary cannot split the gradient.

Bulbs take a colour's hue and saturation and set brightness separately, so
a mid-lightness RGB colour shows paler on a bulb than on screen. Every light
and strip colour therefore goes out at full value with at least
`LED_MIN_SATURATION` (82%) saturation, rising to 100% for fully intense
tracks (`palette.led_native`); `area_colors` and the preview card show
exactly what is sent. Colours picked on the Colour or Pin wheels, and
`#RRGGBB` overrides, are sent exactly as picked.

WLED scales LedFx's DDP stream by its own brightness. Music Mode switches
each participating strip on at full WLED brightness, so
`number.music_mode_brightness` sets the output level. The snapshot restores
each strip's original brightness when Music Mode ends.

### WLED controller settings

Both Gledopto controllers run official WLED firmware and take their settings
from `config/wled/controllers.json`: a shared baseline plus per-controller
name, hostname, LED output, power limit and boot preset.
`python -m scripts.wled check` compares every controller with it (through the
Home Assistant pod, since the agent VM has no route to the IoT VLAN), `apply
<name> --reboot` fixes drift and `flash <name>` installs the pinned firmware.
CI's weekly schedule runs the same check (`wled-drift-weekly`, read-only) and
posts drift or an unreachable controller to ntfy.
Follow the [WLED controller skill](../../.agents/skills/wled-controller/SKILL.md)
to add or replace a controller.

#### Preset library

`library` in `config/wled/controllers.json` gives every controller the same
named looks under the same IDs (10-24): the time-of-day looks Evening
(10), Golden Hour (23) and Wind Down (24), Sunrise, Bedtime, Night Light,
Relax, Bright, Movie, Party, Pink, and the matrix themes Vinyl, Clock,
Fireworks and Arcade. Evening replaced Sunset on 2026-12-22: WLED's Sunset
palette runs into magenta, purple and blue, which turned the rooms purple
all evening. Each is written once and applied to every
segment the controller lists in `segments` (the living room strip has two);
`apply` saves missing or changed ones and the weekly check reports drift.
Home Assistant picks them by name through each strip's preset select
(`select.living_room_led_strip_preset`, `select.kitchen_counter_led_strip_preset`,
`select.bedroom_led_strip_preset`, renamed live from the integration's
names on 2026-11-30). `tests/test_wled.py` checks that every preset name used
in scenes, scripts and automations exists in the library. Design a new look
in the WLED dashboard, copy its effect, palette, speed, intensity and colour
into the library, and `apply`.

Users of the library:

- Scenes: the bedroom scenes (Bright, Movie, Night Light, Party, Pink,
  Relax) and the living room Movie scene set their strip's preset; the shared
  Party script sets Party on all shared strips.
- `script.evening_strips`, run by the lighting director, unless that
  room's Music Mode is on: 45 minutes before sunset, with someone home, it
  lights the strips with Golden Hour (slow amber Noise Pal on Orangery); the
  evening switch-on (sunset, or arriving after dark) gives each strip it lit
  Evening (solid bright warm white), or Wind Down after 22:30; at 22:30
  strips still on Golden Hour or Evening move to Wind Down (a soft amber
  Candle Multi flicker, matching the bulbs' sleep mode). Golden Hour and
  Wind Down skip strips showing a look picked by hand or by a scene.
- The bedroom wake-up fade starts the Sunrise preset (WLED's Sunrise effect,
  speed 20 = 20 minutes) instead of ramping the strip like a lamp.
- `script.bedroom_bedtime_nudge`: the phone bedtime reminder breathes the
  strip amber (Bedtime) for five minutes, then puts back what it showed, only
  while the strip is on and Bedroom Music Mode is off.
- `bedroom_strip_matrix_theme`: with `input_boolean.bedroom_strip_follows_matrix`
  on, the bedroom strip follows `sensor.bedroom_matrix_active_mode` (published
  by the matrix, see `services/led-matrix/DEPLOYMENT.md`): Spotify gives Vinyl,
  Clock & Weather gives Clock, Fireworks gives Fireworks, and Arcade or AI
  Arcade give Arcade. It replaces only a time-of-day look or another theme, so a look
  picked by hand or by a scene stays.

The bedroom strip left Adaptive Lighting on 2026-11-30: its interval
adaptation recoloured and dimmed whatever preset ran. The lamps stay in it.

Settings that matter for Music Mode and why:

- Colour gamma 2.8 (`light.gc.col`) with realtime gamma on (`if.live.no-gc:
  false`). Without both, the weaker channels of LedFx's colours show far too
  bright and the strip drifts toward white.
- UDP sync receive off, so other WLED devices cannot change a strip.
- Stays off at power-on (`def.on: false`); Home Assistant turns it on.
- OTA lock on with a passcode, Arduino OTA off, uploads only from the same
  subnet, Wi-Fi settings locked with it (the page answers 401), and a
  fallback AP (`WLED-AP`) password. Both passwords are in
  `gitops/secrets/<secret>.sops.yaml` (Secret `home-assistant/<secret>`, keys
  `ota-passcode`, `ap-password`); `check` compares their lengths.
- DNS `10.0.20.1` (OPNsense), NTP on (US Central), Wi-Fi sleep off, 42 fps.

Living Room Window Strips (`10.0.20.181`, `wled-living-room`, Secret `wled-living-room`):

- One output: 103 WS2812B LEDs on GPIO 16. A phantom second output (30 LEDs
  on GPIO 2, nothing attached) took 902 mA of the limit until it was removed
  on 2026-11-14.
- Power limiter 4000 mA (55 mA per LED) with a 5 V 5 A supply fed from one
  end: keep it there; above ~4.5 A the first connector and strip copper
  carry too much without power injection.
- Boot preset 1 "Default 51-52" restores the two WLED segments matching the
  strip's sections, 0-51 and 51-103, saved with segment bounds and without
  brightness or power, so it does not turn the strip on. WLED forgets
  segments on reboot without it. The preset is in the config file too, so
  `apply` recreates it after a factory reset. LedFx's stream ignores WLED segments. HA's
  WLED integration makes one light per segment, so
  `light.living_room_led_strip` is a light group of
  `light.living_room_wled_gledopto_segment_0` and `_segment_1`
  (`home-assistant/core/configuration.yaml`); controlling one segment alone
  leaves the other half running its effect.
- LedFx device `living-room-led-strip` has 103 pixels; its virtual uses two
  segments, 0-50 and 51-102, in `copy` mode as a 52-pixel virtual.
  Segment 0 is reversed so that both strips start from the inner window
  edges with the existing wiring. Updating the device name or pixel count can reset
  the virtual to one segment. Restore the pair with
  `POST /api/virtuals/living-room-led-strip`
  `{"segments": [["living-room-led-strip", 0, 50, true],
  ["living-room-led-strip", 51, 102, false]]}`.

Living Room 8-Bar Strip (`10.0.20.138`, `wled-living-room-8-bar`, Secret
`wled-living-room-8-bar`) uses a 12 V, 8 A supply and 241 WS2815 LEDs.
The first three outputs drive 60 LEDs each on GPIOs 16, 2 and 17. Output 4
drives 61 LEDs on GPIO 18. The global limiter stays at 6000 mA. Boot preset 1
restores one segment per output, and the shared presets apply to all four.

Dining Room Strip (`10.0.20.102`, `wled-dining-room`, Secret
`wled-dining-room`) drives 119 WS2815 LEDs on GPIO 16 with a 12 V, 4 A
supply and a 3200 mA limit. Its single segment spans pixels 0–118.

Kitchen counter (`10.0.20.113`, `wled-kitchen-counter`, Secret
`wled-kitchen-counter`): one output of 179 WS2815 LEDs (12 mA per LED) on
GPIO 16 with a 12 V 6 A supply. The strip draws at most about 2.2 A, so the
5000 mA global limit only guards against a wrong LED count or type. The
per-output limit is set to 0 mA because WLED uses the global limit for this
controller. It shipped with Gledopto's 0.15.4 build and moved to official
16.0.1 on 2026-11-29.

Rupan's bedroom (`10.0.20.114`, `wled-rupan-bedroom`, Secret
`wled-rupan-bedroom`): one output of 91 WS2812B LEDs (5 V, 55 mA per LED) on
GPIO 16, set up like the living room strip with a 4000 mA limit. It came with
official 16.0.1 and replaced the bedroom's Roku light strip on 2026-11-30. It
is a bedroom light, not a shared-spaces one: keep it out of the shared Music
Mode and the homelab-05 LedFx instance. Bedroom Music Mode drives it (see
Bedroom).

### Album pins

`light.music_mode_pin` ("Pin colour to this album", `light.py`) pins a colour
to the playing album. On means the album is pinned: every time it plays it
shows that colour exactly. Switching it on pins the colour showing now (the
held manual colour if any, which then goes back to Auto); its colour wheel
edits the pin; switching it off removes the pin, so the album goes back to
automatic colours. It is unavailable while nothing plays. Pins match the
first credited artist and the album by prefix, so features and deluxe
editions follow; a track without an album is pinned by title.

Pins live in Home Assistant storage (`.storage/music_director.pins`,
`pins.py`), so they survive restarts and change without a deploy.
`sensor.music_director` reports `album`, `pinned_colour` and
`palette_source: override` for pinned tracks. The held manual colour still
beats a pin.

`select.music_mode_effect_pin` ("Pin effect to this album", `select.py`)
pins an effect the same way: choose an effect to pin it to the playing
album, or Auto to unpin it. A pin holds a colour, an effect or both, and
each is set and cleared on its own (unpinning the colour keeps a pinned
effect). A pinned effect replaces the automatic choice and a configured
override's effect. An explicit effect on either strip's dropdown takes precedence for that strip.
`sensor.music_director` reports `pinned_effect`, and `effect_mode` is
`pinned`, `manual` or `auto`.

`music_director.overrides` in `home-assistant/core/configuration.yaml` seeds
pins and sets effects. Each colour entry becomes a pin once (keys recorded
in the store), so removing it from the dashboard sticks; edit or remove
seeded colours from the dashboard, not the YAML. Each entry needs at least
one of `artist`, `album` or `title` (artist and album match by prefix,
title exactly, case and punctuation ignored) and at least one of `color` (a
`NAMED_HUES` name, or a quoted `"#RRGGBB"` colour that every light shows
exactly) or `effect` (an effect from the table above). The first matching
entry wins; the dropdowns still take precedence. Example:

```yaml
  overrides:
    - artist: The Weeknd
      album: Dawn FM
      color: deep blue
```

## Manual effect override

**Windows Effect**, **8-Bar Effect**, **Dining Effect** and **Counter Effect** apply independently and
hold across tracks. **Auto** uses the strip's default, and **Track Auto**
picks by genre. An album pin applies in either automatic mode. The dashboard
shows the actual effect for each strip from `sensor.music_director`'s
`strip_effects` attribute.

## Device offline alert

`music_mode_device_alert` notifies `notify.rupan_phone` while Music Mode is
on when LedFx stops answering (`sensor.music_director` `ledfx_status` is
`unreachable` or `error` for a minute; set by the effect API calls and the
audio feed), or a participating light or WLED strip is unavailable for a
minute. It checks again a minute
after Music Mode starts, so devices already offline are reported. Lights of
areas not taking part are ignored. A test keeps its light list in step with
`scripts/shared_music_area.yaml`.

## Bedroom

Bedroom Music Mode (`input_boolean.bedroom_music_mode`) works the same way
for Rupan's bedroom, as the integration's `bedroom` zone (`zones.bedroom`
under `music_director:` in `configuration.yaml`). Each zone has its own
`Director`: player, Music Mode toggle, LedFx instance, strips, areas and
controls. The zones share the Spotify account, the library and genre
lookups, the configured overrides, the track cache, the playlists and the
album pins, so a pin set in either room shows in both.

| | Shared spaces | Bedroom |
| --- | --- | --- |
| Player | `media_player.homelab_05_speaker` | `media_player.bedroom_speaker` (Bluetooth, via nas-01) |
| LedFx | homelab-05 `10.0.30.15` | nas-01 `10.0.30.20` |
| Sensor | `sensor.music_director` | `sensor.music_director_bedroom` |
| Strips | living room, kitchen counter | `bedroom-led-strip` (`light.bedroom_led_strip`), `bedroom-matrix-2d` (the LED matrix) |
| Areas | five, `script.shared_music_area` | `desk_lamp`, `floor_lamp` (Roku), `script.bedroom_music_area` |
| Controls | `light.music_mode_colour`, ... | `light.bedroom_music_mode_colour`, `_pin`, `number.bedroom_music_mode_brightness`, `select.bedroom_music_mode_effect_pin`, `switch.bedroom_music_mode_drop_flash`, `_ledfx_manual`, `input_select.bedroom_music_mode_effect`, `input_select.bedroom_music_mode_matrix_effect` |
| Toggles | `input_boolean.music_mode_<area>` | `input_boolean.bedroom_music_mode_led_strip`, `_matrix`, `_desk_lamp`, `_floor_lamp` |

The NAS skips automatic Bose reconnection after link loss or an audio service
restart to avoid repeated connection tones during overnight maintenance.
Use **Connect Bedroom Speaker** in Home Assistant after a dropout. Morning
music requests a connection automatically. Check `bluetoothctl info E4:58:BC:10:CA:C9`
on nas-01 before testing a connection, which can sound a tone.

Differences from the shared spaces:

- The Adaptive Lighting switch `all_dimmable_lights` also covers shared
  lights, so the bedroom never switches it off. Its lamps and the strip are
  marked manually controlled instead, and a lamp switched back on
  mid-session is marked again before it is painted. The strip is not in
  Adaptive Lighting: it runs WLED presets (see Preset library).
- The LED matrix is a second output of the zone (LedFx virtual
  `bedroom-matrix-2d`, profile `matrix: true`). It takes the track's
  colours, brightness, sections and drop flashes like the strip, but plays
  LedFx 2D effects: Auto plays the 2D counterpart of the strip's effect
  (`MATRIX_COUNTERPARTS` in `rules.py`, e.g. power → `equalizer2d`, melt →
  `soap2d`), and `input_select.bedroom_music_mode_matrix_effect` picks one
  by hand; its last option, Spotify Vinyl, pauses LedFx on the matrix
  (`rules.MATRIX_VINYL`). The display follows
  `binary_sensor.bedroom_matrix_music_mode` (Music Mode on, matrix toggle
  on, effect not Spotify Vinyl; the matrix service's `MUSIC_MODE_ENTITY`),
  so with Spotify Vinyl its Auto shows the vinyl. The laptop streamer
  (`services/led-matrix/laptop_streamer.py`, run on the laptop) holds the
  matrix in Laptop mode only while that sensor is on and the display is
  powered, and hands it back to Auto otherwise. While it holds the matrix it
  shows the DDP frames it receives on UDP 4048, falling back to its own
  visualizer: the laptop's LedFx renders `matrix_looks` (the matrix's
  `{virtual: {type, config}}` on `sensor.music_director_bedroom`, apart
  from `strip_looks`) to a 64x64 virtual sending DDP to 127.0.0.1:4048, so
  the matrix keeps the chosen effect and colours with the laptop's audio.
  `input_boolean.bedroom_music_mode_matrix` switches it in or out,
  powering the display with it. Two modes, by the followed player: with
  the speaker, nas-01's LedFx drives the strip and the matrix; with the
  laptop (`external_ledfx`), nas-01 lets go of both and the laptop's LedFx
  drives them, the strip from `strip_looks` and the matrix from
  `matrix_looks` (below). The old fixed LedFx scene `bedroom-music-mode` is
  no longer activated.
- `script.bedroom_music_mode_end` runs first in Bedroom Lights Off and Lights
  On, like `shared_music_mode_end`.
- `bedroom_music_mode_device_alert` covers the bedroom LedFx, the strip and
  taking-part lamps.
- `audio_delay` is 1.0 s like the soundbar's, not yet measured for the
  Bluetooth speaker. If colour changes land early or late, measure it with
  the pause test and set `zones.bedroom.audio_delay`.
- The sidebar panel, `music_director.prepare_playlists` and the configured
  overrides serve both zones; `music_director.refresh` re-decides every
  zone, and `music_director.preview_drop` takes `zone: bedroom`.

The bedroom LedFx device and virtual `bedroom-led-strip` live on nas-01's
instance (`/var/lib/ledfx-bedroom/config`); see
[Roku bridge architecture](roku-bridge-architecture.md) for that instance.

### Music from the laptop

Bedroom Music Mode also follows Rupan's laptop, whatever it plays on (its
speakers, headphones or the Bose over its own Bluetooth). Two paths carry it:

- **The song.** The laptop pushes its Spotify player (title, artist, album,
  cover, length) to the LED matrix, which publishes it to Home Assistant as
  `sensor.laptop_playback` (`services/led-matrix/DEPLOYMENT.md`). The bedroom
  zone lists it under `other_players` with no audio delay: the zone follows
  the first playing player in order, the speaker first, so the speaker wins
  when both play. Music Mode's 15-minute idle end waits for both.
- **The lights.** The laptop's own LedFx, which hears the laptop's audio
  directly, drives the bedroom strip while the laptop plays. The laptop
  entry has `external_ledfx: true`: while it is the followed player the
  Director deletes its effect on nas-01's LedFx (so the two never stream to
  the strip together) and publishes on
  `sensor.music_director_bedroom`: `player` (the followed entity),
  `external_ledfx`, `strip_looks` (`{virtual: {type, config}}` for each
  taking-part strip, ready to `POST /api/virtuals/<id>/effects`),
  `matrix_looks` (the same for the matrix) and `flash` (`{seq, tools}`:
  each drop flash or test flash raises `seq`, and `tools` holds a LedFx
  oneshot payload per output, ready to `POST /api/virtuals_tools/<id>`).
  Live-audio drops come from nas-01's LedFx, which cannot hear the laptop,
  so in laptop mode only song-timeline drop cues and the test button flash.
  A service on the laptop applies the looks to its LedFx while
  `external_ledfx` is true and Bedroom Music Mode is on, deletes the
  effects otherwise, and plays `flash` once per new `seq`. Only
  outbound connections: the laptop reads Home Assistant and sends DDP to
  the WLED strip on its own network.

Tried first and removed on 2026-12-01: streaming the laptop's audio to
nas-01 over ROC and mixing it with the speaker's monitor. The stream arrived
(once the laptop's management address was allowed), but the bedroom LedFx
heard almost no dynamics and neither the strip nor the matrix reacted; with
no read access to nas-01's PipeWire there was no way to see why. nas-01 is
back to analysing only the speaker's monitor.

The laptop side (the mirror service, its LedFx device for the strip, the
extra push fields) is in Rupan's own NixOS configuration, not in this
repository. Check it from here: while the laptop plays with Bedroom Music
Mode on, `sensor.laptop_playback` is `playing`, `sensor.music_director_bedroom`
has `external_ledfx: true` and a `strip_looks` entry, nas-01's
`bedroom-led-strip` virtual has no effect, and the strip's WLED
`/json/info` reports `live: true` with `lip` the laptop's address.

## Verify and troubleshoot

1. Turn on Music Mode and play a track on the soundbar. Read
   `sensor.music_director`: its state is the effect, and `metadata_sources`
   should list `reccobeats`, `library:*`, `musicbrainz` or `deezer`.
2. Read `GET /api/virtuals/living-room-led-strip` and
   `GET /api/virtuals/kitchen-counter-led-strip` on LedFx at
   `http://10.0.30.15:8888`. From an agent VM use a localhost port-forward
   to `service/ledfx` in the `music-assistant` namespace. Toggle the kitchen
   strip off and back on while both are participating. Its virtual should
   follow its toggle while the living-room virtual stays active.
3. Home Assistant logs one `music_director` line per track with the family,
   effect, palette source and metadata sources. Set
   `custom_components.music_director` to debug for per-source failures.
4. Library lookup: `kubectl -n media logs deploy/navidrome -c lookup`; it
   needs the `navidrome` container's `/data` volume and opens the database
   read-only.

## Music Studio

[Music Studio](https://music-studio.rupan.dev) is behind the Roommates Access
policy. The isolated deployment uses the same image as shared LedFx. Each
browser session has its own analysis and effect process, up to four at once.
The pod has no physical devices, PulseAudio socket or HA credentials.
Cilium allows TCP 8095 to cluster nodes for the host-networked Music Assistant.
The proxy sends only to homelab-05 and signs requests with a dedicated key.
Closing the tab ends the session. Idle streams expire after two minutes.

### Music Assistant in the 3D room

Open Music Assistant to browse tracks, albums and playlists. An empty search
browses the synced library. Enter a query to search all sources, or select
Library, Local, Spotify or YouTube Music. Open a collection to browse its
tracks. Select a song to play, use + to queue, or use More and Play shown to
queue the displayed results. The queue belongs to this tab. Provider availability,
stream limits and seek support still apply. All Roommates use the Music Assistant
server’s configured providers.

Studio signs POST requests to the Music Assistant runtime extension at
`/studio-library` with a dedicated shared key. The two namespace copies are
SOPS-encrypted in `gitops/secrets/studio-library-*.sops.yaml`. Rotate them
together and restart both deployments after Flux applies the secrets.
The extension accepts catalog lookups, timeline requests and audio for
previously returned IDs. A timeline lookup resolves a local provider mapping
inside Music Assistant and calls song-timeline on the cluster. The browser
gets an opaque audio reference to that mapping and selected timeline fields.
It never accepts arbitrary media URLs, controls a player or edits a playlist.
Search again if cached IDs expire or Music Assistant restarts. When upgrading
Music Assistant, verify the startup hook, provider lookup, playlist traversal
and PCM output against the pinned runtime. Revert the Studio and Music Assistant
changes together if the adapter breaks. Local file playback remains independent.

The browser buffers 48 kHz stereo PCM, then schedules audio and sends a 30 kHz
downmix to LedFx. Pausing closes the stream and resuming requests the playback
position again. The starting tempo and energy use the first three seconds.
Music Assistant streams use the vibe palette without embedded cover art.

### Score rehearsal

[Rehearse](https://music-studio.rupan.dev/score), the second mode of the
studio, runs a full song locally in the browser. It shares the live room's
3D model, and switching modes pauses the other transport. Open the
**Music Assistant** panel (or press `/`), search a local track and
select it to load a section draft. New analyses enter the song-timeline queue.
Studio checks every 15 seconds. Cancel stops waiting and leaves the shared
analysis job intact. Selecting another library result replaces the current
library slot. Save edits first. Music Assistant audio buffers up to ten
minutes (about 115 MB in the tab). Use local pairing for longer songs.

Try **Speed Dial** by Pi’erre Bourne (2:30). Its analyzed version opens
**Open Line**. Compare **Codex production** and **Section rules** while playing.
The lookup key is the SHA-256 of the serialized v2 timeline fields in director
order. Changed analysis falls back to section rules. A file replaced at the
same path can still have stale analysis. Check timing by ear.

Open **Score tools** and, on **Edit**, choose **Save director brief**. Give that JSON
to a frontier agent and bring the returned score JSON back with **Open score
or AI show** on the same song. The brief includes title, layout, beat times,
eight-beat stem summaries, sections, drops and a score example. Audio,
library paths and playback IDs stay out. No model receives data automatically.
A score alone keeps the selected recording paired. Opening a full show
replaces the timeline and releases audio.

The two bundled demos are Stateside (168.04 s) and Reminder (218.879 s).
Switch between Layered AI, Local AI and Section rules to compare at the
same position. Stateside opens on **Spatial AI**, *Arrivals*, an agent
production built on the physical axes: light flies from the windows toward
the couch bars, both drops radiate from the windows and the outro carries it
back out. It also has the original authored score. Changing
songs releases the recording. Choose **Play with Music Assistant** to hear
either demo at the current position. The browser searches the library by
title, checks artist and length, then buffers one stereo recording in the tab
(32–42 MB). Press Play if your browser blocks automatic playback. Switching
versions or seeking reuses that recording. Silent preview cancels loading or
releases audio. This mode leaves room players and LEDs alone.

Local pairing and silent playback work without Music Assistant, including
for imports. Imported titles are never sent for lookup.
No recording or library path ships with the examples. The player checks duration within 0.75 s, which cannot distinguish
edits of equal length. It samples the audio clock on each frame.

The **Edit** tab accepts JSON. The palette colours drive the background,
vocal and moving accents in order. Cue beats are increasing zero-based
indices into the measured beat grid, with null at song start. Opening a v2
timeline with four stems creates a rule-based starting score. Load the
timeline before reopening a saved score. Save edits locally before leaving.
Rehearsal uses the eight 60-pixel couch bars (881 visible room pixels).
Both views omit the unmatched controller address. **Schematic** switches
the stage to the flat plan and **3D room** back to the model. The **Strips**
camera looks down on both opposing pairs.
Windows face the couch bars and dining faces the L-shaped counter. Select
Bars to check the bottom-to-top orientation. The overview looks down the bars,
so they appear shorter. The room uses the same RGB values as
the schematic, reordered to windows, dining, counter and eight bar slots.
Four bars occupy the centre slots. The room adds gamma and light spill.
The score controls the strips only. The renderer lowers its resolution on
slower devices by itself. The schematic works without WebGL.

The schematic, 3D room and director brief share the ordered paths in
`stripPaths` in `score.js`. Coordinates are metres. X increases from the
lounge toward the kitchen, Y is height and Z runs from windows toward the
couch. Check the dining endpoints against Door3 when replacing the scan.
Motifs and room-wide layers evaluate these physical positions, so a tide or
room sweep lights the windows with the couch bars and the dining strip with
the counter. Only strip-axis layers keep the artistic bar stagger.
The positions describe the model and have not been surveyed on the hardware.

A cue can include a `layers` array. The director chooses up to two accents.
The editor accepts up to six. Each layer chooses a target (bars, windows,
dining, counter or room), a stem (vocals, drums, bass or other) and an
effect (ribbon, chase, split, comet, curtain, echo, wave or pulse). Echo follows a moving
line with two fading copies and offsets the vertical bars in time. Wave
sends two continuous crests along the axis each cycle. Pulse flashes the
whole target at the start of each cycle and decays. For example

```json
{
  "name": "Vocal answer",
  "beat": 68,
  "motif": "drift",
  "level": 0.65,
  "layers": [
    {"target": "bars", "signal": "vocals", "effect": "ribbon"},
    {"target": "windows", "signal": "drums", "effect": "comet", "beats": 2, "reverse": true}
  ]
}
```

Optional `axis` sets the path of motion. `strip` follows pixel order and is
the default for fixture targets; room layers cannot use it. `across` runs
from the lounge to the kitchen (the room default), `depth` from windows and
dining toward bars and counter, `height` from floor to ceiling, `radial`
outward from the origin and `around` rotates about it. `origin` is `centre`
(the target's own centre, default) or a fixture group, so a room radial from
`counter` spreads out of the kitchen. Physical axes are normalised over the
targeted pixels, so `{"target": "windows", "axis": "across"}` sweeps both
rails as one span. `width` (0.25–4, default 1) scales the profile and `offset`
(0–1 of a cycle, default 0) shifts its timing; two otherwise identical layers
at offsets 0 and 0.5 answer each other. Other optional fields are `gain`
(0–1, default 0.85), `beats` (1, 2, 4, 8 or 16, default 4), `reverse`
(default false) and `color` (palette index 0–2, default 1 for vocals and 2
otherwise). Each layer uses screen blending before cue intensity and
transitions are applied.

Open **Score tools → Playground** in Rehearse to audition one motif and one layer
on a steady 120 BPM clock with constant stems, independent of any song.
It exposes every layer field. **Answer** adds a reversed copy half a cycle
later in the vocal colour. Audition plays it in the schematic or the 3D room.

No packets go to WLED. Run `node --test gitops/websites/music-studio/check_*.mjs`
and regenerate the site assets after editing. To verify a rollout, open
/score and select the tenth Stateside cue in Layered AI. Confirm the bars
show vocal ribbons and the counter follows bass. Switch views while playing
and check the clock advances. Switch to Live and back and check that both transports resume.
Revert the website change and generated ConfigMap together to roll back.
Assets are served with an ETag and `no-cache`, so a rollout reaches browsers
on their next load.

### Dining strip score player

The [local player](../../scripts/music_score/player.mjs) uses the four-bar
room layout and extracts only the dining fixture. Studio in the cluster stays
preview-only. From the repository root on Node 24, start with the simulation.

```sh
node --test scripts/music_score/check_player.mjs
node scripts/music_score/player.mjs calibrate
```

Open the temporary loopback URL in the same machine's browser. Select
**Start output**. The generated 16-second track pairs three tones at 2, 8
and 14 seconds with amber accents at the left end, centre and right end.
A teal marker travels between them. The preview brightens the RGB values from
the outgoing packet for visibility. The counters measure sends, late requests
and the longest gap between browser replies. They cannot measure LED latency
or confirm UDP delivery.

For a song, stop the calibration process with Ctrl+C and run
`node scripts/music_score/player.mjs stateside context`. Open the new URL,
choose matching audio and click **Start output**. Use `stateside` or `reminder` and
`context` or `grid`. The audio stays in the tab. Duration must match within
0.75 seconds, which can still admit a different edit. Confirm the terminal
counts UDP frames, seek across a transition and pause. The counter should stop.
Use **Start output** to resume and Ctrl+C to shut down the player.

For physical commissioning use a LAN computer with direct access to the dining
WLED HTTP API, UDP 4048 and the shared LedFx API. Leave Shared Music Mode off.
Confirm the strip is on with an easily recognized steady look. Close any other
player for the same controller. Start a new session explicitly with

```sh
node scripts/music_score/player.mjs calibrate --dining
```

The address comes from the DHCP reservation. Confirm the page says **Dining
strip**. The first output check requires one forward segment covering pixels
0 through 118, idle LedFx and WLED, no override, and a bounded realtime timeout.
It refuses an off strip. It never changes presets, power or brightness settings.
Each [DDP](https://kno.wled.ge/interfaces/ddp/) packet contains 119 RGB triples
scaled to a quarter of the rendered channel values. The browser samples the
audio playhead at a target of 25 fps. Time spent checking ownership can skip
frames. Frames more than 150 ms late are skipped without extending the idle
deadline. A request at least one second late or over a second without output
requires rearming. The player sends no catch-up bursts.

Pause, hide the tab or click **Release** to stop sending. Release leaves
audio playback alone. Expect the last frame to persist until WLED's realtime
timeout (2.5 seconds at the observed setting). Wait for the prior look before
rearming. If the controller or LedFx stops responding, output stops at the next
check. The player polls about every 600 ms for another source, LedFx activation
or state changes. This can miss brief overlaps or another sender at the same IP.
Avoid competing sessions. If recovery fails, quit the player, inspect active
senders and confirm WLED reports `live: false` before resuming normal control.

For the first in-room trial, set **Light advance** to zero. Record the strip
and tones together. For each marker subtract the audible onset time from the
first amber frame time. If the light consistently trails by 80 ms, enter 80.
If it leads by 40 ms, enter -40. Release before adjusting, then replay the
calibration. A single offset cannot correct growing drift. Record the offsets,
camera frame rate and output device in the [plan](../architecture/music-to-light.md).
Confirm manual override, pause and closing the player each relinquish the strip.

For a song run `node scripts/music_score/player.mjs stateside context --dining`
and enter the measured value in the new tab before starting. Advance accepts
whole milliseconds from -500 to 500. It shifts only the light sampling time,
pads out-of-range samples with black and resets to zero on page load.

### Room shows

The [room-show player](../../gitops/websites/music-studio/room-show.mjs)
plays authored Studio scores on all four shared strips during normal
listening. It runs as `deployment/room-show` in `music-studio`, renders with
the same `score.js` as the simulator and sends DDP to the windows, bar,
dining and counter controllers. Shows come from `libraryScores` in
`shows.json`, keyed by the SHA-256 of the song's canonical timeline, the same
key Studio uses. A show only plays when the library's current analysis is
the one it was written for. *Arrivals* is registered for Stateside.

`music_director` decides when a show runs, via `roomshow.py` and the
`room_show` block in `home-assistant/core/configuration.yaml`. Each second it
checks **Music Room Shows** (`switch.music_room_shows`, off by default),
Shared Music Mode, LedFx Manual, the followed player and its pause state,
whether the song has a show, and whether the timeline is in sync. When all
hold, it removes LedFx's effect from the covered strips and renews the
player's three-second lease with song time zero on the wall clock. The
player slews small resync corrections and jumps on seeks. On pause, a new
track, lost sync, a switch change or a player refusal, the director stops
the player and resends LedFx's look. Three refusals in a row leave that song
to LedFx. The Music Mode sensor's `room_show` attribute shows `playing` or
the reason it is not running.

Before each session and about once a second, the player refuses or stops if
LedFx streams to a covered strip, another host holds WLED realtime, a strip
is off, or someone changes a strip's brightness or preset. It never writes
controller settings. Output is the rendered value times `scale` (0.5) and
the Music Mode brightness. WLED's own brightness and current limits still
apply. Controller addresses and the egress policy come from the DHCP
reservations when `python -m scripts.websites.studio` regenerates
`room.yaml` and `room-show.yaml`. Wiring lives in `room-layout.json`.

Commission in the room before turning the switch on. The left window rail is
reversed and the bars use one forward span, as in LedFx's virtuals. Bar
order and direction are unverified. With Shared Music Mode off and the
strips on, forward the player and run the order test:

```sh
kubectl -n music-studio port-forward svc/room-show 18081:8081
curl -s -XPOST localhost:18081/test -d '{}'
curl -s localhost:18081/status
```

Each fixture lights in turn for three seconds in score order: window L,
window R, Bar 1 to Bar 4 as named in Studio (each bottom to top), dining
then counter, each with its own colour. A head should travel from the
fixture's first score pixel. Fix `start` or `reverse` in `room-layout.json`
for any fixture that runs the wrong way or lights out of order, regenerate
and ship. A test can be limited with `{"outputs": ["bars"]}` and stopped with
`curl -XPOST localhost:18081/stop -d '{}'`. The lease does not apply to a
test; it ends after 24 seconds.

Then turn on Music Room Shows and play Stateside through Music Assistant.
After about ten seconds the sensor should read `playing`. Film the strips
with the audio and compare the drop at 1:59.5 with the light. Set
`advanceMs` in `room-layout.json` (positive when the light trails). Pause
and skip should return the strips to LedFx within about three seconds.
WLED reports the node address as the realtime source; if the status shows
`has another realtime source` while LedFx is idle, compare `lip` in a
controller's `/json/info` with the pod's `HOST_IP`.

### Play an imported show

Use the [offline director](#generate-a-show-offline) to produce a JSON bundle
with both `timeline` and `score`. From the repository root, try it on loopback
first. A score-only export lacks the beat grid and stem data.

```sh
node scripts/music_score/player.mjs show /tmp/show.json
```

Verify the recording version and cue timing. To remember that exact file,
stop the process and run these commands with the original recording and a new
destination path.

```sh
node scripts/music_score/player.mjs bind /tmp/show.json /path/to/recording.flac /tmp/paired.json
node scripts/music_score/player.mjs show /tmp/paired.json
```

Binding adds a SHA-256 digest to a private copy of the bundle. It preserves
the input JSON fields and adds no recording path or audio. Existing output
files and attempts to rebind a different recording are rejected. Keep the
bundle private. The browser checks the selected file locally before enabling
output. Even editing tags changes the digest. Supported limits are 2 MB for
the bundle and 256 MiB for the bound recording.

The digest proves that subsequent selections match the file chosen during
binding. It cannot establish which audio produced a previously cached timeline.
Unbound imports support loopback only. For a bound import, appending
`--dining` to the last command uses the same commissioning checks as the
[local player](#dining-strip-score-player). The two bundled demos continue
to use duration matching.

### Direct a show with Codex

Use the [music-studio-director skill](../../skills/music-studio-director/SKILL.md)
to compose a score from an existing schema 2 timeline. The authoring commands
run locally with Node 24. They do not submit a model request or send DDP.
For example, inspect the second verse and render the published Reminder score
from the repository root with

```sh
cd gitops/websites/music-studio
work=$(mktemp -d)
node production.mjs inspect reminder 104 110
node -p 'JSON.stringify(require("./shows.json").agent.reminder)' > "$work/score.json"
node production.mjs build reminder "$work/score.json" reminder.ir.json > "$work/show.json"
node production.mjs check "$work/show.json"
node production.mjs preview "$work/show.json" > "$work/overview.png"
node production.mjs clip "$work/show.json" 119 123 12 > "$work/drop.png"
```

The overview shows actual rendered RGB samples across the song. Rows follow
fixture order. Preview accepts start and end times in seconds and optionally
the bar count. Clip takes start, end, a frame count (2–48) and the bar count
and draws a room plan per frame, so movement between facing fixtures is
visible. The check samples 24 frames per cue for channel peak and mean and
runs the local director's review. The review flags dim phrases, a low peak,
more than three room-wide flashes a second (a room-mean swing of at least a
tenth of full scale on each side of a peak, after the WCAG general flash
idea) and phrases of at least 8 s whose pixels change by under one level per
half second. `motion` reports the flagged times and cues. The local director
feeds the same warnings back to the model before accepting a score. These are
render heuristics, not a photosensitivity certification. Inspect transitions
and the 3D room before making visual judgments. The skill includes the edit
format.

In [rehearsal](https://music-studio.rupan.dev/score), select Reminder and
**Codex** to inspect *Afterimage*. In **Score tools → Edit**, **Save show
with timeline** downloads a player-compatible bundle with the current editor
contents. An imported recording digest survives export. The download contains
no audio. **Save score** still exports the editable score alone.

### Blind comparison

For the first frontier trial select Reminder and **Blind A/B · Codex vs local**.
This pairs Codex with local Context AI using the same timeline and readings.
The Codex version has extra cues, a new effect and visual revision. Interpret
votes as preferences between the two shows. This trial cannot isolate model
quality. The existing **Blind A/B** button runs the separate context experiment.

At [/score](https://music-studio.rupan.dev/score), choose Stateside or Reminder
and pair matching audio. Save any pending edits first. Select **Blind A/B**
before inspecting the named versions. Play a full song, then revisit transitions
with **Show A** and **Show B**. The bars, view and playhead stay in place.
Each trial randomizes which letter receives the track interpretations. The
editor, cue labels, concept and version selector stay hidden until you leave.

After trying both, pick A, B or a tie and select **Reveal**. The preferred
score stays selected, or the last preview for a tie. Cancel restores the
previous version. Record the result and any telling moments yourself before
switching songs or restarting. No votes are transmitted or saved. The UI
hides labels for casual listening. The scores remain inspectable in the browser.

**Timeline AI** and **Context AI** use the same local model, title, phrase
grid, generation settings and requested seed (7712). Context AI also receives
short attributed readings from a local MusicIR file. The model may vary across
runs and the director may request revisions. One pair per song cannot
establish which method works better.

### Generate a show offline

Use a [schema 2 timeline](song-timeline.md) with four stems. The generator
uses the [local model](inference.md) through a loopback port-forward.
Start it in a separate terminal with
`kubectl -n inference port-forward svc/llm 19181:8080`. Studio has no
inference access. From the repository root with Node 24, run

```sh
cd gitops/websites/music-studio
node director.mjs stateside.json 'Stateside · PinkPantheress' --brief
node director.mjs stateside.json 'Stateside · PinkPantheress' \
  'Neon seen through rain on a night train. Let the first drop foreshadow the second.' > /tmp/show.json
```

To inspect a contextual brief without inference, run

```sh
node director.mjs stateside.json 'Stateside · PinkPantheress' --brief stateside.ir.json
```

Replace `--brief` with an empty string or a direction to generate a score.
Omit the final file for ordinary generation. The optional file must match
the exact title and SHA-256 of the serialized timeline selected by `prepare`.
This check catches changed analysis. The browser still checks audio by duration.
The offline adapter sends only the kind, author and reading for each claim.
It never fetches links. Keep links and review metadata in the source document.

To regenerate both pairs with the inference forward running, use
`node pairs.mjs > /tmp/studio-pairs.json` in the site directory. Check for a
successful exit before replacing `shows.json` with the output. Run
`node --test check_*.mjs` and regenerate with `python -m scripts.websites.studio`
from the repository root. The site serves the finished scores without the
research files or inference credentials.

For a library track, forward `kubectl -n media port-forward svc/song-timeline
18890:8890` and use `curl --fail --get --data-urlencode "path=$relative"
http://127.0.0.1:18890/timeline -o /tmp/timeline.json -w '%{http_code}'`
with the path relative to the music root. HTTP 202 queues analysis. Retry
until HTTP 200 before using /tmp/timeline.json as the first argument.

Replace the timeline, title and optional direction for other tracks. Open
the resulting file with **Score tools → Edit → Open score or AI show**.
It contains a timeline and a score. Save score exports just the editable
score. Apply edits before comparing, and save them before leaving.

The director groups section starts and builds and drops of strength at
least 0.2 by beat. It sends the model a compact brief with 2–32 phrases,
including each stem's average level, plus the direction. Timing comes from
the grid. The model selects a concept, palette, cue names, motifs and
intensities. The model chooses hush, soft, steady, rising, strong or peak.
The compiler maps these to 32, 44, 56, 70, 84 and 100 percent and scales
each colour so its brightest channel reaches 255 before dimming.
The director samples 16 frames per cue of at least five seconds
and requests a revision when every sampled channel stays below 28 in a cue
or the whole sampled show peaks below 120. This heuristic checks visibility
only. Up to three attempts cover revisions, busy responses and invalid plans.
Check warnings on stderr before using a valid score with outstanding issues.
Stop the port-forward when done. Test without the GPU using
`node --test check_director.mjs check_score.mjs` from the site directory.

### Room simulator

Select Walk to start between the lounge and dining table at 1.64 m eye height.
Use WASD, arrow keys or the on-screen stick to move. The mouse looks around
without dragging: Walk locks the pointer, and Escape frees it. Click the room
to look again. On touch screens, drag to look. **Full screen** or F shows the
room alone in any view, and Space still plays or pauses there. In full screen
Escape also closes it, because the browser owns that key. With the mouse free,
Escape or Walk returns to the previous view. Any camera preset exits
directly to that view. Movement stays level and uses the rendered walls and
furniture as approximate obstacles. Run the collision tests with
`node --test gitops/websites/music-studio/check_walk.mjs` on Node 24.

Add songs accepts multiple local files. The browser plays stereo and sends
30 kHz mono samples in 500-sample blocks over the same-origin WebSocket.
Only audio samples, a track hash, thumbnail colours and control values go to
the process. Recordings are never saved on the server. The worker
buffers 14 ticks ahead and the browser selects frames against playback time.
The window pair uses a 52-pixel virtual. LedFx interpolates the
first 51 pixels in reverse. Dining (119) and counter (179) both start at the
left when facing them. Select Bars for a front view of the green couch.

Studio always simulates the eight-bar layout (881 room pixels), in both
Live and Rehearse. Each vertical metre has 60 LEDs, ordered left to right
and bottom to top. Output 1 covers bars 1 and 2, output 2 covers 3 and 4,
and so on. The 26 cm pitch and 1.23 m lower edge are estimates. The
simulation leaves the physical controller unchanged.

Couch bars run as a single Blade Power+ virtual over all 480 bar pixels.

**Effect** under **Lights** applies Auto, Follow track (Track Auto) or one of
the ten shared strip effects to every strip. Auto uses
Blade Power+ for windows and dining, Power at 55% gain for the counter.
A drop uses the shared ramp, hold and fade timings. Music Director uses the
live loudness fallback on songs. The 64-beat cue sheet is only for the demo.
Tempo and energy are estimated from the file. Adjust genre, energy and mood
under **Vibe**. Studio samples
embedded JPEG art near the start of a file and falls back to the vibe palette.
The track hash differs from HA's artist/title/album key and can change Track
Auto choices. No HA metadata, song-timeline stems or saved HA pins are read.
The 60 Hz analysis stream drives one render per tick, while the physical
LedFx devices request 62 Hz. Random sparks, frame timing and transitions
can differ.

Under **Lights**, **Room lamps** lights the floor lamp, tulip lamp and Good
Vibes sign in the music colours. Daylight fades in an illustrative skyline, ambient skylight and
sunlight through the scanned openings. At zero, High shows nighttime
window reflections. Sun angle and intensity are fixed estimates from the
daylight photos, independent of local time and LED output. The photos
are reference material only and are never served to browsers.

With every light off the room keeps only a faint skylight, so it reads
near black, in both modes. Studio opens in Lounge. The top bar’s **Graphics** menu
defaults to **High**. Choose **Low** for a lighter GPU load. Live and
Rehearse share the selection. The browser saves it locally when storage
is available. Frame rate never changes the selection or resolution.
High adds multisample antialiasing, a higher resolution budget, fine crevice
shading, light film grain, and live mirrors in the TV, window glass and
floor. A mirror seen in another mirror shows its last image, which bounds the
cost of each frame. Mirrors take turns: the floor redraws on one frame and
one other mirror in view on the next, each placed with the view it was drawn
for. A large camera jump redraws them all. A depth pass comes first, so a
pixel lights only the surface it shows. Open the page with `?perf` for the
frame rate, slowest frame, script time, image size and graphics card. Floor reflections stay sharp at contact and blur with
height, like satin laminate. High caps the image at 2.3 million pixels and Low at
960,000 pixels, both limited by the display’s native resolution. Three
relit probes give metal, varnish and glass their surroundings at either
setting. The page compiles every shader before the loading veil lifts, so
the first frames do not stall.

The furnishings follow photos of the room, tidied up. The wall art is drawn
for the simulator and only resembles the real posters. The room needs
WebGL 2 with float render targets.

The renderer applies WLED colour gamma 2.8 and an approximate 4 A window
limiter. A five-tap filter models frosted covers in linear RGB, stopping at
each physical rail end. The same light drives the cover and surrounding
surfaces. Run `node --test gitops/websites/music-studio/check_diffusion.mjs` to check
light spread, end caps and power limiting. The scan supplies the walls,
floor and openings. Decorative detail, diffuser width,
light falloff, brightness and fixture placement are estimates.

### Rebuilding the traced room

The room is static and light adds up, so Blender path-traces every light
source once and the browser mixes the results in live colours. Each strip
has a map of bounced light and a map of how much of its direct light the
furniture lets through. The browser works out the unblocked direct light
from the individual LEDs, so a moving dot moves its glow on the wall. The
floor lamp, window lamp, neon sign, sky and sun each have one whole map.
Bounced light uses a strip's mean colour, so a dot moving within one strip
only changes the direct light.

The scripts live in `gitops/websites/music-studio/bake`:

| Script | Output |
| --- | --- |
| `model.py`, `kit.py` | The furnished room, modelled in Studio metres. Soft goods run Blender's cloth solver and are cached in `$work/cache`. |
| `shell.mjs` | Bare walls, floor and ceiling from the private scan. Uses the page's own `shell.js`, so the atlas layouts agree. |
| `preview.py` | Cycles stills for checking shapes. |
| `atlas.py` | One light atlas for the furnishings, and `room.mesh.gz`. |
| `light.py` | The traced layers, in `$work/light`. Skips layers that exist. |
| `photos.py` | Both rugs, the laminate, velour, chenille and zebra wood, cut from the room's own photos. |
| `view.py` | The neighbourhood outside by day and by night: bare trees, houses and distant blocks modelled and rendered in Blender. It resembles the real view without showing where the flat is. |
| `maps.mjs`, `draw.js` | The other finish maps, from Poly Haven scans (CC0) and drawings made here. |
| `pack.py` | `assets/room.zip`, the one file the page downloads. |

Use Blender 5.2, Node 24 and Open Image Denoise (`nixpkgs#openimagedenoise`),
which cleans the traced layers. Set `OIDN` to its `oidnDenoise` program, and
`PLAYWRIGHT` and `CHROME` for `maps.mjs`. `photos.py` needs Python
with NumPy, SciPy and OpenCV, and `$photos` holds the full-size JPEG previews
inside the iPhone DNG files. Only the flattened swatches are published. Keep the working directory private and outside
Git, with the RoomPlan `room.json` inside. The published mesh holds only the
furnishings. The scan and everything `shell.mjs` writes stay private.

```sh
work="$HOME/music-studio/v2/work" maps="$HOME/music-studio/v2/maps3"
cd gitops/websites/music-studio
run() { blender -b "$1" --python-exit-code 1 --python "bake/$2" -- "$work" "${@:3}"; }
node bake/shell.mjs "$work"
run --factory-startup model.py
run "$work/room.blend" preview.py Lounge,Corner day
run "$work/room.blend" atlas.py
rm -rf "$work/light"            # after any change of shape or strip position
run "$work/atlas.blend" light.py 0.45
python bake/photos.py "$photos" "$maps"
blender -b --factory-startup --python-exit-code 1 --python bake/view.py -- "$maps"
node bake/maps.mjs "$HOME/music-studio/v2/tex/src" "$maps"
run --factory-startup pack.py "$maps"
node --test check_pack.mjs
```

The last argument of `light.py` scales the sample count. 0.12 gives a
usable draft in ten minutes on the agent VM and 0.45, the shipped quality,
takes about an hour. Run it detached. The atlas and the layers must come
from the same `atlas.py` run.
Changing a colour, roughness or map in `model.py` needs `model.py`,
`atlas.py` and `pack.py`. Retrace too when a large surface changes colour,
because its bounce does.

`python -m scripts.websites.studio` splits `room.zip` over the
`studio-assets-<n>` ConfigMaps, and the server joins them as `/room.zip`.

Check Lounge, Sofa, Bars, Dining and Kitchen on High with the strips lit,
with everything off, and with full daylight. Check that a single lit bar
throws a soft shadow behind the sofa, and that the windows and TV mirror
the bars. Low drops those mirrors and the reflections of dull surfaces.
The traced light is a close simulation, not a measurement of the real LEDs.

After editing Studio assets or the director’s pure modules, run
`python -m scripts.websites.studio` and `python -m unittest tests.test_music_studio`.
The studio-visual ConfigMap carries the asset reader, shell, material, diffusion and optics modules.
The deterministic zip carries the pure modules into the website ConfigMap.
After a LedFx upgrade, also exercise all effects, segment order and copy
interpolation from gitops/websites/music-studio in the pinned LedFx image.
Mount the directory read-only at /studio with no network, set HOME to a
writable tmpfs and run `/app/.venv/bin/python -B /studio/check_engine.py`.
For browser checks forward the service to 127.0.0.1 port 8811, the local
origin allowed for WebSocket tests.
The room geometry comes from the studio-model Secret in music-studio,
encrypted in gitops/secrets. Keep raw photos and the USDZ outside Git.
The website owns the namespace. On initial creation reconcile secrets again
if Flux tried to install the Secret before the namespace existed.

To rebuild the local Three.js dependency from gitops/websites/music-studio,
install three@0.187.0 and esbuild@0.28.2 into a temporary directory, set
NODE_PATH to its node_modules and run its esbuild binary with
`vendor.js --format=esm --bundle --minify | gzip -n > three.js.gz`.
Retain THREE-LICENSE.txt. Verify the origin by port-forwarding
music-studio-svc port 80 and checking the room and cues, then check that
unauthenticated requests to both / and /room.json redirect to Access.
Revert the site and tunnel before removing the Access application.
