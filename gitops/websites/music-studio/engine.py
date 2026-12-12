"""One LedFx web audio source per session. No devices, network or HA client."""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from ledfx.effects.audio import WEB_AUDIO_CLIENTS, AudioAnalysisSource
from ledfx.effects.bands import BandsAudioEffect
from ledfx.effects.blade_power_plus import BladePowerPlus
from ledfx.effects.energy import EnergyAudioEffect
from ledfx.effects.gradient import TemporalGradientEffect
from ledfx.effects.lava_lamp import Lavalamp
from ledfx.effects.math import interpolate_pixels
from ledfx.effects.melt import Melt
from ledfx.effects.power import PowerAudioEffect
from ledfx.effects.scroll import ScrollAudioEffect
from ledfx.effects.strobe import Strobe
from ledfx.effects.wavelength import WavelengthAudioEffect
from ledfx.events import Events
from ledfx.transitions import Transitions

sys.path.insert(0, str(Path(__file__).with_name("director.zip")))
from director import choreo, palette, rules, sections

EFFECTS = {
    "blade_power_plus": BladePowerPlus,
    "power": PowerAudioEffect,
    "energy": EnergyAudioEffect,
    "bands": BandsAudioEffect,
    "scroll": ScrollAudioEffect,
    "melt": Melt,
    "gradient": TemporalGradientEffect,
    "lava_lamp": Lavalamp,
    "strobe": Strobe,
    "wavelength": WavelengthAudioEffect,
}
# Virtual length, default Auto effect, Music Director brightness gain.
PROFILES = (
    ("windows", 52, "blade_power_plus", 1),
    ("dining", 119, "blade_power_plus", 1),
    ("counter", 179, "power", 0.55),
)
SECTIONS = (sections.NORMAL, sections.QUIET, sections.LOUD, sections.BLACKOUT)


def physical(windows, dining, counter, bars):
    """LedFx copy mapping. Reversal happens after interpolation."""
    return (
        np.concatenate(
            (interpolate_pixels(windows, 51)[::-1], windows, dining, counter, bars)
        )
        .clip(0, 255)
        .astype(np.uint8)
    )


class Session:
    def __init__(self, directory):
        WEB_AUDIO_CLIENTS.add("Studio")
        core = SimpleNamespace(
            config={
                "sendspin_always_on": False,
                "melbanks": {
                    "coeffs_type": "matt_mel",
                    "max_frequencies": [350, 2000, 15000],
                    "samples": 24,
                    "min_frequency": 20,
                    "peak_isolation": 0.4,
                },
            },
            config_dir=directory,
            dev_enabled=lambda: False,
        )
        core.events = Events(core)
        devices = AudioAnalysisSource.query_devices()
        index = next(i for i, d in enumerate(devices) if d.get("client") == "Studio")
        core.audio = AudioAnalysisSource(
            core,
            {
                "audio_device_name": "Studio",
                "audio_device": index,
                "sample_rate": 60,
                "min_volume": 0.2,
                "fft_size": 4096,
                "pitch_method": "yinfft",
                "onset_method": "hfc",
            },
        )
        self.core = core
        self.effects = {}
        self.tracker = sections.SectionTracker()
        self.drops = sections.DropDetector()
        self.tick = -1
        self.flash = -100
        self.transitions = {}
        self.lengths = {}
        self.cover = None
        self.cover_data = ""
        self.prior_key = None
        self.prior_effect = None
        self.fades = {}
        self.label = ""
        self.section = sections.NORMAL

    def configure(self, cfg):
        self.cfg = cfg
        genre = cfg["genre"].lower()
        self.features = rules.Features(
            genres=(genre,),
            bpm=cfg["bpm"],
            energy=cfg["energy"] / 100,
            valence=cfg["mood"] / 100,
        )
        family = rules.classify(self.features)
        if cfg["key"] != self.prior_key:
            self.prior_effect = getattr(self, "track", None)
            self.prior_key = cfg["key"]
        self.track = rules.choose_effect(family, cfg["key"], self.prior_effect)
        self.base = palette.vibe_palette(
            (genre,),
            self.features.energy,
            self.features.valence,
            rules.tempo_level(cfg["bpm"]),
            rules.intensity(self.features, family),
        )
        if cfg.get("art", "") != self.cover_data:
            self.cover_data = cfg["art"]
            rgb = bytes.fromhex(self.cover_data)
            self.cover = (
                palette.extract_palette(list(zip(rgb[::3], rgb[1::3], rgb[2::3])))
                if rgb
                else None
            )
        if self.cover:
            self.base = palette.with_intensity(self.cover, self.base.intensity)
        if cfg.get("color"):
            self.base = palette.named_palette(cfg["color"])
        if cfg.get("testDrop"):
            self.flash = self.tick + 1
        self.apply()

    def apply(self):
        drive = sections.SECTION_DRIVE[self.section]
        p = palette.with_intensity(
            choreo.section_variant(self.base, self.label),
            self.base.intensity + sections.SECTION_INTENSITY[self.section],
        )
        self.colors = palette.triad(p)
        self.area_bytes = np.asarray(
            palette.area_colors(p, 5), dtype=np.uint8
        ).tobytes() + bytes(
            [
                sections.bulb_brightness_pct(self.cfg["power"], self.section),
                palette.neon_sign(p),
            ]
        )
        # One contiguous virtual by default. Overrides replace just one 60-pixel slice.
        bars = self.cfg["bars"]
        profiles = [*PROFILES, ("bars", 60 * len(bars), "blade_power_plus", 1)]
        for i, value in enumerate(bars):
            if value not in ("group", "off"):
                profiles.append((f"bar{i}", 60, value, 1))
        lengths = {k: n for k, n, _, _ in profiles}
        for key, old_length in self.lengths.items():
            if lengths.get(key) != old_length:
                self.effects.pop(key)[2]._deactivate()
                if key in self.fades:
                    self.fades.pop(key)[1]._deactivate()
                del self.transitions[key]
        self.lengths = lengths
        for key, n, default, gain in profiles:
            if key not in self.transitions:
                self.transitions[key] = Transitions(n)
            name = (
                self.cfg["effects"].get(key, "auto")
                if key in ("windows", "dining", "counter", "bars")
                else default
            )
            if name == "auto":
                name = default
            if name == "track":
                name = self.track
            config = rules.effect_config(name, p, self.features, drive)
            config.update(
                brightness=round(
                    self.cfg["power"]
                    / 100
                    * sections.SECTION_BRIGHTNESS[self.section]
                    * gain,
                    3,
                ),
                background_color=palette.to_hex(self.colors[2]),
                background_brightness=0.07 if name == "blade_power_plus" else 0.0,
            )
            if name == "blade_power_plus":
                config.update(
                    frequency_range="Beat", mirror=False, multiplier=0.6 + drive
                )
            elif name == "gradient":
                config.update(mirror=False, gradient_roll=0.8, speed=1.5 + 4 * drive)
            old = self.effects.get(key)
            if old and old[0] == name:
                if old[1] != config:
                    old[2].update_config(config)
                    self.effects[key] = (name, config, old[2])
                continue
            if old:
                if key in self.fades:
                    self.fades.pop(key)[1]._deactivate()
                self.fades[key] = (self.tick, old[2])
            effect = EFFECTS[name](self.core, config)
            effect.activate(
                SimpleNamespace(
                    effective_pixel_count=n,
                    frequency_range=SimpleNamespace(min=20, max=15000),
                    id=key,
                )
            )
            self.effects[key] = (name, config, effect)

    def render(self, tick, samples):
        if self.tick < 0 or tick != self.tick + 1:
            self.tracker.reset(tick / 60)
            self.drops.reset(tick / 60)
            for _, effect in self.fades.values():
                effect._deactivate()
            self.fades.clear()
            self.flash = -100
        self.tick = tick
        self.core.audio._audio_sample_callback(samples, 500, None, None)
        level = float(self.core.audio.melbanks.melbanks_filtered[-1].sum())
        self.tracker.add(level, tick / 60)
        if self.drops.add(level, tick / 60):
            self.flash = tick
        label = self.cfg["section"]
        section = choreo.SECTION_OF_LABEL.get(label, self.tracker.section)
        if section != self.section or label != self.label:
            self.section, self.label = section, label
            self.apply()
        outputs = {}
        for key, (_, config, effect) in self.effects.items():
            effect._render()
            pixels = effect.get_pixels().clip(0, 255)
            if key in self.fades:
                start, old = self.fades[key]
                f = min(1, (tick - start) / 90)
                old._render()
                self.transitions[key].add(pixels, old.get_pixels().clip(0, 255), f)
                if f >= 1:
                    old._deactivate()
                    del self.fades[key]
            if self.cfg["flash"]:
                ramp, hold, fade = (
                    (90, 200, 850) if key == "counter" else (50, 140, 500)
                )
                elapsed = (tick - self.flash) * 1000 / 60
                amount = max(
                    0, min(elapsed / ramp, 1, 1 - (elapsed - ramp - hold) / fade)
                )
                strength = min(
                    0.55 if key == "counter" else 1.0, config["brightness"] * 1.4
                )
                pixels = (
                    pixels * (1 - amount) + np.array(self.colors[2]) * amount * strength
                )
            outputs[key] = pixels
        # Fixed wire size so changing layouts cannot desynchronise the stream.
        bars = np.zeros((480, 3), dtype=np.uint8)
        bars[: len(outputs["bars"])] = outputs["bars"].clip(0, 255)
        for i, value in enumerate(self.cfg["bars"]):
            if value != "group":
                bars[i * 60 : (i + 1) * 60] = (
                    0 if value == "off" else outputs[f"bar{i}"].clip(0, 255)
                )
        return physical(outputs["windows"], outputs["dining"], outputs["counter"], bars)


if __name__ == "__main__":
    # The binary stream has one reply per command. Reserve stdout for it.
    out = sys.stdout.buffer
    sys.stdout = sys.stderr
    session = Session(sys.argv[1])
    out.write(b"R")
    while tag := sys.stdin.buffer.read(1):
        if tag == b"C":
            session.configure(json.loads(sys.stdin.buffer.readline()))
            out.write(b"C")
        elif tag == b"F":
            clock = sys.stdin.buffer.read(4)
            pcm = (
                np.frombuffer(sys.stdin.buffer.read(1000), dtype="<i2").astype(
                    np.float32
                )
                / 32768
            )
            pixels = session.render(int.from_bytes(clock, "little"), pcm)
            out.write(
                clock
                + bytes([SECTIONS.index(session.section)])
                + bytes(np.asarray(session.colors, dtype=np.uint8))
                + pixels.tobytes()
                + session.area_bytes
            )
        else:
            break
