"""Tests for sending players only the creatures their character sees.

A player's program is told of its own character and of the tokens in sight,
each reduced to what shows on the map.  A creature out of sight is not there
at all: no name, no position, no hit points; the other player characters
included.  The turn order and the selections follow the same rule."""

import asyncio
import json

import pytest
import websockets

from Core.combatant import TRUE_SIGHT, Combatant
from Core.map_manager import MapManager
from Core.player_client import PlayerClient
from Core.server import GameServer
from Core.ws_bridge import WSBridge

WIDTH = 30


def do(server, action, **fields):
    return server.process_intent({"action": action, **fields})


@pytest.fixture
def server(tmp_path):
    """A dark corridor.  Alice (a PC) at column 5 sees 3 tiles around her.
    Bob (a PC) stands far off in the dark.  An Orc is beside her, a Goblin
    far away."""
    srv = GameServer(snapshot_interval=0)
    map_file = tmp_path / "map.txt"
    map_file.write_text("1" * WIDTH + "\n")
    do(srv, "load_map", path=str(map_file))
    for name, init, pc in (("Alice", 12, True), ("Bob", 18, True), ("Orc", 20, False),
                           ("Goblin", 3, False)):
        do(srv, "add_combatant",
           combatant={"name": name, "initiative": init, "hp": 9, "max_hp": 15,
                      "is_pc": pc, "notes": f"secret of {name}", "icon": f"{name}.png"})
    do(srv, "update_combatant", name="Alice", fields={"darkvision": True, "sight_radius": 3})
    do(srv, "place_token", name="Alice", pos=[5, 0])  # sees 2..8
    do(srv, "place_token", name="Bob", pos=[25, 0])
    do(srv, "place_token", name="Orc", pos=[7, 0])
    do(srv, "place_token", name="Goblin", pos=[20, 0])
    return srv


def names(server, player="Alice"):
    return [t["name"] for t in server.tokens_for(player)]


def token(server, name, player="Alice"):
    return next(t for t in server.tokens_for(player) if t["name"] == name)


def last_view(events, player="Alice"):
    views = [e for e in events if e.get("action") == "view_updated" and e["target"] == player]
    return views[-1] if views else None


# ---------------------------------------------------------- who is shown


def test_a_player_is_told_of_their_own_character_and_the_tokens_in_sight(server):
    assert names(server) == ["Alice", "Orc"]  # not Bob, not the Goblin
    assert names(server, "Bob") == ["Bob"]  # he sees nothing in the dark
    assert server.tokens_for("Nobody") == []


def test_a_token_in_sight_is_reduced_to_what_shows_on_the_map(server):
    orc = token(server, "Orc")
    assert orc == {"name": "Orc", "pos": [7, 0], "size": 1, "icon": "Orc.png",
                   "color": None, "conditions": []}
    assert "9" not in json.dumps(orc) and "secret" not in json.dumps(orc)


def test_a_players_own_character_is_whole_but_for_the_dms_notes(server):
    me = token(server, "Alice")
    assert me["hp"] == 9 and me["max_hp"] == 15 and me["darkvision"] is True
    assert me["notes"] == ""


def test_the_tokens_are_in_name_order_not_in_turn_order(server):
    do(server, "move_token", name="Goblin", pos=[4, 0])
    do(server, "move_token", name="Bob", pos=[6, 0])
    assert [c.name for c in server.combatants] == ["Orc", "Bob", "Alice", "Goblin"]  # initiative
    assert names(server) == ["Alice", "Bob", "Goblin", "Orc"]


def test_hidden_is_never_shown_and_invisible_only_to_who_can_see_it(server):
    do(server, "update_combatant", name="Orc", fields={"conditions": ["Hidden"]})
    assert names(server) == ["Alice"]
    do(server, "update_combatant", name="Orc", fields={"conditions": ["Invisible"]})
    assert names(server) == ["Alice"]
    do(server, "update_combatant", name="Alice", fields={"conditions": ["See-invisible"]})
    assert token(server, "Orc")["conditions"] == ["Invisible"]  # shown, drawn faded
    # True Sight shows it too, within its range only
    do(server, "update_combatant", name="Alice",
       fields={"conditions": [TRUE_SIGHT], "true_sight_radius": 1})
    assert names(server) == ["Alice"]  # the Orc is 2 tiles away
    do(server, "update_combatant", name="Alice", fields={"true_sight_radius": 2})
    assert names(server) == ["Alice", "Orc"]


def test_only_conditions_that_show_on_a_token_are_sent(server):
    do(server, "update_combatant", name="Orc", fields={"conditions": ["Prone", "Dead", "Poisoned"]})
    assert token(server, "Orc")["conditions"] == ["Dead"]


# ------------------------------------------------ coming and going


def test_a_creature_walking_out_of_sight_is_gone_and_walking_in_appears(server):
    events = do(server, "move_token", name="Orc", pos=[15, 0])  # out of her sight
    assert [t["name"] for t in last_view(events)["tokens"]] == ["Alice"]
    assert "Orc" not in json.dumps(last_view(events))  # she is not told where it went
    events = do(server, "move_token", name="Goblin", pos=[3, 0])  # into her sight
    assert [t["name"] for t in last_view(events)["tokens"]] == ["Alice", "Goblin"]


def test_what_happens_out_of_sight_sends_a_player_nothing(server):
    for intent in (
        dict(action="move_token", name="Goblin", pos=[21, 0]),
        dict(action="apply_damage", name="Goblin", amount=3),
        dict(action="update_combatant", name="Goblin", fields={"conditions": ["Prone"]}),
        dict(action="add_combatant", combatant={"name": "Wraith", "initiative": 1, "hp": 5}),
        dict(action="place_token", name="Wraith", pos=[22, 0]),
        dict(action="delete_combatant", name="Wraith"),
    ):
        assert last_view(server.process_intent(intent)) is None, intent


def test_damage_to_a_creature_in_sight_tells_a_player_nothing_either(server):
    assert last_view(do(server, "apply_damage", name="Orc", amount=4)) is None


def test_the_other_player_characters_are_seen_like_anyone_else(server):
    assert "Bob" not in names(server)
    do(server, "move_token", name="Bob", pos=[6, 0])
    assert token(server, "Bob") == {"name": "Bob", "pos": [6, 0], "size": 1,
                                    "icon": "Bob.png", "color": None, "conditions": []}
    assert "Alice" not in names(server, "Bob")  # he still sees nothing, in the dark


# ----------------------------------------- turn order and selections


def test_whose_turn_it_is_is_told_only_if_that_token_is_seen(server):
    server.active_index = 0
    assert server.get_active().name == "Orc"  # first in the order
    assert server._active_for("Alice") == "Orc" and server._active_for("Bob") is None
    events = do(server, "advance_turn")  # Bob's turn: she does not see him
    assert server.get_active().name == "Bob"
    assert last_view(events)["active"] is None
    assert not any(e.get("target") == "Alice" and "Bob" in json.dumps(e) for e in events)


def test_a_selection_is_told_only_on_a_token_the_player_sees(server):
    events = do(server, "select", name="Orc")  # the DM, in the tracker
    assert last_view(events)["selections"] == {"dm": "Orc", "players": {}}
    events = do(server, "select", name="Goblin")  # one she does not see
    assert last_view(events)["selections"] == {"dm": None, "players": {}}
    do(server, "select", name="Orc", selector="Bob", color="blue")
    assert server._selections_for("Alice")["players"] == {"Bob": ["Orc", "blue"]}
    do(server, "clear_selection", selector="Bob")
    assert server._selections_for("Alice")["players"] == {}
    do(server, "select", name="Orc")
    do(server, "advance_turn")  # a new turn deselects the DM's token
    assert server._selections_for("Alice")["dm"] is None


# -------------------------------------------------------------- snapshot


def test_a_players_snapshot_holds_their_tokens_and_their_own_permissions(server):
    server.player_move_locks.update({"Alice": True, "Bob": False})
    server.active_index = 0  # the Orc's turn
    state = server.get_snapshot(player_name="Alice")["state"]
    assert [c["name"] for c in state["combatants"]] == ["Alice", "Orc"]
    assert state["active"] == "Orc" and state["active_index"] == -1
    assert state["player_move_locks"] == {"Alice": True}
    text = json.dumps(state)
    assert "Goblin" not in text and "Bob" not in text and "secret of" not in text
    # the DM's own is whole
    whole = server.get_snapshot()["state"]
    assert len(whole["combatants"]) == 4 and whole["combatants"][0]["notes"] == "secret of Orc"
    assert whole["player_move_locks"] == {"Alice": True, "Bob": False}


# ------------------------------------------------- where a player may move


def test_a_player_may_move_only_where_their_character_has_seen(server):
    assert server.player_may_stand("Alice", [8, 0])  # explored floor
    assert not server.player_may_stand("Alice", [15, 0])  # never seen
    assert not server.player_may_stand("Alice", [-1, 0]) and not server.player_may_stand("Alice", [5, 3])
    assert not server.player_may_stand("Alice", "there") and not server.player_may_stand("Nobody", [5, 0])
    assert GameServer().player_may_stand("Alice", [5, 0]) is False  # no such character


def test_a_player_may_not_step_through_a_door_not_known_open(tmp_path):
    srv = GameServer(snapshot_interval=0)
    map_file = tmp_path / "door.txt"
    map_file.write_text("11311\n")
    do(srv, "load_map", path=str(map_file))
    do(srv, "add_combatant", combatant={"name": "Alice", "initiative": 1, "hp": 1,
                                        "is_pc": True, "darkvision": True})
    do(srv, "place_token", name="Alice", pos=[0, 0])
    assert not srv.player_may_stand("Alice", [2, 0])  # the shut door
    do(srv, "toggle_door", x=2, y=0)
    assert srv.player_may_stand("Alice", [2, 0]) and srv.player_may_stand("Alice", [4, 0])


# ------------------------------------------------------------ over the wire


async def _connect(bridge, name, role="player", password=None):
    ws = await websockets.connect(f"ws://{bridge.host}:{bridge.port}")
    hello = {"type": "hello", "role": role, "name": name}
    if password:
        hello["password"] = password
    await ws.send(json.dumps(hello))
    return ws


async def _drain(ws, quiet=0.2):
    out = []
    try:
        while True:
            out.append(json.loads(await asyncio.wait_for(ws.recv(), quiet)))
    except asyncio.TimeoutError:
        return out


def test_nothing_a_player_receives_names_a_creature_they_have_not_seen(server):
    bridge = WSBridge(server, host="localhost", port=0, dm_password="dm")
    bridge.start()

    async def _test():
        alice = await _connect(bridge, "Alice")
        dm = await _connect(bridge, "DM", role="dm", password="dm")
        await _drain(dm)
        for intent in (
            {"action": "add_combatant",
             "combatant": {"name": "Lich", "initiative": 30, "hp": 99, "notes": "phylactery"}},
            {"action": "place_token", "name": "Lich", "pos": [22, 0]},
            {"action": "move_token", "name": "Goblin", "pos": [21, 0]},
            {"action": "apply_damage", "name": "Goblin", "amount": 2},
            {"action": "select", "name": "Lich"},
            {"action": "advance_turn"},
            {"action": "advance_turn"},
            {"action": "update_combatant", "name": "Bob", "fields": {"hp": 1}},
            {"action": "undo"},
            {"action": "delete_combatant", "name": "Lich"},
            {"action": "move_token", "name": "Orc", "pos": [8, 0]},  # this one she sees
        ):
            await dm.send(json.dumps(intent))
        got = await _drain(alice, 0.5), await _drain(dm, 0.3)
        await alice.close(), await dm.close()
        return got

    try:
        to_alice, to_dm = asyncio.run(_test())
    finally:
        bridge.stop()
    text = json.dumps(to_alice)
    for secret in ("Lich", "Goblin", "Bob", "phylactery", "secret of"):
        assert secret not in text, secret
    assert "Lich" in json.dumps(to_dm)  # the DM's connection is told everything
    kinds = {m.get("action") for m in to_alice if m.get("type") == "event"}
    assert not kinds & {"combatant_added", "combatant_updated", "combatant_removed",
                        "token_placed", "token_moved", "turn_advanced",
                        "selection_changed", "selection_cleared"}
    # what she does get: her view, with the Orc where it now stands, and no hit points
    last = [m for m in to_alice if m.get("action") == "view_updated"][-1]
    orc = next(t for t in last["tokens"] if t["name"] == "Orc")
    assert orc["pos"] == [8, 0] and "hp" not in orc


def test_a_permission_and_a_claimed_identity_go_to_the_player_concerned(server):
    bridge = WSBridge(server, host="localhost", port=0)
    bridge.start()

    async def _test():
        alice = await _connect(bridge, "Alice")
        bob = await _connect(bridge, "Bob")
        await _drain(alice), await _drain(bob)
        bridge.submit({"action": "set_player_lock", "name": "Bob", "lock_type": "move", "locked": True})
        bridge.submit({"action": "claim_identity", "name": "Bob", "color": "#2266CC",
                       "icon": "Bob2.png", "portrait_source": "Elf_01.png"})
        got = await _drain(alice, 0.4), await _drain(bob, 0.4)
        await alice.close(), await bob.close()
        return got

    try:
        to_alice, to_bob = asyncio.run(_test())
    finally:
        bridge.stop()
    assert {"player_lock_changed", "identity_claimed"} <= {m.get("action") for m in to_bob}
    assert not {"player_lock_changed", "identity_claimed"} & {m.get("action") for m in to_alice}


def test_a_player_cannot_select_or_walk_to_what_they_have_not_seen(server):
    server.player_selection_locks["Alice"] = True
    server.player_move_locks["Alice"] = True
    bridge = WSBridge(server, host="localhost", port=0)
    bridge.start()

    async def _test():
        alice = await _connect(bridge, "Alice")
        await _drain(alice)
        replies = []
        for intent in (
            {"action": "select", "name": "Goblin"},  # she does not see it
            {"action": "move_token", "name": "Alice", "pos": [20, 0]},  # never explored
            {"action": "select", "name": "Orc"},
            {"action": "move_token", "name": "Alice", "pos": [6, 0]},
        ):
            await alice.send(json.dumps(intent))
            replies.append(await _drain(alice, 0.3))
        await alice.close()
        return replies

    try:
        no_select, no_move, select, move = asyncio.run(_test())
    finally:
        bridge.stop()
    assert "can see" in no_select[0]["reason"] and "see" in no_move[0]["reason"]
    assert select[-1]["selections"]["players"] == {"Alice": ["Orc", select[-1]["selections"]["players"]["Alice"][1]]}
    assert next(c for c in server.combatants if c.name == "Alice").pos == [6, 0]


# ---------------------------------------------------------- player's side


def test_player_mirror_takes_the_tokens_and_keeps_the_ones_it_had():
    mirror = GameServer(snapshot_interval=0)
    client = PlayerClient(server=mirror, host="localhost", port=0, name="Alice")
    me = {"name": "Alice", "pos": [5, 0], "hp": 9, "is_pc": True}
    orc = {"name": "Orc", "pos": [7, 0], "size": 1, "icon": "Orc.png", "color": None, "conditions": []}
    client._apply_incremental(
        {"action": "view_updated", "target": "Alice", "view": {"visible": []},
         "tokens": [me, orc], "active": "Orc", "selections": {"dm": "Orc", "players": {}}}
    )
    assert [c.name for c in mirror.combatants] == ["Alice", "Orc"]
    assert mirror.get_active().name == "Orc" and mirror.player_selections["dm"] == "Orc"
    alice_object = mirror.combatants[0]
    # she moves, the Orc leaves, a Goblin comes: her token is the same object, moved
    client._apply_incremental(
        {"action": "view_updated", "target": "Alice", "view": {"visible": []},
         "tokens": [{**me, "pos": [6, 0]}, {"name": "Goblin", "pos": [8, 0]}],
         "active": None, "selections": {"dm": None, "players": {}}}
    )
    assert [c.name for c in mirror.combatants] == ["Alice", "Goblin"]
    assert mirror.combatants[0] is alice_object and alice_object.pos == [6, 0]
    assert mirror.get_active() is None


def test_players_map_shows_the_selections_it_is_sent():
    mirror = GameServer(snapshot_interval=0)
    mirror.combatants = [Combatant("Alice", 1, pos=[0, 0]), Combatant("Orc", 2, pos=[1, 0])]
    mm = MapManager(mirror, "", map_data=[[1, 1]])
    mm._player_name = "Alice"
    mirror.player_selections = {"dm": "Orc", "players": {"Bob": ["Orc", "blue"]}}
    mm._take_selections()
    assert mm.selected_token is mirror.combatants[1]
    assert mm._remote_selections == {"Bob": ("Orc", "blue")}
    mirror.player_selections = {"dm": None, "players": {}}
    mm._take_selections()
    assert mm.selected_token is None and mm._remote_selections == {}


def test_a_real_players_program_holds_only_the_creatures_in_sight(server):
    bridge = WSBridge(server, host="localhost", port=0)
    bridge.start()
    mirror = GameServer(snapshot_interval=0)
    client = PlayerClient(server=mirror, host=bridge.host, port=bridge.port, name="Alice")
    client.start()

    def held(expected):
        for _ in range(100):
            asyncio.run(asyncio.sleep(0.02))
            if sorted(c.name for c in mirror.combatants) == expected:
                return True
        return False

    try:
        assert client._first_snapshot_ready.wait(5)
        assert held(["Alice", "Orc"])
        orc = next(c for c in mirror.combatants if c.name == "Orc")
        assert orc.hp is None and orc.notes == "" and orc.initiative == 0  # not sent
        bridge.submit({"action": "move_token", "name": "Goblin", "pos": [4, 0]})
        assert held(["Alice", "Goblin", "Orc"])
        bridge.submit({"action": "move_token", "name": "Orc", "pos": [18, 0]})
        assert held(["Alice", "Goblin"])  # it walked off: gone, and not where to
        bridge.submit({"action": "update_combatant", "name": "Goblin", "fields": {"conditions": ["Hidden"]}})
        assert held(["Alice"])
        bridge.submit({"action": "delete_combatant", "name": "Alice"})
        assert held([])  # her own character taken out of the session
    finally:
        client.stop()
        bridge.stop()
