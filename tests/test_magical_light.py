"""Tests for Magical Light: a zone that lights like a light, that Darkness
cannot stop, and that cancels Darkness where the two overlap.
"""

import pytest

from Core.aoe import (
    AOE_COLOR_NAMES,
    DARKNESS,
    DM_ONLY_COLORS,
    MAGICAL_LIGHT,
    sight_zones,
    zone_signature,
)
from Core.combatant import Combatant
from Core.los import compute_vision
from Core.map_manager import MapManager
from Core.server import GameServer

CORRIDOR = [[1] * 12]  # one row, columns 0..11


def sphere(color, centre_col, size, **extra):
    """A sphere on the corridor covering centre_col - size .. centre_col + size + 1."""
    return {
        "id": extra.pop("id", 1),
        "anchor": [centre_col + 1.0, 0.5],
        "shape": "sphere",
        "size": size,
        "angle": 0.0,
        "aperture": 53.0,
        "color": color,
        "hidden": False,
        **extra,
    }


DARK = sphere(DARKNESS, 5, 1, id=1)  # columns 4..7
LIGHT = sphere(MAGICAL_LIGHT, 7, 1, id=2)  # columns 6..9


def cols(tiles):
    return sorted(col for col, _row in tiles)


def vision(origin, radius, aoes, lights=(), **kwargs):
    zones = sight_zones(aoes, CORRIDOR)
    return compute_vision(
        CORRIDOR,
        origin,
        radius,
        lights,
        darkness=zones["darkness"],
        light_zones=zones["light_zones"],
        **kwargs,
    )


# ----------------------------------------------------------- the two zones


def test_the_test_zones_cover_what_they_say():
    assert cols(sight_zones([DARK], CORRIDOR)["darkness"]) == [4, 5, 6, 7]
    assert cols(sight_zones([LIGHT], CORRIDOR)["light_zones"][0]["tiles"]) == [6, 7, 8, 9]


def test_where_they_overlap_darkness_and_magical_light_cancel_each_other():
    zones = sight_zones([DARK, LIGHT], CORRIDOR)
    assert cols(zones["cancelled"]) == [6, 7]
    assert cols(zones["darkness"]) == [4, 5]  # what is left of the Darkness
    assert [cols(z) for z in zones["darkness_zones"]] == [[4, 5]]
    assert cols(zones["light_zones"][0]["tiles"]) == [8, 9]  # and of the light


def test_a_hidden_zone_cancels_nothing():
    hidden_light = {**LIGHT, "hidden": True}
    zones = sight_zones([DARK, hidden_light], CORRIDOR)
    assert cols(zones["darkness"]) == [4, 5, 6, 7] and zones["light_zones"] == []
    hidden_dark = {**DARK, "hidden": True}
    zones = sight_zones([hidden_dark, LIGHT], CORRIDOR)
    assert zones["darkness"] == frozenset() and zones["cancelled"] == frozenset()
    assert cols(zones["light_zones"][0]["tiles"]) == [6, 7, 8, 9]


def test_magical_light_is_a_dm_only_zone_not_a_colour():
    assert MAGICAL_LIGHT in DM_ONLY_COLORS and DARKNESS in DM_ONLY_COLORS
    assert MAGICAL_LIGHT not in AOE_COLOR_NAMES


def test_zone_signature_follows_both_zones_and_ignores_the_rest():
    red = sphere("red", 2, 1, id=9)
    assert zone_signature([DARK, LIGHT]) == zone_signature([red, DARK, {**LIGHT, "id": 7}])
    assert zone_signature([DARK]) != zone_signature([DARK, LIGHT])
    assert zone_signature([{**LIGHT, "hidden": True}, red]) == ()


# ------------------------------------------------------------ what is seen


def test_alone_it_lights_its_tiles_like_a_light():
    visible, _ = vision((0, 0), 0, [LIGHT])  # a dark map
    assert cols(visible) == [6, 7, 8, 9]
    levels = {}
    vision((0, 0), 0, [LIGHT], levels=levels)
    # brightest at its anchor (between columns 7 and 8), fading to nothing at
    # its edge, like a light source at the edge of its radius
    assert levels[(7, 0)] == levels[(8, 0)] > 0.5
    assert levels[(6, 0)] == levels[(9, 0)] == 0.0


def test_the_cancelled_tiles_are_neither_dark_nor_lit():
    # dark map: the light's own tiles 8, 9 are seen; the cancelled 6, 7 are
    # plain unlit floor (not seen, but not Darkness either); 4, 5 still dark
    visible, dark_seen = vision((11, 0), 0, [DARK, LIGHT])
    assert cols(visible) == [8, 9]
    assert dark_seen == set()

    # lit map, looking from the far side: she sees through the cancelled
    # tiles up to what is left of the Darkness
    visible, dark_seen = vision((11, 0), 20, [DARK, LIGHT])
    assert cols(visible) == [6, 7, 8, 9, 10, 11]
    assert dark_seen == {(5, 0)}


def test_an_ordinary_light_can_light_the_cancelled_tiles():
    torch = [{"pos": [7, 0], "radius": 3}]
    visible, _ = vision((11, 0), 0, [DARK], torch)
    assert visible == set()  # swallowed: the torch stands in Darkness
    visible, _ = vision((11, 0), 0, [DARK, LIGHT], torch)
    assert {(6, 0), (7, 0)} <= visible  # Darkness cancelled there: it shines
    assert not {(4, 0), (5, 0)} & visible  # but not into what is left


def test_darkness_does_not_stop_magical_light():
    # a wide light over the whole zone: it lights both sides of it
    wide = sphere(MAGICAL_LIGHT, 5, 4, id=2)  # columns 1..10
    zones = sight_zones([DARK, wide], CORRIDOR)
    assert zones["darkness"] == frozenset()  # all of it cancelled
    visible, _ = vision((11, 0), 0, [DARK, wide])
    assert cols(visible) == [1, 2, 3, 8, 9, 10]  # lit on both sides, not in between


def test_its_light_does_not_spill_onto_the_tiles_it_cancelled():
    levels = {}
    vision((11, 0), 0, [DARK, LIGHT], levels=levels)
    assert (7, 0) not in levels and (6, 0) not in levels


def test_a_viewer_standing_on_a_cancelled_tile_is_not_blind():
    visible, dark_seen = vision((7, 0), 20, [DARK, LIGHT])
    assert (11, 0) in visible and dark_seen == {(5, 0)}
    blind, _ = vision((7, 0), 20, [DARK])
    assert blind == set()


def test_walls_around_a_magical_light_show():
    room = [
        [2, 2, 2, 2, 2],
        [2, 1, 1, 1, 2],
        [2, 1, 1, 1, 2],
        [2, 2, 2, 2, 2],
    ]
    light = {**sphere(MAGICAL_LIGHT, 0, 3), "anchor": [2.5, 2.0]}
    zones = sight_zones([light], room)
    visible, _ = compute_vision(room, (1, 1), 0, light_zones=zones["light_zones"])
    assert {(1, 1), (3, 2)} <= visible  # the floor
    assert {(0, 0), (2, 0), (4, 3)} <= visible  # walls and corners


# ------------------------------------------------------------------ server


@pytest.fixture
def server(tmp_path):
    srv = GameServer(snapshot_interval=0)
    map_file = tmp_path / "map.txt"
    map_file.write_text("1" * 12 + "\n")
    srv.process_intent({"action": "load_map", "path": str(map_file)})
    srv.map_lit = True  # daylight, so that only the zones limit sight
    srv.process_intent(
        {
            "action": "add_combatant",
            "combatant": {"name": "Alice", "initiative": 10, "hp": 10, "is_pc": True},
        }
    )
    return srv


def add_zone(server, aoe, **changes):
    fields = {k: v for k, v in {**aoe, **changes}.items() if k != "id"}
    server.process_intent({"action": "aoe_add", **fields})
    return server.aoe_areas[-1]["id"]


def explored(server, name="Alice"):
    return cols(server.explored_tiles.get(name, set()))


def test_revealing_a_magical_light_opens_up_the_darkness_and_undo_closes_it(server):
    add_zone(server, DARK)
    light_id = add_zone(server, LIGHT, hidden=True)
    server.process_intent({"action": "place_token", "name": "Alice", "pos": [11, 0]})
    assert explored(server) == [8, 9, 10, 11]  # up to the Darkness

    events = server.process_intent(
        {"action": "aoe_update", "id": light_id, "fields": {"hidden": False}}
    )
    assert explored(server) == [6, 7, 8, 9, 10, 11]
    assert any(e.get("action") == "explored_updated" for e in events)

    undone = server.process_intent({"action": "undo"})
    assert explored(server) == [8, 9, 10, 11]
    state = next(e for e in undone if e.get("type") == "snapshot")["state"]
    assert state["forget_tiles"] == {"Alice": [[6, 0], [7, 0]]}


def test_on_a_dark_map_a_magical_light_is_what_lets_her_see(server):
    server.map_lit = False
    server.process_intent({"action": "place_token", "name": "Alice", "pos": [0, 0]})
    assert explored(server) == []
    add_zone(server, LIGHT)
    assert explored(server) == [6, 7, 8, 9]


# ----------------------------------------------------------- player's map


def player_map(aoes, pos=(11, 0), lit=True, conditions=()):
    mirror = GameServer(snapshot_interval=0)
    mirror.map_lit = lit
    mirror.combatants.append(
        Combatant("Alice", 10, pos=list(pos), is_pc=True, conditions=list(conditions))
    )
    mirror.aoe_areas = [dict(a) for a in aoes]
    mm = MapManager(mirror, "", map_data=CORRIDOR)
    mm._player_name = "Alice"
    mm._update_los()
    return mm


def test_player_sees_into_the_cancelled_part_and_the_rest_stays_black():
    mm = player_map([DARK, LIGHT])
    assert cols(mm._current_los) == [6, 7, 8, 9, 10, 11]
    assert cols(mm._dark_shown) == [4, 5]  # the black zone, minus the hole
    # where the two overlap (columns 6, 7) neither is drawn: the light's
    # tint is on the rest of its zone only
    tinted = [cols(tiles) for aoe, tiles in mm._scene_aoes if aoe["color"] == MAGICAL_LIGHT]
    assert tinted == [[8, 9]]


def test_player_map_follows_a_magical_light_being_added_and_removed():
    mm = player_map([DARK])
    assert cols(mm._current_los) == [8, 9, 10, 11]
    mm.server.aoe_areas = [dict(DARK), dict(LIGHT)]
    mm._update_los()
    assert cols(mm._current_los) == [6, 7, 8, 9, 10, 11]
    mm.server.aoe_areas = [dict(DARK)]
    mm._update_los()
    assert cols(mm._current_los) == [8, 9, 10, 11] and cols(mm._dark_shown) == [4, 5, 6, 7]


def test_the_picker_offers_both_zones_to_the_dm_only():
    dm = MapManager(GameServer(snapshot_interval=0), "", map_data=CORRIDOR)
    assert dm._aoe_picker_colors()[-2:] == (DARKNESS, MAGICAL_LIGHT)
    dm._player_name = "Alice"
    assert not set(DM_ONLY_COLORS) & set(dm._aoe_picker_colors())


def test_the_picker_dialog_script_is_valid_and_names_both_zones(monkeypatch):
    import subprocess

    captured = {}

    def fake_run(cmd, **kwargs):
        captured["cmd"] = cmd
        return subprocess.CompletedProcess(cmd, 0, stdout="sphere\n3\n0.0\nmagical_light\n")

    monkeypatch.setattr(subprocess, "run", fake_run)
    dm = MapManager(GameServer(snapshot_interval=0), "", map_data=CORRIDOR)
    params = dm._run_aoe_picker_subprocess()
    assert params == {"shape": "sphere", "size": 3, "aperture": 0.0, "color": MAGICAL_LIGHT}
    script, colors = captured["cmd"][2], captured["cmd"][3]
    compile(script, "<aoe picker>", "exec")  # the dialog code at least parses
    assert "Magical Light (cancels Darkness)" in script
    assert colors.split(",")[-2:] == [DARKNESS, MAGICAL_LIGHT]
