# Soundbar EQ

The living room soundbar plays from the kiosk user's PipeWire graph on
`homelab-05` over the USB SPDIF optical adapter. An adjustable EQ sits in
front of that output and is controlled from Home Assistant.

## Signal chain

```
Sendspin / satellite / Moonlight -> soundbar_eq (default sink, filter-chain)
  -> alsa_output.usb-Generic_USB_SPDIF_Adapter_...analog-stereo -> LG soundbar
```

- `soundbar-eq-filter.service` runs a standalone `pipewire -c` filter-chain
  as the kiosk user, so installing or changing it never restarts the main
  graph. Its sink, `soundbar_eq`, has six biquads: an anti-clipping preamp,
  bass (80 Hz low shelf), low mids (250 Hz), mids (1 kHz), presence (3.5 kHz)
  and treble (10 kHz high shelf). It plays only into the SPDIF node
  (`node.dont-fallback`), never back into itself.
- `soundbar-eq.service` (`flake/modules/soundbar-eq.py`) owns the gains. It
  stores them in `/var/lib/soundbar-eq/state.json` (persisted), publishes
  Home Assistant entities through MQTT discovery on the roku-bridge broker
  user, and writes the gains with `pw-cli set-param`. Every 5 s it checks the
  filter's node id; a new node (filter restart, PipeWire restart) is made the
  default sink at unity volume and gets the stored gains again.
- Boosts are offset by an automatic preamp (the negative of the combined
  curve's peak), so presets never clip. Cuts need no preamp.
- LedFx and the Jarvis spectrum read the SPDIF monitor, so they react to the
  equalized sound.

## Home Assistant

Entities (device "Soundbar EQ", Living Room): `select.soundbar_eq_preset`,
`switch.soundbar_eq_enabled`, `number.soundbar_eq_{bass,low_mid,mid,presence,treble}`
(-12 to +12 dB, 0.5 dB steps) and `sensor.soundbar_eq_response` (preamp in dB;
`frequencies`/`response` attributes draw the curve). The Shared Spaces
dashboard's Soundbar EQ section has the toggle, preset chips, the response
curve and one slider per band.

Presets live in `PRESETS` in `soundbar-eq.py`. Moving a slider sets the preset
to Custom; returning every band to a preset's values selects it again. The
switch bypasses the EQ (all gains 0 dB) without losing the settings.

## Checks

```sh
python -m unittest tests.test_soundbar_eq -v
ssh agent-observer@10.0.30.15 journalctl -u soundbar-eq -u soundbar-eq-filter -n 50
```

If the soundbar is silent, check that `wpctl status` (as kiosk, see
`docs/runbooks/jarvis-voice.md` failure symptoms) shows `Soundbar EQ` as the
default sink and its output linked to the SPDIF adapter. If the adapter's
node name changes, update `homelab.soundbar-eq.outputNode` on `homelab-05`.
The soundbar's own sound mode and bass level (LG remote or app) stack on top
of this EQ; keep them at Standard and 0 so the dashboard is the one control.
