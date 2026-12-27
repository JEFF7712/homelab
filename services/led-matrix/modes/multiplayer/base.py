from abc import ABC, abstractmethod
from collections.abc import Callable

from PIL import ImageDraw

Particle = tuple[float, float, float, float, tuple[int, int, int], float]


def step_particles(particles: list[Particle], dt: float) -> list[Particle]:
    """Move particles by dt and keep those with life left."""
    return [
        (px + vx * dt, py + vy * dt, vx, vy, color, life - dt)
        for px, py, vx, vy, color, life in particles
        if life - dt > 0
    ]


class MultiplayerGame(ABC):
    """Abstract interface for a multiplayer game engine."""

    def __init__(self, solo_vs_ai: bool = False) -> None:
        self.solo_vs_ai = solo_vs_ai
        self.winner: int = 0  # 0: ongoing, 1: P1, 2: P2
        self.sfx_callback: Callable[[str], None] | None = None
        # Continuous tilt axis in [-1, 1] from the controller, None when inactive
        self.p1_analog: float | None = None
        self.p2_analog: float | None = None

    def play_sfx(self, name: str) -> None:
        """Trigger an 8-bit sound effect broadcast."""
        if self.sfx_callback:
            try:
                self.sfx_callback(name)
            except Exception:
                pass

    def get_final_score(self) -> int:
        """Return the current or game-over score for high-score tracking."""
        return 0

    @abstractmethod
    def reset(self) -> None:
        """Reset the game state for a new round/match."""

    @abstractmethod
    def update(
        self,
        dt: float,
        p1_inputs: set[str],
        p2_inputs: set[str],
        p1_events: list[str] | None = None,
        p2_events: list[str] | None = None,
    ) -> None:
        """Update physics and logic for the current frame."""

    @abstractmethod
    def render(self, draw: ImageDraw.ImageDraw) -> None:
        """Render the game frame onto a 64x64 canvas."""

    @abstractmethod
    def get_status_text(self) -> str:
        """Return a compact status string for the mobile controller header."""

    def is_game_over(self) -> bool:
        return self.winner != 0
