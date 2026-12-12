"""Tests for light-driven visibility: the per-map lit/dark setting, what a
character sees on a dark map, and how the player's map shows it.
"""

import pygame
import pytest

from Core.aoe import DARKNESS
from Core.combatant import Combatant
from Core.los import compute_vision
from Core.map_manager import MapManager
from Core.player_client import PlayerClient
from Core.protocol import validate_intent
from Core.server import GameServer

CORRIDOR = [[1] * 12]

# Two rooms side by side, a wall with a shut door between them.
#          col: 0123456789
ROOMS = [
    [2, 2, 2, 2, 2, 2, 2, 2, 2],
    [2, 1, 1, 1, 2, 1, 1, 1, 2],
    [2, 1, 1, 1, 3, 1, 1, 1, 2],
    [2, 1, 1, 1, 2, 1, 1, 1, 2],
    [2, 2, 2, 2, 2, 2, 2, 2, 2],
]


def cols(tiles):
    return sorted(col for col, _row in tiles)


# ------------------------------------------------- the rule on a dark map
# (a dark map gives a character no sight of its own: radius 0)


def test_in_the_dark_nothing_is_seen_not_even_the_own_tile():
    visible, dark_seen = compute_vision(CORRIDOR, (0, 0), 0)
    assert visible == set() and dark_seen == set()


def test_in_the_dark_only_patches_of_light_are_seen():
    lights = [{"pos": [2, 0], "radius": 1}, {"pos": [8, 0], "radius": 1}]
    visible, _ = compute_vision(CORRIDOR, (0, 0), 0, lights)
    assert cols(visible) == [1, 2, 3, 7, 8, 9]


def test_standing_in_the_light_you_see_your_own_tile():
    visible, _ = compute_vision(CORRIDOR, (2, 0), 0, [{"pos": [2, 0], "radius": 1}])
    assert (2, 0) in visible


def test_a_wall_lit_from_the_next_room_stays_dark():
    # Light in the left room; viewer in the dark right room, door shut.
    visible, _ = compute_vision(ROOMS, (6, 2), 0, [{"pos": [2, 2], "radius": 4}])
    assert visible == set()


def test_a_lit_room_shows_its_walls_and_corners_from_inside():
    visible, _ = compute_vision(ROOMS, (1, 1), 0, [{"pos": [2, 2], "radius": 4}])
    floor = {(c, r) for c in (1, 2, 3) for r in (1, 2, 3)}
    walls = {(c, r) for c in range(5) for r in range(5)} - floor
    assert visible == floor | walls  # the room, its walls, its four corners
    assert (4, 2) in visible  # the shut door, from this side


def test_light_through_an_open_door_shows_only_what_it_falls_on():
    door_open = {(2, 4): "open"}
    visible, _ = compute_vision(
        ROOMS, (6, 2), 0, [{"pos": [2, 2], "radius": 3}], door_states=door_open
    )
    assert {(2, 2), (3, 2), (4, 2), (5, 2)} <= visible  # along the lit doorway
    assert (7, 2) not in visible and (6, 1) not in visible  # the unlit room


def test_on_a_lit_map_the_sight_radius_works_as_before():
    visible, _ = compute_vision(CORRIDOR, (0, 0), 3)
    assert cols(visible) == [0, 1, 2, 3]


def test_darkness_shows_as_blackness_where_a_light_falls_on_it():
    zone = frozenset({(5, 0), (6, 0)})
    light = [{"pos": [2, 0], "radius": 6}]
    visible, dark_seen = compute_vision(CORRIDOR, (0, 0), 0, light, darkness=zone)
    assert cols(visible) == [0, 1, 2, 3, 4]
    assert dark_seen == {(5, 0)}  # its lit face; nothing in or behind it
    # in the dark, an unlit Darkness cannot be told from the dark around it
    assert compute_vision(CORRIDOR, (0, 0), 0, darkness=zone) == (set(), set())


# ------------------------------------------------------------------ server


@pytest.fixture
def server(tmp_path):
    srv = GameServer(snapshot_interval=0)
    map_file = tmp_path / "map.txt"
    map_file.write_text("1" * 12 + "\n")
    srv.process_intent({"action": "load_map", "path": str(map_file)})
    srv.process_intent(
        {
            "action": "add_combatant",
            "combatant": {"name": "Alice", "initiative": 10, "hp": 10, "is_pc": True},
        }
    )
    return srv


def do(server, action, **fields):
    return server.process_intent({"action": action, **fields})


def explored(server, name="Alice"):
    return cols(server.explored_tiles.get(name, set()))


def test_a_map_is_dark_until_the_dm_lights_it(server):
    assert GameServer(snapshot_interval=0).map_lit is False  # a fresh session
    assert server.map_lit is False  # a freshly loaded map
    assert validate_intent({"action": "set_map_lit", "lit": True}) == (True, None)
    events = do(server, "set_map_lit", lit=True)
    assert server.map_lit is True
    assert events[0] == {"type": "event", "action": "map_lit_changed", "lit": True}
    assert server.get_snapshot()["state"]["map_lit"] is True


def test_unaided_sight_is_nothing_on_a_dark_map_and_the_radius_on_a_lit_one(server):
    alice = server.combatants[0]
    assert server.unaided_sight_for(alice) == 0
    assert server.sight_radius_for(alice) == server.visibility_radius  # unchanged
    do(server, "set_map_lit", lit=True)
    assert server.unaided_sight_for(alice) == server.visibility_radius


def test_on_a_dark_map_only_lit_tiles_are_explored(server):
    do(server, "set_map_lit", lit=False)
    do(server, "place_token", name="Alice", pos=[0, 0])
    assert explored(server) == []
    do(server, "add_light_source", pos=[3, 0], radius=1, color="warm")
    assert explored(server) == [2, 3, 4]
    do(server, "move_token", name="Alice", pos=[6, 0])  # walking in the dark
    assert explored(server) == [2, 3, 4]


def test_lighting_the_map_reveals_it_and_undo_takes_that_back(server):
    do(server, "set_map_lit", lit=False)
    do(server, "place_token", name="Alice", pos=[0, 0])
    events = do(server, "set_map_lit", lit=True)
    assert explored(server) == list(range(11))
    assert any(e.get("action") == "explored_updated" for e in events)

    undone = do(server, "undo")
    assert server.map_lit is False and explored(server) == []
    assert undone[-1]["label"] == "light the map"
    state = next(e for e in undone if e.get("type") == "snapshot")["state"]
    assert state["map_lit"] is False and len(state["forget_tiles"]["Alice"]) == 11


def test_lighting_survives_a_save_but_a_new_map_starts_dark(server, tmp_path):
    do(server, "set_map_lit", lit=True)
    path = str(tmp_path / "save.json")
    server.save_to_file(path)
    loaded = GameServer(snapshot_interval=0)
    loaded.load_from_file(path)
    assert loaded.map_lit is True

    other = tmp_path / "other.txt"
    other.write_text("1111\n")
    do(server, "load_map", path=str(other))
    assert server.map_lit is False


def test_a_save_from_before_this_setting_loads_as_dark(server, tmp_path):
    import json

    path = tmp_path / "old.json"
    server.save_to_file(str(path))
    data = json.loads(path.read_text())
    del data["map_lit"]
    path.write_text(json.dumps(data))
    loaded = GameServer(snapshot_interval=0)
    loaded.map_lit = True
    loaded.load_from_file(str(path))
    assert loaded.map_lit is False


# ----------------------------------------------------------- player's side


def test_player_mirror_follows_the_map_lighting():
    mirror = GameServer(snapshot_interval=0)
    client = PlayerClient(server=mirror, host="localhost", port=0, name="Alice")
    assert mirror.map_lit is False  # dark until told otherwise
    client._apply_incremental({"action": "map_lit_changed", "lit": True})
    assert mirror.map_lit is True
    client._apply_snapshot({"map_lit": False})
    assert mirror.map_lit is False
    client._apply_snapshot({"map_lit": True})
    client._apply_snapshot({})  # a snapshot without the setting: dark
    assert mirror.map_lit is False


def player_map(lit, lights=(), explored=()):
    mirror = GameServer(snapshot_interval=0)
    mirror.map_lit = lit
    mirror.combatants.append(Combatant("Alice", 10, pos=[0, 0], is_pc=True))
    mirror.combatants.append(Combatant("Wraith", 5, pos=[5, 0]))
    mirror.light_sources.extend(lights)
    mm = MapManager(mirror, "", map_data=CORRIDOR)
    mm._player_name = "Alice"
    mm._explored_tiles = set(explored)
    mm._update_los()
    return mm


def test_player_on_a_dark_map_sees_only_what_is_lit():
    mm = player_map(lit=False, lights=[{"pos": [8, 0], "radius": 1}])
    assert cols(mm._current_los) == [7, 8, 9]
    assert (5, 0) not in mm._current_los  # the Wraith in the dark is not drawn
    assert cols(mm._explored_tiles) == [7, 8, 9]


def test_player_sight_follows_the_map_being_lit_and_darkened():
    mm = player_map(lit=False)
    assert mm._current_los == set()
    mm.server.map_lit = True
    mm._update_los()
    assert cols(mm._current_los) == list(range(11))
    mm.server.map_lit = False
    mm._update_los()
    assert mm._current_los == set()
    assert cols(mm._explored_tiles) == list(range(11))  # remembered


def test_minimap_fog_follows_the_map_seen_shadowed_remembered_never_seen():
    mm = player_map(
        lit=False, lights=[{"pos": [8, 0], "radius": 4}], explored={(0, 0), (1, 0)}
    )
    fog = mm._minimap_fog((12, 1))  # one pixel per tile
    alpha = [fog.get_at((col, 0))[3] for col in range(12)]
    memory, never = mm._MEMORY_FOG_ALPHA, 255
    # columns:  0       1       2      3      4 (edge) 5 (shadow) 6..10 lit  11
    assert alpha == [memory, memory, never, never, memory, memory // 2, 0, 0, 0, 0, 0, memory // 2]
    assert 150 < memory < 255  # almost black, not black


def test_remembered_tiles_are_painted_almost_black_and_unseen_ones_black():
    mm = player_map(
        lit=False, lights=[{"pos": [8, 0], "radius": 1}], explored={(0, 0), (1, 0)}
    )
    mm.tile_size = 10
    from Core.map_manager import TOOLBAR_WIDTH

    surface = pygame.Surface((120 + TOOLBAR_WIDTH, 10))
    surface.fill((200, 200, 200))
    mm._draw_fog(surface)
    shade = [surface.get_at((col * 10 + 5, 5))[0] for col in range(12)]
    assert shade[8] == 200  # in sight: untouched
    assert shade[4] == 0  # never seen: black
    assert 0 < shade[0] < 70  # remembered: almost black, but not black



# ------------------------------------------------ shadow on tiles in sight
# (baseline near a light, darker towards the edge of its radius)


def test_light_level_falls_steadily_from_the_light_to_its_radius():
    from Core.los import light_level

    light = {"pos": [0, 0], "radius": 10}
    assert [light_level(light, col, 0) for col in (0, 5, 10, 14)] == [1.0, 0.5, 0.0, 0.0]


def test_vision_reports_the_light_level_of_every_tile_in_sight():
    levels = {}
    visible, _ = compute_vision(
        CORRIDOR, (11, 0), 0, [{"pos": [0, 0], "radius": 10}], levels=levels
    )
    assert set(levels) == visible
    assert [round(levels[(col, 0)], 2) for col in (0, 4, 8, 10)] == [1.0, 0.6, 0.2, 0.0]
    assert (10, 0) in visible  # the edge of the radius is still seen, at level 0


def test_the_levels_of_several_lights_add_up():
    lights = [{"pos": [0, 0], "radius": 10}, {"pos": [10, 0], "radius": 10}]
    levels = {}
    compute_vision(CORRIDOR, (5, 0), 0, lights, levels=levels)
    assert round(levels[(5, 0)], 2) == 1.0  # half from each: together, full light
    assert round(levels[(0, 0)], 2) == 1.0  # one at its source, the other at its edge
    assert round(levels[(2, 0)], 2) == 1.0


def test_what_a_character_sees_by_its_own_sight_is_fully_lit():
    levels = {}
    visible, _ = compute_vision(CORRIDOR, (0, 0), 3, levels=levels)  # a lit map
    assert levels == {tile: 1.0 for tile in visible}


def test_walls_get_a_light_level_too():
    levels = {}
    visible, _ = compute_vision(
        ROOMS, (1, 1), 0, [{"pos": [2, 2], "radius": 4}], levels=levels
    )
    assert set(levels) == visible
    assert round(levels[(2, 0)], 2) == 0.5  # wall, two tiles from the light


def shadow_map(baseline_share=0.5):
    mm = MapManager(GameServer(snapshot_interval=0), "", map_data=CORRIDOR)
    mm._BASELINE_SHARE = baseline_share
    return mm


def test_no_shadow_in_the_inner_half_then_building_up_to_the_remembered_darkness():
    mm = shadow_map()
    # a radius-10 light: level = 1 - distance / 10
    share = {d: round(mm._shadow_share(1 - d / 10), 2) for d in range(11)}
    assert [share[d] for d in range(6)] == [0.0] * 6  # baseline out to half
    assert [share[d] for d in (6, 7, 8, 9, 10)] == [0.1, 0.35, 0.65, 0.9, 1.0]
    assert mm._shadow_share(1.7) == 0.0  # several lights: still no shadow


def test_the_baseline_share_moves_where_the_shadow_starts():
    assert shadow_map(0.8)._shadow_share(0.3) == 0.0  # still baseline at 70% out
    assert shadow_map(0.8)._shadow_share(0.1) > 0.0
    assert shadow_map(0.2)._shadow_share(0.7) > 0.0  # shadow already at 30% out
    assert shadow_map(0.0)._shadow_share(1.0) == 0.0  # only the light's own tile


def test_tiles_in_sight_are_shaded_from_baseline_to_the_remembered_darkness():
    from Core.map_manager import TOOLBAR_WIDTH

    mm = player_map(
        lit=False, lights=[{"pos": [0, 0], "radius": 10}], explored={(11, 0)}
    )
    mm.tile_size = 10
    surface = pygame.Surface((120 + TOOLBAR_WIDTH, 10))
    surface.fill((200, 200, 200))
    mm._draw_fog(surface)
    shade = [surface.get_at((col * 10 + 5, 5))[0] for col in range(12)]
    assert shade[:6] == [200] * 6  # baseline: untouched
    assert shade[6] > shade[7] > shade[8] > shade[9] > shade[10]  # ever darker
    assert shade[10] == shade[11]  # the edge is as dark as the remembered tile


# ------------------------------------------------ fade at the edge of view
# (remembered tiles next to the view are drawn between seen and remembered)


def edge_map(grid, seen, explored, levels=None, door_states=None):
    """A player's map with what is in sight and remembered set by hand."""
    mm = MapManager(GameServer(snapshot_interval=0), "", map_data=grid)
    mm._player_name = "Alice"
    mm._current_los = {(col, 0) for col in seen}
    mm._explored_tiles = {(col, 0) for col in explored}
    mm._light_levels = {(col, 0): lvl for col, lvl in (levels or {}).items()}
    mm._player_door_states = dict(door_states or {})
    return mm


def fade_by_col(mm):
    return {col: alpha for (col, _row), alpha in mm._compute_edge_fade().items()}


def test_remembered_tiles_fade_in_over_two_tiles_past_the_edge_of_view():
    mm = edge_map(CORRIDOR, seen=range(0, 4), explored=range(12))
    memory = mm._MEMORY_FOG_ALPHA
    # first tile a third of the way to the remembered darkness, second two
    # thirds; from the third on, the full fog (not in the fade at all)
    assert fade_by_col(mm) == {4: memory // 3, 5: memory * 2 // 3}


def test_the_fade_never_reaches_an_unexplored_tile():
    mm = edge_map(CORRIDOR, seen=range(0, 4), explored=range(0, 5))
    assert set(fade_by_col(mm)) == {4}
    assert fade_by_col(edge_map(CORRIDOR, seen=range(0, 4), explored=range(0, 4))) == {}


def test_the_fade_does_not_pass_through_a_wall_or_a_shut_door():
    #         col: 0  1  2  3  4  5
    walled = [[1, 1, 1, 2, 1, 1]]
    assert fade_by_col(edge_map(walled, seen=range(0, 4), explored=range(6))) == {}
    doored = [[1, 1, 1, 3, 1, 1]]
    assert fade_by_col(edge_map(doored, seen=range(0, 4), explored=range(6))) == {}
    # ... but it does go through a door the player last saw open
    opened = edge_map(doored, seen=range(0, 3), explored=range(6), door_states={(0, 3): "open"})
    assert set(fade_by_col(opened)) == {3, 4}


def test_the_fade_starts_from_the_shadow_of_the_tile_it_borders():
    # the last tile in sight is itself half in shadow
    mm = edge_map(CORRIDOR, seen=range(0, 4), explored=range(12), levels={3: 0.25})
    memory = mm._MEMORY_FOG_ALPHA
    edge_shadow = mm._shadow_alpha((3, 0))
    assert 0 < edge_shadow < memory
    fade = fade_by_col(mm)
    assert edge_shadow < fade[4] < fade[5] < memory
    assert fade[4] == int(edge_shadow + (memory - edge_shadow) / 3)


def test_the_fade_can_be_switched_off_or_widened():
    mm = edge_map(CORRIDOR, seen=range(0, 4), explored=range(12))
    mm._EDGE_FADE_TILES = 0
    assert mm._compute_edge_fade() == {}
    mm._EDGE_FADE_TILES = 4
    assert sorted(fade_by_col(mm)) == [4, 5, 6, 7]


def test_the_edge_of_view_is_drawn_as_a_fade_not_a_step():
    from Core.map_manager import TOOLBAR_WIDTH

    mirror = GameServer(snapshot_interval=0)
    mirror.map_lit = True
    mirror.visibility_radius = 3
    mirror.combatants.append(Combatant("Alice", 10, pos=[0, 0], is_pc=True))
    mirror.combatants.append(Combatant("Wraith", 5, pos=[4, 0]))  # in the fade
    mm = MapManager(mirror, "", map_data=CORRIDOR)
    mm._player_name = "Alice"
    mm._explored_tiles = {(col, 0) for col in range(9)}
    mm._update_los()
    assert cols(mm._current_los) == [0, 1, 2, 3]  # what is seen has not changed
    assert (4, 0) not in mm._current_los  # so the Wraith there is still hidden

    mm.tile_size = 10
    surface = pygame.Surface((120 + TOOLBAR_WIDTH, 10))
    surface.fill((200, 200, 200))
    mm._draw_fog(surface)
    shade = [surface.get_at((col * 10 + 5, 5))[0] for col in range(12)]
    assert shade[3] == 200  # in sight
    assert shade[3] > shade[4] > shade[5] > shade[6]  # fading out
    assert shade[6] == shade[8]  # the remembered darkness
    assert shade[9] == 0  # never seen: black, no fade into it


# -------------------------------------------------------------- light spill
# (within its radius a light reaches a little into the shadows it casts)

# A lit corridor along row 1 with a side pocket going down from column 3.
# The light at the west end has no straight line into the pocket.
#          col: 0  1  2  3  4
POCKET = [
    [2, 2, 2, 2, 2],
    [1, 1, 1, 1, 1],
    [2, 2, 2, 1, 2],
    [2, 2, 2, 1, 2],
    [2, 2, 2, 1, 2],
    [2, 2, 2, 2, 2],
]
WEST_LIGHT = {"pos": [0, 1], "radius": 6}


def pocket_levels(viewer=(3, 4), light=WEST_LIGHT, **kwargs):
    levels = {}
    visible, _ = compute_vision(POCKET, viewer, 0, [light], levels=levels, **kwargs)
    return visible, levels


def test_the_light_has_no_straight_line_into_the_pocket():
    from Core.los import compute_los

    straight = compute_los(POCKET, WEST_LIGHT["pos"], WEST_LIGHT["radius"])
    assert (3, 1) in straight and (3, 2) not in straight


def test_light_spills_two_steps_into_a_shadow_halving_each_time():
    visible, levels = pocket_levels()
    # (3, 2) is beside (2, 1), the best-lit corridor tile next to it: level 2/3
    assert round(levels[(3, 2)], 3) == round((1 - 2 / 6) * 0.5, 3)
    assert round(levels[(3, 3)], 3) == round((1 - 2 / 6) * 0.25, 3)
    assert (3, 2) in visible and (3, 3) in visible  # dimly lit, so seen
    assert (3, 4) not in visible  # a third step: the dark, even underfoot


def test_spill_can_be_switched_off(monkeypatch):
    from Core import los

    monkeypatch.setattr(los, "LIGHT_SPILL_STEPS", 0)
    visible, _ = pocket_levels()
    assert (3, 2) not in visible and (3, 1) in visible


def test_spill_does_not_lengthen_a_light():
    # radius 2: the pocket's second tile is beyond the light's radius
    visible, levels = pocket_levels(light={"pos": [2, 1], "radius": 2})
    assert (3, 2) in visible  # 1.4 tiles away: inside the radius
    assert (3, 3) not in visible  # 2.2 tiles away: outside it
    # and along the open corridor nothing is added past the radius
    corridor, _ = compute_vision(CORRIDOR, (11, 0), 0, [{"pos": [0, 0], "radius": 3}])
    assert cols(corridor) == [0, 1, 2, 3]


def test_spill_does_not_go_through_a_wall_or_a_shut_door():
    visible, _ = compute_vision(ROOMS, (6, 2), 0, [{"pos": [2, 2], "radius": 6}])
    assert visible == set()  # the next room, door shut: still dark


def test_spill_does_not_squeeze_through_a_closed_corner():
    from Core.los import _spill

    # One lit tile at (1, 1); walls to its east and south close the corner
    # towards (2, 2).
    walls = {(2, 1), (1, 2)}
    level_of = {(1, 1): 1.0}
    _spill(level_of, {"pos": [1, 1], "radius": 6}, lambda c, r: (c, r) in walls, 4, 4)
    assert (2, 2) not in level_of
    assert level_of[(0, 0)] == 0.5  # an open diagonal is fine

    # On a single row: a wall takes the light but does not pass it on.
    strip = {(0, 0): 1.0}
    _spill(strip, {"pos": [0, 0], "radius": 6}, lambda c, r: (c, r) == (1, 0), 4, 1)
    assert strip == {(0, 0): 1.0, (1, 0): 0.5}


def test_the_wall_of_a_dimly_lit_corner_shows():
    visible, _ = pocket_levels(viewer=(3, 3))
    assert (2, 2) in visible and (4, 2) in visible  # the pocket's walls


def test_server_records_what_a_character_sees_by_spilled_light(tmp_path):
    srv = GameServer(snapshot_interval=0)
    map_file = tmp_path / "pocket.txt"
    map_file.write_text("\n".join("".join(map(str, row)) for row in POCKET) + "\n")
    srv.process_intent({"action": "load_map", "path": str(map_file)})
    srv.process_intent(
        {
            "action": "add_combatant",
            "combatant": {"name": "Alice", "initiative": 10, "is_pc": True},
        }
    )
    srv.process_intent({"action": "add_light_source", "pos": [0, 1], "radius": 6, "color": "warm"})
    srv.process_intent({"action": "place_token", "name": "Alice", "pos": [3, 4]})
    assert {(3, 2), (3, 3)} <= srv.explored_tiles["Alice"]
    assert (3, 4) not in srv.explored_tiles["Alice"]
