"""Tests for door memory on the server (step 2 of sending players only what
they know): the DM's server remembers, for each player, the state every door
and trap had when their character last saw it, saves it, and sends it to
that player alone; the player's map draws doors from it."""

import asyncio
import json

import pytest
import websockets

from Core.combatant import Combatant
from Core.los import looked_through
from Core.map_manager import MapManager
from Core.player_client import PlayerClient
from Core.server import GameServer
from Core.ws_bridge import WSBridge

# One row.  col: 0  1  2  3  4  5  6  7  8  9 10 11
ROW = [1, 1, 1, 3, 1, 6, 1, 5, 1, 1, 1, 1]  # wooden door 3, trap 5, secret door 7
DOOR, TRAP, SECRET = (0, 3), (0, 5), (0, 7)  # (row, col), as states are keyed


def do(server, action, **fields):
    return server.process_intent({"action": action, **fields})


def doors_seen(events, name=None):
    """{player: {(row, col): state}} from the doors_seen events in *events*."""
    out = {}
    for e in events:
        if e.get("action") == "doors_seen" and name in (None, e["target"]):
            for key, state in e["doors"].items():
                row, col = key.split(",")
                out.setdefault(e["target"], {})[(int(row), int(col))] = state
    return out


@pytest.fixture
def server(tmp_path):
    srv = GameServer(snapshot_interval=0)
    map_file = tmp_path / "map.txt"
    map_file.write_text("".join(str(t) for t in ROW) + "\n")
    do(srv, "load_map", path=str(map_file))  # dark
    for name in ("Alice", "Bob"):
        do(srv, "add_combatant",
           combatant={"name": name, "initiative": 10, "hp": 10, "is_pc": True})
    # Alice sees 3 tiles around her by Darkvision; Bob, in the dark, nothing.
    do(srv, "update_combatant", name="Alice",
       fields={"darkvision": True, "sight_radius": 3})
    do(srv, "place_token", name="Bob", pos=[11, 0])
    return srv


def known(server, name="Alice"):
    return dict(server.known_doors.get(name, {}))


# ------------------------------------------------------------------ learning


def test_a_door_in_sight_is_known_as_it_is(server):
    events = do(server, "place_token", name="Alice", pos=[0, 0])
    assert known(server) == {DOOR: "closed"}
    assert doors_seen(events) == {"Alice": {DOOR: "closed"}}

    events = do(server, "toggle_door", x=3, y=0)
    assert known(server) == {DOOR: "open"}
    assert doors_seen(events) == {"Alice": {DOOR: "open"}}  # not Bob: he sees nothing
    assert known(server, "Bob") == {}


def test_a_door_that_changes_out_of_sight_stays_as_it_was_last_seen(server):
    do(server, "place_token", name="Alice", pos=[0, 0])
    do(server, "toggle_door", x=3, y=0)  # she sees it open
    do(server, "move_token", name="Alice", pos=[8, 0])  # ...and walks on, past it
    assert DOOR not in {(t[1], t[0]) for t in server.view_of(server.combatants[0])["visible"]}
    events = do(server, "toggle_door", x=3, y=0)  # shut behind her
    assert doors_seen(events) == {}
    assert known(server)[DOOR] == "open"
    events = do(server, "move_token", name="Alice", pos=[4, 0])  # she looks back
    assert known(server)[DOOR] == "closed"
    assert doors_seen(events)["Alice"][DOOR] == "closed"


def test_a_trap_is_known_once_it_is_seen_revealed(server):
    do(server, "toggle_door", x=3, y=0)
    do(server, "place_token", name="Alice", pos=[0, 0])  # sees 0..3: not the trap
    do(server, "toggle_door", x=5, y=0, tile_type=6)  # revealed, out of her sight
    assert TRAP not in known(server)
    do(server, "move_token", name="Alice", pos=[2, 0])  # sees 0..5
    assert known(server)[TRAP] == "open"


def test_revealing_a_trap_in_sight_tells_the_player_though_the_view_is_the_same(server):
    do(server, "toggle_door", x=3, y=0)
    do(server, "place_token", name="Alice", pos=[2, 0])
    assert TRAP not in known(server)  # the tile is in sight: it is just floor
    events = do(server, "toggle_door", x=5, y=0, tile_type=6)
    assert not any(e.get("action") == "view_updated" for e in events)
    assert doors_seen(events) == {"Alice": {TRAP: "open"}}


def test_a_secret_door_is_a_wall_until_seen_open(server):
    do(server, "toggle_door", x=3, y=0)
    do(server, "place_token", name="Alice", pos=[5, 0])  # sees 2..7: up to the "wall"
    assert SECRET not in known(server)  # nothing recorded: it would give it away
    do(server, "toggle_door", x=7, y=0, tile_type=5)
    assert known(server)[SECRET] == "open"
    # once she knows it is a door, she also sees it shut
    do(server, "toggle_door", x=7, y=0, tile_type=5)
    assert known(server)[SECRET] == "closed"


def test_a_hidden_trap_or_secret_door_in_sight_leaves_no_trace_in_what_is_sent(server):
    do(server, "toggle_door", x=3, y=0)
    events = do(server, "place_token", name="Alice", pos=[5, 0])  # trap and secret door in sight
    assert known(server) == {DOOR: "open"}
    assert doors_seen(events) == {"Alice": {DOOR: "open"}}
    state = server.get_snapshot(player_name="Alice")["state"]
    assert state["known_doors"] == {"0,3": "open"}


def test_nothing_is_learned_and_nothing_sent_when_nothing_changes(server):
    do(server, "place_token", name="Alice", pos=[0, 0])
    assert doors_seen(do(server, "select", name="Alice")) == {}
    assert doors_seen(do(server, "move_token", name="Alice", pos=[1, 0])) == {}


# -------------------------------------------- a door one looks through


LIT_ROOM = [[1, 1, 1, 3, 1, 1, 1, 1]]  # a door at column 3, a room beyond


def test_looked_through_finds_the_tiles_on_a_clear_line_to_something_seen():
    visible = {(5, 0), (6, 0), (7, 0)}
    open_door = {(0, 3): "open"}
    assert looked_through(LIT_ROOM, (0, 0), visible, [(3, 0)], open_door) == {(3, 0)}
    # shut, the line is not clear: nothing is looked through
    assert looked_through(LIT_ROOM, (0, 0), visible, [(3, 0)], {}) == set()
    # a tile already in sight, or the viewer's own, is not "looked through"
    assert looked_through(LIT_ROOM, (0, 0), visible | {(3, 0)}, [(3, 0)], open_door) == set()
    # off the line: beside it, or beyond what is seen
    grid = [[1] * 8, [1] * 8]
    assert looked_through(grid, (0, 0), {(6, 0)}, [(3, 1), (7, 0)]) == set()
    # Darkness in the way makes the line not clear
    assert looked_through(LIT_ROOM, (0, 0), visible, [(3, 0)], open_door, blocked={(4, 0)}) == set()


@pytest.fixture
def dark_doorway(tmp_path):
    """Alice (no Darkvision) at one end of a dark corridor; a door; a lit room."""
    srv = GameServer(snapshot_interval=0)
    map_file = tmp_path / "map.txt"
    map_file.write_text("11131111\n")
    do(srv, "load_map", path=str(map_file))
    do(srv, "add_combatant",
       combatant={"name": "Alice", "initiative": 10, "hp": 10, "is_pc": True})
    do(srv, "add_light_source", pos=[6, 0], radius=1, color="warm")
    do(srv, "place_token", name="Alice", pos=[0, 0])
    return srv


def test_an_open_door_in_the_dark_is_known_open_by_who_sees_the_room_behind(dark_doorway):
    server = dark_doorway
    assert server.view_of(server.combatants[0])["visible"] == frozenset()
    assert known(server) == {}  # shut and unlit: she does not even see the door

    events = do(server, "toggle_door", x=3, y=0)
    view = server.view_of(server.combatants[0])["visible"]
    assert sorted(view) == [(5, 0), (6, 0), (7, 0)]  # the lit room, not the doorway
    assert known(server) == {DOOR: "open"}
    assert doors_seen(events) == {"Alice": {DOOR: "open"}}


def test_when_it_shuts_again_in_the_dark_she_keeps_what_she_last_saw(dark_doorway):
    server = dark_doorway
    do(server, "toggle_door", x=3, y=0)
    do(server, "toggle_door", x=3, y=0)  # shut: the room is gone from view
    assert server.view_of(server.combatants[0])["visible"] == frozenset()
    assert known(server) == {DOOR: "open"}  # the unlit door itself was not seen


# ------------------------------------------------- snapshot, save, undo, map


def test_a_players_snapshot_carries_their_doors_and_a_general_one_none(server):
    do(server, "place_token", name="Alice", pos=[0, 0])
    do(server, "toggle_door", x=3, y=0)
    assert server.get_snapshot(player_name="Alice")["state"]["known_doors"] == {"0,3": "open"}
    assert server.get_snapshot(player_name="Bob")["state"]["known_doors"] == {}
    assert "known_doors" not in server.get_snapshot()["state"]


def test_door_memory_is_saved_and_loaded_with_the_session(server, tmp_path):
    do(server, "place_token", name="Alice", pos=[0, 0])
    do(server, "toggle_door", x=3, y=0)
    do(server, "move_token", name="Alice", pos=[9, 0])  # away from the door
    do(server, "toggle_door", x=3, y=0)  # shut, unseen
    path = tmp_path / "save.json"
    server.save_to_file(str(path))
    assert json.loads(path.read_text())["known_doors"]["Alice"]["0,3"] == "open"

    loaded = GameServer(snapshot_interval=0)
    do(loaded, "load", path=str(path))
    assert loaded.door_states == {DOOR: "closed"}  # as it is
    assert loaded.known_doors["Alice"][DOOR] == "open"  # as she remembers it


def test_a_save_without_door_memory_or_with_a_damaged_one_still_loads(server, tmp_path):
    path = tmp_path / "save.json"
    server.save_to_file(str(path))
    data = json.loads(path.read_text())
    data["known_doors"] = {"Alice": {"0,3": "open", "x": "open", "0,5": "ajar"}, "Bob": 7}
    path.write_text(json.dumps(data))
    loaded = GameServer(snapshot_interval=0)
    loaded.load_from_file(str(path))
    assert loaded.known_doors == {"Alice": {DOOR: "open"}, "Bob": {}}
    del data["known_doors"]
    path.write_text(json.dumps(data))
    loaded.load_from_file(str(path))
    assert loaded.known_doors == {}


def test_a_new_map_starts_with_nothing_known(server, tmp_path):
    do(server, "place_token", name="Alice", pos=[0, 0])
    assert known(server)
    other = tmp_path / "other.txt"
    other.write_text("1111\n")
    do(server, "load_map", path=str(other))
    assert server.known_doors == {}


def test_undo_forgets_a_door_with_the_tile_it_was_seen_on(server):
    do(server, "toggle_door", x=3, y=0)
    do(server, "toggle_door", x=5, y=0, tile_type=6)  # the trap is revealed
    do(server, "place_token", name="Alice", pos=[0, 0])  # sees 0..3
    do(server, "move_token", name="Alice", pos=[2, 0])  # sees 0..5: the trap too
    assert known(server)[TRAP] == "open"
    do(server, "undo")
    assert TRAP not in known(server) and known(server) == {DOOR: "open"}
    state = server.get_snapshot(player_name="Alice")["state"]
    assert state["known_doors"] == {"0,3": "open"}


def test_undoing_a_door_shows_it_as_it_is_again_to_who_sees_it(server):
    do(server, "place_token", name="Alice", pos=[0, 0])
    do(server, "toggle_door", x=3, y=0)
    assert known(server)[DOOR] == "open"
    events = do(server, "undo")
    assert known(server)[DOOR] == "closed"
    assert doors_seen(events)["Alice"][DOOR] == "closed"


# ------------------------------------------------------------ over the wire


def test_door_memory_reaches_only_its_own_player(server):
    do(server, "place_token", name="Alice", pos=[0, 0])
    bridge = WSBridge(server, host="localhost", port=0)
    bridge.start()

    async def connect(name):
        ws = await websockets.connect(f"ws://{bridge.host}:{bridge.port}")
        await ws.send(json.dumps({"type": "hello", "role": "player", "name": name}))
        await ws.recv()
        return ws, json.loads(await ws.recv())["state"]

    async def drain(ws):
        out = []
        try:
            while True:
                out.append(json.loads(await asyncio.wait_for(ws.recv(), 0.15)))
        except asyncio.TimeoutError:
            return out

    async def _test():
        alice, alice_state = await connect("Alice")
        bob, bob_state = await connect("Bob")
        await drain(alice), await drain(bob)
        bridge.submit({"action": "toggle_door", "x": 3, "y": 0})
        got = await drain(alice), await drain(bob)
        await alice.close(), await bob.close()
        return alice_state, bob_state, got

    try:
        alice_state, bob_state, (to_alice, to_bob) = asyncio.run(_test())
    finally:
        bridge.stop()
    assert alice_state["known_doors"] == {"0,3": "closed"} and bob_state["known_doors"] == {}
    assert [m["doors"] for m in to_alice if m.get("action") == "doors_seen"] == [{"0,3": "open"}]
    assert not any(m.get("action") == "doors_seen" for m in to_bob)


# ---------------------------------------------------------- player's side


def test_player_mirror_keeps_the_doors_it_is_sent():
    mirror = GameServer(snapshot_interval=0)
    client = PlayerClient(server=mirror, host="localhost", port=0, name="Alice")
    client._apply_snapshot({"known_doors": {"0,3": "open"}})
    first = mirror.known_doors["Alice"]
    assert first == {DOOR: "open"}
    client._apply_snapshot({})  # a general snapshot: they stay
    assert mirror.known_doors["Alice"] is first
    client._apply_incremental(
        {"action": "doors_seen", "target": "Bob", "doors": {"0,5": "open"}}
    )
    assert mirror.known_doors["Alice"] is first  # somebody else's
    client._apply_incremental(
        {"action": "doors_seen", "target": "Alice", "doors": {"0,3": "closed", "0,5": "open"}}
    )
    assert mirror.known_doors["Alice"] == {DOOR: "closed", TRAP: "open"}


def player_map(known_doors):
    mirror = GameServer(snapshot_interval=0)
    # the doors as they truly are: all open, the trap revealed
    mirror.door_states = {DOOR: "open"}
    mirror.secret_door_states = {SECRET: "open"}
    mirror.trap_states = {TRAP: "open"}
    mirror.known_doors = {"Alice": dict(known_doors)}
    mm = MapManager(mirror, "", map_data=[list(ROW)])
    mm._player_name = "Alice"
    mm._explored_tiles = {(c, 0) for c in range(len(ROW))}
    return mm


def test_the_players_map_draws_doors_as_last_seen_not_as_they_are():
    mm = player_map({DOOR: "closed"})
    assert mm._door_state(3, DOOR) == "closed"
    assert mm._door_state(6, TRAP) is None  # never seen: an ordinary floor tile
    assert mm._door_state(5, SECRET) is None  # never seen: a wall
    mm._player_name = None  # the DM sees them as they are
    assert (mm._door_state(3, DOOR), mm._door_state(6, TRAP), mm._door_state(5, SECRET)) == (
        "open", "open", "open",
    )


def test_a_player_can_step_through_a_door_only_if_known_open():
    assert not player_map({DOOR: "closed"})._footprint_ok(3, 0, 1)
    assert not player_map({})._footprint_ok(3, 0, 1)
    assert player_map({DOOR: "open"})._footprint_ok(3, 0, 1)
    assert not player_map({})._footprint_ok(7, 0, 1)  # the secret door: a wall


def test_a_map_with_no_server_behind_it_learns_doors_the_same_way():
    game = GameServer(snapshot_interval=0)
    game.combatants.append(
        Combatant("Alice", 10, pos=[0, 0], is_pc=True, darkvision=True, sight_radius=3)
    )
    mm = MapManager(game, "", map_data=[list(ROW)])
    mm._player_name = "Alice"
    mm._update_los()
    assert mm._door_state(3, DOOR) == "closed"
    game.door_states[DOOR] = "open"
    mm._update_los()
    assert mm._door_state(3, DOOR) == "open"


def test_a_real_player_remembers_doors_across_a_reconnect_from_another_machine(server):
    do(server, "place_token", name="Alice", pos=[0, 0])
    do(server, "toggle_door", x=3, y=0)  # she sees it open
    do(server, "move_token", name="Alice", pos=[9, 0])
    do(server, "toggle_door", x=3, y=0)  # shut behind her, unseen
    bridge = WSBridge(server, host="localhost", port=0)
    bridge.start()
    try:
        for _machine in ("first", "another"):
            mirror = GameServer(snapshot_interval=0)  # nothing local
            mm = MapManager(mirror, "", map_path=None)
            mm._player_name = "Alice"
            mirror.subscribe(mm.handle_server_event)
            client = PlayerClient(server=mirror, host=bridge.host, port=bridge.port, name="Alice")
            client.start()
            try:
                assert client._first_snapshot_ready.wait(5)
                mm._update_los()
                assert mm._door_state(3, DOOR) == "open"  # as she last saw it
                assert server.door_states.get(DOOR) == "closed"  # as it is...
                assert mirror.door_states == {}  # ...which she is not told
            finally:
                client.stop()
                asyncio.run_coroutine_threadsafe(client._ws.close(), client._loop)
            asyncio.run(asyncio.sleep(0.3))  # let the server see her leave
    finally:
        bridge.stop()
