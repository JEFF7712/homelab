import unittest
from dataclasses import replace

from ha_matrix_streamer import select_active_mode
from ha_source import HomeAssistantSource
from modes import PrintProgressRenderer
from modes.base import (
    PRINT_DONE_HOLD_S,
    HAState,
    PlaybackState,
    PrinterState,
    RenderContext,
)

PREFIX = "a1_03900d642327265"


def sensor(suffix: str) -> str:
    return f"sensor.{PREFIX}_{suffix}"


def make_source() -> HomeAssistantSource:
    source = HomeAssistantSource(
        base_url="http://127.0.0.1:8123",
        token="test-token",
        entity="media_player.spotify_rupan",
        mode_entity="input_select.bedroom_matrix_mode",
        printer_prefix=PREFIX,
    )
    source._connected = True
    return source


def added(entities: dict) -> dict:
    return {"id": 1, "type": "event", "event": {"a": entities}}


def changed(entities: dict) -> dict:
    return {
        "id": 1,
        "type": "event",
        "event": {"c": {e: {"+": diff} for e, diff in entities.items()}},
    }


class PrinterSourceTest(unittest.TestCase):
    def test_parses_bambu_sensors(self) -> None:
        source = make_source()
        source.handle_event(
            added(
                {
                    sensor("print_status"): {"s": "running", "lc": 100.0},
                    sensor("current_stage"): {"s": "printing"},
                    sensor("task_name"): {"s": "LED Strip v2-1-1"},
                    sensor("print_progress"): {"s": "17"},
                    sensor("remaining_time"): {"s": "5.06666666666667"},
                    sensor("current_layer"): {"s": "4"},
                    sensor("total_layer_count"): {"s": "90"},
                    sensor("nozzle_temperature"): {"s": "250"},
                    sensor("bed_temperature"): {"s": "unavailable"},
                }
            )
        )
        printer = source.hub_state().printer
        self.assertEqual(printer.status, "running")
        self.assertEqual(printer.task, "LED Strip v2-1-1")
        self.assertEqual(printer.progress, 17.0)
        self.assertAlmostEqual(printer.remaining_hours or 0, 5.0667, places=3)
        self.assertEqual((printer.layer, printer.total_layers), (4, 90))
        self.assertEqual(printer.nozzle_temp, 250.0)
        self.assertIsNone(printer.bed_temp)
        self.assertTrue(printer.in_progress())

    def test_subscribes_to_printer_sensors_only_when_configured(self) -> None:
        self.assertIn(sensor("print_status"), make_source().printer_entities)
        plain = HomeAssistantSource(
            "http://127.0.0.1:8123", "t", "media_player.spotify_rupan"
        )
        self.assertEqual(plain.printer_entities, {})

    def test_finish_counts_only_after_an_observed_active_status(self) -> None:
        source = make_source()
        # Connecting while the printer already sits on "finish" (for example
        # after an HA restart) must not start a fresh 30-minute hold.
        source.handle_event(added({sensor("print_status"): {"s": "finish", "lc": 5.0}}))
        self.assertIsNone(source.hub_state().printer.finished_at)

        source.handle_event(
            changed({sensor("print_status"): {"s": "prepare", "lc": 10.0}})
        )
        source.handle_event(
            changed({sensor("print_status"): {"s": "running", "lc": 20.0}})
        )
        # A Wi-Fi dropout between running and finish keeps the transition.
        source.handle_event(
            changed({sensor("print_status"): {"s": "offline", "lc": 30.0}})
        )
        source.handle_event(
            changed({sensor("print_status"): {"s": "finish", "lc": 40.0}})
        )
        printer = source.hub_state().printer
        self.assertEqual(printer.status, "finish")
        self.assertEqual(printer.finished_at, 40.0)

        # Attribute-only updates keep the original finish time.
        source.handle_event(changed({sensor("print_status"): {"lu": 50.0}}))
        self.assertEqual(source.hub_state().printer.finished_at, 40.0)

        source.handle_event(
            changed({sensor("print_status"): {"s": "running", "lc": 60.0}})
        )
        self.assertIsNone(source.hub_state().printer.finished_at)


class AutoModeTest(unittest.TestCase):
    now = 10_000.0
    playing = PlaybackState(available=True, playing=True)

    def auto(self, printer: PrinterState, **hub: object) -> str:
        state = replace(HAState(mode="Auto", printer=printer), **hub)
        return select_active_mode(state, self.playing, self.now)

    def test_print_in_progress_takes_over_auto(self) -> None:
        for status in ("prepare", "running", "pause"):
            self.assertEqual(self.auto(PrinterState(status=status)), "3D Print")

    def test_holds_for_thirty_minutes_after_finishing(self) -> None:
        for status in ("finish", "failed"):
            recent = PrinterState(status=status, finished_at=self.now - 60)
            self.assertEqual(self.auto(recent), "3D Print")
            stale = PrinterState(
                status=status, finished_at=self.now - PRINT_DONE_HOLD_S - 1
            )
            self.assertEqual(self.auto(stale), "Spotify")
        self.assertEqual(self.auto(PrinterState(status="finish")), "Spotify")
        self.assertEqual(self.auto(PrinterState(status="idle")), "Spotify")

    def test_music_mode_power_and_explicit_modes_win(self) -> None:
        printing = PrinterState(status="running")
        self.assertEqual(self.auto(printing, music_mode=True), "LedFx")
        self.assertEqual(self.auto(printing, power=False), "Off")
        self.assertEqual(self.auto(printing, mode="Fireworks"), "Fireworks")
        self.assertEqual(
            select_active_mode(HAState(mode="Auto"), PlaybackState(), self.now),
            "Clock & Weather",
        )


class RendererTest(unittest.TestCase):
    def render(self, printer: PrinterState, tick: float = 1.0):
        renderer = PrintProgressRenderer(clock=lambda: 1_000_000.0)
        ctx = RenderContext(
            tick=tick,
            dt=0.05,
            ha_state=HAState(printer=printer),
            spotify_state=PlaybackState(),
            spotify_art=None,
        )
        return renderer.render(ctx, size=64)

    def test_renders_every_status(self) -> None:
        printers = [
            PrinterState(),
            PrinterState(status="idle", nozzle_temp=24),
            PrinterState(status="prepare", stage="auto_bed_leveling"),
            PrinterState(
                status="running",
                task="A very long print job name that cannot fit",
                progress=42,
                remaining_hours=1.5,
                layer=40,
                total_layers=90,
                nozzle_temp=250,
            ),
            PrinterState(status="pause", progress=60),
            PrinterState(status="finish", progress=100, finished_at=999_000.0),
            PrinterState(status="failed", progress=30, finished_at=999_000.0),
        ]
        for printer in printers:
            frame = self.render(printer)
            self.assertEqual(frame.size, (64, 64))
            self.assertIsNotNone(frame.getbbox(), printer)

    def test_part_and_bar_grow_with_progress(self) -> None:
        def lit(progress: float) -> int:
            frame = self.render(PrinterState(status="pause", progress=progress))
            # The build-plate part column and the progress bar rows.
            part = frame.crop((5, 13, 23, 37))
            bar = frame.crop((2, 40, 62, 44))
            return sum(
                1
                for image in (part, bar)
                for pixel in image.getdata()
                if max(pixel) > 60
            )

        self.assertLess(lit(10), lit(50))
        self.assertLess(lit(50), lit(100))

    def test_progress_bar_is_solid_while_running(self) -> None:
        printer = PrinterState(status="running", progress=50)
        bars = [
            self.render(printer, tick=tick).crop((2, 40, 62, 44))
            for tick in (0.0, 0.7, 1.9)
        ]
        self.assertEqual(len({bar.tobytes() for bar in bars}), 1)
        self.assertNotIn((255, 255, 255), bars[0].getdata())

    def test_running_animation_moves(self) -> None:
        printer = PrinterState(status="running", progress=30)
        self.assertNotEqual(
            self.render(printer, tick=0.0).tobytes(),
            self.render(printer, tick=0.4).tobytes(),
        )


if __name__ == "__main__":
    unittest.main()
