"""Board geometry, piece tables and rotation shared by both Tetris games."""

from __future__ import annotations

COLS = 10
ROWS = 17
CELL = 3
BOARD_W = COLS * CELL
BOARD_H = ROWS * CELL
ORIGIN_X = (64 - BOARD_W) // 2
ORIGIN_Y = 11

SHAPES: dict[str, list[list[int]]] = {
    "I": [[0, 0, 0, 0], [1, 1, 1, 1], [0, 0, 0, 0], [0, 0, 0, 0]],
    "O": [[1, 1], [1, 1]],
    "T": [[0, 1, 0], [1, 1, 1], [0, 0, 0]],
    "S": [[0, 1, 1], [1, 1, 0], [0, 0, 0]],
    "Z": [[1, 1, 0], [0, 1, 1], [0, 0, 0]],
    "J": [[1, 0, 0], [1, 1, 1], [0, 0, 0]],
    "L": [[0, 0, 1], [1, 1, 1], [0, 0, 0]],
}

COLORS: dict[str, tuple[int, int, int]] = {
    "I": (60, 220, 230),
    "O": (240, 210, 60),
    "T": (180, 90, 230),
    "S": (90, 220, 110),
    "Z": (240, 80, 90),
    "J": (70, 120, 240),
    "L": (240, 150, 60),
}


def rotate_matrix(matrix: list[list[int]]) -> list[list[int]]:
    n = len(matrix)
    return [[matrix[n - 1 - j][i] for j in range(n)] for i in range(n)]


def matrix_cells(matrix: list[list[int]]) -> list[tuple[int, int]]:
    return [
        (x, y) for y, row in enumerate(matrix) for x, value in enumerate(row) if value
    ]
