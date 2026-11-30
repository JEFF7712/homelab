"""Base definitions for LED Matrix display mode renderers."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

from PIL import Image

PRINT_ACTIVE_STATUSES = frozenset({"prepare", "running", "pause"})
PRINT_DONE_STATUSES = frozenset({"finish", "failed"})
PRINT_DONE_HOLD_S = 30 * 60


@dataclass(frozen=True)
class PrinterState:
    status: str = ""
    stage: str = ""
    task: str = ""
    progress: float | None = None
    remaining_hours: float | None = None
    layer: int | None = None
    total_layers: int | None = None
    nozzle_temp: float | None = None
    bed_temp: float | None = None
    # Wall-clock time the printer left an active status for finish/failed.
    finished_at: float | None = None

    def in_progress(self) -> bool:
        return self.status in PRINT_ACTIVE_STATUSES

    def recently_done(self, now: float) -> bool:
        return (
            self.status in PRINT_DONE_STATUSES
            and self.finished_at is not None
            and now - self.finished_at < PRINT_DONE_HOLD_S
        )

    def showing(self, now: float) -> bool:
        """True while a print runs and for 30 minutes after it ends."""
        return self.in_progress() or self.recently_done(now)


@dataclass(frozen=True)
class HAState:
    connected: bool = False
    power: bool = True
    mode: str = "Auto"
    brightness: float = 0.7
    weather_temp: float = 72.0
    weather_condition: str = "sunny"
    weather_unit: str = "°F"
    music_mode: bool = False
    cycle: bool = True
    fireworks_audio: bool = False
    fireworks_volume: float = 0.25
    fireworks_delay: float = 0.3
    printer: PrinterState = PrinterState()


@dataclass(frozen=True)
class PlaybackState:
    available: bool = False
    playing: bool = False
    title: str = ""
    artist: str = ""
    artwork_url: str = ""
    updated_at: float = 0.0


@dataclass
class RenderContext:
    tick: float
    dt: float
    ha_state: HAState
    spotify_state: PlaybackState
    spotify_art: Image.Image | None
    brightness: float = 0.7
    rotation_speed: float = 45.0


class ModeRenderer(ABC):
    @abstractmethod
    def render(self, ctx: RenderContext, size: int = 64) -> Image.Image:
        """Render a single frame for the mode."""
        ...
