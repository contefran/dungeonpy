"""Tests for magical Darkness: a zone that blocks sight and swallows light,
the True Sight condition that sees through it, and who may place it.
"""

import pygame
import pytest

from Core.aoe import AOE_COLOR_NAMES, DARKNESS, darkness_signature, darkness_tiles
from Core.combatant import TRUE_SIGHT, Combatant
from Core.los import compute_los, compute_vision
from Core.map_manager import TOOLBAR_WIDTH, MapManager
from Core.player_client import PlayerClient
from Core.server import GameServer

CORRIDOR = [[1] * 12]  # one row, columns 0..11
ZONE = frozenset({(4, 0), (5, 0), (6, 0), (7, 0)})
# The sphere that covers exactly ZONE on the corridor
DARK_AOE = dict(
    anchor=[6.0, 0.5], shape="sphere", size=1, angle=0.0, aperture=53.0, color=DARKNESS
)


def cols(tiles):
    return sorted(col for col, _row in tiles)


# ----------------------------------------------------------------- the rule


def test_darkness_stops_a_line_of_sight_like_a_wall():
    seen = compute_los(CORRIDOR, (0, 0), 10, blocked=ZONE)
    assert cols(seen) == [0, 1, 2, 3, 4]  # the face of the zone, nothing behind


def test_from_outside_nothing_inside_or_behind_is_seen():
    visible, dark_seen = compute_vision(CORRIDOR, (0, 0), 10, darkness=ZONE)
    assert cols(visible) == [0, 1, 2, 3]
    assert dark_seen == {(4, 0)}
    assert not visible & ZONE


def test_from_inside_nothing_is_seen_at_all():
    visible, dark_seen = compute_vision(CORRIDOR, (5, 0), 10, darkness=ZONE)
    assert visible == set()
    assert dark_seen == {(5, 0)}


def test_true_sight_sees_as_if_the_zone_were_not_there():
    for origin in ((0, 0), (5, 0)):
        visible, dark_seen = compute_vision(
            CORRIDOR, origin, 20, darkness=ZONE, true_sight_radius=20
        )
        assert cols(visible) == list(range(12))
        assert dark_seen == set()


def test_a_light_inside_darkness_lights_nothing():
    light = [{"pos": [5, 0], "radius": 6}]
    visible, _ = compute_vision(CORRIDOR, (0, 0), 2, light, darkness=ZONE)
    assert cols(visible) == [0, 1, 2]
    # ...not even for True Sight: the light is swallowed, whoever looks.
    # A True Sight of 7 tiles sees the whole zone (its own sight, in the
    # dark), but nothing past it: the tiles there would need that light.
    visible, _ = compute_vision(
        CORRIDOR, (0, 0), 2, light, darkness=ZONE, true_sight_radius=7
    )
    assert cols(visible) == [0, 1, 2, 3, 4, 5, 6, 7]


def test_light_does_not_pass_through_darkness():
    light = [{"pos": [9, 0], "radius": 8}]  # on the far side of the zone
    lit_without = compute_vision(CORRIDOR, (0, 0), 1, light)[0]
    assert {(2, 0), (3, 0)} <= lit_without
    visible, _ = compute_vision(CORRIDOR, (0, 0), 1, light, darkness=ZONE)
    assert cols(visible) == [0, 1]
    # True Sight reaching across the zone looks through it and sees the lit
    # tiles behind it...
    visible, _ = compute_vision(
        CORRIDOR, (0, 0), 1, light, darkness=ZONE, true_sight_radius=7
    )
    assert cols(visible) == list(range(12))
    # ...but one that ends inside the zone is stopped by the rest of it.
    visible, dark_seen = compute_vision(
        CORRIDOR, (0, 0), 1, light, darkness=ZONE, true_sight_radius=5
    )
    assert cols(visible) == [0, 1, 2, 3, 4, 5]
    # In the dark, the Darkness past one's sight is not seen as a black face
    # either: unlit, it cannot be told from the dark around it.
    assert dark_seen == set()


def test_a_light_on_the_near_side_still_works():
    light = [{"pos": [3, 0], "radius": 2}]
    visible, dark_seen = compute_vision(CORRIDOR, (0, 0), 1, light, darkness=ZONE)
    assert cols(visible) == [0, 1, 2, 3]
    assert not visible & ZONE


# ------------------------------------------------------- what counts as one


def test_only_a_revealed_darkness_zone_is_darkness():
    def tiles(**changes):
        return darkness_tiles([{"id": 1, "hidden": False, **DARK_AOE, **changes}], CORRIDOR)

    assert tiles() == ZONE
    assert tiles(hidden=True) == frozenset()  # prepared by the DM, not cast yet
    assert tiles(color="black") == frozenset()  # just a colour
    assert tiles(color="red") == frozenset()


def test_black_is_a_plain_colour_and_darkness_is_not_one():
    assert "black" in AOE_COLOR_NAMES
    assert DARKNESS not in AOE_COLOR_NAMES


def test_darkness_signature_ignores_ids_and_other_aoes():
    dark = {"id": 1, "hidden": False, **DARK_AOE}
    red = {"id": 2, "hidden": False, **{**DARK_AOE, "color": "red"}}
    assert darkness_signature([dark]) == darkness_signature([red, {**dark, "id": 7}])
    assert darkness_signature([dark]) != darkness_signature([{**dark, "anchor": [7.0, 0.5]}])
    assert darkness_signature([{**dark, "hidden": True}]) == ()


# ------------------------------------------------------------------- server


@pytest.fixture
def server(tmp_path):
    srv = GameServer(snapshot_interval=0)
    map_file = tmp_path / "map.txt"
    map_file.write_text("1" * 12 + "\n")
    srv.process_intent({"action": "load_map", "path": str(map_file)})
    # A dark map, and Alice sees 10 tiles by Darkvision: within them only the
    # Darkness limits her sight (so these also show that it stops Darkvision).
    srv.visibility_radius = 10
    srv.process_intent(
        {
            "action": "add_combatant",
            "combatant": {
                "name": "Alice", "initiative": 10, "hp": 10, "is_pc": True,
                "darkvision": True,
            },
        }
    )
    return srv


def do(server, action, **fields):
    return server.process_intent({"action": action, **fields})


def explored(server, name="Alice"):
    return cols(server.explored_tiles.get(name, set()))


def test_server_does_not_record_what_darkness_hides(server):
    do(server, "aoe_add", **DARK_AOE, hidden=False)
    do(server, "place_token", name="Alice", pos=[0, 0])
    assert explored(server) == [0, 1, 2, 3]


def test_removing_darkness_reveals_what_it_hid(server):
    do(server, "aoe_add", **DARK_AOE, hidden=False)
    do(server, "place_token", name="Alice", pos=[0, 0])
    events = do(server, "aoe_remove", id=server.aoe_areas[0]["id"])
    assert explored(server) == list(range(11))  # sight radius 10
    assert any(e.get("action") == "explored_updated" for e in events)
    # ...and undoing the removal takes those tiles back
    state = next(e for e in do(server, "undo") if e.get("type") == "snapshot")["state"]
    assert explored(server) == [0, 1, 2, 3]
    assert [4, 0] in state["forget_tiles"]["Alice"]


def test_hidden_darkness_does_nothing_until_revealed(server):
    do(server, "aoe_add", **DARK_AOE, hidden=True)
    aoe_id = server.aoe_areas[0]["id"]
    do(server, "place_token", name="Alice", pos=[0, 0])
    assert explored(server) == list(range(11))

    do(server, "aoe_update", id=aoe_id, fields={"hidden": False})
    assert server.aoe_areas[0]["id"] == aoe_id  # never removed in between
    do(server, "move_token", name="Alice", pos=[1, 0])
    assert 11 not in explored(server)  # the far end is now behind the zone


def test_moving_darkness_away_reveals_only_what_it_no_longer_covers(server):
    do(server, "aoe_add", **DARK_AOE, hidden=False)
    do(server, "place_token", name="Alice", pos=[0, 0])
    # two tiles further: the zone now covers columns 6..9
    events = do(
        server, "aoe_update", id=server.aoe_areas[0]["id"], fields={"anchor": [8.0, 0.5]}
    )
    assert events[0]["action"] == "aoe_updated"
    assert explored(server) == [0, 1, 2, 3, 4, 5]


def test_true_sight_explores_through_darkness(server):
    do(server, "aoe_add", **DARK_AOE, hidden=False)
    do(server, "place_token", name="Alice", pos=[0, 0])
    assert explored(server) == [0, 1, 2, 3]
    do(server, "update_combatant", name="Alice", fields={"conditions": [TRUE_SIGHT]})
    # the whole corridor: True Sight reaches 24 tiles, in the dark as well
    assert explored(server) == list(range(12))


def test_see_invisible_does_not_see_through_darkness(server):
    do(server, "aoe_add", **DARK_AOE, hidden=False)
    do(server, "update_combatant", name="Alice", fields={"conditions": ["See-invisible"]})
    do(server, "place_token", name="Alice", pos=[0, 0])
    assert explored(server) == [0, 1, 2, 3]


def test_a_black_aoe_does_not_touch_sight(server):
    do(server, "aoe_add", **{**DARK_AOE, "color": "black"}, hidden=False)
    do(server, "place_token", name="Alice", pos=[0, 0])
    assert explored(server) == list(range(11))


# ------------------------------------------------------------ player's side


def test_player_mirror_applies_an_aoe_update():
    mirror = GameServer(snapshot_interval=0)
    client = PlayerClient(server=mirror, host="localhost", port=0, name="Alice")
    mirror.aoe_areas = [{"id": 3, "hidden": True, **DARK_AOE}, {"id": 4, **DARK_AOE}]
    client._apply_incremental(
        {"action": "aoe_updated", "aoe": {"id": 3, "hidden": False, **DARK_AOE}}
    )
    assert [a["id"] for a in mirror.aoe_areas] == [3, 4]
    assert mirror.aoe_areas[0]["hidden"] is False


def player_map(pos, conditions=(), hidden=False, color=DARKNESS):
    mirror = GameServer(snapshot_interval=0)
    # Dark map, Darkvision 10 tiles: within them only the Darkness limits sight
    mirror.visibility_radius = 10
    mirror.combatants.append(
        Combatant(
            "Alice", 10, pos=list(pos), is_pc=True, conditions=list(conditions),
            darkvision=True,
        )
    )
    mirror.combatants.append(Combatant("Wraith", 5, pos=[5, 0]))  # inside the zone
    mirror.aoe_areas = [{"id": 1, "hidden": hidden, **{**DARK_AOE, "color": color}}]
    mm = MapManager(mirror, "", map_data=CORRIDOR)
    mm._player_name = "Alice"
    mm._update_los()
    return mm


def test_player_looking_at_darkness_sees_the_whole_zone_as_blackness():
    mm = player_map((0, 0))
    assert cols(mm._current_los) == [0, 1, 2, 3]
    assert mm._dark_shown == set(ZONE)
    assert (5, 0) not in mm._current_los  # so the Wraith in it is not drawn
    assert not mm._explored_tiles & ZONE


def test_player_inside_darkness_sees_nothing_and_the_whole_map_goes_black():
    mm = player_map((5, 0))
    assert mm._current_los == set()
    assert mm._blind
    # Not just the zone: from inside there is no telling where it ends.
    mm.tile_size = 10
    surface = pygame.Surface((120 + TOOLBAR_WIDTH, 10))
    surface.fill((200, 200, 200))
    mm._draw_darkness(surface)
    assert all(
        surface.get_at((col * 10 + 5, 5))[:3] == mm._DARKNESS_SOLID for col in range(12)
    )


def test_only_a_player_inside_darkness_without_true_sight_is_blind():
    assert not player_map((0, 0))._blind  # outside, looking at it
    assert not player_map((5, 0), conditions=[TRUE_SIGHT])._blind
    assert not player_map((5, 0), hidden=True)._blind  # not cast yet
    assert not player_map((5, 0), color="black")._blind  # just a colour


def test_player_sees_again_on_leaving_the_darkness_and_keeps_the_memory():
    mm = player_map((0, 0))
    remembered = set(mm._explored_tiles)
    mm.server.combatants[0].pos = [5, 0]
    mm._update_los()
    assert mm._blind and mm._explored_tiles == remembered  # hidden, not erased
    mm.server.combatants[0].pos = [3, 0]
    mm._update_los()
    assert not mm._blind and cols(mm._current_los) == [0, 1, 2, 3]


def test_player_with_true_sight_sees_into_the_zone():
    mm = player_map((0, 0), conditions=[TRUE_SIGHT])
    assert (5, 0) in mm._current_los
    assert mm._dark_shown == set()
    # sees through all of it: the zone is tinted where it is in sight, and
    # none of it is painted solid
    tinted = [tiles for aoe, tiles in mm._scene_aoes if aoe["color"] == DARKNESS]
    assert tinted == [frozenset(ZONE)]


def test_player_is_not_affected_by_hidden_darkness_or_a_black_aoe():
    for mm in (player_map((0, 0), hidden=True), player_map((0, 0), color="black")):
        assert cols(mm._current_los) == list(range(11))
        assert mm._dark_shown == set()


def test_player_sight_follows_the_zone_being_revealed_and_removed():
    mm = player_map((0, 0), hidden=True)
    mm.server.aoe_areas = [{**mm.server.aoe_areas[0], "hidden": False}]
    mm._update_los()
    assert cols(mm._current_los) == [0, 1, 2, 3] and mm._dark_shown == set(ZONE)
    mm.server.aoe_areas = []
    mm._update_los()
    assert cols(mm._current_los) == list(range(11)) and mm._dark_shown == set()


def test_darkness_is_painted_solid_only_where_the_player_is_looking_at_it():
    mm = player_map((0, 0))
    mm.tile_size = 10
    surface = pygame.Surface((120 + TOOLBAR_WIDTH, 10))
    surface.fill((200, 200, 200))
    mm._draw_darkness(surface)
    solid = [surface.get_at((col * 10 + 5, 5))[:3] == mm._DARKNESS_SOLID for col in range(12)]
    assert solid == [col in (4, 5, 6, 7) for col in range(12)]


def test_dm_sees_no_light_glow_inside_darkness():
    server = GameServer(snapshot_interval=0)
    server.light_sources.append({"pos": [2, 0], "radius": 6, "color": "warm", "alpha": 200})
    server.aoe_areas = [{"id": 1, "hidden": False, **DARK_AOE}]
    mm = MapManager(server, "", map_data=CORRIDOR)
    mm.tile_size = 10
    surface = pygame.Surface((120 + TOOLBAR_WIDTH, 10))
    mm.draw_lights(surface)
    glow = [surface.get_at((col * 10 + 5, 5))[:3] != (0, 0, 0) for col in range(9)]
    assert glow == [True, True, True, True, False, False, False, False, False]


def test_only_the_dm_is_offered_darkness_in_the_picker():
    dm = MapManager(GameServer(snapshot_interval=0), "", map_data=CORRIDOR)
    assert DARKNESS in dm._aoe_picker_colors()
    dm._player_name = "Alice"
    assert DARKNESS not in dm._aoe_picker_colors()
    assert "black" in dm._aoe_picker_colors()
