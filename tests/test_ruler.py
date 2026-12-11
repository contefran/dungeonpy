"""Tests for the ruler: the 5-10-5 distance rule and the drawing helper.

Nothing here needs a display — drawing goes to an off-screen surface.
"""

import pygame
import pytest

from Core.ruler import draw_measurement, grid_distance_feet

GOLD = (255, 200, 0)
BLACK = (0, 0, 0, 255)
BOUNDS = pygame.Rect(0, 0, 400, 300)


# ---------------------------------------------------------------- distance


def test_same_tile_is_zero():
    assert grid_distance_feet((3, 4), (3, 4)) == 0


@pytest.mark.parametrize("end", [(6, 0), (-6, 0), (0, 6), (0, -6)])
def test_straight_steps_cost_five_feet(end):
    assert grid_distance_feet((0, 0), end) == 30


@pytest.mark.parametrize(
    "steps, feet", [(1, 5), (2, 15), (3, 20), (4, 30), (5, 35), (6, 45)]
)
def test_diagonal_steps_alternate_five_and_ten(steps, feet):
    assert grid_distance_feet((0, 0), (steps, steps)) == feet
    assert grid_distance_feet((0, 0), (-steps, steps)) == feet


def test_mixed_path_adds_straight_and_diagonal():
    # 3 diagonal steps (5 + 10 + 5) then 4 straight ones (20)
    assert grid_distance_feet((2, 1), (9, 4)) == 40


def test_distance_is_symmetric():
    assert grid_distance_feet((1, 8), (7, 3)) == grid_distance_feet((7, 3), (1, 8))


# ----------------------------------------------------------------- drawing


@pytest.fixture
def screen():
    surface = pygame.Surface(BOUNDS.size)
    surface.fill(BLACK)
    return surface


@pytest.fixture
def font():
    pygame.font.init()
    return pygame.font.Font(None, 18)


def test_band_joins_the_two_footprints(screen):
    start = pygame.Rect(40, 40, 20, 20)
    end = pygame.Rect(240, 40, 20, 20)
    draw_measurement(screen, start, end, 8, GOLD, 50, None, BOUNDS)
    assert screen.get_at(start.center) != BLACK
    assert screen.get_at(end.center) != BLACK
    assert screen.get_at((150, 50)) != BLACK  # on the band, between the tiles
    assert screen.get_at((150, 80)) == BLACK  # well off it


def test_distance_is_written_only_when_positive(screen, font):
    tile = pygame.Rect(200, 150, 20, 20)
    above = (tile.centerx, tile.top - 14)  # inside the label box
    draw_measurement(screen, tile, tile, 8, GOLD, 0, font, BOUNDS)
    assert screen.get_at(above) == BLACK
    draw_measurement(screen, tile, tile, 8, GOLD, 5, font, BOUNDS)
    assert screen.get_at(above) != BLACK


def test_label_stays_inside_bounds(screen, font):
    # End tile in the top-right corner: no room above it or to its right.
    start = pygame.Rect(100, 100, 20, 20)
    end = pygame.Rect(390, 0, 20, 20)
    bounds = pygame.Rect(0, 0, 300, 300)
    unlabelled = screen.copy()
    draw_measurement(unlabelled, start, end, 8, GOLD, 60, None, bounds)
    draw_measurement(screen, start, end, 8, GOLD, 60, font, bounds)
    changed = [
        (x, y)
        for x in range(BOUNDS.width)
        for y in range(BOUNDS.height)
        if screen.get_at((x, y)) != unlabelled.get_at((x, y))
    ]
    assert changed  # the label was drawn...
    assert all(bounds.collidepoint(pos) for pos in changed)  # ...inside the bounds


def test_measurement_entirely_off_screen_draws_nothing(screen):
    start = pygame.Rect(-500, -500, 20, 20)
    end = pygame.Rect(-300, -400, 20, 20)
    draw_measurement(screen, start, end, 8, GOLD, 40, None, BOUNDS)
    assert screen.get_at((0, 0)) == BLACK
