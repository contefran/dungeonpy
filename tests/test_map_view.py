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
        ("add_light", "add_aoe"),
    ):
        assert rects[left].y == rects[right].y
        assert rects[left].x < rects[right].x


def test_toolbar_offers_each_mode_its_own_buttons():
    dm, _ = toolbar()
    assert {"add_object", "add_light", "recenter_all", "dice"} <= set(dm)
    assert "remove_light" not in dm  # lights are removed with their handle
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


# ------------------------------------------------------- lights and the fog


def lit_map(player):
    """One-row map with a light at column 2; the tile size is 10 px."""
    server = GameServer(snapshot_interval=0)
    server.light_sources.append({"pos": [2, 0], "radius": 4, "color": "warm", "alpha": 200})
    m = MapManager(server, "", map_data=[[1] * 8])
    m.tile_size = 10
    if player:
        m._player_name = "Alice"
    return m


def glows(surface, col):
    return surface.get_at((col * 10 + 5, 5))[:3] != (0, 0, 0)


def test_dm_sees_the_glow_of_a_light_everywhere():
    mm = lit_map(player=False)
    surface = pygame.Surface((80 + TOOLBAR_WIDTH, 10))
    mm.draw_lights(surface)
    assert all(glows(surface, col) for col in range(0, 5))


def test_player_sees_the_glow_only_on_tiles_in_sight():
    mm = lit_map(player=True)
    # A player's map is sent each light with the tiles in sight its glow
    # falls on (here columns 0..2 of the 0..5 the light reaches), and draws
    # exactly those.
    light = mm.server.light_sources[0]
    mm._scene_lights = [(light, frozenset({(0, 0), (1, 0), (2, 0)}))]
    mm._explored_tiles = {(col, 0) for col in range(8)}  # all remembered
    surface = pygame.Surface((80 + TOOLBAR_WIDTH, 10))
    mm.draw_lights(surface)
    assert [glows(surface, col) for col in range(5)] == [True, True, True, False, False]


def test_player_out_of_sight_of_a_lit_area_sees_no_glow_at_all():
    mm = lit_map(player=True)
    mm._current_los = {(7, 0)}
    mm._explored_tiles = {(col, 0) for col in range(8)}
    surface = pygame.Surface((80 + TOOLBAR_WIDTH, 10))
    mm.draw_lights(surface)
    assert not any(glows(surface, col) for col in range(8))


# ----------------------------------------------- player sight is recomputed
# only when something it depends on changes


def sighted_player(monkeypatch):
    from Core import server as server_module
    from Core.combatant import Combatant

    server = GameServer(snapshot_interval=0)
    # A dark map and Darkvision: the range (sight radius) applies
    server.visibility_radius = 10
    server.combatants.append(
        Combatant("Alice", 10, pos=[1, 0], is_pc=True, darkvision=True)
    )
    m = MapManager(server, "", map_data=[[1, 1, 1, 3, 1, 1, 1, 1]])
    m._player_name = "Alice"
    calls = []
    real = server_module.compute_vision

    def counting(*args, **kwargs):
        calls.append(args[1])
        return real(*args, **kwargs)

    # A view is worked out in one place, GameServer.view_of(); the map only
    # takes it.  (Here the map's own server stands in for the DM's.)
    monkeypatch.setattr(server_module, "compute_vision", counting)
    return m, server, calls


def test_sight_is_not_recomputed_while_nothing_changes(monkeypatch):
    mm, server, calls = sighted_player(monkeypatch)
    mm._update_los()
    first = set(mm._current_los)
    assert calls
    calls.clear()
    for _ in range(5):
        mm._update_los()
    assert calls == [] and mm._current_los == first


def test_sight_follows_a_move_a_door_a_light_and_the_radius(monkeypatch):
    mm, server, calls = sighted_player(monkeypatch)
    mm._update_los()
    assert (4, 0) not in mm._current_los  # behind the closed door

    server.door_states[(0, 3)] = "open"
    mm._update_los()
    assert (4, 0) in mm._current_los

    server.visibility_radius = 2
    mm._update_los()
    assert (4, 0) not in mm._current_los

    server.light_sources.append({"pos": [6, 0], "radius": 1})
    mm._update_los()
    assert (6, 0) in mm._current_los

    server.combatants[0].pos = [0, 0]
    mm._update_los()
    assert (3, 0) not in mm._current_los and (2, 0) in mm._current_los


def test_sight_is_recomputed_after_tiles_are_forgotten(monkeypatch):
    mm, server, calls = sighted_player(monkeypatch)
    mm._update_los()
    in_sight = set(mm._current_los)
    mm._pending_forget.append({(2, 0)})  # an undo took a tile back...
    mm._update_los()
    assert (2, 0) in mm._explored_tiles  # ...but it is in sight: seen again
    assert mm._current_los == in_sight
