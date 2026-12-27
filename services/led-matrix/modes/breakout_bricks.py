"""Brick and spark types and the brick layout shared by both Breakout games."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class Brick:
    x: int
    y: int
    w: int
    h: int
    color: tuple[int, int, int]
    alive: bool = True


@dataclass
class Spark:
    x: float
    y: float
    vx: float
    vy: float
    color: tuple[int, int, int]
    life: float = 0.4


ROW_COLORS = [
    (255, 40, 50),  # Red
    (255, 130, 20),  # Orange
    (255, 215, 30),  # Yellow
    (40, 220, 90),  # Green
    (30, 190, 255),  # Cyan
    (220, 50, 200),  # Magenta
]


def brick_layout() -> list[Brick]:
    """Six rows of eight bricks, starting below the top HUD band."""
    bw, bh = 7, 2
    return [
        Brick(x=2 + c_idx * (bw + 1), y=13 + r_idx * 3, w=bw, h=bh, color=color)
        for r_idx, color in enumerate(ROW_COLORS)
        for c_idx in range(8)
    ]
