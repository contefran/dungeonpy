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


def test_minimap_fog_follows_the_map_seen_remembered_never_seen():
    mm = player_map(
        lit=False, lights=[{"pos": [8, 0], "radius": 1}], explored={(0, 0), (1, 0)}
    )
    fog = mm._minimap_fog((12, 1))  # one pixel per tile
    alpha = [fog.get_at((col, 0))[3] for col in range(12)]
    seen, remembered, never = 0, mm._MEMORY_FOG_ALPHA, 255
    assert alpha == [remembered] * 2 + [never] * 5 + [seen] * 3 + [never] * 2
    assert 150 < remembered < 255  # almost black, not black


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

