"""Tests for step 4 of sending players only what they know: the map itself.
A player's program is sent the tiles the character has seen, nothing else:
not the grid, not the objects in rooms never seen, not where the map file is.
A secret door is a wall, and a trap plain floor, until seen for what it is."""

import asyncio
import json
import random

import pytest
import websockets

from Core.map_manager import MapManager
from Core.player_client import PlayerClient
from Core.server import GameServer
from Core.ws_bridge import WSBridge

# Two rooms and a corridor.  3 = door, 5 = secret door, 6 = trap.
#        col: 0123456789012345
MAP = """\
2222222222222222
2111311112111112
2111211612111112
2111211115111112
2222222222222222
"""
GRID = [[int(ch) for ch in line] for line in MAP.split()]
DOOR, TRAP, SECRET = (4, 1), (7, 2), (9, 3)  # (col, row)


def do(server, action, **fields):
    return server.process_intent({"action": action, **fields})


@pytest.fixture
def server(tmp_path):
    """Dark map.  Alice, in the left room, sees 2 tiles around her."""
    srv = GameServer(snapshot_interval=0)
    map_file = tmp_path / "rooms.txt"
    map_file.write_text(MAP)
    do(srv, "load_map", path=str(map_file))
    for name in ("Alice", "Bob"):
        do(srv, "add_combatant",
           combatant={"name": name, "initiative": 10, "hp": 10, "is_pc": True})
    do(srv, "update_combatant", name="Alice", fields={"darkvision": True, "sight_radius": 2})
    do(srv, "place_token", name="Alice", pos=[2, 2])
    return srv


def triples(flat):
    return {(c, r): t for c, r, t in zip(flat[0::3], flat[1::3], flat[2::3])}


def snapshot_for(server, name="Alice"):
    return server.get_snapshot(player_name=name)["state"]


# ---------------------------------------------------------- what is sent


def test_a_players_snapshot_holds_the_tiles_seen_and_not_the_map(server):
    state = snapshot_for(server)
    assert state["map_grid"] is None and state["map_path"] is None
    assert state["map_size"] == [16, 5]
    tiles = triples(state["map_tiles"])
    assert set(tiles) == server.explored_tiles["Alice"]
    assert all(tiles[(c, r)] == GRID[r][c] for c, r in tiles)
    assert (13, 2) not in tiles  # the far room: never seen, not sent
    # the DM's own snapshot is the whole map
    whole = server.get_snapshot()["state"]
    assert whole["map_grid"] == GRID and whole["map_path"]
    # ...and a general snapshot made personal is cut the same way
    personal = server.personal_snapshot(server.get_snapshot(), "Alice")["state"]
    assert personal["map_grid"] is None and triples(personal["map_tiles"]) == tiles


def test_a_player_who_has_seen_nothing_is_sent_no_tile(server):
    state = snapshot_for(server, "Bob")  # not placed yet
    assert state["map_size"] == [16, 5] and state["map_tiles"] == []


def test_tiles_arrive_as_they_are_explored(server):
    do(server, "toggle_door", x=4, y=1)
    events = do(server, "move_token", name="Alice", pos=[3, 1])  # by the open door
    explored = next(e for e in events if e.get("action") == "explored_updated")
    new = triples(explored["tiles"])
    assert set(new) == {tuple(t) for t in explored["new_tiles"]}  # exactly the new tiles
    assert new[(5, 1)] == 1 and all(t == GRID[r][c] for (c, r), t in new.items())


def test_a_secret_door_is_a_wall_and_a_trap_is_floor_until_seen_for_what_it_is(server):
    do(server, "toggle_door", x=4, y=1)
    do(server, "move_token", name="Alice", pos=[7, 1])  # in the corridor: sees both
    tiles = triples(snapshot_for(server)["map_tiles"])
    assert tiles[TRAP] == 1 and tiles[SECRET] == 2  # plain floor, a wall
    assert server.known_tile("Alice", *TRAP) == 1 and server.known_tile("Alice", *SECRET) == 2

    events = do(server, "toggle_door", x=7, y=2, tile_type=6)  # the trap is revealed
    seen = next(e for e in events if e.get("action") == "doors_seen")
    assert triples(seen["tiles"]) == {TRAP: 6}
    events = do(server, "toggle_door", x=9, y=3, tile_type=5)  # the secret door opens
    seen = next(e for e in events if e.get("action") == "doors_seen")
    assert triples(seen["tiles"])[SECRET] == 5
    tiles = triples(snapshot_for(server)["map_tiles"])
    assert tiles[TRAP] == 6 and tiles[SECRET] == 5


def test_a_hidden_trap_leaves_no_trace_anywhere_in_what_a_player_is_sent(server):
    do(server, "toggle_door", x=4, y=1)
    everything = []
    everything += do(server, "move_token", name="Alice", pos=[7, 1])  # standing by it
    everything.append(server.get_snapshot(player_name="Alice"))
    hers = [e for e in everything if e.get("target", "Alice") == "Alice"]
    for message in hers:
        for key in ("tiles", "map_tiles"):
            flat = message.get(key) or message.get("state", {}).get(key) or []
            assert 6 not in list(triples(flat).values())
            assert 5 not in list(triples(flat).values())


def test_undo_takes_the_tiles_back_out_of_what_the_player_holds(server):
    before = set(triples(snapshot_for(server)["map_tiles"]))
    do(server, "toggle_door", x=4, y=1)
    do(server, "move_token", name="Alice", pos=[3, 1])
    assert set(triples(snapshot_for(server)["map_tiles"])) > before
    undone = do(server, "undo")
    general = next(e for e in undone if e.get("type") == "snapshot")
    personal = server.personal_snapshot(general, "Alice")["state"]
    # the snapshot she gets holds the map as she knew it before the step
    assert set(triples(personal["map_tiles"])) == server.explored_tiles["Alice"]
    assert (5, 1) not in triples(personal["map_tiles"])


# ------------------------------------------------------------- map objects


def test_objects_are_known_once_a_tile_they_stand_on_is_explored(server):
    do(server, "add_map_object", pos=[1, 1], icon="Chest.png", width=1, height=1)  # in her room
    do(server, "add_map_object", pos=[12, 1], icon="Table.png", width=2, height=2)  # far room
    assert [o["icon"] for o in snapshot_for(server)["map_objects"]] == ["Chest.png"]
    assert snapshot_for(server, "Bob")["map_objects"] == []
    assert len(server.get_snapshot()["state"]["map_objects"]) == 2  # the DM's


def test_an_object_comes_with_the_view_and_goes_when_it_is_removed(server):
    events = do(server, "add_map_object", pos=[1, 1], icon="Chest.png", width=1, height=1)
    view = next(e for e in events if e.get("action") == "view_updated")
    assert view["target"] == "Alice" and [o["icon"] for o in view["map_objects"]] == ["Chest.png"]
    # one she cannot know of: nothing is sent to her at all
    events = do(server, "add_map_object", pos=[12, 1], icon="Table.png", width=1, height=1)
    assert not any(e.get("action") == "view_updated" for e in events)
    events = do(server, "remove_map_object", pos=[1, 1])
    view = next(e for e in events if e.get("action") == "view_updated")
    assert view["map_objects"] == []


# ------------------------------------------------------------ over the wire


async def _session(bridge, name, intents, quiet=0.3):
    """Connect *name*, let the DM do *intents*, return every message received."""
    ws = await websockets.connect(f"ws://{bridge.host}:{bridge.port}")
    await ws.send(json.dumps({"type": "hello", "role": "player", "name": name}))
    got = []
    for intent in intents:
        bridge.submit(intent)
    try:
        while True:
            got.append(json.loads(await asyncio.wait_for(ws.recv(), quiet)))
    except asyncio.TimeoutError:
        pass
    await ws.close()
    return got


def test_nothing_a_player_receives_tells_of_what_the_character_has_not_seen(server):
    do(server, "add_map_object", pos=[12, 1], icon="Table.png", width=2, height=2)
    do(server, "add_light_source", pos=[13, 2], radius=1, color="warm")  # in the shut far room
    bridge = WSBridge(server, host="localhost", port=0)
    bridge.start()
    try:
        got = asyncio.run(
            _session(
                bridge, "Alice",
                [
                    {"action": "toggle_door", "x": 4, "y": 1},
                    {"action": "move_token", "name": "Alice", "pos": [7, 1]},
                    {"action": "add_map_object", "pos": [14, 3], "icon": "Chest.png",
                     "width": 1, "height": 1},
                    {"action": "undo"},
                    {"action": "advance_turn"},
                ],
            )
        )
    finally:
        bridge.stop()

    seen_ever = set()  # every tile she was ever sent
    for m in got:
        state = m.get("state", {})
        assert state.get("map_grid") is None, "a whole map reached a player"
        assert not m.get("path") and not state.get("map_path")
        for flat in (m.get("tiles"), state.get("map_tiles")):
            seen_ever |= set(triples(flat or []))
        for obj in (m.get("map_objects") or []) + (state.get("map_objects") or []):
            assert obj["icon"] != "Table.png" and obj["pos"][0] < 11
        assert m.get("action") not in ("map_object_added", "map_object_removed")
    assert seen_ever, "she was sent no tile at all"
    # the far room (columns 11..14) is behind a secret door she never saw open
    assert all(col <= 10 for col, _row in seen_ever)
    text = json.dumps(got)
    assert "Table.png" not in text


def test_a_new_map_is_announced_without_saying_where_its_file_is(server, tmp_path):
    other = tmp_path / "other_place.txt"
    other.write_text("1111\n1111\n")
    bridge = WSBridge(server, host="localhost", port=0, dm_password="dm")
    bridge.start()

    async def _test():
        dm = await websockets.connect(f"ws://{bridge.host}:{bridge.port}")
        await dm.send(json.dumps({"type": "hello", "role": "dm", "name": "DM", "password": "dm"}))
        alice = asyncio.ensure_future(
            _session(bridge, "Alice", [{"action": "load_map", "path": str(other)}])
        )
        to_alice = await alice
        to_dm = []
        try:
            while True:
                to_dm.append(json.loads(await asyncio.wait_for(dm.recv(), 0.2)))
        except asyncio.TimeoutError:
            pass
        await dm.close()
        return to_alice, to_dm

    try:
        to_alice, to_dm = asyncio.run(_test())
    finally:
        bridge.stop()
    hers = next(m for m in to_alice if m.get("action") == "map_loaded")
    assert hers["path"] is None
    assert "other_place" not in json.dumps(to_alice)
    assert next(m for m in to_dm if m.get("action") == "map_loaded")["path"] == str(other)
    # her part of the new map: its size, and no tile yet (her token is not on it)
    last = [m for m in to_alice if m.get("type") == "snapshot"][-1]["state"]
    assert last["map_size"] == [4, 2] and last["map_tiles"] == []


# ---------------------------------------------------------- player's side


def test_player_mirror_builds_its_map_from_the_tiles_it_is_sent():
    mirror = GameServer(snapshot_interval=0)
    client = PlayerClient(server=mirror, host="localhost", port=0, name="Alice")
    client._apply_snapshot({"map_size": [4, 3], "map_tiles": [0, 0, 2, 1, 0, 1, 1, 1, 3]})
    assert mirror.map_grid == [[2, 1, 0, 0], [0, 3, 0, 0], [0, 0, 0, 0]]
    grid = mirror.map_grid
    client._apply_incremental(
        {"action": "explored_updated", "target": "Alice", "new_tiles": [[2, 0]], "tiles": [2, 0, 1]}
    )
    assert mirror.map_grid is grid and grid[0] == [2, 1, 1, 0]  # written into the same grid
    client._apply_incremental(
        {"action": "doors_seen", "target": "Alice", "doors": {"2,3": "open"}, "tiles": [3, 2, 5]}
    )
    assert grid[2][3] == 5
    # tiles outside the map, or junk, are ignored
    client._apply_incremental(
        {"action": "explored_updated", "target": "Alice", "new_tiles": [], "tiles": [9, 9, 1, 1]}
    )
    assert grid == [[2, 1, 1, 0], [0, 3, 0, 0], [0, 0, 0, 5]]
    # a later snapshot replaces the map: tiles forgotten through an undo are gone
    client._apply_snapshot({"map_size": [4, 3], "map_tiles": [0, 0, 2]})
    assert mirror.map_grid == [[2, 0, 0, 0], [0, 0, 0, 0], [0, 0, 0, 0]]


def test_player_mirror_takes_its_objects_with_the_view():
    mirror = GameServer(snapshot_interval=0)
    client = PlayerClient(server=mirror, host="localhost", port=0, name="Alice")
    chest = {"pos": [1, 1], "icon": "Chest.png", "width": 1, "height": 1}
    client._apply_incremental(
        {"action": "view_updated", "target": "Alice", "view": {"visible": []},
         "own_aoes": [], "map_objects": [chest]}
    )
    assert mirror.map_objects == [chest]


def test_a_players_aoe_preview_goes_through_the_doors_as_last_seen():
    mirror = GameServer(snapshot_interval=0)
    mirror.door_states = {}  # a player's mirror holds no door states
    mirror.known_doors = {"Alice": {(1, 4): "open"}}
    mm = MapManager(mirror, "", map_data=GRID)
    mm._player_name = "Alice"
    assert mm._door_dicts() == ({(1, 4): "open"},) * 3
    mm._player_name = None
    assert mm._door_dicts() == ({}, {}, {})


def test_a_real_players_program_holds_exactly_the_map_its_character_has_seen(server):
    do(server, "add_map_object", pos=[12, 1], icon="Table.png", width=1, height=1)
    bridge = WSBridge(server, host="localhost", port=0)
    bridge.start()
    mirror = GameServer(snapshot_interval=0)
    mm = MapManager(mirror, "", map_path=None)
    mm._player_name = "Alice"
    mirror.subscribe(mm.handle_server_event)
    client = PlayerClient(server=mirror, host=bridge.host, port=bridge.port, name="Alice")
    client.start()

    def held():
        return {
            (c, r): t for r, row in enumerate(mirror.map_grid) for c, t in enumerate(row) if t
        }

    def settle():
        for _ in range(150):
            asyncio.run(asyncio.sleep(0.02))
            mm._update_los()
            explored = server.explored_tiles["Alice"]
            expected = {(c, r): server.known_tile("Alice", c, r) for c, r in explored}
            if held() == expected and mm._explored_tiles == explored:
                return True
        return False

    rng = random.Random(4)
    floor = [(c, r) for r, row in enumerate(GRID) for c, t in enumerate(row) if t == 1 and c < 10]
    try:
        assert client._first_snapshot_ready.wait(5)
        assert settle()
        assert mm.map_data is mirror.map_grid  # the map draws from the tiles she was sent
        assert mirror.map_path is None and mirror.map_objects == []
        steps = [{"action": "toggle_door", "x": 4, "y": 1}]
        steps += [{"action": "move_token", "name": "Alice", "pos": list(rng.choice(floor))}
                  for _ in range(6)]
        steps += [{"action": "toggle_door", "x": 7, "y": 2, "tile_type": 6},
                  {"action": "move_token", "name": "Alice", "pos": [7, 1]}]
        for intent in steps:
            bridge.submit(intent)
            assert settle(), intent
            assert all(col <= 10 for col, _row in held())  # never the far room
            assert held().get(SECRET) in (None, 2)  # the secret door: unknown, or a wall
        assert held()[TRAP] == 6  # revealed, and seen
        known_then = len(held())
        for _ in range(4):
            bridge.submit({"action": "undo"})
            assert settle()
        assert len(held()) < known_then  # the tiles those steps showed are blank again
    finally:
        client.stop()
        bridge.stop()
