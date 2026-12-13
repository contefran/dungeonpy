"""Tests for Darkvision.

A flag per character, not a condition.  On a dark map a character with
Darkvision sees everything in line within its range (its "sight radius"),
whatever the light; without it, only what a light falls on.  Magical
Darkness stops it.  On a lit map nobody's sight is limited and the flag and
the range play no part.
"""

import pytest

from Core.aoe import DARKNESS
from Core.combatant import (
    DAYLIGHT_SIGHT_RADIUS,
    DEFAULT_SIGHT_RADIUS,
    Combatant,
)
from Core.los import compute_los, compute_vision
from Core.map_manager import MapManager
from Core.server import GameServer

WIDTH = 20
CORRIDOR = [[1] * WIDTH]


def cols(tiles):
    return sorted(col for col, _row in tiles)


# ---------------------------------------------------------------- the flag


def test_darkvision_is_off_unless_given():
    assert Combatant("Orc", 5).darkvision is False
    assert Combatant.from_dict({"name": "Orc"}).darkvision is False  # older saves
    assert Combatant("Elf", 5, darkvision=True).to_dict()["darkvision"] is True
    assert Combatant.from_dict({"name": "Elf", "darkvision": True}).darkvision is True


def test_the_usual_range_is_twelve_tiles():
    assert DEFAULT_SIGHT_RADIUS == 12  # 60 ft
    assert GameServer(snapshot_interval=0).visibility_radius == 12


# ------------------------------------------------------------------ server


@pytest.fixture
def server(tmp_path):
    srv = GameServer(snapshot_interval=0)
    map_file = tmp_path / "map.txt"
    map_file.write_text("1" * WIDTH + "\n")
    srv.process_intent({"action": "load_map", "path": str(map_file)})  # dark
    for name in ("Elf", "Human"):
        srv.process_intent(
            {
                "action": "add_combatant",
                "combatant": {"name": name, "initiative": 10, "hp": 10, "is_pc": True},
            }
        )
    return srv


def do(server, action, **fields):
    return server.process_intent({"action": action, **fields})


def give_darkvision(server, name="Elf", on=True):
    return do(server, "update_combatant", name=name, fields={"darkvision": on})


def explored(server, name="Elf"):
    return cols(server.explored_tiles.get(name, set()))


def get(server, name):
    return next(c for c in server.combatants if c.name == name)


def test_in_the_dark_only_the_one_with_darkvision_sees(server):
    give_darkvision(server)
    do(server, "place_token", name="Elf", pos=[0, 0])
    do(server, "place_token", name="Human", pos=[0, 0])
    assert explored(server, "Elf") == list(range(13))  # own tile + 12
    assert explored(server, "Human") == []


def test_giving_darkvision_reveals_at_once_and_undo_takes_it_back(server):
    do(server, "place_token", name="Elf", pos=[0, 0])
    assert explored(server) == []
    events = give_darkvision(server)
    assert get(server, "Elf").darkvision is True
    assert events[0]["combatant"]["darkvision"] is True
    assert explored(server) == list(range(13))
    assert any(e.get("action") == "explored_updated" for e in events)

    undone = do(server, "undo")
    assert get(server, "Elf").darkvision is False
    assert explored(server) == []
    state = next(e for e in undone if e.get("type") == "snapshot")["state"]
    assert len(state["forget_tiles"]["Elf"]) == 13


def test_taking_darkvision_away_keeps_what_was_seen_but_shows_nothing_new(server):
    give_darkvision(server)
    do(server, "place_token", name="Elf", pos=[0, 0])
    give_darkvision(server, on=False)
    assert server.unaided_sight_for(get(server, "Elf")) == 0
    do(server, "move_token", name="Elf", pos=[7, 0])
    assert explored(server) == list(range(13))  # remembered, nothing added


def test_the_range_is_the_characters_own_or_the_default(server):
    give_darkvision(server)
    elf = get(server, "Elf")
    assert server.unaided_sight_for(elf) == 12
    do(server, "update_combatant", name="Elf", fields={"sight_radius": 4})
    assert server.unaided_sight_for(elf) == 4
    do(server, "place_token", name="Elf", pos=[0, 0])
    assert explored(server) == [0, 1, 2, 3, 4]

    # the default moved by the DM, and the character back to following it
    do(server, "set_visibility_radius", radius=6)
    assert server.unaided_sight_for(elf) == 4  # its own range still rules
    do(server, "update_combatant", name="Elf", fields={"sight_radius": None})
    assert server.unaided_sight_for(elf) == 6
    assert explored(server) == [0, 1, 2, 3, 4, 5, 6]


def test_the_range_alone_gives_no_sight_in_the_dark(server):
    do(server, "update_combatant", name="Human", fields={"sight_radius": 30})
    do(server, "place_token", name="Human", pos=[0, 0])
    assert server.unaided_sight_for(get(server, "Human")) == 0
    assert explored(server, "Human") == []


def test_light_beyond_the_range_is_still_seen(server):
    give_darkvision(server)
    do(server, "update_combatant", name="Elf", fields={"sight_radius": 3})
    do(server, "add_light_source", pos=[15, 0], radius=1, color="warm")
    do(server, "place_token", name="Elf", pos=[0, 0])
    assert explored(server) == [0, 1, 2, 3, 14, 15, 16]


def test_magical_darkness_stops_darkvision(server):
    give_darkvision(server)
    do(
        server, "aoe_add", shape="line", anchor=[5.0, 0.5], size=2, angle=0.0,
        aperture=53.0, color=DARKNESS, hidden=False,
    )
    do(server, "place_token", name="Elf", pos=[0, 0])
    seen = explored(server)
    dark = cols(server._sight_zones()["darkness"])
    assert dark and min(dark) <= 12  # the zone is within the range
    assert seen == list(range(min(dark)))  # up to the zone, nothing in or past it


def test_on_a_lit_map_everyone_sees_everything_in_line(server):
    do(server, "set_map_lit", lit=True)
    do(server, "set_visibility_radius", radius=2)
    do(server, "update_combatant", name="Human", fields={"sight_radius": 1})
    do(server, "place_token", name="Elf", pos=[0, 0])
    do(server, "place_token", name="Human", pos=[0, 0])
    assert server.unaided_sight_for(get(server, "Human")) == DAYLIGHT_SIGHT_RADIUS
    assert explored(server, "Elf") == list(range(WIDTH))
    assert explored(server, "Human") == list(range(WIDTH))


def test_darkvision_is_stored_as_a_plain_yes_or_no(server):
    give_darkvision(server, on="yes")
    assert get(server, "Elf").darkvision is True
    give_darkvision(server, on=0)
    assert get(server, "Elf").darkvision is False


def test_darkvision_survives_save_and_load_and_reaches_the_players(server, tmp_path):
    give_darkvision(server)
    state = server.get_snapshot()["state"]
    assert {c["name"]: c["darkvision"] for c in state["combatants"]} == {
        "Elf": True, "Human": False,
    }
    path = str(tmp_path / "save.json")
    server.save_to_file(path)
    loaded = GameServer(snapshot_interval=0)
    loaded.load_from_file(path)
    assert {c.name: c.darkvision for c in loaded.combatants} == {
        "Elf": True, "Human": False,
    }


def test_a_duplicate_keeps_the_darkvision_and_its_range(server):
    give_darkvision(server)
    do(server, "update_combatant", name="Elf", fields={"sight_radius": 24})
    do(server, "duplicate_combatant", name="Elf")
    copy = get(server, "Elf 2")
    assert copy.darkvision is True and copy.sight_radius == 24


# ------------------------------------------------------------- the picture


def test_what_darkvision_shows_is_drawn_without_shadow():
    # Light level 1 = as drawn, no shadow: the same as daylight.
    levels = {}
    visible, _ = compute_vision(CORRIDOR, (0, 0), 5, levels=levels)
    assert cols(visible) == [0, 1, 2, 3, 4, 5]
    assert all(levels[tile] >= 1.0 for tile in visible)


def player_map(darkvision, lit=False, radius=None):
    mirror = GameServer(snapshot_interval=0)
    mirror.map_lit = lit
    mirror.combatants.append(
        Combatant(
            "Elf", 10, pos=[0, 0], is_pc=True, darkvision=darkvision,
            sight_radius=radius,
        )
    )
    mirror.combatants.append(Combatant("Wraith", 5, pos=[5, 0]))
    mm = MapManager(mirror, "", map_data=CORRIDOR)
    mm._player_name = "Elf"
    mm._update_los()
    return mm


def test_player_with_darkvision_sees_the_room_and_the_creatures_in_it():
    mm = player_map(darkvision=True)
    assert cols(mm._current_los) == list(range(13))
    assert (5, 0) in mm._current_los  # so the Wraith in the dark is drawn
    assert cols(mm._explored_tiles) == list(range(13))


def test_player_without_darkvision_sees_nothing_in_the_dark():
    mm = player_map(darkvision=False, radius=30)
    assert mm._current_los == set()


def test_players_map_follows_darkvision_and_its_range_being_changed():
    mm = player_map(darkvision=False)
    elf = mm.server.combatants[0]
    assert mm._current_los == set()

    elf.darkvision = True  # as a combatant_updated from the DM would
    mm._update_los()
    assert cols(mm._current_los) == list(range(13))

    elf.sight_radius = 3
    mm._update_los()
    assert cols(mm._current_los) == [0, 1, 2, 3]

    elf.darkvision = False
    mm._update_los()
    assert mm._current_los == set()
    assert cols(mm._explored_tiles) == list(range(13))  # remembered


def test_player_on_a_lit_map_sees_to_the_end_whatever_the_range():
    mm = player_map(darkvision=False, lit=True, radius=1)
    assert cols(mm._current_los) == list(range(WIDTH))


# ----------------------------------------------------- daylight on a small map


def test_a_radius_larger_than_the_map_sees_what_a_just_large_enough_one_does():
    grid = [
        [2, 2, 2, 2, 2, 2, 2, 2, 2],
        [2, 1, 1, 1, 2, 1, 1, 1, 2],
        [2, 1, 1, 1, 3, 1, 1, 1, 2],
        [2, 1, 1, 1, 2, 1, 1, 1, 2],
        [2, 2, 2, 2, 2, 2, 2, 2, 2],
    ]
    doors = {(2, 4): "open"}
    for pos in ((1, 1), (3, 2), (7, 3), (0, 0), (8, 4)):
        enough = compute_los(grid, pos, 20, doors)
        assert compute_los(grid, pos, DAYLIGHT_SIGHT_RADIUS, doors) == enough
