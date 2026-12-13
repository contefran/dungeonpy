"""Tests for True Sight with a range.

True Sight is a condition (so it can have a duration) with a range per
character, 24 tiles unless changed.  Within the range the character sees in
the dark, sees through magical Darkness and sees Invisible creatures.
Beyond it the ordinary rules hold.
"""

import pytest

from Core.aoe import DARKNESS
from Core.combatant import (
    DEFAULT_TRUE_SIGHT_RADIUS,
    TRUE_SIGHT,
    Combatant,
    normalize_true_sight_radius,
)
from Core.los import compute_vision, hidden_darkness, in_range
from Core.map_manager import MapManager
from Core.server import GameServer

WIDTH = 30
CORRIDOR = [[1] * WIDTH]
ZONE = frozenset((c, 0) for c in range(8, 13))  # columns 8..12


def cols(tiles):
    return sorted(col for col, _row in tiles)


# --------------------------------------------------------------- the range


def test_the_standard_range_is_twenty_four_tiles():
    assert DEFAULT_TRUE_SIGHT_RADIUS == 24  # 120 ft
    assert Combatant("Mage", 5).true_sight_radius == 24
    assert Combatant.from_dict({"name": "Mage"}).true_sight_radius == 24  # older saves


@pytest.mark.parametrize(
    "given, kept",
    [(10, 10), ("7", 7), (0, 1), (-3, 1), (500, 30), (None, 24), ("far", 24), (True, 24)],
)
def test_the_range_is_kept_within_bounds(given, kept):
    assert normalize_true_sight_radius(given) == kept
    assert Combatant("Mage", 5, true_sight_radius=given).true_sight_radius == kept


def test_the_range_counts_only_while_the_condition_lasts():
    mage = Combatant("Mage", 5, true_sight_radius=10)
    assert mage.true_sight_range() == 0
    mage.conditions.append(TRUE_SIGHT)
    assert mage.true_sight_range() == 10
    mage.conditions.remove(TRUE_SIGHT)
    assert mage.true_sight_range() == 0
    assert mage.true_sight_radius == 10  # kept for the next time


def test_the_range_is_saved_with_the_combatant():
    data = Combatant("Mage", 5, true_sight_radius=10).to_dict()
    assert data["true_sight_radius"] == 10
    assert Combatant.from_dict(data).true_sight_radius == 10


# ---------------------------------------------------------------- the rule


def test_hidden_darkness_is_what_lies_beyond_the_range():
    assert hidden_darkness(ZONE, (0, 0)) == ZONE  # no True Sight: all of it
    assert hidden_darkness(ZONE, (0, 0), 10) == {(11, 0), (12, 0)}
    assert hidden_darkness(ZONE, (0, 0), 12) == frozenset()
    assert hidden_darkness(frozenset(), (0, 0), 5) == frozenset()
    assert in_range((0, 0), (3, 4), 5) and not in_range((0, 0), (4, 4), 5)


def test_true_sight_sees_in_the_dark_within_its_range():
    visible, dark_seen = compute_vision(CORRIDOR, (0, 0), 0, true_sight_radius=6)
    assert cols(visible) == [0, 1, 2, 3, 4, 5, 6]
    assert dark_seen == set()


def test_true_sight_is_the_farther_of_itself_and_the_viewers_own_sight():
    # Darkvision 12, True Sight 6: the Darkvision still reaches 12
    visible, _ = compute_vision(CORRIDOR, (0, 0), 12, true_sight_radius=6)
    assert cols(visible) == list(range(13))


def test_darkness_within_the_range_is_seen_through_and_beyond_it_blocks():
    # Daylight, True Sight 10: columns 8, 9, 10 of the zone are seen into;
    # 11 is its face from there on, and nothing behind it is seen.
    visible, dark_seen = compute_vision(
        CORRIDOR, (0, 0), 100, darkness=ZONE, true_sight_radius=10
    )
    assert cols(visible) == list(range(11))
    assert dark_seen == {(11, 0)}


def test_a_range_past_the_zone_sees_everything_behind_it():
    visible, dark_seen = compute_vision(
        CORRIDOR, (0, 0), 100, darkness=ZONE, true_sight_radius=12
    )
    assert cols(visible) == list(range(WIDTH))
    assert dark_seen == set()


def test_standing_in_a_darkness_larger_than_the_range():
    everywhere = frozenset((c, 0) for c in range(WIDTH))
    visible, dark_seen = compute_vision(
        CORRIDOR, (15, 0), 100, darkness=everywhere, true_sight_radius=3
    )
    assert cols(visible) == [12, 13, 14, 15, 16, 17, 18]  # 3 tiles each way
    assert dark_seen == {(11, 0), (19, 0)}  # the darkness closes in beyond
    # without True Sight: nothing at all
    assert compute_vision(CORRIDOR, (15, 0), 100, darkness=everywhere) == (
        set(), {(15, 0)},
    )


# ------------------------------------------------------------------ server


@pytest.fixture
def server(tmp_path):
    srv = GameServer(snapshot_interval=0)
    map_file = tmp_path / "map.txt"
    map_file.write_text("1" * WIDTH + "\n")
    srv.process_intent({"action": "load_map", "path": str(map_file)})  # dark
    srv.process_intent(
        {
            "action": "add_combatant",
            "combatant": {"name": "Mage", "initiative": 10, "hp": 10, "is_pc": True},
        }
    )
    return srv


def do(server, action, **fields):
    return server.process_intent({"action": action, **fields})


def explored(server, name="Mage"):
    return cols(server.explored_tiles.get(name, set()))


def mage(server):
    return server.combatants[0]


def test_the_condition_reveals_the_dark_up_to_the_range(server):
    do(server, "place_token", name="Mage", pos=[0, 0])
    assert explored(server) == []
    do(server, "update_combatant", name="Mage", fields={"conditions": [TRUE_SIGHT]})
    assert explored(server) == list(range(25))  # own tile + 24


def test_changing_the_range_changes_what_is_seen(server):
    do(server, "update_combatant", name="Mage", fields={"true_sight_radius": 4})
    assert mage(server).true_sight_radius == 4
    do(server, "place_token", name="Mage", pos=[0, 0])
    assert explored(server) == []  # the range alone gives nothing
    do(server, "update_combatant", name="Mage", fields={"conditions": [TRUE_SIGHT]})
    assert explored(server) == [0, 1, 2, 3, 4]
    events = do(server, "update_combatant", name="Mage", fields={"true_sight_radius": 9})
    assert explored(server) == list(range(10))
    assert any(e.get("action") == "explored_updated" for e in events)


def test_the_range_sent_to_the_server_is_kept_within_bounds(server):
    do(server, "update_combatant", name="Mage", fields={"true_sight_radius": 999})
    assert mage(server).true_sight_radius == 30
    do(server, "update_combatant", name="Mage", fields={"true_sight_radius": "junk"})
    assert mage(server).true_sight_radius == 24


def test_darkness_beyond_the_range_hides_what_is_behind_it(server):
    do(
        server, "aoe_add", shape="sphere", anchor=[10.5, 0.5], size=2, angle=0.0,
        aperture=53.0, color=DARKNESS, hidden=False,
    )
    dark = cols(server._sight_zones()["darkness"])
    do(server, "update_combatant", name="Mage",
       fields={"conditions": [TRUE_SIGHT], "true_sight_radius": dark[1]})
    do(server, "place_token", name="Mage", pos=[0, 0])
    # sees into the zone as far as the range goes, and no farther
    assert explored(server) == list(range(dark[1] + 1))


def test_when_the_duration_runs_out_true_sight_ends(server):
    do(server, "add_combatant", combatant={"name": "Orc", "initiative": 5, "hp": 5})
    do(server, "place_token", name="Mage", pos=[0, 0])
    do(
        server, "update_combatant", name="Mage",
        fields={
            "conditions": [TRUE_SIGHT],
            "condition_timers": {TRUE_SIGHT: [server.turn + 1, 10]},
            "true_sight_radius": 6,
        },
    )
    assert mage(server).true_sight_range() == 6
    while TRUE_SIGHT in mage(server).conditions:
        assert server.turn < 5
        do(server, "advance_turn")
    assert mage(server).true_sight_range() == 0
    assert mage(server).true_sight_radius == 6
    do(server, "move_token", name="Mage", pos=[20, 0])
    assert explored(server) == list(range(7))  # remembered; nothing new in the dark


def test_dragging_the_range_slider_is_one_undo_step(server):
    do(server, "update_combatant", name="Mage", fields={"conditions": [TRUE_SIGHT]})
    for radius in (20, 16, 12, 8):
        do(server, "update_combatant", name="Mage", fields={"true_sight_radius": radius})
    assert mage(server).true_sight_radius == 8
    do(server, "undo")
    assert mage(server).true_sight_radius == 24
    assert TRUE_SIGHT in mage(server).conditions


def test_a_duplicate_keeps_the_range_but_not_the_condition(server):
    do(server, "update_combatant", name="Mage",
       fields={"conditions": [TRUE_SIGHT], "true_sight_radius": 9})
    do(server, "duplicate_combatant", name="Mage")
    copy = next(c for c in server.combatants if c.name == "Mage 2")
    assert copy.true_sight_radius == 9 and copy.true_sight_range() == 0


# ---------------------------------------------------------- player's map


def player_map(radius, lit=True, zone=True, conditions=(TRUE_SIGHT,)):
    mirror = GameServer(snapshot_interval=0)
    mirror.map_lit = lit
    mirror.combatants.append(
        Combatant(
            "Mage", 10, pos=[0, 0], is_pc=True, conditions=list(conditions),
            true_sight_radius=radius,
        )
    )
    if zone:  # a line covering columns 8..12
        mirror.aoe_areas = [
            dict(
                id=1, hidden=False, shape="line", anchor=[8.0, 0.5], size=4,
                angle=0.0, aperture=53.0, color=DARKNESS,
            )
        ]
    mm = MapManager(mirror, "", map_data=CORRIDOR)
    mm._player_name = "Mage"
    mm._update_los()
    return mm


def test_the_zone_is_as_the_tests_assume():
    mm = player_map(10)
    assert mm.server._sight_zones(CORRIDOR)["darkness"] == ZONE


def test_player_sees_into_the_zone_as_far_as_the_range():
    mm = player_map(10)
    assert cols(mm._current_los) == list(range(11))
    tinted = [cols(tiles) for aoe, tiles in mm._scene_aoes if aoe["color"] == DARKNESS]
    assert tinted == [[8, 9, 10]]  # the overlay where she sees through
    assert mm._dark_shown == {(11, 0), (12, 0)}  # solid black, the rest overlaid
    assert not mm._blind


def test_player_without_the_condition_gets_nothing_from_the_range():
    mm = player_map(10, conditions=())
    assert cols(mm._current_los) == list(range(8))
    assert mm._dark_shown == ZONE


def test_player_in_the_dark_sees_by_true_sight():
    mm = player_map(5, lit=False, zone=False)
    assert cols(mm._current_los) == [0, 1, 2, 3, 4, 5]


def test_players_sight_follows_the_range_and_the_condition():
    mm = player_map(10)
    me = mm.server.combatants[0]
    me.true_sight_radius = 20  # past the zone
    mm._update_los()
    assert cols(mm._current_los) == list(range(WIDTH)) and mm._dark_shown == set()
    me.conditions = []  # the duration ran out
    mm._update_los()
    assert cols(mm._current_los) == list(range(8)) and mm._dark_shown == ZONE


def test_the_darkness_overlay_is_drawn_only_where_the_player_sees_through():
    import pygame

    from Core.map_manager import TOOLBAR_WIDTH

    mm = player_map(10)
    mm.tile_size = 10
    surface = pygame.Surface((WIDTH * 10 + TOOLBAR_WIDTH, 10))
    surface.fill((200, 200, 200))
    mm.draw_aoes(surface)

    def touched(col):
        return surface.get_at((col * 10 + 5, 5))[:3] != (200, 200, 200)

    assert [col for col in range(WIDTH) if touched(col)] == [8, 9, 10]


def test_invisible_creatures_are_seen_only_within_the_range():
    viewer = Combatant("Mage", 10, pos=[0, 0], conditions=[TRUE_SIGHT], true_sight_radius=5)
    near = Combatant("Imp", 5, pos=[5, 0], conditions=["Invisible"])
    far = Combatant("Stalker", 5, pos=[6, 0], conditions=["Invisible"])
    big = Combatant("Ogre", 5, pos=[6, 0], size=2)  # a 2x2 footprint from column 6
    assert MapManager._in_true_sight(viewer, near)
    assert not MapManager._in_true_sight(viewer, far)
    assert not MapManager._in_true_sight(viewer, big)
    viewer.true_sight_radius = 6
    assert MapManager._in_true_sight(viewer, far) and MapManager._in_true_sight(viewer, big)
    viewer.conditions = []
    assert not MapManager._in_true_sight(viewer, near)
