"""Tests for carried light: a light source that moves with a token.

A radius per character (0 = none), set by the DM.  It is a light like a
placed one, for everybody: it is what sight and the glows are made of,
together with the placed sources, but it is not in ``light_sources``.
"""

import json

import pygame
import pytest

from Core.aoe import DARKNESS
from Core.combatant import CARRIED_LIGHT_MAX, Combatant, normalize_carried_light
from Core.map_manager import TOOLBAR_WIDTH, MapManager
from Core.server import GameServer

WIDTH = 30


def cols(tiles):
    return sorted(col for col, _row in tiles)


# ------------------------------------------------------------ the combatant


def test_nobody_carries_a_light_unless_given_one():
    assert Combatant("Orc", 5).carried_light == 0
    assert Combatant.from_dict({"name": "Orc"}).carried_light == 0  # older saves
    assert Combatant("Orc", 5, pos=[3, 3]).carried_light_source() is None


@pytest.mark.parametrize(
    "given, kept",
    [(8, 8), ("12", 12), (0, 0), (-4, 0), (999, CARRIED_LIGHT_MAX), (None, 0),
     ("torch", 0), (True, 0)],
)
def test_the_radius_is_kept_within_bounds(given, kept):
    assert normalize_carried_light(given) == kept
    assert Combatant("Orc", 5, carried_light=given).carried_light == kept


def test_the_light_is_where_the_token_is():
    bearer = Combatant("Bearer", 5, pos=[4, 7], carried_light=8)
    light = bearer.carried_light_source()
    assert light["pos"] == [4, 7] and light["radius"] == 8
    assert light["color"] == "warm" and light["alpha"] == 60  # a default light
    assert light["carried_by"] == "Bearer"
    bearer.pos = None  # not on the map: no light
    assert bearer.carried_light_source() is None


def test_a_large_token_carries_its_light_at_its_centre():
    ogre = Combatant("Ogre", 5, pos=[4, 7], size=3, carried_light=8)
    assert ogre.carried_light_source()["pos"] == [5, 8]


def test_the_radius_is_saved_with_the_combatant():
    data = Combatant("Bearer", 5, carried_light=8).to_dict()
    assert data["carried_light"] == 8
    assert Combatant.from_dict(data).carried_light == 8


# ------------------------------------------------------------------ server


@pytest.fixture
def server(tmp_path):
    srv = GameServer(snapshot_interval=0)
    map_file = tmp_path / "map.txt"
    map_file.write_text("1" * WIDTH + "\n")
    srv.process_intent({"action": "load_map", "path": str(map_file)})  # dark
    for name in ("Bearer", "Watcher"):
        srv.process_intent(
            {
                "action": "add_combatant",
                "combatant": {"name": name, "initiative": 10, "hp": 10, "is_pc": True},
            }
        )
    return srv


def do(server, action, **fields):
    return server.process_intent({"action": action, **fields})


def give_light(server, radius, name="Bearer"):
    return do(server, "update_combatant", name=name, fields={"carried_light": radius})


def explored(server, name):
    return cols(server.explored_tiles.get(name, set()))


def get(server, name):
    return next(c for c in server.combatants if c.name == name)


def test_a_carried_light_lets_its_bearer_and_everyone_else_see(server):
    give_light(server, 3)
    do(server, "place_token", name="Watcher", pos=[0, 0])
    assert explored(server, "Watcher") == []  # dark, no light on the map yet
    do(server, "place_token", name="Bearer", pos=[10, 0])
    assert explored(server, "Bearer") == [7, 8, 9, 10, 11, 12, 13]
    assert explored(server, "Watcher") == [7, 8, 9, 10, 11, 12, 13]


def test_the_light_moves_with_the_token_for_everyone(server):
    give_light(server, 2)
    do(server, "place_token", name="Watcher", pos=[0, 0])
    do(server, "place_token", name="Bearer", pos=[10, 0])
    events = do(server, "move_token", name="Bearer", pos=[20, 0])
    assert server.all_lights()[0]["pos"] == [20, 0]
    assert explored(server, "Watcher") == [8, 9, 10, 11, 12, 18, 19, 20, 21, 22]
    told = [e["target"] for e in events if e.get("action") == "explored_updated"]
    assert sorted(told) == ["Bearer", "Watcher"]


def test_undoing_the_move_takes_back_what_the_light_showed_to_others(server):
    give_light(server, 2)
    do(server, "place_token", name="Watcher", pos=[0, 0])
    do(server, "place_token", name="Bearer", pos=[10, 0])
    do(server, "move_token", name="Bearer", pos=[20, 0])
    undone = do(server, "undo")
    assert get(server, "Bearer").pos == [10, 0]
    assert explored(server, "Watcher") == [8, 9, 10, 11, 12]
    state = next(e for e in undone if e.get("type") == "snapshot")["state"]
    assert cols(state["forget_tiles"]["Watcher"]) == [18, 19, 20, 21, 22]


def test_lighting_putting_out_and_resizing_the_light(server):
    do(server, "place_token", name="Watcher", pos=[0, 0])
    do(server, "place_token", name="Bearer", pos=[10, 0])
    assert server.all_lights() == []
    events = give_light(server, 1)
    assert explored(server, "Watcher") == [9, 10, 11]
    assert any(e.get("action") == "explored_updated" for e in events)
    give_light(server, 3)
    assert explored(server, "Watcher") == [7, 8, 9, 10, 11, 12, 13]
    give_light(server, 0)  # put out: nothing new is seen afterwards
    assert server.all_lights() == []
    do(server, "move_token", name="Bearer", pos=[25, 0])
    assert explored(server, "Watcher") == [7, 8, 9, 10, 11, 12, 13]


def test_the_radius_sent_to_the_server_is_kept_within_bounds(server):
    give_light(server, 500)
    assert get(server, "Bearer").carried_light == CARRIED_LIGHT_MAX
    give_light(server, "junk")
    assert get(server, "Bearer").carried_light == 0


def test_a_creature_that_is_not_a_player_character_can_carry_one_too(server):
    do(server, "add_combatant", combatant={"name": "Goblin", "initiative": 3, "hp": 5})
    give_light(server, 1, name="Goblin")
    do(server, "place_token", name="Watcher", pos=[0, 0])
    do(server, "place_token", name="Goblin", pos=[15, 0])
    assert explored(server, "Watcher") == [14, 15, 16]
    do(server, "delete_combatant", name="Goblin")  # the light goes with it
    assert server.all_lights() == []
    do(server, "move_token", name="Watcher", pos=[1, 0])
    assert explored(server, "Watcher") == [14, 15, 16]


def test_magical_darkness_swallows_a_carried_light(server):
    give_light(server, 3)
    do(server, "place_token", name="Watcher", pos=[0, 0])
    do(
        server, "aoe_add", shape="sphere", anchor=[10.5, 0.5], size=1, angle=0.0,
        aperture=53.0, color=DARKNESS, hidden=False,
    )
    assert (10, 0) in server._sight_zones()["darkness"]
    do(server, "place_token", name="Bearer", pos=[10, 0])  # inside the zone
    assert explored(server, "Watcher") == []
    assert explored(server, "Bearer") == []


def test_carried_lights_are_not_placed_light_sources(server, tmp_path):
    give_light(server, 3)
    do(server, "place_token", name="Bearer", pos=[10, 0])
    do(server, "add_light_source", pos=[2, 0], radius=1, color="warm")
    assert [ls["pos"] for ls in server.light_sources] == [[2, 0]]
    assert [ls["pos"] for ls in server.all_lights()] == [[2, 0], [10, 0]]
    assert len(server.get_snapshot()["state"]["light_sources"]) == 1

    path = tmp_path / "save.json"
    server.save_to_file(str(path))
    saved = json.loads(path.read_text())
    assert len(saved["light_sources"]) == 1
    loaded = GameServer(snapshot_interval=0)
    loaded.load_from_file(str(path))
    assert get(loaded, "Bearer").carried_light == 3
    assert [ls["pos"] for ls in loaded.all_lights()] == [[2, 0], [10, 0]]


def test_dragging_the_slider_is_one_undo_step(server):
    for radius in (2, 4, 6, 8):
        give_light(server, radius)
    do(server, "undo")
    assert get(server, "Bearer").carried_light == 0


def test_a_duplicate_carries_the_same_light(server):
    give_light(server, 8)
    do(server, "duplicate_combatant", name="Bearer")
    assert get(server, "Bearer 2").carried_light == 8


# ----------------------------------------------------------- player's map


def player_map(bearer_pos, radius=2):
    mirror = GameServer(snapshot_interval=0)  # dark
    mirror.combatants.append(Combatant("Watcher", 10, pos=[0, 0], is_pc=True))
    mirror.combatants.append(
        Combatant("Bearer", 9, pos=list(bearer_pos), carried_light=radius)
    )
    mm = MapManager(mirror, "", map_data=[[1] * WIDTH])
    mm._player_name = "Watcher"
    mm.tile_size = 10
    mm._update_los()
    return mm


def glowing(mm):
    surface = pygame.Surface((WIDTH * 10 + TOOLBAR_WIDTH, 10))
    mm.draw_lights(surface)
    return [c for c in range(WIDTH) if surface.get_at((c * 10 + 5, 5))[:3] != (0, 0, 0)]


def test_player_sees_what_another_tokens_light_shows_and_the_token_itself():
    mm = player_map((10, 0))
    assert cols(mm._current_los) == [8, 9, 10, 11, 12]
    assert (10, 0) in mm._current_los  # so the Bearer's token is drawn


def test_players_sight_follows_the_light_when_its_bearer_moves():
    mm = player_map((10, 0))
    bearer = mm.server.combatants[1]
    bearer.pos = [20, 0]  # as a token_moved from the server would
    mm._update_los()
    assert cols(mm._current_los) == [18, 19, 20, 21, 22]
    bearer.carried_light = 0  # put out
    mm._update_los()
    assert mm._current_los == set()
    assert cols(mm._explored_tiles) == [8, 9, 10, 11, 12, 18, 19, 20, 21, 22]


def test_the_glow_of_a_carried_light_is_drawn_around_the_token():
    mm = player_map((10, 0))
    # the tile at the very edge of the radius is in sight but too faint to glow
    assert glowing(mm) == [9, 10, 11]
    mm._player_name = None  # the DM sees it too
    assert glowing(mm) == [9, 10, 11]


def test_a_players_own_carried_light_lets_them_see_around_them():
    mirror = GameServer(snapshot_interval=0)
    mirror.combatants.append(
        Combatant("Bearer", 10, pos=[10, 0], is_pc=True, carried_light=2)
    )
    mm = MapManager(mirror, "", map_data=[[1] * WIDTH])
    mm._player_name = "Bearer"
    mm._update_los()
    assert cols(mm._current_los) == [8, 9, 10, 11, 12]
    assert mm._light_levels[(10, 0)] >= 1.0  # no shadow where the torch is
