"""Tests for server-side views (step 1 of sending players only what they
know): what a character sees is worked out by the DM's server, sent to that
character's player alone, and the player's map draws from it."""

import asyncio
import json
import random

import pytest
import websockets

from Core import server as server_module
from Core.combatant import TRUE_SIGHT, Combatant
from Core.los import compute_vision
from Core.map_manager import MapManager
from Core.player_client import PlayerClient
from Core.protocol import EMPTY_PLAYER_VIEW, EMPTY_VIEW, decode_view, encode_view
from Core.server import GameServer, _load_map_grid
from Core.ws_bridge import WSBridge

WIDTH = 30


def cols(tiles):
    return sorted(col for col, _row in tiles)


def do(server, action, **fields):
    return server.process_intent({"action": action, **fields})


def views(events, name=None):
    """The view_updated events in *events* (for *name* only, if given), decoded."""
    return [
        (e["target"], decode_view(e["view"]))
        for e in events
        if e.get("action") == "view_updated" and name in (None, e["target"])
    ]


# ------------------------------------------------------------- on the wire


def test_a_view_survives_the_wire():
    light = {"pos": [4, 4], "radius": 3, "color": "warm", "alpha": 60}
    aoe = {"id": 7, "color": "red", "hidden": False}
    view = {
        "visible": frozenset({(3, 4), (5, 4), (4, 4)}),
        "levels": {(3, 4): 1.0, (4, 4): 0.25, (5, 4): 1.7},
        "dark_shown": frozenset({(9, 9)}),
        "blind": True,
        "lights": [(light, frozenset({(3, 4), (4, 4)}))],
        "aoes": [(aoe, frozenset({(5, 4)}))],
    }
    sent = json.loads(json.dumps(encode_view(view)))  # really through JSON
    back = decode_view(sent)
    assert back["visible"] == view["visible"]
    assert back["levels"] == {(3, 4): 1.0, (4, 4): 0.25, (5, 4): 1.0}  # full light = 1
    assert sent["dim"] == [4, 4, 0.25]  # only the tiles in shadow are listed
    assert back["dark_shown"] == view["dark_shown"] and back["blind"] is True
    assert back["lights"] == view["lights"] and back["aoes"] == view["aoes"]


def test_an_empty_view_and_junk_decode_to_nothing_seen():
    assert decode_view(encode_view(EMPTY_PLAYER_VIEW)) == EMPTY_PLAYER_VIEW
    for junk in (None, 7, "view", {}, {"visible": 3}, {"visible": [1, 2], "dim": 5},
                 {"visible": [], "lights": [{"pos": [1, 1]}]}):
        assert decode_view(junk) == EMPTY_PLAYER_VIEW


# --------------------------------------------------------- the server's view


@pytest.fixture
def server(tmp_path):
    srv = GameServer(snapshot_interval=0)
    map_file = tmp_path / "map.txt"
    map_file.write_text("1" * WIDTH + "\n")
    do(srv, "load_map", path=str(map_file))  # a dark corridor
    for name in ("Alice", "Bob"):
        do(srv, "add_combatant",
           combatant={"name": name, "initiative": 10, "hp": 10, "is_pc": True})
    do(srv, "add_combatant", combatant={"name": "Orc", "initiative": 5, "hp": 5})
    # Alice sees 2 tiles around her by Darkvision, so where she stands matters;
    # Bob sees by light alone.
    do(srv, "update_combatant", name="Alice",
       fields={"darkvision": True, "sight_radius": 2})
    do(srv, "add_light_source", pos=[10, 0], radius=2, color="warm")
    do(srv, "place_token", name="Alice", pos=[0, 0])
    do(srv, "place_token", name="Bob", pos=[29, 0])
    return srv


def get(server, name):
    return next(c for c in server.combatants if c.name == name)


def test_the_view_is_the_vision_rule_applied_to_the_character(server):
    view = server.view_of(get(server, "Alice"))
    assert cols(view["visible"]) == [0, 1, 2, 8, 9, 10, 11, 12]
    assert view["levels"][(10, 0)] >= 1.0 and view["levels"][(8, 0)] < 0.5
    assert view["levels"][(2, 0)] == 1.0  # by her own sight: no shadow
    assert cols(server.view_of(get(server, "Bob"))["visible"]) == [8, 9, 10, 11, 12]
    assert server.view_of(get(server, "Orc")) is EMPTY_VIEW  # not on the map
    assert server.view_of(None) is EMPTY_VIEW


def test_a_view_is_worked_out_once_and_kept_until_something_changes(server, monkeypatch):
    calls = []
    real = server_module.compute_vision
    monkeypatch.setattr(
        server_module, "compute_vision",
        lambda *a, **k: calls.append(a[1]) or real(*a, **k),
    )
    alice = get(server, "Alice")
    first = server.view_of(alice)
    assert server.view_of(alice) is first and calls == []  # kept from before

    do(server, "select", name="Alice")  # nothing to do with sight
    do(server, "chat_message", to="Alice", text="hello")
    assert server.view_of(alice) is first and calls == []

    do(server, "move_token", name="Alice", pos=[1, 0])
    assert calls == [(1, 0)]  # once: for the fog record and the view together
    assert server.view_of(alice) is not first


def test_a_player_is_sent_a_view_only_when_theirs_changes(server):
    assert views(do(server, "highlight_tile", pos=[1, 0], owner="DM", color="gold")) == []
    assert views(do(server, "chat_message", to="Bob", text="hi")) == []
    # Alice takes a step: her view changes, Bob's does not
    moved = views(do(server, "move_token", name="Alice", pos=[4, 0]))
    assert [name for name, _ in moved] == ["Alice"]
    assert cols(moved[0][1]["visible"]) == [2, 3, 4, 5, 6, 8, 9, 10, 11, 12]
    # a door or a light is everybody's business: both see the light go out
    out = dict(views(do(server, "set_light_source_on", pos=[10, 0], on=False)))
    assert sorted(out) == ["Alice", "Bob"]
    assert cols(out["Alice"]["visible"]) == [2, 3, 4, 5, 6]
    assert out["Bob"]["visible"] == frozenset()
    # the same intent again changes nothing, so nothing is sent
    assert views(do(server, "set_light_source_on", pos=[10, 0], on=False)) == []


def test_a_change_that_leaves_a_view_as_it_was_is_not_sent(server):
    # A second light far from Alice and out of her line... there is no such
    # place in a corridor, so: one that only lights tiles she already sees.
    do(server, "move_token", name="Alice", pos=[10, 0])
    before = server.view_of(get(server, "Alice"))
    events = do(server, "add_light_source", pos=[10, 0], radius=1, color="warm")
    after = server.view_of(get(server, "Alice"))
    assert after["visible"] == before["visible"]
    sent = views(events, "Alice")
    assert (sent == []) == (after == before)  # sent only if anything differs


def test_true_sight_running_out_takes_the_view_away(server):
    do(server, "update_combatant", name="Bob",
       fields={"conditions": [TRUE_SIGHT], "true_sight_radius": 4,
               "condition_timers": {TRUE_SIGHT: [server.turn + 1, 10]}})
    lit = [8, 9, 10, 11, 12]
    assert cols(server.view_of(get(server, "Bob"))["visible"]) == lit + [25, 26, 27, 28, 29]
    sent = []
    while TRUE_SIGHT in get(server, "Bob").conditions:
        assert server.turn < 6
        sent += views(do(server, "advance_turn"), "Bob")
    assert sent and cols(sent[-1][1]["visible"]) == lit  # back to the light alone


def test_a_character_taken_off_the_map_is_sent_an_empty_view(server):
    gone = views(do(server, "delete_combatant", name="Alice"))
    assert ("Alice", EMPTY_PLAYER_VIEW) in [(n, v) for n, v in gone]
    assert views(do(server, "chat_message", to="Bob", text="hi")) == []  # and only once


def test_creatures_nobody_plays_are_not_followed(server):
    events = do(server, "place_token", name="Orc", pos=[10, 0])
    assert views(events, "Orc") == []
    assert "Orc" not in server._views_sent


def test_the_fog_record_is_made_of_the_same_view(server):
    do(server, "move_token", name="Alice", pos=[20, 0])
    do(server, "add_light_source", pos=[22, 0], radius=1, color="warm")
    seen = server.view_of(get(server, "Alice"))["visible"]
    assert seen <= server.explored_tiles["Alice"]


# ---------------------------------------------------------------- snapshots


def test_a_players_snapshot_carries_their_view_and_a_general_one_none(server):
    mine = server.get_snapshot(player_name="Alice")["state"]
    assert cols(decode_view(mine["view"])["visible"]) == [0, 1, 2, 8, 9, 10, 11, 12]
    assert "view" not in server.get_snapshot()["state"]
    nobody = server.get_snapshot(player_name="Carol")["state"]
    assert decode_view(nobody["view"]) == EMPTY_PLAYER_VIEW


def test_a_general_snapshot_is_made_personal_for_each_player(server):
    do(server, "move_token", name="Alice", pos=[20, 0])
    do(server, "add_light_source", pos=[22, 0], radius=1, color="warm")
    undone = do(server, "undo")
    general = next(e for e in undone if e.get("type") == "snapshot")
    # both saw the new light, from either end of the corridor
    assert set(general["state"]["forget_tiles"]) == {"Alice", "Bob"}

    alice = server.personal_snapshot(general, "Alice")["state"]
    bob = server.personal_snapshot(general, "Bob")["state"]
    assert set(alice["forget_tiles"]) == {"Alice"} and set(bob["forget_tiles"]) == {"Bob"}
    carol = server.personal_snapshot(general, "Carol")["state"]
    assert carol["forget_tiles"] == {}  # nothing of anybody else's
    for name, state in (("Alice", alice), ("Bob", bob)):
        truth = server.player_view_of(get(server, name))
        got = decode_view(state["view"])
        assert got["visible"] == truth["visible"] and got["lights"] == truth["lights"]
    assert sorted(map(tuple, alice["explored_tiles"])) == sorted(
        server.explored_tiles["Alice"]
    )
    assert "view" not in general["state"]  # the original is left as it was


# ------------------------------------------------------------ over the wire


async def _connect(bridge, name, role="player", password=None):
    ws = await websockets.connect(f"ws://{bridge.host}:{bridge.port}")
    hello = {"type": "hello", "role": role, "name": name}
    if password:
        hello["password"] = password
    await ws.send(json.dumps(hello))
    await ws.recv()  # hello_ack
    snapshot = json.loads(await ws.recv())
    return ws, snapshot


async def _drain(ws, quiet=0.15):
    out = []
    try:
        while True:
            out.append(json.loads(await asyncio.wait_for(ws.recv(), quiet)))
    except asyncio.TimeoutError:
        return out


def test_views_and_personal_snapshots_reach_only_their_own_player(server):
    bridge = WSBridge(server, host="localhost", port=0, dm_password="dm")
    bridge.start()

    async def _test():
        alice, alice_first = await _connect(bridge, "Alice")
        bob, _ = await _connect(bridge, "Bob")
        dm, _ = await _connect(bridge, "DM", role="dm", password="dm")
        for ws in (alice, bob, dm):
            await _drain(ws)
        await dm.send(json.dumps({"action": "move_token", "name": "Alice", "pos": [4, 0]}))
        got = {"alice": await _drain(alice), "bob": await _drain(bob), "dm": await _drain(dm)}
        await dm.send(json.dumps({"action": "undo"}))
        undo = {"alice": await _drain(alice), "bob": await _drain(bob), "dm": await _drain(dm)}
        for ws in (alice, bob, dm):
            await ws.close()
        return alice_first, got, undo

    try:
        alice_first, got, undo = asyncio.run(_test())
    finally:
        bridge.stop()

    first = decode_view(alice_first["state"]["view"])
    assert cols(first["visible"]) == [0, 1, 2, 8, 9, 10, 11, 12]

    def targets(messages):
        return [m["target"] for m in messages if m.get("action") == "view_updated"]

    assert targets(got["alice"]) == ["Alice"]
    assert targets(got["bob"]) == [] and targets(got["dm"]) == []

    def snap(messages):
        return next(m for m in messages if m.get("type") == "snapshot")["state"]

    assert "view" in snap(undo["alice"]) and "view" in snap(undo["bob"])
    assert "view" not in snap(undo["dm"])  # the DM's is the general one
    assert decode_view(snap(undo["alice"])["view"]) != decode_view(snap(undo["bob"])["view"])


# ---------------------------------------------------------- player's side


def test_player_mirror_keeps_the_view_it_is_sent():
    mirror = GameServer(snapshot_interval=0)
    client = PlayerClient(server=mirror, host="localhost", port=0, name="Alice")
    assert mirror.player_view is None
    view = {**EMPTY_PLAYER_VIEW, "visible": frozenset({(1, 0)}), "levels": {(1, 0): 1.0}}
    client._apply_snapshot({"view": encode_view(view)})
    assert mirror.player_view == view
    client._apply_snapshot({})  # a general snapshot: the view stays
    assert mirror.player_view == view
    other = {**EMPTY_PLAYER_VIEW, "visible": frozenset({(2, 0)}), "levels": {(2, 0): 0.3}}
    client._apply_incremental(
        {"action": "view_updated", "target": "Bob", "view": encode_view(other)}
    )
    assert mirror.player_view == view  # somebody else's: ignored
    client._apply_incremental(
        {"action": "view_updated", "target": "Alice", "view": encode_view(other)}
    )
    assert mirror.player_view == other


def test_the_players_map_draws_what_the_server_sent_not_what_it_could_work_out():
    mirror = GameServer(snapshot_interval=0)
    mirror.map_lit = True  # by its own reckoning the player would see everything
    mirror.combatants.append(Combatant("Alice", 10, pos=[0, 0], is_pc=True))
    mm = MapManager(mirror, "", map_data=[[1] * WIDTH])
    mm._player_name = "Alice"
    mirror.player_view = {
        **EMPTY_PLAYER_VIEW,
        "visible": frozenset({(0, 0), (1, 0), (2, 0)}),
        "levels": {(0, 0): 1.0, (1, 0): 1.0, (2, 0): 0.2},
    }
    mm._update_los()
    assert cols(mm._current_los) == [0, 1, 2]
    assert mm._light_levels[(2, 0)] == 0.2
    assert cols(mm._explored_tiles) == [0, 1, 2]
    # a new view from the server replaces it
    mirror.player_view = {**EMPTY_PLAYER_VIEW, "visible": frozenset({(5, 0)}),
                          "levels": {(5, 0): 1.0}}
    mm._update_los()
    assert cols(mm._current_los) == [5] and cols(mm._explored_tiles) == [0, 1, 2, 5]


def test_a_map_with_no_server_behind_it_works_its_view_out_the_same_way():
    game = GameServer(snapshot_interval=0)
    game.combatants.append(Combatant("Alice", 10, pos=[0, 0], is_pc=True, darkvision=True))
    game.visibility_radius = 4
    grid = [[1] * WIDTH]
    mm = MapManager(game, "", map_data=grid)
    mm._player_name = "Alice"
    mm._update_los()
    assert cols(mm._current_los) == [0, 1, 2, 3, 4]
    assert mm._current_los == set(game.view_of(game.combatants[0], map_grid=grid)["visible"])


def test_a_real_players_map_follows_the_dm_through_moves_doors_lights_and_undo(tmp_path):
    grid_text = "\n".join(["2222222222", "2111311112", "2111211112", "2222222222"]) + "\n"
    map_file = tmp_path / "rooms.txt"
    map_file.write_text(grid_text)
    dm = GameServer(snapshot_interval=0)
    do(dm, "load_map", path=str(map_file))
    do(dm, "add_combatant", combatant={"name": "Alice", "initiative": 9, "hp": 9, "is_pc": True})
    do(dm, "place_token", name="Alice", pos=[1, 1])
    do(dm, "add_light_source", pos=[2, 1], radius=3, color="warm")
    do(dm, "add_light_source", pos=[7, 1], radius=3, color="warm")
    bridge = WSBridge(dm, host="localhost", port=0)
    bridge.start()
    mirror = GameServer(snapshot_interval=0)
    mm = MapManager(mirror, "", map_path=None)
    mm._player_name = "Alice"
    mirror.subscribe(mm.handle_server_event)
    client = PlayerClient(server=mirror, host=bridge.host, port=bridge.port, name="Alice")
    client.start()

    def settled():
        for _ in range(100):
            asyncio.run(asyncio.sleep(0.02))
            mm._update_los()
            truth = dm.view_of(next(c for c in dm.combatants if c.name == "Alice"))
            if mm._current_los == set(truth["visible"]) and mm._explored_tiles == dm.explored_tiles["Alice"]:
                return True
        return False

    try:
        assert client._first_snapshot_ready.wait(5)
        assert settled()
        seen_shut = set(mm._current_los)
        assert (6, 1) not in seen_shut  # the far room is behind the shut door
        bridge.submit({"action": "toggle_door", "x": 4, "y": 1})
        assert settled() and (6, 1) in mm._current_los
        bridge.submit({"action": "move_token", "name": "Alice", "pos": [3, 2]})
        assert settled()
        bridge.submit({"action": "set_light_source_on", "pos": [7, 1], "on": False})
        assert settled() and (6, 1) not in mm._current_los
        for _ in range(3):
            bridge.submit({"action": "undo"})
            assert settled()
        assert mm._current_los == seen_shut  # back where it started, fog and all
    finally:
        client.stop()
        bridge.stop()


# ------------------------------------------------------ the rule, at large


def test_on_the_real_maps_the_view_is_always_the_rule_with_the_true_doors():
    import glob
    import os

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    rng = random.Random(11)
    checked = 0
    for path in sorted(glob.glob(os.path.join(root, "Maps", "*.txt"))):
        grid = _load_map_grid(path)
        floor = [(c, r) for r, row in enumerate(grid) for c, t in enumerate(row) if t in (1, 16)]
        door_tiles = [(r, c) for r, row in enumerate(grid) for c, t in enumerate(row) if t == 3]
        game = GameServer(snapshot_interval=0)
        game.map_grid = grid
        me = Combatant("Alice", 10, pos=list(rng.choice(floor)), is_pc=True)
        game.combatants.append(me)
        for _ in range(6):
            game.light_sources.append({"pos": list(rng.choice(floor)), "radius": rng.choice([2, 5])})
        mm = MapManager(game, "", map_data=grid)
        mm._player_name = "Alice"
        for _ in range(40):
            change = rng.choice(["move", "door", "flag"])
            if change == "move":
                me.pos = list(rng.choice(floor))
            elif change == "door" and door_tiles:
                key = rng.choice(door_tiles)
                game.door_states[key] = "closed" if game.door_states.get(key) == "open" else "open"
            else:
                me.darkvision = not me.darkvision
            mm._update_los()
            expected, _ = compute_vision(
                grid, tuple(me.pos), game.unaided_sight_for(me), game.all_lights(),
                game.door_states, game.iron_door_states, game.secret_door_states,
            )
            assert mm._current_los == expected
            checked += 1
    assert checked >= 80
