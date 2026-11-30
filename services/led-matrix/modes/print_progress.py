"""3D print progress mode: a growing part under a sweeping nozzle plus stats."""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from datetime import datetime

from PIL import Image, ImageDraw

from modes.base import ModeRenderer, PrinterState, RenderContext
from modes.text_utils import Color, draw_fitted_text

STATUS_STYLE: dict[str, tuple[str, Color]] = {
    "running": ("PRINTING", (80, 200, 255)),
    "pause": ("PAUSED", (255, 190, 40)),
    "prepare": ("PREPARING", (130, 150, 255)),
    "finish": ("DONE", (80, 230, 120)),
    "failed": ("FAILED", (255, 70, 70)),
}
IDLE_STYLE: tuple[str, Color] = ("IDLE", (120, 130, 150))
FILAMENT = (255, 140, 40)
DIM = (110, 120, 140)

# Build-plate scene on the left: the part grows from the plate upwards.
PART_LEFT, PART_RIGHT = 5, 22
PART_TOP, PLATE_Y = 13, 36


def format_duration(hours: float) -> str:
    minutes = max(0, round(hours * 60))
    if minutes >= 60:
        return f"{minutes // 60}h{minutes % 60:02d}m"
    return f"{minutes}m"


def humanize_stage(stage: str) -> str:
    return stage.replace("_", " ").upper()


class PrintProgressRenderer(ModeRenderer):
    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self.clock = clock

    def render(self, ctx: RenderContext, size: int = 64) -> Image.Image:
        printer = ctx.ha_state.printer
        now = self.clock()
        frame = Image.new("RGB", (size, size), (0, 0, 0))
        draw = ImageDraw.Draw(frame)
        label, color = STATUS_STYLE.get(printer.status, IDLE_STYLE)
        done = printer.status in ("finish", "failed")
        active = printer.in_progress()

        draw_fitted_text(
            draw,
            printer.task or "3D PRINTER",
            (2, 1, size - 2, 9),
            color,
            align="left",
            preferred_size=8,
        )
        self._draw_part(draw, printer, ctx.tick, color)

        if active or printer.status == "finish":
            progress = 100.0 if printer.status == "finish" else printer.progress
            headline = f"{round(progress)}%" if progress is not None else "--%"
        else:
            headline = label
            label = (
                ""
                if done or printer.status == "idle"
                else humanize_stage(printer.status or "no data")
            )
        draw_fitted_text(
            draw, headline, (29, 11, size - 1, 27), color, preferred_size=16
        )
        draw_fitted_text(draw, label, (29, 29, size - 1, 37), color, preferred_size=7)

        self._draw_bar(draw, printer, ctx.tick, color, size)

        if printer.status == "prepare" and printer.stage:
            draw_fitted_text(
                draw,
                humanize_stage(printer.stage),
                (2, 47, size - 2, 55),
                DIM,
                preferred_size=7,
            )
        elif printer.layer is not None and printer.total_layers:
            draw_fitted_text(
                draw,
                f"L{printer.layer}/{printer.total_layers}",
                (2, 47, 38, 55),
                DIM,
                align="left",
                preferred_size=7,
            )
        if printer.nozzle_temp is not None and printer.status != "prepare":
            draw_fitted_text(
                draw,
                f"{round(printer.nozzle_temp)}°",
                (40, 47, size - 2, 55),
                (255, 120, 80),
                align="right",
                preferred_size=7,
            )

        if done and printer.finished_at is not None:
            ago = format_duration((now - printer.finished_at) / 3600)
            draw_fitted_text(
                draw, f"{ago} ago", (2, 56, size - 2, 64), DIM, preferred_size=7
            )
        elif active and printer.remaining_hours is not None:
            draw_fitted_text(
                draw,
                format_duration(printer.remaining_hours),
                (2, 56, 34, 64),
                (230, 230, 240),
                align="left",
                preferred_size=7,
            )
            eta = datetime.fromtimestamp(now + printer.remaining_hours * 3600)
            hour = eta.strftime("%I").lstrip("0") or "12"
            draw_fitted_text(
                draw,
                f"{hour}:{eta:%M}",
                (36, 56, size - 2, 64),
                DIM,
                align="right",
                preferred_size=7,
            )
        return frame

    def _fraction(self, printer: PrinterState) -> float:
        if printer.status == "finish":
            return 1.0
        if printer.progress is None:
            return 0.0
        return max(0.0, min(1.0, printer.progress / 100))

    def _draw_part(
        self,
        draw: ImageDraw.ImageDraw,
        printer: PrinterState,
        tick: float,
        color: Color,
    ) -> None:
        draw.line([(2, PLATE_Y + 1), (25, PLATE_Y + 1)], fill=(70, 75, 90))
        height = PLATE_Y - PART_TOP
        filled = round(height * self._fraction(printer))
        failed = printer.status == "failed"
        for row in range(filled):
            y = PLATE_Y - row
            shade = 1.0 if row % 2 else 0.78
            base = (150, 50, 50) if failed else FILAMENT
            draw.line(
                [(PART_LEFT, y), (PART_RIGHT, y)],
                fill=tuple(round(c * shade) for c in base),
            )
        if printer.status in ("finish", "failed"):
            # Head parked beside the part, clear of the title row, once the job ends.
            self._draw_nozzle(draw, 2, PART_TOP + 5, (90, 95, 110))
            return
        top = PLATE_Y - filled
        if printer.status == "running":
            sweep = (math.sin(tick * 2.4) + 1) / 2
            x = round(PART_LEFT + sweep * (PART_RIGHT - PART_LEFT))
            draw.point((x, top), fill=(255, 230, 160))
            self._draw_nozzle(draw, x, top - 1, (200, 205, 215))
        elif printer.status == "pause":
            mid = (PART_LEFT + PART_RIGHT) // 2
            on = int(tick * 2) % 2 == 0
            self._draw_nozzle(draw, mid, top - 1, color if on else (60, 50, 20))
        elif printer.status == "prepare":
            # Heating glow pulses on the hovering nozzle.
            pulse = (math.sin(tick * 3) + 1) / 2
            glow = (round(120 + 135 * pulse), round(40 + 40 * pulse), 30)
            self._draw_nozzle(draw, (PART_LEFT + PART_RIGHT) // 2, top - 4, glow)

    @staticmethod
    def _draw_nozzle(
        draw: ImageDraw.ImageDraw, x: int, tip_y: int, fill: Color
    ) -> None:
        draw.rectangle((x - 2, tip_y - 5, x + 2, tip_y - 2), fill=fill)
        draw.line([(x, tip_y - 1), (x, tip_y)], fill=fill)

    def _draw_bar(
        self,
        draw: ImageDraw.ImageDraw,
        printer: PrinterState,
        tick: float,
        color: Color,
        size: int,
    ) -> None:
        left, right, top, bottom = 2, size - 3, 40, 43
        draw.rectangle((left, top, right, bottom), fill=(18, 20, 28))
        width = round((right - left + 1) * self._fraction(printer))
        if width <= 0:
            return
        draw.rectangle((left, top, left + width - 1, bottom), fill=color)
        if printer.status == "running":
            # A highlight travels along the filled part of the bar.
            x = left + round((tick * 18) % max(1, width))
            draw.line([(x, top), (x, bottom)], fill=(255, 255, 255))
