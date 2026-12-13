"""Tests for dice rolling: the pure rules, the server intent, and its routing."""

import asyncio
import json
import random

import pytest
import websockets

from Core.dice import DICE_TYPES, MAX_PER_TYPE, normalize_counts, roll_dice
from Core.protocol import validate_intent
from Core.server import GameServer
from Core.ws_bridge import WSBridge

# ------------------------------------------------------------------ rules


def test_roll_dice_shape_and_ranges():
    results = roll_dice({4: 2, 6: 0, 20: 3, 100: 5}, random.Random(1))
    assert [(sides, len(values)) for sides, values in results] == [(4, 2), (20, 3), (100, 5)]
    for sides, values in results:
        assert all(1 <= v <= sides for v in values)


def test_roll_dice_follows_dice_types_order_and_skips_empty():
    results = roll_dice({20: 1, 4: 1, 8: 0}, random.Random(2))
    assert [sides for sides, _ in results] == [4, 20]
    assert roll_dice({}) == []


@pytest.mark.parametrize("sides", DICE_TYPES)
def test_roll_dice_reaches_every_face(sides):
    rng = random.Random(3)
    seen = set()
    for _ in range(200):
        seen.update(roll_dice({sides: 10}, rng)[0][1])
    assert seen == set(range(1, sides + 1))


def test_normalize_counts_accepts_json_string_keys():
    assert normalize_counts({"6": 2, "20": 1}) == {6: 2, 20: 1}
    assert normalize_counts({6: 2, 20: 1}) == {6: 2, 20: 1}


def test_normalize_counts_drops_junk_and_clamps():
    dirty = {"6": 500, "7": 3, "20": 0, "8": -2, "d4": 1, "12": "x", "10": None, "4": "3"}
    assert normalize_counts(dirty) == {6: MAX_PER_TYPE, 4: 3}
    for junk in (None, [], "6", 42):
        assert normalize_counts(junk) == {}


# ----------------------------------------------------------------- server


def test_dice_roll_intent_is_in_the_protocol():
    assert validate_intent({"action": "dice_roll", "counts": {"6": 1}}) == (True, None)
    ok, reason = validate_intent({"action": "dice_roll"})
    assert not ok and "counts" in reason


def test_server_rolls_and_reports_who_threw():
    server = GameServer()
    events = server.process_intent(
        {"action": "dice_roll", "counts": {"6": 3, "20": 1}, "from": "Alice", "color": "#4488FF"}
    )
    assert len(events) == 1
    e = events[0]
    assert (e["action"], e["from"], e["color"]) == ("dice_rolled", "Alice", "#4488FF")
    assert [(sides, len(values)) for sides, values in e["results"]] == [(6, 3), (20, 1)]
    assert all(1 <= v <= sides for sides, values in e["results"] for v in values)
    json.dumps(e)  # must survive the wire


def test_server_dice_roll_defaults_to_the_dm():
    e = GameServer().process_intent({"action": "dice_roll", "counts": {20: 1}})[0]
    assert (e["from"], e["color"]) == ("DM", "gold")


def test_server_ignores_empty_or_bogus_dice_rolls():
    server = GameServer()
    for counts in ({}, {"6": 0}, {"7": 2}, "lots", None):
        assert server.process_intent({"action": "dice_roll", "counts": counts}) == []


def test_server_caps_the_number_of_dice():
    e = GameServer().process_intent({"action": "dice_roll", "counts": {"6": 10_000}})[0]
    assert len(e["results"][0][1]) == MAX_PER_TYPE


def test_dice_roll_reaches_in_process_subscribers():
    server = GameServer()
    seen = []
    server.subscribe(seen.append)
    server.submit({"action": "dice_roll", "counts": {"8": 2}})
    rolled = [e for e in seen if e.get("action") == "dice_rolled"]
    assert len(rolled) == 1 and rolled[0]["from"] == "DM"


# ----------------------------------------------------------------- bridge


@pytest.fixture
def bridge():
    # A DM password, so the test can watch from a DM connection over the network.
    b = WSBridge(GameServer(), host="localhost", port=0, dm_password="dm-secret")
    b.start()
    yield b
    b.stop()


async def _hello(ws, role, name):
    hello = {"type": "hello", "role": role, "name": name}
    if role == "dm":
        hello["password"] = "dm-secret"
    await ws.send(json.dumps(hello))
    ack = json.loads(await ws.recv())
    await ws.recv()  # initial snapshot
    return ack


async def _drain(ws, timeout=0.4):
    """Everything the socket receives until it goes quiet."""
    out = []
    try:
        while True:
            out.append(json.loads(await asyncio.wait_for(ws.recv(), timeout=timeout)))
    except asyncio.TimeoutError:
        return out


def _rolled(messages):
    return [m for m in messages if m.get("action") == "dice_rolled"]


def test_player_roll_goes_to_the_dm_and_back_to_the_player_only(bridge):
    in_process = []
    bridge.server.subscribe(in_process.append)
    url = f"ws://{bridge.host}:{bridge.port}"

    async def _test():
        async with (
            websockets.connect(url) as dm_ws,
            websockets.connect(url) as alice_ws,
            websockets.connect(url) as bob_ws,
        ):
            await _hello(dm_ws, "dm", "DM")
            ack = await _hello(alice_ws, "player", "Alice")
            await _hello(bob_ws, "player", "Bob")
            for ws in (dm_ws, alice_ws, bob_ws):
                await _drain(ws, 0.2)
            # A player cannot pass themselves off as somebody else
            await alice_ws.send(
                json.dumps(
                    {"action": "dice_roll", "counts": {"6": 2}, "from": "Bob", "color": "gold"}
                )
            )
            return ack, [await _drain(ws) for ws in (dm_ws, alice_ws, bob_ws)]

    ack, (dm_got, alice_got, bob_got) = asyncio.run(_test())

    local = _rolled(in_process)  # what the DM's own map and tracker see
    assert len(local) == 1
    assert local[0]["from"] == "Alice"
    assert local[0]["color"] == ack.get("color", local[0]["color"]) != "gold"
    assert [(s, len(v)) for s, v in local[0]["results"]] == [(6, 2)]

    assert len(_rolled(alice_got)) == 1  # the thrower sees their own result
    assert _rolled(alice_got)[0]["results"] == local[0]["results"]  # ...the same one
    assert len(_rolled(dm_got)) == 1  # a DM connected over WebSocket sees it too
    assert _rolled(bob_got) == []  # other players do not


def test_dm_roll_stays_with_the_dm(bridge):
    in_process = []
    bridge.server.subscribe(in_process.append)
    url = f"ws://{bridge.host}:{bridge.port}"

    async def _test():
        async with websockets.connect(url) as alice_ws:
            await _hello(alice_ws, "player", "Alice")
            await _drain(alice_ws, 0.2)
            bridge.submit({"action": "dice_roll", "counts": {"20": 1}})
            return await _drain(alice_ws)

    alice_got = asyncio.run(_test())
    assert len(_rolled(in_process)) == 1 and _rolled(in_process)[0]["from"] == "DM"
    assert _rolled(alice_got) == []
