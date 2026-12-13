"""Tests for step 3 of sending players only what they know: the glows, the
AoE tints and the painting of Darkness on a player's map come from the DM's
server, cut to what the character sees; lights, AoEs and door states as such
are no longer sent to players."""

import asyncio
import json

import pygame
import pytest
import websockets

from Core import server as server_module
from Core.aoe import DARKNESS, MAGICAL_LIGHT
from Core.combatant import TRUE_SIGHT, Combatant
from Core.map_manager import TOOLBAR_WIDTH, MapManager
from Core.player_client import PlayerClient
from Core.protocol import EMPTY_PLAYER_VIEW, decode_view
from Core.server import GameServer
from Core.ws_bridge import WSBridge

WIDTH = 30


def cols(tiles):
    return sorted(col for col, _row in tiles)


def do(server, action, **fields):
    return server.process_intent({"action": action, **fields})


def aoe(col, color="red", size=1, **more):
    """A sphere centred on tile *col* of the one-row map: it covers col-size..col+size."""
    return dict(
        anchor=[col + 0.5, 0.5], shape="sphere", size=size, angle=0.0, aperture=53.0,
        color=color, **more,
    )


@pytest.fixture
def server(tmp_path):
    """A dark corridor.  Alice sees 3 tiles around her (Darkvision) and, like
    Bob at the far end, whatever a light falls on."""
    srv = GameServer(snapshot_interval=0)
    map_file = tmp_path / "map.txt"
    map_file.write_text("1" * WIDTH + "\n")
    do(srv, "load_map", path=str(map_file))
    for name in ("Alice", "Bob"):
        do(srv, "add_combatant",
           combatant={"name": name, "initiative": 10, "hp": 10, "is_pc": True})
    do(srv, "update_combatant", name="Alice",
       fields={"darkvision": True, "sight_radius": 3})
    do(srv, "place_token", name="Alice", pos=[5, 0])  # sees 2..8
    do(srv, "place_token", name="Bob", pos=[29, 0])
    return srv


def get(server, name):
    return next(c for c in server.combatants if c.name == name)


def scene(server, name="Alice"):
    return server.player_view_of(get(server, name))


def glows(server, name="Alice"):
    return [(light["pos"], cols(tiles)) for light, tiles in scene(server, name)["lights"]]


def tints(server, name="Alice"):
    return [(a["color"], cols(tiles)) for a, tiles in scene(server, name)["aoes"]]


def sent_views(events):
    return {e["target"]: decode_view(e["view"]) for e in events if e.get("action") == "view_updated"}


# -------------------------------------------------------------------- glows


def test_a_glow_is_cut_to_the_tiles_in_sight(server):
    do(server, "add_light_source", pos=[7, 0], radius=3, color="cool", alpha=90)
    # the light reaches 4..10 and so she sees those; every one of them glows
    assert cols(scene(server)["visible"]) == [2, 3, 4, 5, 6, 7, 8, 9, 10]
    assert glows(server) == [([7, 0], [4, 5, 6, 7, 8, 9, 10])]
    (light, _tiles), = scene(server)["lights"]
    assert light == {"pos": [7, 0], "radius": 3, "color": "cool", "alpha": 90}


def test_a_light_with_nothing_in_sight_is_not_in_the_view_at_all(server):
    # behind a wall of Darkness: its glow never reaches a tile she sees
    do(server, "aoe_add", **aoe(12, DARKNESS, size=0), hidden=False)
    do(server, "add_light_source", pos=[20, 0], radius=2, color="warm")
    assert glows(server) == []
    assert glows(server, "Bob") == [([20, 0], [18, 19, 20, 21, 22])]  # he is on its side
    do(server, "set_light_source_on", pos=[20, 0], on=False)
    assert glows(server, "Bob") == []  # put out: no glow for anyone


def test_a_carried_light_glows_like_a_placed_one(server):
    do(server, "update_combatant", name="Bob", fields={"carried_light": 1})
    assert glows(server) == [([29, 0], [28, 29])]


def test_a_glow_does_not_fall_on_walls(tmp_path):
    srv = GameServer(snapshot_interval=0)
    map_file = tmp_path / "room.txt"
    map_file.write_text("22222\n21112\n22222\n")
    do(srv, "load_map", path=str(map_file))
    do(srv, "add_combatant", combatant={"name": "Alice", "initiative": 1, "hp": 1, "is_pc": True})
    do(srv, "place_token", name="Alice", pos=[1, 1])
    do(srv, "add_light_source", pos=[2, 1], radius=3, color="warm")
    (_, tiles), = scene(srv)["lights"]
    assert sorted(tiles) == [(1, 1), (2, 1), (3, 1)]  # the floor; the walls are seen, not tinted
    assert (2, 0) in scene(srv)["visible"]


def test_changing_only_the_look_of_a_light_sends_the_players_who_see_it_a_new_view(server):
    do(server, "add_light_source", pos=[20, 0], radius=1, color="warm", alpha=60)
    # the same light again, in another colour: sight does not change, the picture does
    do(server, "remove_light_source", pos=[20, 0])
    events = do(server, "add_light_source", pos=[20, 0], radius=1, color="red", alpha=60)
    views = sent_views(events)
    assert set(views) == {"Alice", "Bob"}
    assert [light["color"] for light, _ in views["Alice"]["lights"]] == ["red"]


# --------------------------------------------------------------------- AoEs


def test_an_aoe_is_cut_to_the_tiles_in_sight(server):
    do(server, "aoe_add", **aoe(8, "red", size=2), hidden=False)  # covers 6..10
    assert tints(server) == [("red", [6, 7, 8])]  # she sees up to 8
    assert tints(server, "Bob") == []  # nothing of it where he looks


def test_an_aoe_out_of_sight_or_hidden_by_the_dm_is_not_in_the_view(server):
    events = do(server, "aoe_add", **aoe(20, "blue"), hidden=False)  # far from both
    assert tints(server) == [] and sent_views(events) == {}  # nobody is told anything
    do(server, "aoe_add", **aoe(5, "red"), hidden=True)  # on her, but not shown yet
    assert tints(server) == []
    shown = do(server, "aoe_update", id=server.aoe_areas[-1]["id"], fields={"hidden": False})
    assert tints(server) == [("red", [4, 5, 6])]
    assert set(sent_views(shown)) == {"Alice"}


def test_a_players_own_aoe_shows_on_what_they_have_explored_and_no_farther(server):
    do(server, "move_token", name="Alice", pos=[10, 0])  # she has now explored 2..13
    do(server, "move_token", name="Alice", pos=[5, 0])  # ...and sees 2..8 again
    do(server, "aoe_add", **aoe(13, "green", size=3), owner="Alice", hidden=False)  # 10..16
    # hers: drawn on explored tiles she is not looking at, but not on 14..16,
    # which she has never seen (that would show her where the floor goes on)
    assert tints(server) == [("green", [10, 11, 12, 13])]
    assert tints(server, "Bob") == []


def test_a_players_own_hidden_aoe_is_still_theirs_to_see(server):
    do(server, "aoe_add", **aoe(5, "green"), owner="Alice", hidden=True)
    (entry, tiles), = scene(server)["aoes"]
    assert entry["hidden"] is True and cols(tiles) == [4, 5, 6]


def test_the_owner_is_sent_their_aoes_in_full_and_nobody_elses(server):
    do(server, "aoe_add", **aoe(20, "blue"), hidden=False)  # the DM's
    events = do(server, "aoe_add", **aoe(5, "green"), owner="Alice", hidden=False)
    mine = next(e for e in events if e.get("action") == "view_updated" and e["target"] == "Alice")
    assert [(a["color"], a["owner"]) for a in mine["own_aoes"]] == [("green", "Alice")]
    assert mine["own_aoes"][0]["anchor"] == [5.5, 0.5]  # what she needs to move it
    moved = do(server, "aoe_update", id=mine["own_aoes"][0]["id"], fields={"anchor": [6.5, 0.5]})
    again = next(e for e in moved if e.get("action") == "view_updated" and e["target"] == "Alice")
    assert again["own_aoes"][0]["anchor"] == [6.5, 0.5]
    gone = do(server, "aoe_remove", id=mine["own_aoes"][0]["id"])
    last = next(e for e in gone if e.get("action") == "view_updated" and e["target"] == "Alice")
    assert last["own_aoes"] == []


# ----------------------------------------------------------------- Darkness


def test_darkness_looked_at_is_painted_whole_and_seen_through_within_true_sight(server):
    do(server, "aoe_add", **aoe(8, DARKNESS, size=1), hidden=False)  # 7, 8, 9
    view = scene(server)
    assert cols(view["dark_shown"]) == [7, 8, 9] and view["blind"] is False
    assert tints(server) == []  # no overlay: she does not see into it

    do(server, "update_combatant", name="Alice",
       fields={"conditions": [TRUE_SIGHT], "true_sight_radius": 3})  # reaches 2..8
    assert tints(server) == [(DARKNESS, [7, 8])]  # the overlay where she sees through
    # The rest of the zone (9) lies beyond her sight on this dark map: unlit,
    # it cannot be told from the dark around it, so nothing is painted...
    assert cols(scene(server)["dark_shown"]) == []
    # ...in daylight she sees its face, and it is painted solid.
    do(server, "set_map_lit", lit=True)
    assert cols(scene(server)["dark_shown"]) == [9]
    assert tints(server) == [(DARKNESS, [7, 8])]


def test_standing_in_darkness_makes_the_player_blind(server):
    do(server, "aoe_add", **aoe(5, DARKNESS, size=1), hidden=False)
    view = scene(server)
    assert view["blind"] is True and view["visible"] == frozenset()


def test_where_magical_light_cancels_darkness_neither_is_drawn(server):
    do(server, "aoe_add", **aoe(7, DARKNESS, size=1), hidden=False)  # 6, 7, 8
    do(server, "aoe_add", **aoe(9, MAGICAL_LIGHT, size=1), hidden=False)  # 8, 9, 10
    view = scene(server)
    assert cols(view["dark_shown"]) == [6, 7]  # 8 is cancelled
    light_tint = [cols(t) for a, t in view["aoes"] if a["color"] == MAGICAL_LIGHT]
    assert light_tint in ([], [[9, 10]])  # only where she sees it, never on 8


# ------------------------------------------------- what a player is sent


def test_a_players_snapshot_holds_no_lights_no_other_aoes_and_no_door_states(server):
    do(server, "add_light_source", pos=[20, 0], radius=2, color="warm")
    do(server, "aoe_add", **aoe(20, "blue"), hidden=False)
    do(server, "aoe_add", **aoe(5, "green"), owner="Alice", hidden=False)
    server.door_states[(0, 3)] = "open"
    server.trap_states[(0, 4)] = "open"
    mine = server.get_snapshot(player_name="Alice")["state"]
    assert mine["light_sources"] == []
    assert [a["color"] for a in mine["aoe_areas"]] == ["green"]
    assert mine["door_states"] == {} and mine["trap_states"] == {}
    assert server.get_snapshot(player_name="Bob")["state"]["aoe_areas"] == []
    # made personal from a general one, it is the same
    personal = server.personal_snapshot(server.get_snapshot(), "Alice")["state"]
    assert personal["light_sources"] == [] and len(personal["aoe_areas"]) == 1
    # the DM's own is whole
    whole = server.get_snapshot()["state"]
    assert len(whole["light_sources"]) == 1 and len(whole["aoe_areas"]) == 2
    assert whole["door_states"] == {"0,3": "open"}


def test_what_is_worked_out_for_everyone_is_worked_out_once(server, monkeypatch):
    do(server, "add_light_source", pos=[7, 0], radius=3, color="warm")
    calls = []
    real = server_module.compute_los
    monkeypatch.setattr(
        server_module, "compute_los", lambda *a, **k: calls.append(a[1]) or real(*a, **k)
    )
    do(server, "select", name="Alice")
    do(server, "move_token", name="Alice", pos=[6, 0])  # her view changes: the light's reach does not
    assert calls == []
    do(server, "toggle_door", x=3, y=0)  # the world changed: every reach is worked out again...
    assert calls == [(7, 0)]  # ...once, though two players see it
    do(server, "move_light_source", pos=[7, 0], to=[9, 0])
    assert calls == [(7, 0), (9, 0)]


# ------------------------------------------------------------ over the wire


async def _connect(bridge, name, role="player", password=None):
    ws = await websockets.connect(f"ws://{bridge.host}:{bridge.port}")
    hello = {"type": "hello", "role": role, "name": name}
    if password:
        hello["password"] = password
    await ws.send(json.dumps(hello))
    await ws.recv()
    return ws, json.loads(await ws.recv())


async def _drain(ws, quiet=0.15):
    out = []
    try:
        while True:
            out.append(json.loads(await asyncio.wait_for(ws.recv(), quiet)))
    except asyncio.TimeoutError:
        return out


def test_door_light_and_aoe_events_reach_the_dm_and_not_the_players(server):
    bridge = WSBridge(server, host="localhost", port=0, dm_password="dm")
    bridge.start()

    async def _test():
        alice, _ = await _connect(bridge, "Alice")
        dm, _ = await _connect(bridge, "DM", role="dm", password="dm")
        await _drain(alice), await _drain(dm)
        for intent in (
            {"action": "toggle_door", "x": 20, "y": 0},
            {"action": "add_light_source", "pos": [20, 0], "radius": 1, "color": "warm"},
            {"action": "move_light_source", "pos": [20, 0], "to": [21, 0]},
            {"action": "set_light_source_on", "pos": [21, 0], "on": False},
            {"action": "remove_light_source", "pos": [21, 0]},
            {"action": "aoe_add", **aoe(20, "blue"), "hidden": False},
        ):
            await dm.send(json.dumps(intent))
        got = await _drain(alice, 0.4), await _drain(dm, 0.4)
        await alice.close(), await dm.close()
        return got

    try:
        to_alice, to_dm = asyncio.run(_test())
    finally:
        bridge.stop()
    secret = {"door_toggled", "light_source_added", "light_source_moved",
              "light_source_switched", "light_source_removed", "aoe_added"}
    assert secret <= {m.get("action") for m in to_dm}
    assert not secret & {m.get("action") for m in to_alice}
    # what she does receive of them is her own view, when it changes
    assert {m.get("action") for m in to_alice} <= {"view_updated", "explored_updated", "doors_seen"}


def test_a_players_aoe_is_theirs_whatever_their_program_claims(server):
    server.player_aoe_locks["Alice"] = True
    bridge = WSBridge(server, host="localhost", port=0)
    bridge.start()

    async def _test():
        alice, _ = await _connect(bridge, "Alice")
        await _drain(alice)
        for claimed in (None, "Bob"):
            await alice.send(json.dumps({"action": "aoe_add", **aoe(5, "green"), "owner": claimed}))
        await _drain(alice, 0.4)
        await alice.close()

    try:
        asyncio.run(_test())
    finally:
        bridge.stop()
    assert [a["owner"] for a in server.aoe_areas] == ["Alice", "Alice"]


# ---------------------------------------------------------- player's side


def test_player_mirror_holds_its_own_aoes_as_sent_with_the_view():
    mirror = GameServer(snapshot_interval=0)
    client = PlayerClient(server=mirror, host="localhost", port=0, name="Alice")
    own = [{"id": 4, "owner": "Alice", **aoe(5, "green")}]
    client._apply_incremental(
        {"action": "view_updated", "target": "Alice", "view": {"visible": []}, "own_aoes": own}
    )
    assert mirror.aoe_areas == own
    client._apply_incremental(
        {"action": "view_updated", "target": "Bob", "view": {"visible": []}, "own_aoes": []}
    )
    assert mirror.aoe_areas == own  # somebody else's message


def player_map(view):
    mirror = GameServer(snapshot_interval=0)
    mirror.combatants.append(Combatant("Alice", 10, pos=[0, 0], is_pc=True))
    # nothing on the mirror to work a picture out from: no lights, no AoEs
    mm = MapManager(mirror, "", map_data=[[1] * WIDTH])
    mm._player_name = "Alice"
    mm.tile_size = 10
    mirror.player_view = {**EMPTY_PLAYER_VIEW, **view}
    mm._update_los()
    return mm


def painted(mm, draw):
    surface = pygame.Surface((WIDTH * 10 + TOOLBAR_WIDTH, 10))
    draw(surface)
    return [c for c in range(WIDTH) if surface.get_at((c * 10 + 5, 5))[:3] != (0, 0, 0)]


def test_the_players_map_draws_the_glows_it_is_sent():
    light = {"pos": [4, 0], "radius": 3, "color": "warm", "alpha": 200}
    mm = player_map({
        "visible": frozenset((c, 0) for c in range(8)),
        "lights": [(light, frozenset({(3, 0), (4, 0), (5, 0)}))],
    })
    assert painted(mm, mm.draw_lights) == [3, 4, 5]


def test_the_players_map_draws_the_aoe_tiles_it_is_sent():
    mm = player_map({
        "visible": frozenset((c, 0) for c in range(8)),
        "aoes": [({"id": 1, "color": "red", "hidden": False}, frozenset({(2, 0), (3, 0)})),
                 ({"id": 2, "color": DARKNESS, "hidden": False}, frozenset({(6, 0)}))],
    })
    assert painted(mm, mm.draw_aoes) == [2, 3, 6]


def test_the_players_map_paints_the_darkness_it_is_told_to():
    mm = player_map({"dark_shown": frozenset({(4, 0), (5, 0)})})
    assert painted(mm, mm._draw_darkness) == [4, 5] and not mm._blind
    mm = player_map({"blind": True})
    assert mm._blind and painted(mm, mm._draw_darkness) == list(range(WIDTH))


def test_a_real_players_program_draws_glows_and_aoes_without_holding_them(server):
    do(server, "add_light_source", pos=[7, 0], radius=2, color="warm")  # in her sight
    do(server, "add_light_source", pos=[20, 0], radius=1, color="warm")  # she sees it from afar
    do(server, "aoe_add", **aoe(6, "red"), hidden=False)
    server.door_states[(0, 3)] = "open"
    bridge = WSBridge(server, host="localhost", port=0)
    bridge.start()
    mirror = GameServer(snapshot_interval=0)
    mm = MapManager(mirror, "", map_path=None)
    mm._player_name = "Alice"
    mirror.subscribe(mm.handle_server_event)
    client = PlayerClient(server=mirror, host=bridge.host, port=bridge.port, name="Alice")
    client.start()
    try:
        assert client._first_snapshot_ready.wait(5)
        mm._update_los()
        assert mirror.light_sources == [] and mirror.aoe_areas == []
        assert mirror.door_states == {}
        assert sorted(light["pos"] for light, _ in mm._scene_lights) == [[7, 0], [20, 0]]
        assert [(a["color"], cols(t)) for a, t in mm._scene_aoes] == [("red", [5, 6, 7])]
        # the DM moves the far light out of her sight: its glow goes, nothing else comes
        bridge.submit({"action": "aoe_add", **aoe(13, DARKNESS, size=0), "hidden": False})
        for _ in range(50):
            asyncio.run(asyncio.sleep(0.02))
            mm._update_los()
            if len(mm._scene_lights) == 1:
                break
        assert [light["pos"] for light, _ in mm._scene_lights] == [[7, 0]]
        assert mirror.light_sources == [] and mirror.aoe_areas == []
    finally:
        client.stop()
        bridge.stop()
