"""Tests for the dice mat panel: selection, the roll request, and the feed.

Nothing here needs a display — events are built by hand and nothing is drawn.
"""

import pygame
import pytest

from Core.dice import DICE_TYPES, MAX_PER_TYPE
from Core.dice_mat import MAX_THROWS, DiceMat

BOUNDS = pygame.Rect(0, 0, 900, 600)
RED = (215, 40, 40)


@pytest.fixture
def requests():
    return []


@pytest.fixture
def mat(requests):
    m = DiceMat(now_fn=lambda: 0, on_roll=requests.append)
    m.visible = True
    return m


def click(mat, pos, button=1):
    """Press and release a mouse button; returns whether each was consumed."""
    return [
        mat.handle_event(pygame.event.Event(kind, pos=pos, button=button), BOUNDS)
        for kind in (pygame.MOUSEBUTTONDOWN, pygame.MOUSEBUTTONUP)
    ]


# -------------------------------------------------------------- selection


def test_hidden_mat_ignores_events(mat, requests):
    pos = mat._geometry(BOUNDS)["roll"].center
    mat.counts[6] = 1
    mat.visible = False
    assert click(mat, pos) == [False, False]
    assert requests == []


def test_clicks_outside_the_panel_reach_the_map(mat):
    assert click(mat, (50, 300)) == [False, False]


def test_selecting_dice(mat):
    cells = mat._geometry(BOUNDS)["cells"]
    d6, d20 = cells[6], cells[20]
    assert click(mat, d6["plus"].center) == [True, True]
    click(mat, d6["plus"].center)
    click(mat, (d6["rect"].centerx, d6["rect"].y + 10))  # the label adds too
    click(mat, d6["minus"].center)
    click(mat, d20["rect"].center)
    click(mat, d20["rect"].center, button=3)  # right-click removes
    click(mat, d20["rect"].center)
    assert mat.counts[6] == 2
    assert mat.counts[20] == 1
    assert sum(mat.counts.values()) == 3


def test_counts_are_clamped(mat):
    d4 = mat._geometry(BOUNDS)["cells"][4]
    click(mat, d4["minus"].center)
    assert mat.counts[4] == 0
    for _ in range(MAX_PER_TYPE + 5):
        click(mat, d4["plus"].center)
    assert mat.counts[4] == MAX_PER_TYPE


def test_wheel_changes_counts_over_the_selector(mat):
    d8 = mat._geometry(BOUNDS)["cells"][8]["rect"].center
    assert mat._wheel(d8, 1, BOUNDS) and mat._wheel(d8, 1, BOUNDS) and mat._wheel(d8, -1, BOUNDS)
    assert mat.counts[8] == 1
    assert not mat._wheel((50, 300), 1, BOUNDS)  # outside: the map zooms


# ---------------------------------------------------------------- rolling


def test_roll_button_requests_the_selection_and_shows_nothing_itself(mat, requests):
    g = mat._geometry(BOUNDS)
    click(mat, g["roll"].center)
    assert requests == []  # nothing selected: nothing is asked
    mat.counts.update({6: 3, 20: 1})
    click(mat, g["roll"].center)
    assert requests == [{6: 3, 20: 1}]
    assert len(mat.throws) == 0  # the result arrives later, via add_throw
    assert mat.counts[6] == 3  # the selection survives, ready to roll again


def test_without_on_roll_the_mat_rolls_locally():
    mat = DiceMat(now_fn=lambda: 0)
    mat.counts.update({6: 3, 20: 1})
    mat.roll()
    assert [(s, len(v)) for s, v in mat.throws[0].results] == [(6, 3), (20, 1)]


# ------------------------------------------------------------------- feed


def test_feed_is_newest_first_with_name_colour_and_totals(mat):
    mat.add_throw("Alice", RED, [[6, [3, 4]], [20, [17]]])  # lists, as decoded from JSON
    mat.add_throw("DM", (255, 200, 0), [(8, [5])])
    newest, older = mat.throws
    assert (newest.name, newest.color, newest.total) == ("DM", (255, 200, 0), 5)
    assert (older.name, older.color, older.total) == ("Alice", RED, 24)
    assert older.results == [(6, [3, 4]), (20, [17])]


def test_empty_throw_is_ignored(mat):
    mat.add_throw("Alice", RED, [])
    assert len(mat.throws) == 0


def test_feed_forgets_old_throws(mat):
    for i in range(MAX_THROWS + 7):
        mat.add_throw(f"P{i}", RED, [(6, [1])])
    assert len(mat.throws) == MAX_THROWS
    assert mat.throws[0].name == f"P{MAX_THROWS + 6}"


def test_throw_while_closed_marks_unread_until_opened(mat):
    mat.add_throw("Alice", RED, [(6, [1])])
    assert not mat.unread  # the mat is open: nothing to flag
    mat.toggle()
    mat.add_throw("Alice", RED, [(6, [2])])
    assert mat.unread
    mat.toggle()
    assert mat.visible and not mat.unread


def test_clear_resets_selection_and_feed(mat):
    mat.counts.update({8: 2})
    mat.add_throw("Alice", RED, [(8, [1, 2])])
    click(mat, mat._geometry(BOUNDS)["clear"].center)
    assert len(mat.throws) == 0
    assert not any(mat.counts.values())


def test_long_feed_scrolls_instead_of_growing_forever(mat):
    empty = mat._geometry(BOUNDS)["panel"].height
    mat.add_throw("Alice", RED, [(6, [1, 2, 3])])
    assert mat._geometry(BOUNDS)["panel"].height == empty  # fits the minimum
    for _ in range(12):
        mat.add_throw("Alice", RED, [(s, [1] * MAX_PER_TYPE) for s in DICE_TYPES])
    g = mat._geometry(BOUNDS)
    assert BOUNDS.contains(g["panel"])
    assert g["max_scroll"] > 0
    inside = g["mat"].center
    mat._wheel(inside, -1, BOUNDS)
    assert mat._scroll > 0
    for _ in range(1000):
        mat._wheel(inside, -1, BOUNDS)
    assert mat._scroll == g["max_scroll"]
    mat.add_throw("Bob", RED, [(6, [6])])
    assert mat._scroll == 0  # a new throw jumps back to the top


# ------------------------------------------------------------------ panel


def test_close_button_hides_the_mat(mat):
    click(mat, mat._geometry(BOUNDS)["close"].center)
    assert not mat.visible


def test_panel_can_be_dragged(mat):
    header = mat._geometry(BOUNDS)["header"]
    start = (header.x + 60, header.centery)
    end = (start[0] - 300, start[1] + 40)
    mat.handle_event(pygame.event.Event(pygame.MOUSEBUTTONDOWN, pos=start, button=1), BOUNDS)
    assert mat.handle_event(pygame.event.Event(pygame.MOUSEMOTION, pos=end), BOUNDS)
    mat.handle_event(pygame.event.Event(pygame.MOUSEBUTTONUP, pos=end, button=1), BOUNDS)
    panel = mat._geometry(BOUNDS)["panel"]
    assert (panel.x, panel.y) == (header.x - 300, header.y + 40)
    # motion without a drag in progress is not consumed
    assert not mat.handle_event(pygame.event.Event(pygame.MOUSEMOTION, pos=(5, 5)), BOUNDS)
