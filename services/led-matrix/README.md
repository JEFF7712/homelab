# Spotify Matrix Streamer

Streams the current Spotify album art rendered as a rotating vinyl disc to a Raspberry Pi Pico W driving a 64x64 HUB75 RGB LED matrix. TCP over Wi-Fi is the default transport at 20 FPS. Dedicated USB CDC is also available.

## Arcade modes

`AI Arcade` rotates through ten autonomous games: Pong, Snake, Breakout,
Tetris, Pac-Man, Space Invaders, Donkey Kong, Frogger, Doodle Jump,
and Q*bert. Each game runs for 60 seconds before the shuffled rotation advances.
Frogger crosses five traffic lanes and rides logs, turtles, and alligator backs
to fill five homes. Doodle Jump steers between moving platforms and springs as
the camera climbs. Q*bert colors an isometric pyramid while avoiding Coily.

`Arcade` uses the phone controller. Its A/B buttons stay 96 pixels across;
portrait screens stack them beside a responsive 180 to 220 pixel D-pad.
Landscape screens retain the diagonal action-button layout. Direction and
action inputs work simultaneously and release on pointer cancellation.

Arcade labels, scores, and modal messages use `modes/text_utils.py`. Every
text region has explicit width and height bounds; text first scales to fit,
then uses an ellipsis if necessary. Alignment uses visible glyph pixels rather
than font bearings. Borders, title rows, subtitle rows, and HUD columns reserve
separate regions so text cannot spill into adjacent content.

Offline arcade and transport regression checks run from this directory:

```bash
env -u PYTHONPATH uv run --frozen python -m unittest test_arcade_polish test_streaming test_ha_source
```

## Home Assistant source (preferred)

`ha_matrix_streamer.py` follows the existing `media_player.spotify_rupan` entity
through Home Assistant's WebSocket API. It receives that entity's cached state and subsequent compact changes through
`subscribe_entities`, using a dedicated read-only account, and downloads artwork in a
background worker with an eight-image cache. Rendering and acknowledged TCP
delivery run independently at 20 FPS.

`input_select.bedroom_matrix_mode` controls the display. Cycling modes rotate their scenes,
effects, games, and palettes in randomized order. Physics rotates orbiting particles,
bouncing particles, raindrop ripples, harmonic pendulum waves, draining sand,
fire, and a volcanic particle fountain in randomized order every 20 seconds; with Auto-Cycle off, the current scene keeps animating. Its grid
simulations step at a fixed 30 Hz and trails fade by elapsed time, so scenes look
the same at any frame rate. Fireworks plays an endless directed show: peony,
chrysanthemum, willow, palm, crossette, crackle, strobe, heart, multi-break,
and salute shells, plus ground fountains, mines, and comets, arranged in
segments (singles, mirrored pairs, sweeps, fountain lines, colour themes,
barrages). Coordinated passages last roughly 30 to 40 seconds, opening in
blue and cyan with gold tips, then moving through violet/pink, red/orange,
silver/blue, green/lime, red/green, and magenta/yellow palettes. About one in
five singles, crossette, and barrage shells ignores the passage and bursts in
two colours from the full palette. Stars change color during their flight; sparks
inherit their parent's current hue and fade into lingering embers. Crossettes
and multi-break shells retain their passage colors. Gold willows hang longer
and decay to warm orange.
Every two to three minutes, a composed blue-and-gold finale builds from
alternating launches into a rising palm fan and paired crowns, followed by
three gold willows and one large gold closing burst. The last embers fade
before a dark pause and the next blue-and-gold passage. Visualizer and Game of Life
similarly cycle their effects and palettes in randomized order. Homelab Dashboards
rotates Kubernetes nodes and pods, Forgejo/Woodpecker CI with deployment replica
readiness, NAS traffic, and server health every 12 seconds. Its read-only
Prometheus queries run in a background thread. The panel shows `DATA OFFLINE`
when telemetry is unavailable; it does not substitute sample values. The
Prometheus endpoint can be set with `--prometheus-url` or `PROMETHEUS_URL`.
CI status comes from the existing repository monitor's five-minute collection
cycle. The CI panel shows the age of the most recent collection; pending builds
use an indeterminate animation rather than an invented completion percentage.

3D Print follows the bedroom Bambu Lab A1's Home Assistant sensors
(`--printer-prefix` / `PRINTER_PREFIX`, default `a1_03900d642327265`): the job
name, a part that grows layer by layer under a sweeping nozzle, percent, status
(preparing stage, printing, paused, done, failed), a progress bar, layer count,
nozzle temperature, time remaining and the ETA clock time. In Auto, the matrix
switches to it while the printer is preparing, printing or paused, and holds it
for 30 minutes after the print finishes or fails. Only an observed
active-to-finished transition starts that hold, so an HA restart with an idle
printer on `finish` does not bring it back. Bedroom Music Mode still takes
precedence over the print, and the print takes precedence over Spotify.

Fireworks optionally sends sound cues for recorded rocket launch whistles, burst booms,
crackles, and willow/fountain fizz to the NAS bedroom Bose speaker. The NAS
rotates fifteen edited CC0 recordings installed locally at 48 kHz and mixes
them into one stream; fizz cues carry their fountain or willow duration and
sustain for as long as it burns. Recording
sources and edits are listed in
[`CREDITS.md`](../../flake/modules/matrix-audio-samples/CREDITS.md).
The bedroom dashboard
has Fireworks Audio, Volume, and Audio Sync controls. Audio Sync delays only
Fireworks visuals by 0 to 1000 ms to compensate for speaker latency; start near
300 ms and tune on the physical speaker. This is a timing offset, not measured
acoustic synchronization. Bedroom Music Mode mutes the effects. The NAS yields whenever another stream
plays on the Bose output; Spotify playback on other devices does not mute them.
Changing mode, disabling audio, losing HA, or losing sender heartbeats stops
effects. The panel continues rendering if the audio receiver is unreachable.
Set `--fireworks-audio-host` (or `FIREWORKS_AUDIO_HOST`) to the NAS address;
without it the renderer sends no audio. See the matrix release runbook for
the receiver, health endpoint, and recovery.

This entry point makes no Spotify Web API or OAuth requests and has no direct
Spotify fallback. Home Assistant's existing Spotify integration still uses its
own API quota. Reusing its metadata avoids adding a second playback poller.
The legacy laptop polling service remains disabled following the quota warning.

Playing metadata older than 120 seconds, unavailable entities, and disconnected
HA sessions render the idle screen. Paused artwork stays visible without
rotating. Missing or loading artwork also renders idle. HA and Pico connections
recover independently. HA application heartbeats detect stalled connections;
subscription events also count as proof that the connection is alive.

For local qualification, pass a protected HA token file through
`--ha-token-file`, plus `--duration` and `--stats-file` for measured runs.
`--health-file` writes an atomic private JSON health record. Readiness requires
an active HA session and a recent Pico acknowledgement; an idle player is healthy.
No Spotify credentials or saved Spotify tokens are needed.

Deployment, credential provisioning, image publication, and acceptance are
documented in [DEPLOYMENT.md](DEPLOYMENT.md). Kubernetes desired state lives in
`gitops/spotify-matrix`; it has not been applied to the homelab.

## Architecture

- **Pico W:** SeenGreat V3.9 adapter driving a 64x64 HUB75 panel via either CircuitPython 10.3.1 (`firmware/circuitpython/`, 4-bit color depth, `R565`) or the dual-core RP2040 C/PIO/DMA firmware (`firmware/`, see its README for build and flashing; 11-bit gamma BCM, `R889`/`R890` delta+RLE with hardware OE brightness).
- **Host:** Follows HA playback events, caches fitted/color-compensated album art and vinyl overlays, and streams frames with up to four pipelined frames in flight. Identical static frames (`Off`, paused art, unchanged clock ticks) are suppressed on the wire with a 4-second keepalive so readiness stays green while idle bandwidth drops by ~99%.
- **USB:** Connect the Pico directly to the machine running this service. `boot.py` enables separate console and data endpoints. A hardware reset is required after changing USB descriptors. The data endpoint is auto-detected by its `CircuitPython CDC2 control` interface, currently `/dev/ttyACM1`. Console `/dev/ttyACM0` remains available for diagnostics. Stable data path: `/dev/serial/by-id/usb-Raspberry_Pi_Pico_W_E661A4D41730262D-if02`.
- **Wi-Fi:** TCP port `9999` (`10.0.20.136` in production), selected by default. TCP_NODELAY is enabled on both ends, and Wi-Fi power saving is disabled. USB takes priority while its data port is open. UDP is no longer accepted on the Pico receiver.
- **Display & Dithering:** When the receiver greets with `R565`, the host applies perceptual LED gamma and 4x4 Bayer ordered dithering into 8192-byte little-endian RGB565 payloads. When the C/PIO receiver greets with `R888`, the host sends 12288-byte 24-bit RGB888 payloads for hardware gamma BCM scanout. `R889` and `R890` receivers get delta+RLE frames with a 4-byte header carrying hardware OE brightness. `R890` additionally answers a 4-byte `Q` query with `S` plus a 34-byte little-endian telemetry record (uptime, frames, incomplete frames, RX bytes, TCP retransmits/drops/memory errors, refresh Hz, OE brightness, RSSI, Wi-Fi reconnects); the host polls it every 5 s, exposes it as `receiver` in the health file, and logs a `Pico link:` line whenever a fault counter moves.
- **Stall recovery:** Up to four frames may be unacknowledged. When the pipeline is full the host drops the new frame (`dropped_frames` in health) instead of blocking the render loop. The connection is reset only after 3 s without an acknowledgement, which outlasts lwIP retransmission; the first reconnect is immediate and later consecutive ones back off 250 ms.

USB framing is `S565` + 8192 bytes (or `S888` + 12288 bytes on the C firmware). TCP sends a receiver-ready greeting (`R565` or `R888`) after accepting a connection; the sender waits for the complete greeting before transmitting pixels. Both transports return one byte, `A`, per displayed frame. Transport errors close the sender connection and retry with a newly rendered frame. The C firmware boots black and blanks the panel after 30 seconds without a complete frame. Use USB `STATUS` for network diagnostics.

The receiver disables CircuitPython automatic reload so host filesystem metadata writes cannot interrupt playback. After updating `code.py`, explicitly reload through the REPL with Ctrl-D or reset the Pico.

## Requirements

- Python 3.11+
- `uv`

## Quick Hardware Test (No Spotify Required)

To test the panel over Wi-Fi without Spotify:

```bash
uv run spotify_matrix_streamer.py --test
```

This streams an animated vinyl pattern at 20 FPS. For USB, select `--transport usb`. `usb_streamer.py` uses the same USB transport and renderer with a faster test rotation.

For a measured run, including receiver counters and acknowledged FPS:

```bash
uv run python benchmark_stream.py --seconds 60 --fps 20 --console /dev/ttyACM0
```

The benchmark fails if a send is unacknowledged or delivered FPS is below 95% of the requested rate. It measures transfer through completed matrix refresh, not visual panel inspection. Results are saved under `firmware/validation/` as `validation-20261016-wifi.json` and `validation-20261016-usb.json`.

On 2026-10-16, Wi-Fi delivered 1193/1193 acknowledged frames over 60 seconds at 19.88 FPS, with zero incomplete frames. Mean render-to-display latency was 34.6 ms; maximum was 99.6 ms. Wi-Fi occasionally exceeds a 50 ms frame interval, so delivery is not guaranteed to have uniform frame spacing. The USB reference run delivered 1198/1198 acknowledged frames at 19.96 FPS, with 33.6 ms mean and 39.3 ms maximum latency. Five offline transport tests and Pyright passed. The test animation was subsequently replaced by the authenticated Spotify service described below.

The sender can run on a remote homelab host without a USB data connection:

```bash
uv run spotify_matrix_streamer.py --test --transport tcp --pico-ip 10.0.20.131
```

The earlier 6–14 FPS Wi-Fi figures predated the final TCP_NODELAY and direct-framebuffer receiver changes. The current receiver meets the 15–20 FPS target over Wi-Fi.

## Legacy direct Spotify setup

1. Go to the [Spotify Developer Dashboard](https://developer.spotify.com/dashboard) and create an app.
2. In the app settings, add this Redirect URI:
   ```text
   http://127.0.0.1:8888/callback
   ```
3. Start the local setup form:
   ```bash
   uv run python setup_spotify.py
   ```
   Open `http://127.0.0.1:8888`, enter the client ID and secret, and continue to Spotify to approve currently-playing access. The server listens only on loopback, does not log requests, and expires after 30 minutes. Credentials are never placed in the authorization URL or printed to the terminal. After approval, it saves `.env` and the refreshable token cache with owner-only permissions (0600), then exits.

4. Run the streamer:
   ```bash
   uv run spotify_matrix_streamer.py
   ```
   The streamer reuses `~/.cache/spotify_matrix_token.json` and refreshes the access token as needed. Token cache updates are atomic and retain owner-only permissions.

## Local unattended service

`spotify-matrix.service` is the laptop user-service definition. It is installed at
`~/.config/systemd/user/spotify-matrix.service`. It runs the
locked Python environment, restarts after process failures, and reuses the
private credentials and refreshable token cache. It requires the laptop to be
awake and the user service manager running. This is not a homelab deployment.

On 2026-10-16, real Spotify playback reads and an explicit token refresh both
succeeded. The display shows album art while paused and spins while playing.
The previous `pico-matrix-vinyl-demo.service` was stopped before starting this
service so only one sender controls the panel.
An injected process failure also triggered automatic restart after five seconds;
the restarted process loaded saved credentials and resumed Spotify streaming.

After a quota warning in Spotifast, the matrix service was stopped and login
startup disabled pending quota recovery. Spotify pools development-mode quota
across apps owned by the same developer account, so separate client IDs do not
isolate the matrix from a personal Spotifast app on that account. No additional
live API calls were made during the quota investigation.

Playback polling now defaults to 15 seconds (previously 1.5 seconds), slowing to
at least 60 seconds while paused or idle. Rendering and Wi-Fi delivery remain
independent at 20 FPS. HTTP 429 responses honor `Retry-After`; a structured
`QUOTA_EXCEEDED` response stops API polling until manual restart. HTTP 401 gets
at most one refresh/retry. These paths are covered by offline tests. The quota
reason and rate-limit delay are logged explicitly.

Quota reference: [Spotify's July 2026 update](https://developer.spotify.com/blog/2026-07-23-web-api-quota-updates).

## Command Line Options

| Flag | Default | Description |
| :--- | :--- | :--- |
| `--transport` | `tcp` | Wi-Fi TCP or dedicated USB CDC |
| `--serial-port` | auto-detected | Dedicated USB data endpoint, never the REPL console |
| `--pico-ip` | `10.0.20.131` | Pico W IP for TCP |
| `--port` | `9999` | TCP destination port |
| `--fps` | `20` | Requested streaming frame rate |
| `--poll-interval` | `15` | Minimum playback polling interval in seconds; paused/idle polls at least 60 seconds apart |
| `--rotation-speed` | `45.0` | Disc rotation speed in degrees per second |
| `--brightness` | `0.7` | Display brightness scale factor for modes without a mode-specific setting; Spotify vinyl is fixed at full brightness to use the panel's available color range |
| `--test` | `False` | Run animated test pattern without Spotify |
