# Jarvis voice runbook

## Status: disabled (2026-12-06)

Jarvis is switched off and the QuadCast microphone is unplugged from
`homelab-05`. Everything below describes the stack as it runs when enabled.
What is off, and the single switch for each:

- Voice workloads: the `patches` entry in `gitops/voice/kustomization.yaml`
  scales every Deployment in the `voice` namespace to zero. Services, the
  ExternalSecret, the configmaps and the `ollama-models`/`whisper-models` PVCs
  stay, so nothing needs re-downloading.
- Alerts: `kube-prometheus-stack/jarvis-rules.yaml` is commented out of
  `gitops/observability/kustomization.yaml`. The Grafana dashboard stays.
- Microphone setup on `homelab-05`: `jarvisMicrophone = false` in
  `flake/hosts/homelab-05/default.nix` drops `satellite-alsa-restore.service`
  and its QuadCast udev rule. The WirePlumber QuadCast priority rules stay and
  match nothing.
- HA: `jarvis_satellite_watchdog.yaml` watches only the soundbar
  (`media_player.homelab_05_speaker`). The voice config entries
  (ESPHome `Homelab 05 Satellite`, Wyoming `faster-whisper` and
  `chatterbox-turbo`) stay enabled and show unavailable. Disabling them would
  disable their entities and conflict with `entities.yaml` on the next HA
  deploy.

Still running on purpose: the kiosk face and `jarvis-spectrum` (music
visualizer), Sendspin music to the soundbar, the bedroom Wyoming satellite on
`nas-01` (output-only, used for media), and the HA intents, custom sentences
and `jarvis_jev` conversation agent, which need a voice turn to do anything.

To re-enable: plug the QuadCast in, set `jarvisMicrophone = true`, delete the
replica patch, restore `jarvis-rules.yaml`, re-add
`assist_satellite.homelab_05_satellite_assist_satellite` to the watchdog,
and ship (it routes the `homelab-05` fleet deploy). Then run the acceptance in
"Current signal chain" below.

## Scope and ownership

Jarvis is the Homelab voice assistant. The container stack is owned by Flux
(`gitops/voice/`, deployed via `gitops/clusters/homelab-01/voice.yaml`). The
kiosk face is owned by NixOS (`flake/hosts/homelab-05/default.nix` plus
`flake/modules/kiosk.nix`) and served as HA local media
(`home-assistant/www/jarvis/`). The HA-side routing (Wyoming servers, Assist
pipeline, conversation agent, exposed entities) is UI-managed config-entry
state, which this repo treats as `observe-only`; the required settings are
recorded here so a rebuild restores them exactly.

## Current signal chain (display-only replies)

QuadCast microphone on `homelab-05` -> Linux Voice Assistant satellite ->
Home Assistant Assist -> stable STT gateway (`wyoming-whisper.voice:10300`)
-> Nemotron on `homelab-04` (including speaker identification) -> local
intents / Jev Router / configured conversation fallback -> display bridge
(`wyoming-chatterbox.voice:10201`) -> `sensor.jarvis_response` -> face.

Chatterbox, Piper, the TTS gateway, and Groq STT fallback are removed from
Flux. Nemotron is the only STT backend. Recognition is unavailable if it fails.
The old TTS Service name and `jarvis` voice identity are retained solely for
HA pipeline compatibility. The display bridge performs no synthesis: it writes
reply text into the response sensor's `text` attribute using the existing
Jarvis HA credential, then returns 50ms of silent PCM to complete the satellite
turn. Failed publication returns a Wyoming error rather than invisible success.
The satellite also forwards every TTS-start text event to the bridge on port
10202, so HA audio-cache hits still refresh the display.
The satellite runs with `JARVIS_TEXT_ONLY=1`, suppressing even previously cached
spoken replies. Wake chimes, timers and music remain separate audio paths.
No UI-managed pipeline edits are needed. Music playback still uses the soundbar.

The face subscribes to the response sensor along with its three existing
entities. It renders plain text and scrolls long replies. Each reply clears
20 seconds after publication, including when the face reconnects during that
window. The kiosk adopts new face versions through config polling.

Model caches and encrypted Groq credentials are retained for recovery; this
change does not delete persistent data or revoke an external API key. Roll back
by reverting the integration commit through Git/Flux. Historical TTS and Groq
procedures below describe the retired stack and are not current deployment steps.

Acceptance: confirm removed deployments are absent, Nemotron and the satellite
are Ready, send a non-actuating request through Assist, and check that the face
receives the same text via `sensor.jarvis_response`. The Python display bridge
returns silence only; no cloud or local speech synthesis is called.

## Native STT image ownership

Nemotron uses the first-party `apps/jarvis-nemotron` image, pinned by its
registry digest in `gitops/voice/stt-nemotron.yaml`. The image owns Python code
and `/opt/nemo/lib64`; do not mount host libraries or a code ConfigMap over
these paths. Model weights, speaker profiles, and the speaker-ID model remain
external read-only inputs. Keep the image's entrypoint and library search path.

The current build source is `services/voice-supply/Dockerfile.nemotron` and
`scripts/voice/build_image.py`. NeMo and ggml revisions, the complete Nix SDK
and Python wheels are pinned by the manifests in `services/voice-supply/`.
Run the protected manual `native-asr-publish` Woodpecker operation from successful
validation of current main. The protected CI job reaches the builder on
`homelab-04` directly over SSH with its pinned host key. It builds from retained
inputs without networking or
build cache, checks a Docker GPU corpus, and publishes a candidate. A k3s GPU Job
using the production NVIDIA runtime must pass before final release tagging.
Promotion remains a separate protected GitOps PR. Follow
`services/voice-supply/README.md` for the retained inputs and offline build recipe.
Publish only with the `publisher-jarvis-nemotron` identity. The protected file variable
`REGISTRY_JARVIS_PUBLISHER_AUTH_FILE` supplies that identity; the manual
`provision_jarvis_publisher` CI job provisions its initial policy and credential.
It compares existing policy before mutation and retains protected rollback
files on the NAS. Keep `REGISTRY_HTPASSWD_FILE` synchronized after provisioning.

The accepted 2026-10-14 release is `0.0.1001700`, digest
`sha256:1133a10e4cea066a025633fd419b76390fef4d0d9bfc685c37c17a1b98208f8d`,
from Forgejo source `abd32b8d5e40271e46487774fcff41f50b1b212c`.
Pipeline 1700 completed cold offline compilation and Docker GPU verification,
then failed on a registry layer commit response timeout. An operator retried
publication of the existing image without rebuilding. The resulting exact digest
passed `voice/native-asr-proof-1700` under k3s before the final release and
retention tags were created. Pipeline 1700 remains failed; this release has an
explicit operator continuation, not a successful automatic publication receipt.
The publication receipt and complete build and k3s proof logs are retained in
`native-publication-1700.json`, `native-build-1700.log`, and
`native-k3s-proof-1700.log` in the recovery directory below.

The rejected 2026-10-13 candidate is `offline-20261013-950c451`, built from Forgejo
`950c45139d49d1c7b6372973d8d85ffa48031c10`. Cold compilation produced library
SHA-256 `9e1326253bb97fc89a922bc8fc85b6973db79f330de9f2e8b8cc0df823741192`.
Runtime packaging reused that verified compiler layer after an explicit UV
path correction; it does not constitute a second complete uncached build.
The packaged image passed ABI checks, speaker-ID model/profile loading and a
GPU corpus with two distinct utterances and silence under Docker CDI, all
without networking. Its k3s rollout failed because the legacy NVIDIA runtime
loaded a remaining CUDA driver stub. The production pin was restored to
`3e26b17743cd934ea7b9aea6b3d2c7fc04c809a75f223d60bf2b2fad835fe8fc`.
The candidate and its archive are retained for diagnosis, not accepted deployment
or rollback artifacts. A corrected image requires a k3s runtime probe before
another promotion; Docker CDI acceptance does not cover that integration.
The legacy runtime injects the real driver into its original Nix store path.
The Nix-based image searches `/host-driver`, a read-only mount of the host's
`/run/opengl-driver/lib`. Keep this mount in both the release proof Job and
production Deployment. Mounting it over `/run/opengl-driver` inside the container
conflicts with links created by the NVIDIA hook. The isolated
`native-asr-driver-fix2-1689` Job verified this contract with actual GPU recognition.
The original ambiguous "Independent model recovery succeeds." recording is
retained as a diagnostic: both old and new images hear "Moldova" instead of
"model". No recognition labels were rewritten to match observed output.

Publication and recovery receipts are retained under
`/home/rupan/sovereign-recovery/voice/2026-10-13`. Both release and previous
production digests have immutable retention tags. The canonical NAS password
file was repaired to match the existing working protected CI credential;
neither the live verifier nor access-control policy changed.

Read back the destination manifest digest before changing the consumer and
registry lock. A local Docker image ID is not the published manifest digest.
Before replacing the only STT backend, record a working baseline and recovery
image; there is no deployed fallback. After Flux reconciliation, verify native GPU
recognition on `homelab-04`, speaker-ID startup, gateway outcomes, and metrics.
Rollback by reverting the complete integration commit through Git and Flux;
retain the old host library directory until acceptance is complete.

## Canonical entity IDs

Do not rename these without updating `home-assistant/www/jarvis/config.json`
and `home-assistant/www/jarvis/app.js` defaults together:

- `assist_satellite.homelab_05_satellite_assist_satellite`
- `switch.homelab_05_satellite_mute`
- `media_player.homelab_05_speaker`
- `switch.homelab_05_satellite_thinking_sound`
- `number.homelab_05_satellite_mic_volume`
- `select.homelab_05_satellite_wake_word`

`CLIENT_NAME` in `gitops/voice/satellite.yaml` must stay
`Homelab 05 Satellite`. HA derives the entity-ID prefix from it; renaming the
client renames every entity above and breaks the face, the dashboard, and any
automation referencing them.

## HA wiring checklist (UI, observe-only)

1. Wyoming integrations pointing at the in-cluster services:
   `voice-satellite.voice:6053` is the satellite link from HA;
   `wyoming-whisper.voice:10300` for stable STT and
   `wyoming-chatterbox.voice:10201` for the display bridge. HA keeps these
   compatibility identities; the STT gateway currently has only Nemotron.
2. One Assist pipeline with the stable STT gateway and the display bridge
   advertising the compatibility voice `jarvis`,
   and the `Jarvis Jev Router` custom
   conversation agent as the brain. There is no local LLM since Phase 0
   (Ollama removed to free the T1000).
   General conversation delegates to the Google Generative AI fallback
   (wired 2026-09-29, verified live). Set it as the preferred
   pipeline and select it on the
   satellite device.
   The Jarvis conversation prompt file carries the room semantics
   (`home-assistant/conversation/jarvis_prompt.md`, kept in Git for the
   configured cloud fallback):
   downstairs means Living Room plus Kitchen, light commands with no room
   default to all downstairs lights, light color changes default to
   the shared Zigbee bulbs, and music/artist/playlist requests explicitly call
   `script.jarvis_play_media` (`media_content_type` varies: `artist`/`track`/`album`/`playlist`). Bare
   on/off/color light commands (`turn on the lights`, `turn the lights
   to blue`) resolve deterministically to `light.downstairs_lights`
   (Living Room plus Kitchen) through the `JarvisDefaultLights*`
   intents in `home-assistant/custom_sentences/en/jarvis_light_control.yaml`
   and `jarvis_alias.yaml` with `intent_script` handlers in
   `home-assistant/core/configuration.yaml`, so they never reach the
   conversation agent. The canonical
   prompt source is `home-assistant/conversation/jarvis_prompt.md`
   ("Conversation prompt" below); the live copy is UI-managed config-entry
   state, so keep the two in sync on any edit.
   Required conversation-agent settings, in priority order:
   - `Prefer handling commands locally`: ON. Built-in intents answer basic
     light, scene, and state commands without reaching the conversation
     agent. The conversation agent is the fallback for ambiguous,
     multi-step, music, and general questions through the configured Google Generative AI fallback.
   - `Max history messages`: 4. Applies to the cloud fallback;
     follow-ups inside one continued conversation still work.
   - `llm_hass_api`: `assist` for the cloud fallback (omitting
     SmartHQ saves ~1.2k tokens of unused tool schemas).
   The `light.downstairs_lights` group in
   `home-assistant/core/configuration.yaml` is the deterministic backup for
   the room semantics.
3. Terse local replies are enforced in Git, not in the conversation-agent
   prompt: a local
   command never reaches the conversation agent, so the prompt cannot shorten it.
   `home-assistant/custom_sentences/en/jarvis_terse.yaml` overrides the
   built-in action-intent responses (`HassTurnOn`, `HassTurnOff`,
   `HassToggle`, `HassLightSet`) with `Done.` It deploys via the
   `home-assistant-config` ConfigMap
   (`scripts/home_assistant/adapters/core.py` renders every
   `home-assistant/custom_sentences/<lang>/*.yaml` into it under dotted
   `<lang>.<name>` keys, since ConfigMap keys cannot contain slashes, and
   the HA initContainer splits them back into `/config/custom_sentences/`
   on boot). State queries keep their
   dynamic built-in responses; do not override them with static text.
   Extend the override file only after inspecting Assist traces for the
   next most common intents.
   Signature colors live one layer up: the built-in `HassLightSet` handling
   accepts color *names* only (validated by `color_name_to_rgb`), so the
   conversation agent can never emit exact hex and "pink" always lands on CSS pink
   (255, 192, 203). `home-assistant/custom_sentences/en/jarvis_colors.yaml`
   maps phrases like "neon pink" / "hot pink" onto room and plug targets,
   and `intent_script.JarvisSignatureColor` in `configuration.yaml` fires
   `light.turn_on` with hardcoded `rgb_color: [255, 16, 240]`, replying
   `Done.` To add a color: append its phrases to the `jarvis_color` list
   and add a `choose` branch on `{{ jarvis_color }}` in the intent script.
   These requests resolve in the local intent engine, never reaching the
   conversation agent.
4. Expose 15 to 25 conceptual controls to the configured cloud conversation
   fallback, not every raw
   entity. Prefer groups (`light.downstairs_lights`), named lamps actually
   mentioned by voice, climate controls, scenes, music, and the shopping
   list. Diagnostic and status sensors stay available to deterministic local
   queries but do not go into the conversation agent tool schema. Exposure audit 2026-09-17:
   59 down to 37, then cut to 19 managed controls (5 light groups, 4
   plug/sign singles, thermostat plus 2 AC sensors, 3 shared scenes,
   `script.jarvis_play_media`, shopping list, satellite media player,
   stairs light). Dropped: 7 shared-bulb/Roku singles covered by their groups,
   6 bedroom scenes, AC power sensor. Four unregistered entities (sun,
   zone, `sensor.ha_latest_version`, `conversation.home_assistant`) have no
   exposure flag and stay visible; negligible cost.
   Deliberately unexposed: all AC alert internals, Bambu bed/nozzle
   thermometers, AC RSSI/energy-counter sensors, browser_mod screen and
   player, the AC temperature-units selector, the four adaptive-lighting
   control switches (name-collision risk with "turn off all lights"), and
   `switch.zigbee2mqtt_bridge_permit_join` (voice must never open Zigbee
   pairing). Kept AC ambient-temperature, power, and mode sensors for
   "how warm / is it on" queries. When adding devices, expose only the
   control entity, never diagnostic sensors.
   Exposure drift 2026-09-29: effective exposure is 49 entities, well past
   the 19 above, including raw singles, bedroom scenes, AC RSSI/energy
   sensors, and the temperature-units selector this section excludes.
   `script.jarvis_play_media` was re-exposed the same night so the cloud
   fallback can use the designed music path. The rest is left as-is pending
   a re-audit with the bedroom-satellite owner: pruning now could break
   bedroom flows, and every exposed entity widens the cloud tool schema.
5. The kiosk bypass in `configuration.yaml` `trusted_networks` must keep
   `10.0.30.15/32` so an interactive HA login from the kiosk stays
   passwordless. The face websocket itself always needs a long-lived
   token: `homelab.kiosk.haTokenFile`
   (`flake/modules/kiosk.nix`, set on `homelab-05` to the
   `jarvis-kiosk-ha-token` sops-nix secret) holds it, and
   `kiosk-ha-token-seed.service` re-seeds it into the kiosk browser over
   its local DevTools port on every boot. The token is encrypted in
   `secrets/hosts/homelab-05.sops.yaml`; plaintext exists only under
   `/run/secrets` and in the browser profile. To rotate: create a new
   long-lived token in the HA UI, replace `jarvis-kiosk-ha-token` with
   `sops secrets/hosts/homelab-05.sops.yaml`, and ship the change;
   activation restarts `kiosk-ha-token-seed.service`.
6. Satellite audio and VAD tuning (on device `Homelab 05 Satellite`):
   - `select.homelab_05_satellite_finished_speaking_detection`: set to `aggressive`
     (0.25s silence detection vs. 0.7s default).
   - `select.homelab_05_satellite_mic_noise_suppression`: set to `High` (level 3).
   - `number.homelab_05_satellite_mic_volume`: set to `75.0`. At 100% gain, the
     QuadCast S condenser mic saturates room ambient noise, causing Silero VAD to
     treat background hum as ongoing speech until hitting the 10-second STT
     safety timeout. Lowering to 75% with High noise suppression detects the end
     of speech immediately.
7. Music playback (Music Assistant & providers):
   - `script.jarvis_play_media` is exposed to Assist to handle music requests.
   - `home-assistant/automations/jarvis_voice_music_playback.yaml` catches
     play commands before the conversation agent and routes by trigger id: artist phrasings
     ("play some X", "put on X") resolve the artist via search, then start
     an endless artist mix (`music_assistant.play_media`, `radio_mode: true`)
     so playback continues past the first track; song, album, and playlist
     phrasings keep narrower lookups. Individual song requests play immediately
     and continue autoplaying tracks by that artist (`music_assistant.play_media` with `enqueue: replace_next`).
   - Stopping is deterministic and local: `home-assistant/automations/jarvis_music_stop.yaml`
     pauses the satellite speaker on "turn off [the] music", pronoun "turn it off",
     pause, stop, and urgent silence ("shut up", "be quiet"). Never route music
     stop through the conversation agent: on 2026-09-18 "turn off the music" fell to the
     local LLM and
     died on a poisoned chat log while "stop the music" paused in 13 ms.
   - Skipping is deterministic and local: `home-assistant/automations/jarvis_music_skip.yaml`
     advances the satellite speaker on "skip", "skip [this] song", and "next song/track".
     Never route music skip through the conversation agent.
   - Previous and replay track are deterministic and local: `home-assistant/automations/jarvis_music_previous.yaml`
     goes to the previous track or restarts the current track on the satellite speaker.
   - Resuming is deterministic and local: `home-assistant/automations/jarvis_music_resume.yaml`
     resumes or unpauses playback on the satellite speaker.
   - Volume control is deterministic and local: `home-assistant/automations/jarvis_music_volume.yaml`
     handles semantic volume nudges ("turn up/down the volume a bit" -> ±10%,
     "turn it up/down a lot" / "crank it up" -> ±40%, default nudge -> ±10%, mute, unmute,
     numeric target setting "set volume to 50%", and max/min volume).
   - Playback modes are deterministic and local: `home-assistant/automations/jarvis_music_modes.yaml`
     controls shuffle and repeat on the satellite speaker.
   - Track queries are deterministic and local: `JarvisWhatsPlaying` in
     `home-assistant/custom_sentences/en/jarvis_home.yaml` answers "what's playing",
     "what song is this", "what track is this", and "who sings this" directly from speaker state.
   - Play phrasings the sentence triggers miss (no play verb, unusual word
     order) fall through to the Jev Router, which gained a `play_music`
     action on the satellite speaker (`router.py`/`l0.py`/`_execute` call
     `script.jarvis_play_media`). Music is the one Jev action that never
     asks for a device or room: it always targets the default speaker.
   - When the playback automation itself fails, it hands the full utterance
     (`trigger.sentence`) to the Jev Router via `conversation.process`
     (agent `01M3123N8QF2RJ5Z95X7M7K87K`, the Jarvis pipeline engine) for
     a second attempt instead of ending on a canned error. Agents never
     re-run sentence triggers, so this cannot loop. Only if Jev also has
     no reply does the turn fall back to "Could not start playback."
   - "Song by artist" phrasings ("put on Stargazing by Travis Scott") route
     to track search, not the artist mix: the automation maps artist-trigger
     queries containing " by " to `music`, and the script searches "song
     artist" (Spotify ranks the joined query far better than the "by" form),
     preferring results whose title and artist names match both parts.
     Song requests then continue with that artist's radio mix.
   - Provider URI filters must match MA's instance-qualified form
     (`spotify--<id>://...`, not `spotify:...`): a `^spotify:` filter never
     matches, silently disabling platform preference and radio continuation.
   - Template variables in `jarvis_play_media.yaml` render with native types,
     so an all-digit confirm needle (e.g. `library://track/6206` -> `6206`)
     becomes int and `| length` explodes. Every `| length` and `in (...)`
     use on `confirm_needle`/`track_uri`/`artist_uri`/`yt_uri` must pass
     through `| string` first (regression-tested).
   - Platform parameter supports `spotify` (default) and `youtube_music` (`ytmusic`).
   - Music Assistant runs on `homelab-05` host network
     (`gitops/music-assistant/server.yaml`) and routes audio to the satellite speaker.
   - Imported-player reconnect recovery is owned by
     `gitops/music-assistant/runtime/recovery.py`, mounted through a generated
     ConfigMap and installed by the server startup command. Every 30 seconds it
     fetches fresh HA state only for enabled, unavailable imports. Healthy source
     snapshots repair stale availability; missing, unknown, or unavailable sources
     stay unavailable. Reads time out after 15 seconds and retry without restarting
     providers. Provider unload cancels its recovery task. This guards the observed
     2026-11-14 failure where HA restarted, its native satellite recovered, but the
     MA import stayed unavailable until `hass_players` was reloaded.
   - Verify both HA entities and MA availability with
     `python -m scripts.music_assistant_health --wait 60`. For reconnect acceptance,
     restart HA during a maintenance window, wait for its rollout, then run that
     check. Check MA logs for `Home Assistant player recovery enabled` on startup
     and `Recovered stale Home Assistant player` when reconciliation intervenes.
     The startup hook uses the pinned image's Python provider interface; verify
     these checks when upgrading MA, and remove it once upstream guarantees
     reconciliation. Roll back the recovery change through Git/Flux if startup
     fails; the hook never modifies `/data` or stored provider settings.
   - The same startup hook caps MA's queue next/previous debounce at 0.15 s
     (`install_skip_debounce`). Upstream 2.10.4 waits a hardcoded second under
     task id `queue_play_index_<queue>` before starting the chosen track. MA logs
     nothing for this hook. When upgrading MA, confirm `next()`/`previous()` still
     schedule `play_index` through `mass.call_later` with that task id; if not, the
     hook does nothing and skips are slow again.
   - The satellite's music player (`_low_latency_music_player` in
     `gitops/voice/satellite/__main__.py`) runs mpv with a 0.2 s audio buffer and
     a 2 s cache, down from upstream's 0.8 s and 20 s, so skips and pauses are not
     delayed by stale buffered audio. This relies on `homelab-05` keeping its sink
     awake. The TTS player keeps upstream's 0.8 s so short prompts are not clipped.
     `satellite-patch-code` is unhashed: after Flux applies a change, run
     `kubectl -n voice rollout restart deployment/linux-voice-assistant`.
   - Music plays to the soundbar over Sendspin, MA's native protocol:
     `flake/modules/sendspin-player.nix` runs `sendspin daemon` as the kiosk
     user on `homelab-05`, listening on `127.0.0.1:8928`. MA connects to it
     (server-initiated) through the live Sendspin provider setting
     `manual_discovery_ip_addresses = ["ws://127.0.0.1:8928/sendspin"]`, set
     2026-11-19 through `config/providers/save`; MA dials it the moment it
     starts, where a client dialing MA backed off up to 5 minutes after MA
     restarts (measured 4 s from MA start to "Server connected"). If MA ever
     loses that setting the speaker never connects: check
     `config/providers/get {"instance_id": "sendspin"}`. Saving it reloads the
     provider, and MA 2.10.4's Sendspin reload fails before dialing
     (`sendspin/pair_web_player is already registered` in MA logs), so
     restart MA after changing it. MA
     shows it as "Homelab 05 Speaker" (universal player `up25ac6335`, HA entity
     `media_player.homelab_05_speaker`, named "Soundbar"). Jarvis, the face,
     dashboards and the living-room Spotify Connect binding all target it; the
     old HA-relayed `media_player.homelab_05_satellite_media_player_2` ("Satellite
     Relay") is gone: MA 2.11.0 merged that MA player into "Living Room TV" on
     2026-12-22 while the satellite was off, so `scripts.music_assistant_health`
     fails until the relay is imported again. One persistent stream replaces the
     HA `play_media` → satellite mpv path, so skip and pause are applied by MA
     directly. Volume is software (`--hardware-volume false`): MA's slider scales
     only this stream, never the sink Jarvis speaks through. The client identity
     in `/home/kiosk/.config/sendspin-player` is MA's player id and is persisted; losing
     it registers a new player and HA entity. During a voice turn the satellite
     ducks the stream to 50% with `pactl` (`stream_ducker.py`, matched by
     `MUSIC_STREAM_MATCH=sendspin` against the `Sendspin` stream name set in the
     module). Check with `systemctl status sendspin-player` and, from the
     satellite pod, `pactl list sink-inputs`. The module pins `sendspin` 8.0.0 on
     `aiosendspin` 9.1.1. MA 2.11.0 bundles `aiosendspin` 14.0.0 and logs that
     client as "non-compliant" on connect, but plays to it (checked 2026-12-22).
     No `sendspin` release supports 14.x yet; against MA 2.10.4 (9.1.1), the
     nixpkgs `sendspin` 9.1.0 (on 10.x) looped on `HandshakeAbortedError` in
     `journalctl -u sendspin-player` while MA logged nothing. After an MA
     upgrade, check that the soundbar still plays before changing the pin.
   - MA's Wikipedia metadata provider is disabled (live MA setting, changed
     2026-11-17 through `config/providers/save`): it failed every request
     every 30 s.
   - YouTube Music streaming requires a Proof-of-Origin (PO) token server; the
     `pot-provider` companion container (`brainicism/bgutil-ytdlp-pot-provider:1.2.1`)
     runs on `homelab-05` at `http://127.0.0.1:4416`.
   - The face visualizer reacts to the real soundbar output: `jarvis-spectrum`
     (`flake/modules/jarvis-spectrum.nix`, enabled on `homelab-05`) captures the
     SPDIF sink monitor through the kiosk user's PipeWire graph, runs the cava
     FFT, and relays 28 bars at 20 fps over localhost SSE
     (`http://127.0.0.1:2975/spectrum`, health at `/healthz`). The face
     (`home-assistant/www/jarvis/app.js`, `spectrum_url` in `config.json`)
     renders live frames with fast-attack/slow-release smoothing; silence
     renders flat, and a stale or unreachable feed falls back to the
     procedural sines so the kiosk still animates offline.
   - Face deploys ride the HA ConfigMap: `home-assistant/www/<dir>/<file>`
     renders as the `www.<dir>.<file>` key of
     `gitops/home-assistant/config.yaml` (regenerate with
     `python -m scripts.home_assistant validate --sync-gitops`), and the
     `initialize-config` init container copies it to `/config/www/<dir>/`
     before HA starts, so the whole bundle lands at once. A change moves
     `checksum/config`, so Flux restarts HA (about a minute). Bump
     `face_version` in `config.json` with every face change so the kiosk
     reloads. Until 2026-11-20 no pipeline deployed these files and the live
     bundle sat at its 2026-11-03 copy, so the face kept watching the old
     relay player after the Sendspin move. A fresh `?v=` URL fetched before
     the new bundle lands caches the previous bundle under the new version
     and the kiosk shows stale code until the next bump; recover with a
     cache-bypass reload over the kiosk DevTools port (`127.0.0.1:9222` on
     `homelab-05`).
8. Fast local scenes, climate, weather, printer, and routines:
   - Scenes: `JarvisCookingMode` and `JarvisDinnerMode` in `home-assistant/custom_sentences/en/jarvis_home.yaml`
     activate `scene.cooking_bright_kitchen` and `scene.dinner_warm_dim` deterministically.
   - Climate: `home-assistant/automations/jarvis_climate_control.yaml` controls AC on/off
     and relative setpoint changes without hitting the cloud LLM.
   - Weather & rain: `JarvisWeatherQuery` and `JarvisRainQuery` in `home-assistant/custom_sentences/en/jarvis_home.yaml`
     read `weather.forecast_home` locally.
   - 3D printer: `JarvisPrintStatus` reads Bambu Lab A1 print progress and status locally.
   - Routines: `home-assistant/automations/jarvis_routines.yaml` executes "goodnight",
     "leaving", and "good morning" routines deterministically.

## Conversation prompt (canonical)

The canonical prompt source is
`home-assistant/conversation/jarvis_prompt.md`. Paste its fenced text
verbatim into the Jarvis cloud fallback agent config entry. Keep that file and the live
copy in sync on any edit; the live copy is UI-managed config-entry state
with no read API, so behavioral regressions are caught by the live eval
lane (`just jarvis-eval-live`) rather than a state diff.

## Jev semantic command layer

The `jarvis_jev` custom conversation agent is the constrained fallback between
Home Assistant's local intents and the cloud conversation
agent. The preferred Assist pipeline must
keep `Prefer handling commands locally` enabled and select `Jarvis Jev Router`
as its conversation agent. The router delegates only high-confidence general
conversation to the fallback agent, which is the `Google Generative AI`
entry (`conversation.google_ai_conversation`, set in the Jev entry options
as `fallback_agent`, prompt synced verbatim from
`home-assistant/conversation/jarvis_prompt.md`, `llm_hass_api: [assist]`,
verified live 2026-09-29 with "What is the capital of France?" -> "Paris.").

The router sends the unmatched transcript to TypeSafe's hosted API using the
pinned `jev-1.13.0` model. This is a cloud disclosure and is not zero-retention
by default. It sends the full target allowlist as `criteria` (real entity IDs
including `climate.living_room_ac_living_room_ac_thermostat`,
`media_player.homelab_05_speaker`,
`scene.movie_low_living_room`); no entity registry, HA state dump, prompt,
or chat history.
The API key comes from SOPS-managed property `TYPESAFE_API_KEY` through the
`home-assistant-secrets` ExternalSecret and container environment. Never put the
key in the config entry or Git.

Jev selects semantic IDs only. `router.py` owns the closed target and action
allowlists, compatibility checks, exact-number parsing, and confidence gates.
It maps accepted commands to fixed HA entity IDs and services. Jev never emits
an entity ID or service name. The initial automatic thresholds are 0.95 for
reversible controls and 0.98 for climate. The weakest required field wins.
These are conservative starting values and must be calibrated from recorded
distributions before lowering them.

The production decision stack runs the full-string deterministic L0 grammar
before calling hosted Jev. L1 output is advisory until the router independently
finds the selected target and action in the utterance. Color actions also
require the exact supported color, and compound syntax is rejected before any
service call. The release gate replays this same L0 then L1 path, excludes L0
cases from hosted latency, and calculates calibration only for commands the
stack would execute. It does not lower confidence thresholds to improve recall. Only the pinned hosted production model gates release (`--gate-model`, default `jev-1-13-0`); local and research fixtures are scored as advisory and cannot fail the run.

Fail-closed behavior is deliberate, with one exception:

- `play_music` never asks for a device or room; it always targets the
  default satellite speaker, and only an empty query or low confidence
  still clarifies ("Please say what to play.");
- `set_brightness` / `set_temperature` with no usable number use defaults
  instead of clarifying: a dim/brighten/warmer/cooler cue becomes the
  corresponding one-step nudge, a bare light set becomes turn-on at the
  light's own default, and a bare thermostat set uses 72 F
  (`DEFAULT_TEMPERATURE_F`). Digits that fail to parse, number words
  ("seventy"), and two-or-more numbers still clarify, since a value was
  specified but is unreliable;
- medium or low-confidence home commands, unknown targets, pronouns
  without an explicit target, incompatible target/action pairs, and
  malformed numeric arguments perform no action and reply
  `Sorry, I didn't catch that.` (specific guidance is kept only where
  the user can act on it: `Please say what to play.`,
  `Please ask for one action at a time.`, exact-value, color, and
  confirmation prompts);
- compound requests perform no partial action and ask for one action at a time;
- TypeSafe timeout, authentication failure, overload, or malformed output does
  not restore any local-LLM HA control path (there is none since Phase 0);
- only a high-confidence `general_or_conversation` classification delegates to
  the fallback agent with the original conversation context (Google AI;
  replies `General conversation is unavailable` only when delegation is
  rejected or fails).

### Local decision shadow

Every request accepted by the Jev router is also submitted asynchronously to
`local-decision.voice.svc.cluster.local` when `JARVIS_SHADOW_ENABLED=1`
and the shadow deployment is scaled up (currently `replicas: 0` in prod). This shadow path cannot select the HA
route, execute a service, change speech, or delay the hosted Jev response. Only
one local request may be active at a time; another request is skipped rather
than queued behind CPU inference.

The shadow service runs `anthonym21/qwen3-0.6b-rlcd-decision` on the
`homelab-04` CPU. The model is pinned to Hugging Face revision
`b327ec5efb5fdbf8bfafa3b369720ac5f6434b05`; its loader verifies the published
weight hashes. The `eve-rlcd` inference package is pinned to commit
`ce5ebf627058b65acfc41d49e0e334a722a14ba5`, Python dependencies are locked,
and the CPU-only PyTorch wheel leaves the NVIDIA GPU free (Phase 0 removed
Ollama/Qwen; the T1000 is now available for Nemotron and the local
decision-model bench).
The model and runtime cache live under `/persist/voice-models/local-decision`
on `homelab-04`. First startup needs outbound access to GitHub, PyPI, the
PyTorch CPU index, and Hugging Face; steady-state inference is local.

Prometheus scrapes service request, failure, and inference-latency counters at
`/metrics`. Home Assistant logs one `jarvis_shadow` record per completed
comparison with a random request ID, field agreement count, total fields,
overall agreement, and local latency. Logs and metrics never include the
transcript, target, action, or other selected values. The hosted Jev result
remains authoritative until a recorded HA-specific evaluation demonstrates
acceptable accuracy and calibrated thresholds. The current model supports at
most 26 choices per question and is a research checkpoint, not a production
Jev reproduction.

The initial CPU smoke test used about 2.15 GiB RSS, loaded in 2.10 seconds, and
answered a two-choice light-action request in 0.30 seconds on the development
machine. The T600 is intentionally unused: this checkpoint is fp32 and its
published loader does not provide a validated 4-bit path that fits alongside
the existing GPU workload.

Deployment requires three operator steps after the Git change is reviewed and
published: update `TYPESAFE_API_KEY` in `gitops/secrets/homelab-values.sops.yaml` using SOPS,
reconcile Home Assistant through Flux, then add the `Jarvis Jev Router`
integration in HA with an empty fallback agent. Finally, select the router
in the preferred Assist pipeline and re-run
`just jarvis-eval-live`. The local corpus must remain local; Jev-specific
paraphrases must execute one expected action; ambiguous and failure cases must
execute zero actions.

## Conversation lifetime

The Wyoming satellite entity reuses one conversation across wake-word
activations until the chat session expires (verified against the running
HA 2026.9.1 `assist_satellite` code: each run passes the previous
conversation id, so separate "Hey Jarvis" invocations share context).
There is no per-wake reset setting. The `Max history messages: 4` cap applies
to the configured cloud fallback, and the
canonical prompt's pronoun-safety rules force a clarification question when
"it" / "them" has no unambiguous antecedent. Note the `Prompt:` line in HA
debug logs shows the pre-trim history, not what the model received.
Prefer local intent handling for commands that must not depend on context
at all. There is no local model residency to maintain since Phase 0
(Qwen/Ollama removed, KV warmup automation deleted).
Conversation state and decision-model residency are separate.

## Self-talk loop defenses

Current replies are display-only (`JARVIS_TEXT_ONLY=1`), so the old synthesized
reply/speaker/microphone feedback loop is not an active speech-output path.
Music, wake chimes and environmental audio can still reach the microphone.

The transcript sanity guard (`is_garbage_transcript` in
`gitops/voice/voice-id/proxy.py`, covered by `tests/test_transcript_guard.py`)
rejects empty text, repeated-token noise and the narrow observed hallucination
list. It is copied into the native STT image, so guard changes require a rebuild
through the native release workflow. Preserve meaningful lone wake-word and
`Stop.` inputs rather than broadening the denylist indiscriminately.

The disabled `jarvis_satellite_tts_mic_mute` automation records a failed old
experiment: LVA's mute control stopped playback and added chimes, truncating
replies. Do not treat that disabled file as a working capture gate. Historical
synthesis behavior belongs in the [retired speech notes](../research/2026-11-03-retired-voice-synthesis.md).

## Retired speech output

The former Chatterbox/Piper stack and its dated benchmarks are retained in
[historical synthesis notes](../research/2026-11-03-retired-voice-synthesis.md).
Current replies are display-only. The old Service and voice names are compatibility
identities; they do not indicate a running synthesizer. Preserve retained model
files and credentials until their recovery requirements are assessed.

## Satellite health

`gitops/voice/satellite.yaml` gates readiness on a `pgrep -f linux_voice_assistant`
exec check. Do not probe TCP port 6053: `linux-voice-assistant` implements the
single-client ESPHome native protocol where any unauthenticated raw TCP
probe immediately overwrites `state.satellite` and, upon closing, clears it to
`None` (`ha_connected: false`), breaking the HA connection and disabling all
audio processing. Liveness and startup keep the same `pgrep` exec checks.
The HA-level `jarvis_satellite_watchdog.yaml` automation stays as the
higher-level check for HA losing the satellite.

## Pinned images

Voice image digests and source identities belong in the owning manifests under
`gitops/voice/` and `registry/images.lock.json`; use those files for current
pins rather than a second version table here. Native STT publication and retained
supply have additional acceptance gates described above.

After an update, run `just check-changed` and `just fmt-check`; CI runs the full
gate. Re-verify canonical entity IDs after satellite changes. Conversational
Ollama and its warmup job were retired; the Jev router uses the configured cloud
fallback for general conversation. The local decision model is a separate shadow
service, not a replacement conversational backend.

## Model storage

Active model paths are declared beside their consumers:

| Consumer | Host | State under `/persist/voice-models/` |
| --- | --- | --- |
| Native STT (`gitops/voice/stt-nemotron.yaml`) | `homelab-04` | `nemotron`, `whisper` |
| Shadow decision service (`gitops/voice/local-decision.yaml`) | `homelab-04` | `local-decision/models`, `local-decision/runtime` |
| VON (`gitops/voice/von.yaml`) | `homelab-04` | `von/models`, `von/runtime` |

Retired Piper data remains under `piper` on homelab-04; retired Chatterbox data
under `chatterbox/{models,runtime,voices,supply-20261013}` on homelab-05 is
retained for recovery. These consumers are absent from the current Flux resource
list. Their old manifests and [retained voice supply](../../services/voice-supply/README.md)
describe the former runtime, not deployed services.

Native STT requires its model directory. Retained Chatterbox recovery requires
the exact model snapshot, reference voice and hashed wheels before startup;
an empty directory cannot reconstruct them without external recovery inputs.
Confirm independent recovery copies before deleting or moving host state.
Local NVMe avoids a NAS dependency for inference, but is not an independent backup.

## Latency notes

- Measure transcription, routing and display publication separately. There is
  no synthesis phase in the current pipeline and no Groq fallback. Nemotron
  cold starts and remote conversation latency can still delay a reply.
- Keep Assist exposures pruned to limit the cloud fallback's tool schema.

- The face is a Cozmo-style procedural eye engine in
  `home-assistant/www/jarvis/app.js`: expression presets per state (eye
  scale plus upper/lower lids with y/angle/bend, with a right-eye
  asymmetry channel for the confused thinking squint) layered with a
  look assistant (saccades) and a blink assistant (vertical squash),
  all interpolated every animation frame and drawn flat (no glow) on
  `#face-canvas`, with CRT scanlines plus a cached vignette for the
  old-display feel. State colors come from the `#app.state-*` CSS
  variables (`--eye-bg`, `--primary-glow`), overridable per state via
  `face_color_<state>` in `home-assistant/www/jarvis/config.json`.
  Keys 1-6 / click cycle states for visual testing without the pipeline.
  The `music` state blanks the face canvas and shows a DOM overlay
  instead: the media player `entity_picture` (album art, resolved against
  the HA host) on top with a cava-style 28-bar spectrum under it
  (tinted with the dominant album-art color sampled off the loaded image,
  falling back to `--eye-bg`; flat fills only; no audio tap on the kiosk,
  so the bars are layered sines rather than real FFT) and
  `Title - Artist` from the media player attributes in the status label
  (`JARVIS // PLAYING // <track>`). It shows when the satellite media
  player is `playing` while the satellite itself is idle; mute and the
  voice states (`listening`, `processing`, `responding`) keep priority
  over it, so music never masquerades as speaking.
- The face does no canvas shadows or blur, so face rendering should not
  jank the T600; if it does, suspect the pipeline first.
- Face deploys are self-updating. `home-assistant/www/jarvis/` ships in the
  HA ConfigMap and the init container copies it onto the PVC
  (`/config/www/jarvis/`) on every HA start. Bump `face_version` in
  `config.json` with each change. The face polls that file every 60 seconds
  and self-navigates to the new version, bypassing the kiosk browser cache.

## Observability

### Generated topology and drift checks

The non-secret topology report is generated from the Flux manifests and, when
requested, read-only Kubernetes and Home Assistant inspection:

```sh
just voice-topology
just voice-topology-check
```

The report records every voice Deployment and desired replica count, the
ordered STT and TTS gateway backends, Service selectors and targets, live
endpoints, and the Assist pipeline engines. A failed live read is reported as
`unknown`; it is not evidence that a resource was deleted or unhealthy. The
drift check validates the Git-owned invariants only. Deployment uses the task delivery workflow and Flux; live reads remain
separate from offline source checks.

The stable HA targets are `wyoming-whisper.voice:10300` for STT and
`wyoming-chatterbox.voice:10201` for display-only replies. Recover the STT gateway
or display bridge through its owning Flux manifests. Nemotron is the sole STT
backend; if it is unavailable, recognition fails rather than selecting Groq.
Verify the display bridge publishes `sensor.jarvis_response`, including cached
HA replies delivered by the satellite's text-forwarding path.

If the generated report shows HA pipeline drift, inspect the UI-managed
config-entry state and correct the pipeline in HA. Do not silently overwrite
UI-managed state from Git.

`gitops/voice/exporter.yaml` runs `jarvis-exporter`, a dependency-free
Python exporter that holds the HA websocket, tracks satellite state
transitions per turn, and counts `call_service` bus events seen while the
satellite is processing. Scraped via the `jarvis-exporter` ServiceMonitor
into the kube-prometheus-stack Prometheus; visualized by the Jarvis Voice
Grafana dashboard (`grafana-dashboard-jarvis` ConfigMap).
The exporter reaches Home Assistant through a Cilium policy for the `host`,
`remote-node` and `kube-apiserver` entities, restricted to TCP port 8123: HA
uses host networking and can schedule on any node except homelab-05, so
ordinary NetworkPolicy IP blocks do not match its node identity and the
`kube-apiserver` entity alone only covers the control-plane nodes.

Metrics and their exact semantics:

- `jarvis_requests_total{satellite}`: turns that reached idle through responding.
- `jarvis_stt_latency_seconds{satellite}`: listening-phase duration, which is
  utterance time plus transcription. It is not pure STT compute; compare
  turns, not against compute budgets.
- `jarvis_llm_latency_seconds{satellite}`: processing-phase duration.
- `jarvis_tts_latency_seconds{satellite}`: responding-phase duration. The name is
  retained; on the display-only pipeline it does not measure speech synthesis.
- `jarvis_tool_calls_total{satellite}`: service calls on the shared bus
  during processing. Adjacent automations firing mid-turn can inflate this.
- `jarvis_failed_requests_total{satellite,stage}`: turns abandoned from
  processing or responding without ever responding. Listening→idle cancels
  are tracked separately in `jarvis_aborted_requests_total`.
- `jarvis_requests_by_room_total{room}`: completed turns attributed to the
  area of the first targeted entity, else `unknown`.
- `jarvis_turn_speed_class_total{satellite,class}`: completed turns split
  by processing-phase speed, where `class` is `fast` or `slow`. This is a
  latency metric, not a routing label: turns whose processing phase fits
  within `FAST_TURN_MAX_SECONDS` (default `2.0`) count as fast, slower
  turns as slow. Routing ground truth is the `processed_locally` field on
  Assist intent traces, never this series.
- `jarvis_exporter_ha_connected`: 1 while the websocket is authenticated.
- `jarvis_exporter_subscription_state{state}`: active websocket state, with
  `subscribed` required for readiness.
- `jarvis_exporter_reconnects_total`: reconnect attempts (first connect is not
  counted), preserved across websocket reconnects.
- `jarvis_exporter_auth_failures_total`: rejected HA authentication attempts.
- `jarvis_exporter_last_event_age_seconds`: age of the last received websocket
  frame, used to detect a stale subscription.

The exporter liveness probe only proves its process and HTTP loop are alive.
Readiness requires authenticated HA subscriptions. Prometheus should alert
when `jarvis_exporter_ha_connected` is zero, the subscription state is not
`subscribed`, or the last event age is stale.

The exporter needs a Home Assistant long-lived token in SOPS-managed property
`JARVIS_EXPORTER_HA_TOKEN` (consumed via the `homelab-secrets`
ClusterSecretStore). Without it the exporter still serves `/metrics` with
`connected=0`, and the dashboard shows no turns. The exporter source is
`gitops/voice/exporter/exporter.py`; `gitops/voice/kustomization.yaml`
generates the unhashed `jarvis-exporter-code` ConfigMap from it, as it does
`satellite-patch-code` from `gitops/voice/satellite/`.

### Eval loop

`tests/jarvis_voice_eval_corpus.yaml` holds 30 to 80 canonical commands with
their expected routing (`local` vs `llm`), target entities, tools, and replies.
Voice and Jarvis are disabled. The voice unit tests and the automatic Jev
fixture check have been retired. Keep the corpus for optional manual evaluation.

Whenever the model, prompt, Whisper version, or exposures change, run the
corpus live with `just jarvis-eval-live` (`python -m scripts.jarvis_eval`,
`--select <id>` for a subset, `--json` for machine output). The runner
drives `assist_pipeline/run` from the `intent` stage to the `intent` stage
with text input (real pipeline routing, bypassing only wake word and STT;
local-path device actions still execute, so run it when someone is home).
Local cases must route locally with the expected reply and no action outside
`targets`; llm cases must fall through (`processed_locally: false`) and,
with the Google fallback wired, return the cloud reply.
Full cloud-LLM behavior (tool choice, phrasing) stays manual once configured. Keep a smaller acoustic
suite (10 to 20 representative commands) for microphone to Whisper
regressions; intent routing and STT are separate concerns. The manifest file
(`tests/acoustic/manifest.json`) must be committed (labels only; recordings
stay gitignored per `.gitignore`).

## Voice-ID speaker recognition

### Architecture and proxy intercept

Home Assistant Assist consumes Wyoming STT events (`audio-start`, `audio-chunk`,
`audio-stop`), but discards raw audio once transcribed. To achieve speaker-aware
routing and personalization without modifying Home Assistant core:

1. The speaker-ID logic lives in `gitops/voice/voice-id/proxy.py`
   (importable in tests as `scripts.voice_id.proxy` via symlink) and is
   copied byte-for-byte into the `jarvis-nemotron` image as
   `nemotron-bridge/proxy.py`, which the Nemotron bridge imports in process.
   Nemotron is the sole deployed recognizer and owns speaker identification.
2. As the client streams audio, the bridge feeds recognition while buffering
   the 16kHz PCM audio in memory.
3. Upon `audio-stop`, the proxy uses `sherpa-onnx` CAMP++ ONNX model
   (`3dspeaker_speech_campplus_sv_en_voxceleb_16k.onnx`) to compute a 512-dimensional
   speaker embedding vector in ~35ms on CPU.
4. Audio samples shorter than 3.5 seconds are tiled to 3.5s to provide the
   receptive field required by the neural network for high-confidence classification.
5. The embedding is scored via cosine similarity against enrolled profiles
   in `profiles.json` (shipped as SOPS-encrypted Secret `voice-id-profiles`
   in the `voice` namespace, mounted at `/etc/voice-id/profiles.json`; the
   plaintext file stays out of git).
6. If the top score exceeds `threshold` (0.35) and exceeds the runner-up by
   `min_margin` (0.10), the speaker identity is confirmed (`Rupan` or `Sam`).
7. When recognition finishes, the bridge prefixes `speaker <Name>`
   (e.g. `speaker Sam play some Kanye`) before sending it back to Home Assistant.
8. `home-assistant/automations/jarvis_voice_music_playback.yaml` and
   `home-assistant/scripts/jarvis_play_media.yaml` read the speaker identity and route
   music requests directly to Sam's YouTube Music or Rupan's Spotify.

### Speaker enrollment procedure

To add or update speaker voice profiles:
1. Obtain ~20-30s of clear speech in any format (.wav, .m4a, .mp3). Prefer
   far-field samples recorded through the satellite mic itself
   (`pw-record --target=<quadcast-id> --rate=16000 --channels=1`) from the
   usual speaking spot: close-mic enrollment scores poorly against living-room
   audio. Re-enrolling one speaker must keep the others: pass the existing
   enrollment wavs (kept next to the model) for unchanged speakers, since the
   script rewrites the whole file. Keep threshold 0.35 / min_margin 0.10 as
   written by `scripts/voice_id/enroll.py` (a copy under the model volume has
   different defaults; the repo script is authoritative).
2. Convert to 16kHz mono WAV:
   ```sh
   ffmpeg -i user.m4a -ar 16000 -ac 1 /tmp/user.wav
   ```
3. Run the enrollment script inside the voice container or development shell:
   ```sh
   python3 scripts/voice_id/enroll.py \
     --model /persist/voice-models/whisper/voice-id/model.onnx \
     --speaker Rupan /tmp/rupan.wav \
     --speaker Sam /tmp/sam.wav \
     --output /tmp/profiles.json
   ```
4. Fold the result into the tracked SOPS secret (never edit the
   ciphertext by hand; re-encrypt through `sops` so the MAC stays valid):
   ```sh
   export SOPS_AGE_KEY_FILE=$PWD/secrets/keys/flux-age.key
   sops -d gitops/secrets/voice-id-profiles.sops.yaml > /tmp/voice-id.dec.yaml
   python3 - - <<'EOF'
   import sys, base64, yaml
   raw = open('/tmp/profiles.json','rb').read()
   d = yaml.safe_load(open('/tmp/voice-id.dec.yaml'))
   d['data']['profiles.json'] = base64.b64encode(raw).decode()
   yaml.safe_dump(d, open('/tmp/voice-id.dec.yaml','w'))
   EOF
   sops -e --age age1k2vhn663mmw9ancuwm2hfmtfg4xyus9xlvp8rkep4fpvxlqa9gdsms9usl \
     /tmp/voice-id.dec.yaml > gitops/secrets/voice-id-profiles.sops.yaml
   shred -u /tmp/voice-id.dec.yaml /tmp/profiles.json
   ```
   Commit; Flux decrypts via the `secrets` Kustomization and the Nemotron
   pod mounts the new Secret on roll. Never commit plaintext
   `profiles.json`.


## Failure symptoms

- Face stuck on `CONNECT SATELLITE` prompt: kiosk token missing from
  the browser profile. Every reboot wipes it by design (tmpfs root,
  `flake/modules/common-base.nix`): `/home/kiosk` is recreated empty,
  so a fresh Chromium profile has no token until
  `kiosk-ha-token-seed.service` runs. Check
  `systemctl status kiosk-ha-token-seed` on `homelab-05` and confirm
  `/run/secrets/jarvis-kiosk-ha-token` exists (root, mode 400).
  Manual fallback is entering the token once in the kiosk browser.
- Face shows IDLE but never LISTENING: satellite pod not ready or HA Wyoming
  entry pointing at the wrong host. `just status cluster` plus the satellite
  pod events; confirm the HA Wyoming host is `voice-satellite.voice`.
- First turn after deploy is very slow, later turns fine: check Nemotron cold
  start and readiness before tuning routing.
- Recognition fails or loses speaker tags: inspect Nemotron and voice-ID startup.
  There is no deployed Groq fallback.
- Replies do not appear on the face: check display bridge publication errors,
  satellite text forwarding, and the `sensor.jarvis_response` subscription.
- Face state frozen while voice works: HA websocket broken in
`app.js`; use keys 1-6 on the kiosk keyboard to confirm the face itself
still cycles states.
- Mic not detected or satellite in CrashLoopBackOff: verify Pipewire/WirePlumber
  sees the QuadCast on `homelab-05` via `wpctl status`. WirePlumber assigns it
  top priority 3500 (`~alsa_input.*QuadCast.*`), while sink monitor sources are
  lowered to 100. `satellite-alsa-restore.service` unmutes the QuadCast `Mic`
  ALSA control when that card is present. The satellite container
  matches on substring `QuadCast` (first substring hit wins, so if several
  QuadCast nodes appear, confirm the USB source is listed first). For the exact
  Pulse source names the container sees, run it once with `LIST_DEVICES=1`.
- Soundbar loses sound: output runs over the USB SPDIF optical adapter
  (`~alsa_output.usb-.*SPDIF.*`, pinned as default output at WirePlumber
  priority 3000; onboard fallback at 1000, QuadCast headphone jack at 500).
  Optical needs no video clock, so there is no HDMI clock daemon and no ELD
  to repopulate. Check `wpctl status` on `homelab-05` as the kiosk user: the
  default sink (`*`) must be `Soundbar EQ`, playing into `USB SPDIF Adapter
  Analog Stereo` ([soundbar EQ](soundbar-eq.md)). If the adapter
  is missing, reseat USB (card `Adapter` in `/proc/asound/cards`) and confirm
  the soundbar input is set to optical. `satellite-alsa-restore.service`
  unmutes the QuadCast `Mic` ALSA control when that card is present.
- Soundbar volume stays low with HA/MA at maximum: the kiosk user's PipeWire
  sink gain is a separate control. Read it with
  `sudo -u kiosk env XDG_RUNTIME_DIR=/run/user/1001 wpctl get-volume @DEFAULT_AUDIO_SINK@`
  on `homelab-05`. WirePlumber's default 40% slider value applies about -24 dB
  of attenuation before the optical output. With playback stopped and the
  satellite slider low, set the confirmed SPDIF sink to `1.0` using
  `wpctl set-volume <sink-id> 1.0` under the same kiosk environment. The host
  persists `.local/state/wireplumber` for kiosk so route and gain survive reboot.
  Keep listening volume on the satellite and soundbar controls. Obtain permission
  before playback tests, verify a very low satellite volume first, and stop both
  the Spotify source and satellite after the test. Spotify Connect diagnostics
  belong to MA's `spotify_connect` provider; selecting its source without an
  active Spotify session does not reproduce a phone-initiated connection.
