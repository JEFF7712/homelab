---
name: wled-controller
description: Add, replace, update or audit a WLED LED-strip controller (Gledopto or any ESP32 WLED board). Use when the user sets up a new WLED strip, asks whether the WLED controllers are up to date or configured the same, wants WLED firmware updated, or a strip shows washed-out colours, the wrong power limit or a factory hostname.
---

# WLED Controller

Settings come from `config/wled/controllers.json`: a shared `baseline` plus one entry per controller (OPNsense `device` key, SOPS `secret` name, its own `settings` and optional `presets`). Settings are dotted `/json/cfg` paths where a number selects a list element. Each preset lists only the fields that must be in that `presets.json` entry; extra fields on the device are fine, and `apply` writes the listed body when the entry is missing or differs. `scripts/wled.py` checks and applies them. Firmware is pinned there by version, asset and sha256. Strip details and why each setting matters: "WLED controller settings" in `docs/runbooks/shared-music-mode.md`.

The agent VM cannot reach the IoT VLAN, so the script runs every request inside the Home Assistant pod (host networking) with `kubectl exec`. Live mutations carry `HOMELAB_AUTHORIZED=1`.

## Audit

`python -m scripts.wled check [name ...]` prints the firmware, every drifting path and every missing or changed preset for each controller, and exits 1 on drift. Passwords are write-only on WLED, so it compares their lengths with the Secret. CI's weekly schedule runs `wled-drift-weekly` (`check --direct` from the infrastructure VLAN, without the Secrets, so no password lengths) and posts drift or an unreachable controller to ntfy `homelab-alerts`; it never writes. A new controller is covered as soon as it is in the config file. A newer upstream release means bumping `firmware` (version, url, asset, sha256 from the GitHub release's asset digest), then `flash` each controller.

## Adding a controller

1. Join it to Wi-Fi: connect to its `WLED-AP` hotspot (factory password `wled1234`), open `4.3.2.1` and enter the `JSR` network. Ask the user for the strip's LED count, chip and supply voltage/amps; these set the LED type, `ledma` and power limit.
2. Network: in `tofu/opnsense/inventory.nix` add a `devices` entry (DHCP reservation on `clients`, hostname `wled-<place>`) and an `infrastructure-allow-<place>-wled` rule to the `wled_ports` alias, copying the kitchen counter's. Run `just tofu-render` to regenerate `tofu/opnsense/main.tf.json`, which the script reads addresses from.
3. Add the controller to `config/wled/controllers.json` with `id.name`, `id.mdns` (same as the DHCP hostname), `def.ps`, `hw.led.total` and `hw.led.ins.0.*`. The `ledma` codes are 55 (5 V WS2812), 35 (eco), 30 (12 V), 255 (WS2815, 12 mA), 15 (fairy) and 0 (custom). Set `maxpwr` at or below about 80% of the supply, and below what the copper carries on a 5 V strip fed from one end. A boot preset (`def.ps` other than 0) needs its body under `presets`, or a factory reset leaves `def.ps` pointing at nothing; leave `on` and `bri` out of it so a reboot does not light the strip.
4. `python -m scripts.wled secret <name>` generates the OTA passcode and AP password, encrypts `gitops/secrets/<secret>.sops.yaml` to the Flux recipient and lists it in the secrets kustomization. It never prints the values; the agent cannot decrypt them afterwards. Creating a Secret needs the user's go-ahead.
5. Ship (`just ship`), with the runbook updated. Flux then creates `home-assistant/<secret>` and the OPNsense apply adds the reservation and rule. Power-cycle or reconnect the controller so it takes the reserved address.
6. `python -m scripts.wled flash <name>` installs the pinned firmware (it verifies the sha256 and restores the light state) and then applies the settings. Run `apply <name> --reboot` to make boot-time settings (name, hostname, LED output, NTP) take effect, then `check <name>` must print `ok`.
7. Home Assistant: the user adds the WLED integration by IP in the UI. Record it as `home-assistant/integrations/wled_<entry>.yaml`, set the device name, area and entity IDs in `home-assistant/registries/`, and wire it into lighting groups and Music Mode (`music_director.strips`, a `music_mode_<strip>` toggle, scripts and dashboards), following PR #2323. LedFx needs a WLED device and its own virtual using DDP.

## Replacing or resetting a controller

A factory reset loses every setting and both passwords. Keep the config entry and Secret, join Wi-Fi (step 1), restore the reservation (update the MAC in `inventory.nix` if the board changed), then run step 6. If the board is OTA-locked with an unknown passcode, only a USB flash or a factory reset recovers it.

## Gotchas

- `/json/cfg` takes OTA fields (`lock`, `lock-wifi`, `aota`, `same-subnet`, the passcode) only while unlocked or with the current passcode; the script sends the Secret's passcode. With `same-subnet` on, uploads from the pod's subnet are refused, so `flash` unlocks first and `apply` locks again.
- `ota.lock-wifi` makes the Wi-Fi settings page answer 401 while OTA is locked. To move a controller to another network, unlock OTA in Security settings with the passcode first, or factory-reset it.
- WLED saves a preset from an API body only with `"o": true` (`preset_save_body`); without it WLED saves the live state instead.
- Colour gamma (`light.gc.col` 2.8) must be on for LedFx colours to look right; realtime gamma (`if.live.no-gc: false`) does nothing without it. Gledopto ships with it off. WLED reports `col` as the gamma value `light.gc.val`, so a board left at the factory 2.2 shows `col` 2.2 however often `col` is set; the baseline sets both.
- Gledopto's factory firmware is their own fork (`repo: GLEDOPTO/WLED`) and lags upstream; the official ESP32 build works on their boards over OTA.
- A WLED reboot turns the strip off (`def.on: false`); `apply --reboot` and `flash` put back the on/brightness/segment state they saw before.
- Renaming in WLED changes the Home Assistant device name only when the device has no `name_by_user`; entity IDs never change.

## Maintaining this skill

Living doc: when a session learns something durable about WLED (a new board, firmware quirk or setting), update this file, `config/wled/controllers.json` and the runbook together. Verify with `python -m unittest tests.test_wled` and `just fmt-check`.
