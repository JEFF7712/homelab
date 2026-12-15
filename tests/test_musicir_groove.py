"""Drum grooves and their breaks, on synthetic streams."""

from __future__ import annotations

import unittest

from scripts.musicir import groove, layers

BEAT = 0.5  # 120 BPM, four beats a bar


def grid(bars: int) -> layers.Grid:
    beats = [i * BEAT for i in range(bars * 4)]
    return layers.Grid(
        bpm=120.0,
        beats=beats,
        bars=[
            layers.Bar(
                number=b + 1,
                start=b * 2.0,
                end=b * 2.0 + 2.0,
                first_beat=b * 4,
                beats=4,
            )
            for b in range(bars)
        ],
        meter=4,
        pickup_beats=0,
        irregular=[],
    )


def section(bars: int) -> layers.Section:
    return layers.Section(
        id="S1", label="verse", first_bar=1, last_bar=bars, start=0.0, end=bars * 2.0
    )


def every_beat(
    bars: int, skip: set[float] = frozenset(), jitter: float = 0.03
) -> list[list[float]]:
    return [
        [i * BEAT + (jitter if i % 2 else -jitter), 0.8]
        for i in range(bars * 4)
        if i * BEAT not in skip
    ]


class GrooveTest(unittest.TestCase):
    def test_groove_hits_snap_to_the_grid_and_skips_are_found(self) -> None:
        events = {"kick": every_beat(8, skip={9.0})}
        found = groove.streams([section(8)], grid(8), events)
        times = [t for t, _ in found["kick_groove"]]
        self.assertEqual(len(times), 31)
        self.assertTrue(all(abs(t / BEAT - round(t / BEAT)) < 1e-6 for t in times))
        self.assertEqual([t for t, _ in found["kick_missing"]], [9.0])
        self.assertIn((9.0, "kick skipped"), groove.deviations(found))

    def test_leaked_off_beat_hits_stay_out_of_the_groove(self) -> None:
        stabs = [[t, 1.0] for t in (4.18, 4.29, 4.38)]
        events = {"kick": every_beat(8) + stabs}
        found = groove.streams([section(8)], grid(8), events)
        self.assertNotIn(4.18, [t for t, _ in found["kick_groove"]])
        self.assertEqual(len(found["kick_groove"]), 32)
        # Kick bleed is not a fill: fills come from snares and toms.
        self.assertEqual(found["fill"], [])

    def test_a_snare_roll_off_the_backbeat_is_a_fill(self) -> None:
        backbeat = [[b * 2.0 + o, 0.9] for b in range(8) for o in (0.5, 1.5)]
        roll = [[14.0 + k * 0.125, 0.7] for k in range(1, 4)] + [
            [15.25, 0.7],
            [15.375, 0.7],
        ]
        found = groove.streams([section(8)], grid(8), {"snare": backbeat + roll})
        self.assertEqual([t for t, _ in found["fill"]], [14.125])

    def test_a_late_leaky_hit_near_the_slot_is_not_a_skip(self) -> None:
        # Beat 9.0 has no hit on the slot, only a stab 0.11 s late.
        events = {"kick": every_beat(8, skip={9.0}) + [[9.11, 1.0]]}
        found = groove.streams([section(8)], grid(8), events)
        self.assertEqual(found["kick_missing"], [])

    def test_a_pattern_dense_with_bleed_reports_no_skips(self) -> None:
        bleed = [
            [b * 2.0 + k * 0.125, 0.6]
            for b in range(8)
            for k in range(16)
            if k not in (5, 6) and not (b == 4 and k == 0)
        ]
        found = groove.streams([section(8)], grid(8), {"kick": bleed})
        self.assertEqual(found["kick_missing"], [])

    def test_drum_machine_toms_on_the_grid_are_not_fills(self) -> None:
        toms = [[b * 2.0 + k * 0.125, 0.7] for b in range(8) for k in (12, 13, 14, 15)]
        found = groove.streams([section(8)], grid(8), {"tom": toms})
        self.assertEqual(found["fill"], [])
        # The same run once, off any groove, is a fill.
        found = groove.streams([section(8)], grid(8), {"tom": toms[-4:]})
        self.assertEqual([t for t, _ in found["fill"]], [15.5])

    def test_a_fill_across_a_beat_boundary_is_found(self) -> None:
        backbeat = [[b * 2.0 + o, 0.9] for b in range(8) for o in (0.5, 1.5)]
        roll = [[t, 0.7] for t in (13.81, 13.94, 14.06)]
        found = groove.streams([section(8)], grid(8), {"snare": backbeat + roll})
        self.assertEqual([t for t, _ in found["fill"]], [13.81])

    def test_a_stab_in_both_kick_and_snare_is_not_a_fill(self) -> None:
        backbeat = [[b * 2.0 + o, 0.9] for b in range(8) for o in (0.5, 1.5)]
        stab = [[t, 1.0] for t in (8.07, 8.18, 8.28)]
        events = {"snare": backbeat + stab, "kick": every_beat(8) + stab}
        found = groove.streams([section(8)], grid(8), events)
        self.assertEqual(found["fill"], [])

    def test_a_silent_beat_inside_the_groove_is_a_drum_break(self) -> None:
        events = {
            "kick": every_beat(8, skip={10.0, 10.5}, jitter=0.0),
            "hat": [[i * 0.25, 0.4] for i in range(64) if not 10.0 <= i * 0.25 < 11.0],
        }
        found = groove.streams([section(8)], grid(8), events)
        self.assertEqual([t for t, _ in found["drum_break"]], [10.0])


class TestServiceParity(unittest.TestCase):
    """The service derives bars and sections from the timeline alone; they
    must match the research layers the song documents use."""

    def test_bars_and_section_spans_match_the_research_layers(self) -> None:
        import sys
        from pathlib import Path

        sys.path.insert(
            0, str(Path(__file__).resolve().parents[1] / "services/song-timeline")
        )
        import groove as service

        from tests.test_musicir_layers import song

        timeline, features = song()
        timeline["sections"][0]["end"] = 20.0  # overlapping, as the analyser does
        g = layers.grid(timeline)
        mine = service.grid(timeline)
        self.assertEqual(mine.meter, g.meter)
        self.assertEqual(
            [(b.start, b.end) for b in mine.bars], [(b.start, b.end) for b in g.bars]
        )
        self.assertEqual(
            [(s.first_bar, s.last_bar) for s in service.spans(timeline, mine)],
            [(s.first_bar, s.last_bar) for s in layers.sections(timeline, g, features)],
        )


if __name__ == "__main__":
    unittest.main()
