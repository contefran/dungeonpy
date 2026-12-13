"""Tests for the server's undo history: what a step restores, what it leaves
alone, how gestures merge into one step, and how the fog follows.
"""

import pytest

from Core.combatant import Combatant
from Core.map_manager import MapManager
from Core.protocol import validate_intent
from Core.server import UNDO_LIMIT, GameServer


class Clock:
    """A clock the test moves by hand."""

    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def server(clock):
    return GameServer(snapshot_interval=0, clock=clock)


def do(server, action, **fields):
    return server.process_intent({"action": action, **fields})


def add(server, name, initiative=10, **fields):
    # Everyone here has Darkvision: the fog tests rely on a limited sight
    # range, which is what Darkvision gives on a (dark) map.
    fields.setdefault("darkvision", True)
    do(
        server,
        "add_combatant",
        combatant={"name": name, "initiative": initiative, "hp": 10, **fields},
    )


def get(server, name):
    return next(c for c in server.combatants if c.name == name)


def load_map(server, tmp_path, text):
    """Load a map.  It stays dark, as a new map is; the characters see by
    Darkvision (see add()), 10 tiles unless a test says otherwise."""
    map_file = tmp_path / "map.txt"
    map_file.write_text(text)
    do(server, "load_map", path=str(map_file))
    server.visibility_radius = 10


def column_set(server, name):
    """Explored columns of a one-row map."""
    return {col for col, _row in server.explored_tiles.get(name, set())}


def history_event(events):
    return next(e for e in events if e.get("action") == "history_applied")


def snapshot_state(events):
    return next(e for e in events if e.get("type") == "snapshot")["state"]


# ------------------------------------------------------------------ protocol


def test_undo_and_redo_are_valid_intents():
    assert validate_intent({"action": "undo"}) == (True, None)
    assert validate_intent({"action": "redo"}) == (True, None)


# ------------------------------------------------------------- undo and redo


def test_undo_restores_hp_and_the_condition_damage_added(server):
    add(server, "Goblin")
    do(server, "apply_damage", name="Goblin", amount=10)
    assert get(server, "Goblin").hp == 0
    assert "Unconscious" in get(server, "Goblin").conditions

    events = do(server, "undo")
    assert get(server, "Goblin").hp == 10
    assert get(server, "Goblin").conditions == []
    assert history_event(events)["label"] == "10 damage to Goblin"
    assert history_event(events)["kind"] == "undo"


def test_undo_answers_with_a_snapshot_of_the_restored_state(server):
    add(server, "Goblin")
    do(server, "apply_damage", name="Goblin", amount=3)
    state = snapshot_state(do(server, "undo"))
    assert state["combatants"][0]["hp"] == 10
    assert state["forget_tiles"] == {}


def test_redo_reapplies_the_step(server):
    add(server, "Goblin")
    do(server, "apply_damage", name="Goblin", amount=3)
    do(server, "undo")
    events = do(server, "redo")
    assert get(server, "Goblin").hp == 7
    assert history_event(events)["label"] == "3 damage to Goblin"
    assert history_event(events)["kind"] == "redo"
    # ... and the redone step can be undone again
    do(server, "undo")
    assert get(server, "Goblin").hp == 10


def test_steps_are_undone_latest_first(server):
    add(server, "Goblin")
    do(server, "apply_damage", name="Goblin", amount=1)
    do(server, "apply_damage", name="Goblin", amount=2)
    do(server, "undo")
    assert get(server, "Goblin").hp == 9
    do(server, "undo")
    assert get(server, "Goblin").hp == 10
    do(server, "undo")  # the add itself
    assert server.combatants == []


def test_a_new_action_discards_the_redo_history(server):
    add(server, "Goblin")
    do(server, "apply_damage", name="Goblin", amount=3)
    do(server, "undo")
    do(server, "apply_heal", name="Goblin", amount=1)
    events = do(server, "redo")
    assert history_event(events)["label"] is None
    assert get(server, "Goblin").hp == 11  # the heal stands; the redo did nothing


def test_nothing_to_undo_or_redo_changes_nothing(server):
    for action in ("undo", "redo"):
        events = do(server, action)
        assert [e["action"] for e in events] == ["history_applied"]
        assert events[0]["label"] is None
        assert events[0]["can_undo"] is False and events[0]["can_redo"] is False


def test_history_event_reports_what_is_left(server):
    add(server, "Goblin")
    do(server, "apply_damage", name="Goblin", amount=1)
    event = history_event(do(server, "undo"))
    assert event["can_undo"] is True  # the add is still there
    assert event["can_redo"] is True


def test_an_intent_that_changes_nothing_is_not_a_step(server):
    add(server, "Goblin", pos=[2, 2])
    do(server, "move_token", name="Goblin", pos=[2, 2])  # dropped where it was
    do(server, "apply_damage", name="Nobody", amount=5)
    do(server, "undo")  # undoes the add: there was nothing else
    assert server.combatants == []


def test_undo_restores_a_deleted_combatant_and_the_active_turn(server):
    add(server, "A", 20)
    add(server, "B", 15)
    add(server, "C", 10)
    do(server, "advance_turn")  # B is active
    do(server, "delete_combatant", name="A")
    assert server.get_active().name == "B"
    do(server, "undo")
    assert [c.name for c in server.combatants] == ["A", "B", "C"]
    assert server.get_active().name == "B"


def test_undo_of_a_turn_brings_back_expired_conditions(server):
    add(server, "A", 20)
    add(server, "B", 10)
    do(
        server,
        "update_combatant",
        name="B",
        fields={"conditions": ["Prone"], "condition_timers": {"Prone": [1, 10]}},
    )
    do(server, "advance_turn")  # B's turn in round 1: Prone expires
    assert get(server, "B").conditions == []
    do(server, "undo")
    assert get(server, "B").conditions == ["Prone"]
    assert get(server, "B").condition_timers == {"Prone": [1, 10]}
    assert server.get_active().name == "A"


def test_undo_restores_doors_objects_and_lights(server):
    do(server, "toggle_door", x=4, y=1)
    do(server, "add_map_object", pos=[1, 1], icon="Chest.png", width=1, height=1)
    do(server, "add_light_source", pos=[2, 2], radius=4, color="warm")
    for _ in range(3):
        do(server, "undo")
    assert server.door_states == {}
    assert server.map_objects == []
    assert server.light_sources == []


def test_history_is_limited(server):
    add(server, "Goblin", hp=1000)
    for _ in range(UNDO_LIMIT + 10):
        do(server, "apply_damage", name="Goblin", amount=1)
    for _ in range(UNDO_LIMIT + 10):
        do(server, "undo")
    # Only the last UNDO_LIMIT hits came back; the older ones (and the add) stay.
    assert get(server, "Goblin").hp == 1000 - 10


def test_loading_a_map_clears_the_history(server, tmp_path):
    add(server, "Alice", is_pc=True)
    do(server, "apply_damage", name="Alice", amount=3)
    load_map(server, tmp_path, "1111\n")
    assert history_event(do(server, "undo"))["label"] is None
    assert get(server, "Alice").hp == 7


# ------------------------------------------------- what is outside the history


def test_undo_leaves_non_undoable_state_alone(server):
    add(server, "Goblin")
    do(server, "apply_damage", name="Goblin", amount=3)
    do(server, "highlight_tile", pos=[1, 1], owner="DM", color="gold")
    do(server, "set_player_lock", name="Alice", lock_type="move", locked=True)
    do(server, "set_visibility_radius", radius=7)
    do(server, "set_map_visible", visible=True)

    do(server, "undo")  # the damage: the four intents above are not steps
    assert get(server, "Goblin").hp == 10
    assert len(server.tile_highlights) == 1
    assert server.player_move_locks["Alice"] is True
    assert server.visibility_radius == 7
    assert server.map_visible is True


def test_an_identity_claimed_after_a_step_survives_its_undo(server):
    add(server, "Alice", is_pc=True)
    do(server, "apply_damage", name="Alice", amount=3)
    do(
        server,
        "claim_identity",
        name="Alice",
        color="#4488FF",
        icon="Alice.png",
        portrait_source="Human_09.png",
    )
    do(server, "undo")
    alice = get(server, "Alice")
    assert alice.hp == 10
    assert (alice.color, alice.icon) == ("#4488FF", "Alice.png")
    assert alice.portrait_source == "Human_09.png"
    do(server, "redo")
    assert get(server, "Alice").color == "#4488FF"


# ---------------------------------------------------- one gesture, one step

AOE = dict(anchor=[2.0, 2.0], shape="cone", size=3, angle=0.0, aperture=53.0, color="red")


def test_changing_an_aoe_is_one_step_and_keeps_its_id(server):
    do(server, "aoe_add", **AOE)
    original = dict(server.aoe_areas[0])
    # The map moves, rotates and hides an AoE with one aoe_update each
    do(server, "aoe_update", id=original["id"], fields={"anchor": [5.0, 5.0]})
    assert server.aoe_areas[0]["id"] == original["id"]

    events = do(server, "undo")
    assert history_event(events)["label"] == "change AoE"
    assert server.aoe_areas == [original]
    do(server, "redo")
    assert server.aoe_areas[0]["anchor"] == [5.0, 5.0]


def test_an_aoe_update_that_changes_nothing_is_not_a_step(server):
    do(server, "aoe_add", **AOE)
    do(server, "aoe_update", id=server.aoe_areas[0]["id"], fields={"angle": 0.0})
    do(server, "aoe_update", id=999, fields={"angle": 45.0})  # no such AoE
    do(server, "undo")  # undoes the add: there was nothing else
    assert server.aoe_areas == []


def test_removing_then_adding_an_aoe_is_two_steps(server):
    do(server, "aoe_add", **AOE)
    do(server, "aoe_remove", id=server.aoe_areas[0]["id"])
    do(server, "aoe_add", **{**AOE, "anchor": [5.0, 5.0]})

    do(server, "undo")
    assert server.aoe_areas == []
    do(server, "undo")
    assert server.aoe_areas[0]["anchor"] == [2.0, 2.0]


def test_dragging_the_sight_slider_is_one_step(server, clock):
    add(server, "Alice", is_pc=True)
    clock.now += 60
    for radius in (11, 12, 13, 14):
        do(server, "update_combatant", name="Alice", fields={"sight_radius": radius})
        clock.now += 0.2
    do(server, "undo")
    assert get(server, "Alice").sight_radius is None


def test_other_edits_are_never_merged(server, clock):
    add(server, "Alice", is_pc=True)
    do(server, "update_combatant", name="Alice", fields={"conditions": ["Prone"]})
    do(server, "update_combatant", name="Alice", fields={"conditions": ["Prone", "Deaf"]})
    do(server, "undo")
    assert get(server, "Alice").conditions == ["Prone"]


def test_a_step_is_not_merged_into_one_exposed_by_an_undo(server, clock):
    add(server, "Alice", is_pc=True)
    do(server, "update_combatant", name="Alice", fields={"sight_radius": 11})
    do(server, "apply_damage", name="Alice", amount=1)
    do(server, "undo")  # the slider step is on top again
    do(server, "update_combatant", name="Alice", fields={"sight_radius": 12})
    do(server, "undo")
    assert get(server, "Alice").sight_radius == 11


# ---------------------------------------------------------------------- fog

CORRIDOR = "1" * 12 + "\n"
#          col: 0123456789
DOOR_HALL = "2222222222\n" "2111311112\n" "2222222222\n"


def test_undoing_a_move_forgets_the_tiles_it_revealed(server, tmp_path):
    load_map(server, tmp_path, CORRIDOR)
    add(server, "Alice", is_pc=True, sight_radius=2)
    do(server, "place_token", name="Alice", pos=[0, 0])
    assert column_set(server, "Alice") == {0, 1, 2}
    do(server, "move_token", name="Alice", pos=[6, 0])
    assert column_set(server, "Alice") == {0, 1, 2, 4, 5, 6, 7, 8}

    state = snapshot_state(do(server, "undo"))
    assert get(server, "Alice").pos == [0, 0]
    assert column_set(server, "Alice") == {0, 1, 2}
    assert state["forget_tiles"] == {"Alice": [[c, 0] for c in (4, 5, 6, 7, 8)]}


def test_redo_reveals_the_tiles_again(server, tmp_path):
    load_map(server, tmp_path, CORRIDOR)
    add(server, "Alice", is_pc=True, sight_radius=2)
    do(server, "place_token", name="Alice", pos=[0, 0])
    do(server, "move_token", name="Alice", pos=[6, 0])
    do(server, "undo")
    events = do(server, "redo")
    assert column_set(server, "Alice") == {0, 1, 2, 4, 5, 6, 7, 8}
    assert any(e.get("action") == "explored_updated" for e in events)
    # and undoing the redone step forgets them once more
    do(server, "undo")
    assert column_set(server, "Alice") == {0, 1, 2}


def test_tiles_still_in_sight_after_the_undo_are_not_forgotten(server, tmp_path):
    load_map(server, tmp_path, CORRIDOR)
    do(server, "set_visibility_radius", radius=2)
    add(server, "Alice", is_pc=True)
    do(server, "place_token", name="Alice", pos=[0, 0])
    do(server, "move_token", name="Alice", pos=[3, 0])  # reveals 3, 4, 5
    do(server, "set_visibility_radius", radius=4)  # not a step; reveals 6, 7

    state = snapshot_state(do(server, "undo"))  # the move
    # Back at column 0 with radius 4, columns 3 and 4 are in sight anyway.
    assert state["forget_tiles"] == {"Alice": [[5, 0]]}
    assert column_set(server, "Alice") == {0, 1, 2, 3, 4, 6, 7}


def test_opening_a_door_reveals_what_is_behind_it_and_undo_takes_it_back(
    server, tmp_path
):
    load_map(server, tmp_path, DOOR_HALL)
    add(server, "Alice", is_pc=True)
    do(server, "place_token", name="Alice", pos=[1, 1])
    assert (5, 1) not in server.explored_tiles["Alice"]

    events = do(server, "toggle_door", x=4, y=1)
    assert (8, 1) in server.explored_tiles["Alice"]
    assert any(e.get("action") == "explored_updated" for e in events)

    state = snapshot_state(do(server, "undo"))
    assert server.door_states.get((1, 4), "closed") == "closed"
    assert (5, 1) not in server.explored_tiles["Alice"]
    assert [5, 1] in state["forget_tiles"]["Alice"]
    assert (4, 1) in server.explored_tiles["Alice"]  # the door itself is in sight


def test_other_characters_keep_their_fog(server, tmp_path):
    load_map(server, tmp_path, CORRIDOR)
    add(server, "Alice", is_pc=True, sight_radius=2)
    add(server, "Bob", is_pc=True, sight_radius=2)
    do(server, "place_token", name="Alice", pos=[0, 0])
    do(server, "place_token", name="Bob", pos=[9, 0])
    bob_before = set(server.explored_tiles["Bob"])
    do(server, "move_token", name="Alice", pos=[4, 0])
    state = snapshot_state(do(server, "undo"))
    assert server.explored_tiles["Bob"] == bob_before
    assert "Bob" not in state["forget_tiles"]


def test_a_visible_light_extends_the_explored_tiles(server, tmp_path):
    load_map(server, tmp_path, CORRIDOR)
    add(server, "Alice", is_pc=True, sight_radius=2)
    do(server, "place_token", name="Alice", pos=[0, 0])
    do(server, "add_light_source", pos=[2, 0], radius=3, color="warm")
    assert column_set(server, "Alice") == {0, 1, 2, 3, 4, 5}
    do(server, "undo")  # the light
    assert column_set(server, "Alice") == {0, 1, 2}


# ------------------------------------------------------------ player's map


def test_player_map_forgets_tiles_and_door_memory_on_its_own_thread():
    mirror = GameServer(snapshot_interval=0)
    mm = MapManager(mirror, "", map_data=[[1] * 6])
    mm._player_name = "Alice"
    mm._explored_tiles = {(0, 0), (1, 0), (2, 0), (3, 0)}
    mirror.known_doors = {"Alice": {(0, 3): "open", (0, 1): "open"}}

    mm._sync_from_snapshot({"forget_tiles": {"Alice": [[2, 0], [3, 0]], "Bob": [[0, 0]]}})
    # Nothing is dropped by the event itself, only at the start of a frame.
    assert (3, 0) in mm._explored_tiles
    mm._apply_forgotten_tiles()
    assert mm._explored_tiles == {(0, 0), (1, 0)}
    assert mirror.known_doors["Alice"] == {(0, 1): "open"}


def test_dm_map_reports_what_was_undone():
    server = GameServer(snapshot_interval=0)
    mm = MapManager(server, "", map_data=[[1] * 6])
    mm.handle_server_event(
        {"type": "event", "action": "history_applied", "kind": "undo", "label": "move Gale"}
    )
    assert mm._flash[0] == "Undid: move Gale"
    mm.handle_server_event(
        {"type": "event", "action": "history_applied", "kind": "redo", "label": None}
    )
    assert mm._flash[0] == "Nothing to redo"


def test_player_map_drops_a_stale_open_door_before_it_leaks_tiles():
    # The player last saw the door at column 4 open; an undo closed it again,
    # which leaves the server with no state for it at all.
    mirror = GameServer(snapshot_interval=0)
    mirror.visibility_radius = 10
    mirror.combatants.append(
        Combatant("Alice", 10, pos=[1, 1], is_pc=True, darkvision=True)
    )
    grid = [[int(ch) for ch in line] for line in DOOR_HALL.split()]
    mm = MapManager(mirror, "", map_data=grid)
    mm._player_name = "Alice"
    mirror.known_doors = {"Alice": {(1, 4): "open"}}

    mm._update_los()
    assert mirror.known_doors["Alice"] == {(1, 4): "closed"}  # seen as it is now
    assert mm._door_state(3, (1, 4)) == "closed"
    assert (4, 1) in mm._current_los  # the door itself
    assert (5, 1) not in mm._current_los
    assert (5, 1) not in mm._explored_tiles  # not even for one frame
