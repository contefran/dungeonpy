"""Tests for the map's viewport culling: which tiles count as on screen.

Nothing here needs a display — the "window" is an off-screen surface.
"""

import pygame
import pytest

from Core.map_manager import TOOLBAR_WIDTH, MapManager
from Core.server import GameServer

COLS, ROWS = 60, 40
VIEW_W, VIEW_H = 800, 600  # map area of the window (the toolbar is extra)


@pytest.fixture
def window():
    return pygame.Surface((VIEW_W + TOOLBAR_WIDTH, VIEW_H))


@pytest.fixture
def mm():
    m = MapManager(GameServer(snapshot_interval=0), "", map_data=[[1] * COLS] * ROWS)
    m.tile_size = 50
    return m


def visible(mm, window, offset):
    mm.offset_x, mm.offset_y = offset
    return mm._visible_tiles(window)


def test_map_larger_than_the_window_is_cut_to_the_window(mm, window):
    # 800x600 at 50 px per tile: 16 columns and 12 rows fit exactly
    assert visible(mm, window, (0, 0)) == (0, 16, 0, 12)
    assert visible(mm, window, (-500, -250)) == (10, 26, 5, 17)


def test_partly_visible_tiles_at_the_edges_count(mm, window):
    # scrolled 10 px: a sliver of one more tile shows on each side
    assert visible(mm, window, (-510, -260)) == (10, 27, 5, 18)


def test_map_smaller_than_the_window_is_all_visible(mm, window):
    mm.tile_size = 10  # the map is 600x400 px
    assert visible(mm, window, (100, 100)) == (0, COLS, 0, ROWS)


def test_tiles_under_the_toolbar_are_not_drawn(mm, window):
    # The window is TOOLBAR_WIDTH wider than the map area; nothing changes.
    col0, col1, _, _ = visible(mm, window, (0, 0))
    assert (col1 - col0) * mm.tile_size == VIEW_W


@pytest.mark.parametrize(
    "offset",
    [
        (VIEW_W, 0),  # just past the right edge of the map area
        (0, VIEW_H),  # just below
        (-COLS * 50, 0),  # just past the left edge
        (0, -ROWS * 50),  # just above
    ],
)
def test_map_scrolled_out_of_the_window_shows_nothing(mm, window, offset):
    col0, col1, row0, row1 = visible(mm, window, offset)
    assert col0 == col1 or row0 == row1


def test_no_map_shows_nothing(window):
    empty = MapManager(GameServer(snapshot_interval=0), "", map_data=[])
    assert empty._visible_tiles(window) == (0, 0, 0, 0)


# ------------------------------------------------------------------ toolbar

SCREEN_W = 1000


def toolbar(player=False, chat=False):
    m = MapManager(GameServer(snapshot_interval=0), "", map_data=[[1]])
    if player:
        m._player_name = "Alice"
    if chat:
        m._chat_toggle_fn = lambda: None
    return m._toolbar_layout(SCREEN_W)


def test_toolbar_buttons_sit_in_two_columns_inside_the_panel():
    rects, _ = toolbar()
    assert len({r.x for r in rects.values()}) == 2
    for r in rects.values():
        assert SCREEN_W - TOOLBAR_WIDTH < r.left and r.right < SCREEN_W
    as_list = list(rects.values())
    for i, a in enumerate(as_list):
        assert not any(a.colliderect(b) for b in as_list[i + 1 :])


def test_toolbar_pairs_related_buttons_on_one_row():
    rects, _ = toolbar()
    for left, right in (
        ("select", "highlight"),
        ("ruler", "clear"),
        ("add_object", "remove_object"),
        ("add_light", "remove_light"),
    ):
        assert rects[left].y == rects[right].y
        assert rects[left].x < rects[right].x


def test_toolbar_offers_each_mode_its_own_buttons():
    dm, _ = toolbar()
    assert {"add_object", "remove_light", "recenter_all", "dice"} <= set(dm)
    assert not {"chat", "recenter"} & set(dm)

    player, _ = toolbar(player=True, chat=True)
    assert set(player) == {
        "select",
        "highlight",
        "ruler",
        "clear",
        "add_aoe",
        "recenter",
        "chat",
        "dice",
    }
    assert "chat" not in toolbar(player=True, chat=False)[0]


def test_toolbar_separators_fall_between_the_groups():
    rects, separators = toolbar()
    assert len(separators) == 2
    assert rects["clear"].bottom < separators[0] < rects["add_object"].top
    assert rects["recenter_all"].bottom < separators[1] < rects["dice"].top


def test_two_column_toolbar_is_about_half_as_tall():
    rects, _ = toolbar()
    assert max(r.bottom for r in rects.values()) < 340  # was 616 in one column
