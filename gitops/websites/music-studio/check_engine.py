"""Run in the pinned LedFx container with the Studio directory on PYTHONPATH."""

from tempfile import TemporaryDirectory

import engine
import numpy as np
from director import rules


def check_mapping():
    # A linear ramp catches interpolation, reversal, and off-by-one errors.
    windows = np.repeat(np.arange(52)[:, None], 3, axis=1)
    dining = np.repeat(np.arange(119)[:, None], 3, axis=1)
    counter = np.repeat(np.arange(179)[:, None], 3, axis=1)
    bars = np.arange(480 * 3, dtype=np.uint8).reshape(480, 3)
    frame = engine.physical(windows, dining, counter, bars)
    assert frame.shape == (881, 3)
    assert frame.dtype == np.uint8
    np.testing.assert_array_equal(frame[51:103], windows)
    np.testing.assert_array_equal(frame[103:222], dining)
    np.testing.assert_array_equal(frame[222:401], counter)
    np.testing.assert_array_equal(frame[401:], bars)
    np.testing.assert_allclose(frame[:51, 0], np.linspace(51, 0, 51), atol=1)
    np.testing.assert_array_equal(frame[[0, 50, 51, 102], 0], [51, 0, 0, 51])


def check_effects():
    assert set(rules.EFFECTS) == engine.EFFECTS.keys()
    with TemporaryDirectory() as d:
        s = engine.Session(d)
        cfg = {
            "key": "abc",
            "genre": "House",
            "bpm": 123,
            "mood": 60,
            "energy": 80,
            "section": "",
            "flash": True,
            "power": 70,
            "effects": {p[0]: "auto" for p in engine.PROFILES} | {"bars": "auto"},
            "bars": ["group"] * 4,
        }
        s.configure(cfg)
        assert s.effects["windows"][0] == "blade_power_plus"
        assert s.effects["dining"][0] == "blade_power_plus"
        assert s.effects["counter"][0] == "power"
        assert s.effects["counter"][1]["brightness"] == 0.347
        steady = s.effects["counter"][2]
        rng = np.random.default_rng(3)
        tick = 0
        for name in rules.EFFECTS:
            cfg["effects"]["dining"] = name
            s.configure(cfg)
            assert s.effects["counter"][2] is steady
            peak = 0
            for i in range(160):
                samples = rng.normal(0, 0.13 if i % 30 < 15 else 0.001, 500).astype("f")
                frame = s.render(tick, samples)
                tick += 1
                if i >= 90:
                    peak = max(peak, frame[103:222].max())
            assert peak > 0, name
            assert len(s.area_bytes) == 17
            print(name, peak)
        assert not frame[641:].any()
        assert s.effects["bars"][0] == "blade_power_plus"
        cfg["bars"] = ["group", "off", "gradient", "group"] * 2
        cfg["effects"]["bars"] = "gradient"
        s.configure(cfg)
        for _ in range(100):
            frame = s.render(tick, samples)
            tick += 1
        for i, mode in enumerate(cfg["bars"]):
            assert bool(frame[401 + i * 60 : 461 + i * 60].any()) == (mode != "off")
        cfg["bars"] = ["group"] * 4
        s.configure(cfg)
        assert set(s.effects) == set(cfg["effects"])
        assert s.effects["counter"][2] is steady
        cfg["section"] = "break"
        s.configure(cfg)
        s.render(tick, samples)
        assert s.section == "blackout"
        for _, _, fx in s.effects.values():
            fx._deactivate()


if __name__ == "__main__":
    check_mapping()
    check_effects()
