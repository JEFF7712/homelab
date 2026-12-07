# Roku Bulb Bridge Architecture

The bedroom Roku bulbs (`light.desk_lamp_desk_lamp`, `light.floor_lamp_floor_lamp`) are **not** on Z2M and **not** on the HA Roku integration. They are Wyze-derived Roku BC1000X / RK_BA19C hardware controlled by a custom MQTT bridge daemon that translates HA light commands into encrypted HTTP requests on TCP 88. If you are debugging bulb behavior and reach for the Z2M UI, you are looking at the wrong system.

## Data flow

```
HA UI / API
  ↓ publish JSON to roku/light/<mac>/set (schema=json, optimistic)
mosquitto 10.0.30.10:1883
  ACL: home-assistant rw homeassistant/#, rw roku/#
  ACL: roku-bridge   rw homeassistant/#, rw roku/#
  ↓ subscribe
roku-bridge daemon
  systemd unit on adguard-netbird-01, runs as user roku-bridge
  source: flake/modules/adguard-netbird/roku-bridge.py (vendored pin)
  deployed: /nix/store/<hash>-roku-bridge/bin/roku-bridge
  ↓ AES-CBC encrypt + POST http://<bulb-ip>:88/device_request
Bulb (each on 10.0.20.x)
```

After each command the bridge publishes optimistic state to `roku/light/<mac>/state`. HA reads it and updates the UI. Bulbs do **not** report state back to HA — every state value in HA is what HA last sent, not what the bulb is currently doing. Verify physical behavior by looking at the bulb or by reading the bridge log, never by trusting the HA UI alone.

## PIDs

- `P3` — power, `0` or `1`
- `P1501` — brightness, `1`–`100` (percent)
- `P1502` — color temperature, `1800`–`6500` (kelvin)
- `P1507` — RGB, six uppercase hex chars (`FF0000` = red)

The MQTT JSON light command translates as:

| HA payload field | Bridge action |
| --- | --- |
| `state: "OFF"` | early-return P3=0 |
| `state: "ON"` | append P3=1 |
| `color_temp: <mireds>` (takes precedence over RGB) | append P1502=kelvin |
| `color: {r, g, b}` **or** `rgb_color: [r, g, b]` | append P1507=RRGGBB |
| `brightness: <0-255>` | append P1501=pct(%) |

Both the modern `color: {r, g, b}` schema and the legacy `rgb_color: [r, g, b]` schema are accepted. `color_temp` wins over both when present.

## Why both schemas

HA's MQTT JSON light integration drifted from `rgb_color: [r, g, b]` (flat list) to `color: {r, g, b}` (nested object). The bridge originally only matched the legacy form, so color commands silently fell through and bulbs never received `P1507`; the UI updated optimistically but the physical lights stayed put. The bridge now handles both — see commit `953fe41 fix(roku-bridge): handle modern HA MQTT JSON light color schema`. If you touch `ha_to_plist` in the future, keep both branches.

## Files

- `flake/modules/adguard-netbird/roku-bridge.nix` — systemd unit, sops-nix secrets, and bridge user; loads the pinned script below. `mosquitto.nix` in the same directory sets up the broker user/ACL.
- `flake/modules/adguard-netbird/roku-bridge.py` — bridge Python vendored from `github.com/JEFF7712/roku-bulb-local@7b71741` (`scripts/bridge.py`); canonical source for the deployed closure. Re-pin by copying the file and updating the rev in `roku-bridge.nix` (`tests/test_roku_bridge_contract.py` enforces the hash).
- `/home/rupan/projects/roku-bulb-local/scripts/local_set.py` — single-PID tester, useful for bypassing HA and the bridge entirely.
- `/home/rupan/projects/roku-bulb-local/tests/test_bridge.py` — unit tests for `ha_to_plist` and `commanded_state`.
- `/home/rupan/projects/roku-bulb-local/docs/local-http-api.md` — full protocol reference (encryption, pids, OUI checks, crash warning about nested-object `characteristics`).
- `/home/rupan/projects/roku-bulb-local/docs/bulb-inventory.md` — bulb MAC/IP/`enr` inventory (sensitive bits live in gitignored `captures/`).

## Bedroom music mode (isolated LedFx on nas-01)

The bedroom runs its **own** LedFx instance, on `nas-01`, and is deliberately
isolated from shared spaces. Nothing in the living room can reach bedroom
state, and the bedroom cannot reach living-room state.

```
Shairport Sync on nas-01 (Music Assistant bedroom output)
  ↓ Bluetooth Bose Flex 2 (direct playback, no delay)
  ├─ monitor bluez_output.E4_58_BC_10_CA_C9.1.monitor → LedFx instance
  └─ pw-record → bedroom-audio-fft → LED matrix display (DDP/FFT)
LedFx instance on nas-01 (virtuals bedroom-matrix-2d, 2D effects, and
bedroom-led-strip, both set per track by music_director's bedroom zone)
  ├─ DDP to LED Matrix (10.0.40.15:4048)
  └─ DDP to the bedroom WLED strip (10.0.20.114)
```

Since 2026-11-30 Bedroom Music Mode works like the shared spaces' (album
colours, genre effects, per-light toggles): see "Bedroom" in
[Shared music mode](shared-music-mode.md). The desk and floor lamps take one
shade per track through Home Assistant, not per-frame frames.

### Audio tap requirements on nas-01

The effect only produces colour if LedFx can capture the Bluetooth sink
monitor. Four things had to be true, and each one failed silently:

- **Pulse protocol module loaded.** `services.pipewire.pulse.enable` only starts
  the socket unit; it ships no configuration, so the daemon ran on compiled-in
  defaults and refused every Pulse client. The module is requested through
  `services.pipewire.extraConfig.pipewire-pulse` in `flake/modules/nas-base.nix`.
- **`/run/pulse` owned by `pipewire`.** The socket unit creates it `root:root`,
  but `pipewire-pulse` runs as the `pipewire` user and could not write its pid
  file, so the server never listened. A tmpfiles rule in `flake/modules/nas-base.nix`
  hands the directory to `pipewire`.
- **Socket reachable from the container.** The socket is mode `0660
  pipewire:pipewire` and the image runs as uid 1000, so the container needs
  `--group-add ${users.groups.pipewire.gid}` or it sees "Connection refused".
- **ALSA pulse PCM defined.** The image ships
  `libasound_module_pcm_pulse.so` but not pulseaudio's ALSA snippet, so
  `/usr/share/alsa/alsa.conf.d` is empty and ALSA defines no pulse PCM.
  PortAudio then enumerates only a silent `default`, LedFx opens it, receives
  nothing, and the effect deactivates within ~300ms. `flake/modules/ledfx-bedroom.nix`
  mounts an `asound.conf` that defines `pcm.pulse`; PortAudio then lists
  `pulse` and `default`, both of which carry the monitor.

`audio.min_volume` is `0.02` on this instance, not the `0.2` default. On this
source the computed level stays under `0.2`, so the effect renders pure black
(`P1507 000000` at the bridge) while still streaming. Lowering it produces the
expected cycling palette. The shared instance keeps the default because its USB
tap reports a higher level. LedFx once rewrote it to `0.2` on its own (found
2026-12-01), so the unit's prepare step now sets it in `config.json` before
every start (`homelab.ledfxBedroom.audioMinVolume`); a value changed in the UI
lasts only until the next restart.

Shairport Sync streams directly to the Bose Bluetooth sink without
any artificial audio delay. LedFx listens to the Bluetooth sink's monitor,
and `bedroom-audio-fft.service` streams real-time frequency analysis to the
LED matrix display. Other Pulse clients, including the Wyoming satellite, keep
their normal default route.

Two things that look like faults but are not. A Bluetooth sink with no
`PipeWire:Interface:Card` and `device.profile: None` is normal here: the A2DP
profile is not negotiated until a client streams, and audio plays regardless, so
do not read those as a dead Bluetooth path. And the Bose syncs its own volume
back over AVRCP, so the sink volume tracks the speaker's hardware buttons
rather than anything configured in the flake.

Diagnose with `parecord`/`pactl` inside the container before suspecting LedFx:
if the monitor captures real audio but nothing reaches the relay, the gap is in
the virtual, not the audio path.

Why a second instance rather than sharing the one on homelab-05: LedFx can
only analyse audio that reaches the host it runs on. The bedroom speaker is
Bluetooth attached to `nas-01`, so the audio physically exists there;
homelab-05's local tap never sees it. Running the instance next to the audio
is what makes the effect work at all.

Isolation is enforced in three places, all covered by
`tests/test_ledfx_bedroom_isolation.py`:

- **Deployment**: `flake/modules/ledfx-bedroom.nix` is imported only by
  `flake/hosts/nas-01`, never by a shared-spaces host.
- **REST**: separate `ledfx_bedroom_*` rest commands in
  `home-assistant/core/configuration.yaml` point at `10.0.30.20`, while the
  shared `ledfx_*` commands stay on `10.0.30.15`. The NAS API port is opened
  only to the k3s nodes.
- **Content**: the bedroom automations reference only bedroom lights and only
  the bedroom rest commands; the shared Govee automation references only shared
  lights. Each LedFx instance holds its own devices, virtuals, and scenes, and
  the relay is a dumb transport with no shared state between paths.

Deployment: the `deploy-nas-ledfx-bedroom` Woodpecker operation writes a podman authfile built from the
existing read-only `node` registry credential (the same account the k3s nodes
use, so no new secret exists), activates nas-01, and asserts the API answers.
The image is digest-pinned to the same build as the shared instance, and the
container graph lives under `/var/lib/ledfx-bedroom` inside `/persist`,
because the root filesystem is tmpfs and an unpinned image would otherwise be
re-pulled on every boot.

Two LedFx quirks the relay has to absorb, both learned by watching a live
frame stream rather than the docs:

- **Frames are normalized floats, not 0-255.** The docs describe `All_To_One` as
  `[[R, G, B], ...]`, but the device emits values in `0.0-1.0`. Casting them to
  int truncates every channel below 1.0 to zero, so the effect renders as a
  solid black frame and the bulbs never light. The relay rescales a frame only
  when it is float-typed and entirely within `0.0-1.0`.
- **Color and brightness are separate bulb properties.** LedFx sends color
  only, so a color-only command leaves brightness wherever it was and a dark
  frame renders as "on but invisible". The relay splits each frame into a
  level and a hue: `brightness` carries the frame intensity, and the color is
  normalized so its brightest channel is full. The result reproduces the
  intended RGB instead of squaring it with the level.

Pixel order is desk, floor and must match the LedFx group-virtual
segment order. Slugs (`7C67AB0A83AB`, `7C67AB1623B7`) are
MAC-derived topic fragments, already visible as retained discovery topics,
so they live in the plain store config in `ledfx-roku-bridge.nix`. The relay
reuses the `roku-bridge` broker credential, so no new mosquitto user or
secret was needed. The firewall allows UDP 9000 from homelab-05 and nas-01
(`10.0.30.15` and `.20`); see
`flake/modules/adguard-netbird-appliance.nix`.
The 2 bedroom Roku lamp entities are excluded from the HA recorder because music
mode used to stream per-frame optimistic state over MQTT.

Live LedFx objects on the **nas-01** instance (`http://10.0.30.20:8888`),
persisted in `/var/lib/ledfx-bedroom/config` (observed 2026-11-30):

- device `bedroom-osc` (type `osc`, `10.0.30.10:9000`, 2 pixels, `/bedroom`):
  no virtual uses it any more; the per-frame lamp path is idle
- device `bedroom-matrix` (DDP, `10.0.40.15`, 4096 pixels) and its
  virtual `bedroom-matrix-2d` (`equalizer2d`)
- device and virtual `bedroom-led-strip` (`wled`, DDP, `10.0.20.114`,
  91 pixels, one segment 0-90), created 2026-11-30 with
  `POST /api/devices` and `{"id": "bedroom-led-strip", "type": "wled",
  "config": {..., "sync_mode": "DDP"}}` copied from the kitchen strip's
- scene `bedroom-music-mode`: activates `bedroom-matrix-2d` only; unused
  since music_director drives the matrix (2026-12-07)

The shared-spaces instance on homelab-05 (`http://10.0.30.15:8888`) drives
only the living room WLED strip (virtual `living-room-led-strip`), set per
track by the `music_director` integration. Shared bulbs are owned by Home
Assistant's `shared_music_mode` automation and `shared_music_area` script;
see [Shared music mode](shared-music-mode.md).

The obsolete `ledfx-zigbee-bridge` has been removed from the gateway, along
with its UDP 9001 firewall allowance. Its LedFx `music-mode-bulbs` virtual was
also deactivated with `PUT /api/virtuals/music-mode-bulbs` and
`{"active": false}`, which saves the inactive state across restarts. The old
virtual and scene are retained as inactive configuration; do not reactivate
or reconnect them to shared bulbs. An active old virtual used to publish
Zigbee `state: ON` commands independently of the HA toggle, causing lights
to turn back on and share a colour even with Music Mode off.

To verify retirement, check that the gateway has no running
`ledfx-zigbee-bridge.service`, the LedFx virtual is inactive and
`shared-osc` is not streaming, then turn off a shared bulb in HA and confirm
it stays off. The bedroom's separate OSC relay on UDP 9000 remains active.
For rollback, revert the gateway source change and deploy it through the
fleet workflow. Reactivate the old virtual only when deliberately restoring
the legacy music-lighting behaviour; doing so restores the competing writer.

API gotchas, learned live: create devices with `POST /api/devices` **with**
`id`; create virtuals/scenes with `POST` **without** `id` (the id slugifies
from `name`); set virtual segments with `POST /api/virtuals/<id>`
`{"segments": [...]}` (`PUT` on that path only toggles `active`, and
`POST /api/virtuals` with an `id` only updates `config`). Recovery is
`DELETE /api/devices/bedroom-osc`, `DELETE /api/virtuals/bedroom-music-mode-bulbs`,
`DELETE /api/scenes/bedroom-music-mode`.

Two traps cost the most time here:

- **A music virtual with no segments renders nothing.** It still reports
  `active: true`, and the effect still activates, but the frames go nowhere and
  the effect deactivates within a few hundred milliseconds. Re-assert the
  segments after any virtual rebuild and confirm
  `GET /api/virtuals` shows a non-empty `segments` list.
- **`streaming` is reported on the device virtual, not the music virtual.**
  A healthy music-mode run looks like `music-mode-bulbs` `active: true,
  streaming: false` while each device virtual shows `streaming: true`. Reading
  `streaming` off the music virtual makes a working setup look broken.

The `virtuals` list on a device is derived: one entry per segment referencing
it. A music virtual with two segments on one device therefore lists that device
twice, which is expected and not a duplicate-registration bug.

## Retired Roku light strip

The bedroom also had a Roku LS1016X light strip (`7C67AB2A0505`). A firmware
update (1.2.1.13) closed its LAN port-88 server, so it ran on a separate
`roku-cloud-bridge` that drove it through the Roku cloud. A WLED strip in the
bedroom replaced it on 2026-11-30, and the cloud bridge, its unit and its
`roku-cloud-bulbs` and `roku-cloud-cookies` secrets were removed from the host. The local
bridge serves only the desk and floor lamps; do not add another bridge that
answers the same `roku/light/<slug>/set` topics, because two writers on one
bulb flap its optimistic state.

In Home Assistant, `light.bedroom_led_strip` (the WLED strip) took the old
`light.light_strip_light_strip`'s place in the bedroom scenes, scripts,
automations, Adaptive Lighting and the `light.bedroom_roku_lights` group,
which keeps its entity ID for Jarvis and is named "Bedroom Lights".

## Debug commands

```bash
ssh adguard-netbird-01 'sudo journalctl -u roku-bridge -n 40 --no-pager'
ssh adguard-netbird-01 'systemctl show roku-bridge.service -p ExecStart -p EnvironmentFiles'
```

For MQTT inspection, use the appliance and the current unit's Python environment.
Its root-readable broker file is `/run/secrets/rendered/roku-bridge-mqtt.env`,
rendered by sops-nix; the former `/var/lib/roku-bridge/mqtt.env` path is retired.
Load it in-process and subscribe only to the affected `roku/light/<slug>/#`
topics; never print the password or dump unrelated topics. The broker accepts
k3s nodes and the explicitly allowlisted switch at `10.0.20.120`; check the
actual firewall in `flake/modules/adguard-netbird-appliance.nix` when testing
from another client.

Direct encrypted bulb probes belong to the `JEFF7712/roku-bulb-local` producer
repository and need its private bulb inventory. Do not infer a developer
checkout path or copy `enr` values into command arguments or task logs.

## Deploy and recovery

- Permanent changes go through `just ship` and the fleet deployment workflow; scoped recovery uses the [host deployment runbook](nixos-host-deployment.md). The bridge script is baked into `/nix/store/<hash>-roku-bridge/bin/roku-bridge` and the systemd unit points directly at it.
- Emergency / hot-fix path: copy `bridge.py` to `/var/lib/roku-bridge/bridge.py` on the appliance and add a runtime drop-in at `/run/systemd/system/roku-bridge.service.d/override.conf` that overrides `ExecStart` to point at the writable copy. A `systemctl daemon-reload` reloads that drop-in; it remains active until removed or the host reboots, so this is for short-term unblocks only — always follow with a real `nixos-rebuild` so the closure catches up.
- See `docs/gotchas/nix-heredoc-indentation.md` for the indentation pitfall that crashed the bridge during one fix and required exactly this hot-fix dance.
