"""
Tests for WSBridge: WebSocket server wrapping GameServer.

Each test receives a live bridge via the `bridge` fixture (no session password,
no TLS; a DM password, so the tests can drive it as a DM over the network),
which starts on an ephemeral port and tears down automatically after each test.
No mocks — this tests the actual asyncio + websockets plumbing.

All connections must complete a hello handshake before sending intents.
The `dm_hello` / `player_hello` helpers encapsulate that boilerplate.
"""

import asyncio
import json
import pytest
import websockets

from Core.server import GameServer
from Core.ws_bridge import WSBridge


# ---------------------------------------------------------------------------
# Fixtures and helpers
# ---------------------------------------------------------------------------


DM_PASSWORD = "dm-secret"  # what a DM connecting over the network must give


@pytest.fixture
def ws_server():
    return GameServer()


@pytest.fixture
def bridge_as_shipped(ws_server):
    """The bridge as the application starts it: a session password for the
    players, and no DM password."""
    b = WSBridge(ws_server, host="localhost", port=0, password="secret")
    b.start()
    yield b
    b.stop()


@pytest.fixture
def bridge(ws_server):
    b = WSBridge(ws_server, host="localhost", port=0, dm_password=DM_PASSWORD)
    b.start()
    yield b
    b.stop()


@pytest.fixture
def bridge_pw(ws_server):
    """Bridge with a session password set (and the DM password)."""
    b = WSBridge(
        ws_server, host="localhost", port=0, password="secret",
        dm_password=DM_PASSWORD,
    )
    b.start()
    yield b
    b.stop()


def ws_url(b: WSBridge) -> str:
    return f"ws://{b.host}:{b.port}"


def run(coro):
    return asyncio.run(coro)


async def dm_hello(ws):
    """Send DM hello and return the hello_ack + initial snapshot."""
    await ws.send(
        json.dumps(
            {"type": "hello", "role": "dm", "name": "DM", "password": DM_PASSWORD}
        )
    )
    ack = json.loads(await ws.recv())
    snapshot = json.loads(await ws.recv())
    return ack, snapshot


async def next_message(ws):
    """The next message that is not the player's own view being refreshed
    (a view is sent whenever it changes, e.g. once the player is connected)."""
    while True:
        msg = json.loads(await ws.recv())
        if msg.get("action") != "view_updated":
            return msg


async def player_hello(ws, name="Alice"):
    """Send player hello and return the hello_ack + initial snapshot."""
    await ws.send(json.dumps({"type": "hello", "role": "player", "name": name}))
    ack = json.loads(await ws.recv())
    snapshot = json.loads(await ws.recv())
    return ack, snapshot


# ---------------------------------------------------------------------------
# Handshake
# ---------------------------------------------------------------------------


def test_dm_hello_accepted_with_the_dm_password(bridge):
    async def _test():
        async with websockets.connect(ws_url(bridge)) as ws:
            ack, snap = await dm_hello(ws)
            return ack, snap

    ack, snap = run(_test())
    assert ack["ok"] is True
    assert ack["role"] == "dm"
    assert snap["type"] == "snapshot"


def test_player_hello_accepted(bridge):
    async def _test():
        async with websockets.connect(ws_url(bridge)) as ws:
            ack, snap = await player_hello(ws, "Thorin")
            return ack, snap

    ack, snap = run(_test())
    assert ack["ok"] is True
    assert ack["role"] == "player"
    assert snap["type"] == "snapshot"


def test_dm_hello_correct_password(bridge_pw):
    async def _test():
        async with websockets.connect(ws_url(bridge_pw)) as ws:
            await ws.send(
                json.dumps(
                    {"type": "hello", "role": "dm", "name": "DM", "password": DM_PASSWORD}
                )
            )
            ack = json.loads(await ws.recv())
            return ack

    ack = run(_test())
    assert ack["ok"] is True


def test_dm_hello_wrong_password_rejected(bridge_pw):
    async def _test():
        async with websockets.connect(ws_url(bridge_pw)) as ws:
            await ws.send(
                json.dumps(
                    {"type": "hello", "role": "dm", "name": "DM", "password": "wrong"}
                )
            )
            ack = json.loads(await ws.recv())
            return ack

    ack = run(_test())
    assert ack["ok"] is False
    assert "password" in ack["reason"]


# --- A DM over the network ------------------------------------------------
# The players know the session password, so it must not open the DM role.


@pytest.mark.parametrize("password", [None, "secret", "", DM_PASSWORD])
def test_no_dm_over_the_network_on_the_bridge_as_shipped(bridge_as_shipped, password):
    ack, extra = run(
        _hello(bridge_as_shipped, role="dm", name="DM", password=password)
    )
    assert ack["ok"] is False
    assert "disabled" in ack["reason"]
    assert extra == []  # no snapshot


def test_no_dm_over_the_network_on_an_open_session_either(ws_server):
    b = WSBridge(ws_server, host="localhost", port=0)  # no passwords at all
    b.start()
    try:
        ack, extra = run(_hello(b, role="dm", name="DM"))
        player_ack, _ = run(_hello(b, role="player", name="Alice"))
    finally:
        b.stop()
    assert ack["ok"] is False and extra == []
    assert player_ack["ok"] is True  # players still walk in


@pytest.mark.parametrize("password", [None, "secret", "wrong"])
def test_the_session_password_does_not_open_the_dm_role(bridge_pw, password):
    ack, extra = run(_hello(bridge_pw, role="dm", name="DM", password=password))
    assert ack["ok"] is False
    assert "password" in ack["reason"]
    assert extra == []


def test_the_dm_password_does_not_let_a_player_in(bridge_pw):
    ack, _ = run(_hello(bridge_pw, role="player", name="Alice", password=DM_PASSWORD))
    assert ack["ok"] is False


def test_the_dm_password_must_differ_from_the_session_password(ws_server):
    with pytest.raises(ValueError):
        WSBridge(ws_server, host="localhost", port=0, password="same", dm_password="same")


def test_a_refused_dm_cannot_send_intents(bridge_as_shipped, ws_server):
    async def _test():
        async with websockets.connect(ws_url(bridge_as_shipped)) as ws:
            await ws.send(
                json.dumps(
                    {"type": "hello", "role": "dm", "name": "DM", "password": "secret"}
                )
            )
            await ws.recv()  # the refusal
            try:
                await ws.send(json.dumps({"action": "advance_turn"}))
                await asyncio.wait_for(ws.recv(), 0.5)
            except (asyncio.TimeoutError, websockets.exceptions.ConnectionClosed):
                pass

    turn = ws_server.turn
    run(_test())
    assert ws_server.turn == turn


async def _hello(bridge, **fields):
    """Send one hello and return (ack, anything else the server sent after it)."""
    async with websockets.connect(ws_url(bridge)) as ws:
        await ws.send(json.dumps({"type": "hello", **fields}))
        ack = json.loads(await ws.recv())
        extra = []
        try:
            while True:
                extra.append(json.loads(await asyncio.wait_for(ws.recv(), 0.3)))
        except (asyncio.TimeoutError, websockets.exceptions.ConnectionClosed):
            pass
        return ack, extra


def test_player_needs_the_session_password(bridge_pw):
    ack, extra = run(_hello(bridge_pw, role="player", name="Alice"))
    assert ack["ok"] is False
    assert "password" in ack["reason"]
    assert extra == []  # no snapshot, nothing of the session


def test_player_with_a_wrong_password_is_rejected(bridge_pw):
    ack, extra = run(_hello(bridge_pw, role="player", name="Alice", password="Secret"))
    assert ack["ok"] is False
    assert "password" in ack["reason"]
    assert extra == []


@pytest.mark.parametrize("not_a_password", [None, 0, True, ["secret"], {"a": 1}, ""])
def test_a_password_that_is_not_the_right_text_is_rejected(bridge_pw, not_a_password):
    ack, _ = run(
        _hello(bridge_pw, role="player", name="Alice", password=not_a_password)
    )
    assert ack["ok"] is False


def test_player_with_the_session_password_joins(bridge_pw):
    ack, extra = run(_hello(bridge_pw, role="player", name="Alice", password="secret"))
    assert ack["ok"] is True
    assert ack["role"] == "player"
    assert extra[0]["type"] == "snapshot"


def test_without_the_password_one_cannot_learn_who_is_connected(bridge_pw):
    # Alice is in.  A stranger trying her name must be told "wrong password",
    # not "name already connected".
    async def _test():
        async with websockets.connect(ws_url(bridge_pw)) as alice:
            await alice.send(
                json.dumps(
                    {"type": "hello", "role": "player", "name": "Alice",
                     "password": "secret"}
                )
            )
            assert json.loads(await alice.recv())["ok"] is True
            ack, _ = await _hello(bridge_pw, role="player", name="Alice")
            return ack

    ack = run(_test())
    assert ack["ok"] is False
    assert "password" in ack["reason"]


def test_a_session_without_a_password_ignores_one_that_is_sent(bridge):
    ack, _ = run(_hello(bridge, role="player", name="Alice", password="anything"))
    assert ack["ok"] is True


def test_player_client_gives_the_password_and_gets_in(bridge_pw):
    from Core.player_client import PlayerClient

    client = PlayerClient(
        server=GameServer(), host=bridge_pw.host, port=bridge_pw.port,
        name="Alice", password="secret",
    )
    client.start()
    try:
        assert client._running is True
        assert client.reject_reason is None
        assert client._first_snapshot_ready.wait(timeout=5.0)
    finally:
        client.stop()


@pytest.mark.parametrize("password", [None, "wrong"])
def test_player_client_without_the_right_password_is_told_why(bridge_pw, password):
    from Core.player_client import PlayerClient

    client = PlayerClient(
        server=GameServer(), host=bridge_pw.host, port=bridge_pw.port,
        name="Alice", password=password,
    )
    client.start()  # returns at once: a refusal is final, it is not retried
    assert client._running is False
    assert client.reject_reason == "wrong password"


def test_unknown_role_rejected(bridge):
    async def _test():
        async with websockets.connect(ws_url(bridge)) as ws:
            await ws.send(
                json.dumps({"type": "hello", "role": "spectator", "name": "X"})
            )
            ack = json.loads(await ws.recv())
            return ack

    ack = run(_test())
    assert ack["ok"] is False


def test_snapshot_contains_full_state_fields(bridge):
    async def _test():
        async with websockets.connect(ws_url(bridge)) as ws:
            _, snap = await dm_hello(ws)
            return snap

    state = run(_test())["state"]
    assert "combatants" in state
    assert "active_index" in state
    assert "turn" in state
    assert "player_selection_locks" in state
    assert "player_move_locks" in state
    assert "map_grid" in state
    assert "map_path" in state
    assert "map_visible" in state
    assert "tile_highlights" in state


# ---------------------------------------------------------------------------
# WS DM client sends intent → receives event
# ---------------------------------------------------------------------------


def test_ws_intent_advance_turn(bridge):
    async def _test():
        async with websockets.connect(ws_url(bridge)) as ws:
            await dm_hello(ws)
            await ws.send(json.dumps({"action": "advance_turn"}))
            return json.loads(await ws.recv())

    msg = run(_test())
    assert msg["type"] == "event"
    assert msg["action"] == "turn_advanced"
    assert "seq" in msg


def test_ws_intent_add_combatant(bridge):
    async def _test():
        async with websockets.connect(ws_url(bridge)) as ws:
            await dm_hello(ws)
            await ws.send(
                json.dumps(
                    {
                        "action": "add_combatant",
                        "combatant": {"name": "Gandalf", "initiative": 18},
                    }
                )
            )
            return json.loads(await ws.recv())

    msg = run(_test())
    assert msg["action"] == "combatant_added"
    assert msg["combatant"]["name"] == "Gandalf"


# ---------------------------------------------------------------------------
# Invalid intent → error
# ---------------------------------------------------------------------------


def test_invalid_action_returns_error(bridge):
    async def _test():
        async with websockets.connect(ws_url(bridge)) as ws:
            await dm_hello(ws)
            await ws.send(json.dumps({"action": "cast_fireball"}))
            return json.loads(await ws.recv())

    msg = run(_test())
    assert msg["type"] == "error"
    assert "cast_fireball" in msg["reason"]


def test_missing_field_returns_error(bridge):
    async def _test():
        async with websockets.connect(ws_url(bridge)) as ws:
            await dm_hello(ws)
            await ws.send(json.dumps({"action": "apply_damage", "name": "X"}))
            return json.loads(await ws.recv())

    assert run(_test())["type"] == "error"


# ---------------------------------------------------------------------------
# Player permissions
# ---------------------------------------------------------------------------


def test_player_cannot_advance_turn(bridge):
    async def _test():
        async with websockets.connect(ws_url(bridge)) as ws:
            await player_hello(ws, "Thorin")
            await ws.send(json.dumps({"action": "advance_turn"}))
            return json.loads(await ws.recv())

    msg = run(_test())
    assert msg["type"] == "error"
    assert "not permitted" in msg["reason"]


def test_player_cannot_move_another_token(bridge, ws_server):
    ws_server.combatants = []

    async def _test():
        async with websockets.connect(ws_url(bridge)) as ws:
            await player_hello(ws, "Thorin")
            await ws.send(
                json.dumps({"action": "move_token", "name": "Gandalf", "pos": [1, 1]})
            )
            return json.loads(await ws.recv())

    msg = run(_test())
    assert msg["type"] == "error"
    assert "own token" in msg["reason"]


def test_player_move_blocked_when_locked(bridge, ws_server):
    """Player movement is blocked by default (locked)."""
    from Core.combatant import Combatant

    ws_server.combatants = [Combatant("Thorin", 15, pos=[0, 0])]
    ws_server.player_move_locks["Thorin"] = False

    async def _test():
        async with websockets.connect(ws_url(bridge)) as ws:
            await player_hello(ws, "Thorin")
            await ws.send(
                json.dumps({"action": "move_token", "name": "Thorin", "pos": [1, 1]})
            )
            return await next_message(ws)

    msg = run(_test())
    assert msg["type"] == "error"
    assert "not currently allowed" in msg["reason"]


def test_player_move_allowed_when_unlocked(bridge, ws_server):
    from Core.combatant import Combatant

    ws_server.combatants = [Combatant("Thorin", 15, pos=[0, 0])]
    ws_server.player_move_locks["Thorin"] = True

    async def _test():
        async with websockets.connect(ws_url(bridge)) as ws:
            await player_hello(ws, "Thorin")
            await ws.send(
                json.dumps({"action": "move_token", "name": "Thorin", "pos": [2, 3]})
            )
            while True:  # their view, refreshed: it holds their token
                msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=2.0))
                if msg.get("action") == "view_updated" and msg["tokens"][0]["pos"] == [2, 3]:
                    return msg

    msg = run(_test())
    assert [t["name"] for t in msg["tokens"]] == ["Thorin"]
    assert ws_server.combatants[0].pos == [2, 3]


def test_set_player_lock_only_for_dm(bridge):
    async def _test():
        async with websockets.connect(ws_url(bridge)) as ws:
            await player_hello(ws, "Thorin")
            await ws.send(
                json.dumps(
                    {
                        "action": "set_player_lock",
                        "name": "Thorin",
                        "lock_type": "move",
                        "locked": True,
                    }
                )
            )
            return json.loads(await ws.recv())

    msg = run(_test())
    assert msg["type"] == "error"
    assert "not permitted" in msg["reason"]


# ---------------------------------------------------------------------------
# player_connected / player_disconnected events
# ---------------------------------------------------------------------------


def test_player_connected_event_broadcast(bridge):
    """DM should receive a player_connected event when a player joins."""

    async def _test():
        async with (
            websockets.connect(ws_url(bridge)) as dm_ws,
            websockets.connect(ws_url(bridge)) as p_ws,
        ):
            await dm_hello(dm_ws)
            await player_hello(p_ws, "Gimli")
            msg = json.loads(await asyncio.wait_for(dm_ws.recv(), timeout=2.0))
            return msg

    msg = run(_test())
    assert msg["action"] == "player_connected"
    assert msg["name"] == "Gimli"


# ---------------------------------------------------------------------------
# Broadcast
# ---------------------------------------------------------------------------


def test_broadcast_reaches_all_clients(bridge):
    async def _test():
        async with (
            websockets.connect(ws_url(bridge)) as ws1,
            websockets.connect(ws_url(bridge)) as ws2,
        ):
            await dm_hello(ws1)
            await dm_hello(ws2)
            await ws1.send(json.dumps({"action": "advance_turn"}))
            m1 = json.loads(await ws1.recv())
            m2 = json.loads(await ws2.recv())
        return m1, m2

    m1, m2 = run(_test())
    assert m1["action"] == "turn_advanced"
    assert m2["action"] == "turn_advanced"


def test_broadcast_seq_identical_across_clients(bridge):
    async def _test():
        async with (
            websockets.connect(ws_url(bridge)) as ws1,
            websockets.connect(ws_url(bridge)) as ws2,
        ):
            await dm_hello(ws1)
            await dm_hello(ws2)
            await ws1.send(json.dumps({"action": "advance_turn"}))
            m1 = json.loads(await ws1.recv())
            m2 = json.loads(await ws2.recv())
        return m1["seq"], m2["seq"]

    s1, s2 = run(_test())
    assert s1 == s2


# ---------------------------------------------------------------------------
# In-process submit (GUI thread path)
# ---------------------------------------------------------------------------


def test_in_process_submit_reaches_ws_client(bridge):
    async def _test():
        async with websockets.connect(ws_url(bridge)) as ws:
            await dm_hello(ws)
            bridge.submit({"action": "advance_turn"})
            return json.loads(await asyncio.wait_for(ws.recv(), timeout=2.0))

    assert run(_test())["action"] == "turn_advanced"


def test_in_process_submit_state_visible_after_ack(bridge, ws_server):
    async def _test():
        async with websockets.connect(ws_url(bridge)) as ws:
            await dm_hello(ws)
            bridge.submit(
                {
                    "action": "add_combatant",
                    "combatant": {"name": "Legolas", "initiative": 20},
                }
            )
            await asyncio.wait_for(ws.recv(), timeout=2.0)

    run(_test())
    assert any(c.name == "Legolas" for c in ws_server.combatants)


# ---------------------------------------------------------------------------
# client_req_id echo
# ---------------------------------------------------------------------------


def test_client_req_id_echoed_on_ws_event(bridge):
    async def _test():
        async with websockets.connect(ws_url(bridge)) as ws:
            await dm_hello(ws)
            await ws.send(
                json.dumps(
                    {
                        "action": "advance_turn",
                        "client_req_id": "my-req-42",
                    }
                )
            )
            return json.loads(await ws.recv())

    assert run(_test()).get("client_req_id") == "my-req-42"


# ---------------------------------------------------------------------------
# Tile highlight permissions
# ---------------------------------------------------------------------------


def test_player_can_highlight_when_selection_locked(bridge, ws_server):
    ws_server.player_selection_locks["Alice"] = True

    async def _test():
        async with websockets.connect(ws_url(bridge)) as ws:
            await player_hello(ws, "Alice")
            await ws.send(json.dumps({"action": "highlight_tile", "pos": [2, 3]}))
            return json.loads(await asyncio.wait_for(ws.recv(), timeout=2.0))

    msg = run(_test())
    assert msg["type"] == "event"
    assert msg["action"] == "highlights_changed"


def test_player_cannot_highlight_when_not_locked(bridge, ws_server):
    ws_server.player_selection_locks["Alice"] = False

    async def _test():
        async with websockets.connect(ws_url(bridge)) as ws:
            await player_hello(ws, "Alice")
            await ws.send(json.dumps({"action": "highlight_tile", "pos": [2, 3]}))
            return json.loads(await asyncio.wait_for(ws.recv(), timeout=2.0))

    msg = run(_test())
    assert msg["type"] == "error"
    assert "not currently allowed" in msg["reason"]


def test_bridge_injects_owner_into_highlight(bridge, ws_server):
    """Player cannot spoof another owner — bridge overwrites owner field."""
    ws_server.player_selection_locks["Alice"] = True

    async def _test():
        async with websockets.connect(ws_url(bridge)) as ws:
            await player_hello(ws, "Alice")
            # Attempt to claim DM as owner
            await ws.send(
                json.dumps({"action": "highlight_tile", "pos": [1, 1], "owner": "DM"})
            )
            return json.loads(await asyncio.wait_for(ws.recv(), timeout=2.0))

    run(_test())
    # Server should have Alice's highlight, not DM's
    assert all(h["owner"] == "Alice" for h in ws_server.tile_highlights)


# ---------------------------------------------------------------------------
# Chat routing
# ---------------------------------------------------------------------------


def test_duplicate_player_name_rejected(bridge):
    """Two players with the same name — second should be rejected."""

    async def _test():
        async with (
            websockets.connect(ws_url(bridge)) as ws1,
            websockets.connect(ws_url(bridge)) as ws2,
        ):
            await player_hello(ws1, "Alice")
            # Send hello for second Alice — bridge sends ack then closes the socket.
            await ws2.send(
                json.dumps({"type": "hello", "role": "player", "name": "Alice"})
            )
            ack = json.loads(await ws2.recv())
            return ack

    ack = run(_test())
    assert ack["ok"] is False
    assert "already connected" in ack["reason"]


def test_player_disconnected_event_reaches_dm(bridge):
    """DM should receive player_disconnected when a player's connection closes."""

    async def _test():
        async with websockets.connect(ws_url(bridge)) as dm_ws:
            await dm_hello(dm_ws)
            async with websockets.connect(ws_url(bridge)) as p_ws:
                await player_hello(p_ws, "Alice")
                # Drain the player_connected event
                await asyncio.wait_for(dm_ws.recv(), timeout=2.0)
            # Player has disconnected — DM should be notified
            msg = json.loads(await asyncio.wait_for(dm_ws.recv(), timeout=2.0))
            return msg

    msg = run(_test())
    assert msg["action"] == "player_disconnected"
    assert msg["name"] == "Alice"


def test_chat_dm_to_player_only_reaches_target(bridge):
    """DM→player chat message should arrive only at the named player."""

    async def _test():
        async with (
            websockets.connect(ws_url(bridge)) as dm_ws,
            websockets.connect(ws_url(bridge)) as alice_ws,
            websockets.connect(ws_url(bridge)) as bob_ws,
        ):
            await dm_hello(dm_ws)
            await player_hello(alice_ws, "Alice")
            await player_hello(bob_ws, "Bob")
            # Drain player_connected events from DM socket
            await asyncio.wait_for(dm_ws.recv(), timeout=1.0)
            await asyncio.wait_for(dm_ws.recv(), timeout=1.0)

            # DM sends to Alice only
            bridge.submit(
                {"action": "chat_message", "text": "hello Alice", "to": "Alice"}
            )

            alice_msg = json.loads(await asyncio.wait_for(alice_ws.recv(), timeout=2.0))

            bob_got = False
            try:
                await asyncio.wait_for(bob_ws.recv(), timeout=0.5)
                bob_got = True
            except asyncio.TimeoutError:
                pass

            return alice_msg, bob_got

    alice_msg, bob_got = run(_test())
    assert alice_msg["action"] == "chat_message"
    assert alice_msg["text"] == "hello Alice"
    assert bob_got is False


def test_chat_player_to_dm_from_field_injected(bridge):
    """Bridge must inject the 'from' field from the authenticated player identity."""
    received = []
    bridge.server.subscribe(received.append)

    async def _test():
        async with websockets.connect(ws_url(bridge)) as ws:
            await player_hello(ws, "Alice")
            await ws.send(json.dumps({"action": "chat_message", "text": "help!"}))
            await asyncio.sleep(0.2)

    run(_test())
    chat_events = [e for e in received if e.get("action") == "chat_message"]
    assert len(chat_events) == 1
    assert chat_events[0]["from"] == "Alice"


# ---------------------------------------------------------------------------
# Undo
# ---------------------------------------------------------------------------


def test_player_cannot_undo(bridge):
    async def _test():
        async with websockets.connect(ws_url(bridge)) as ws:
            await player_hello(ws, "Thorin")
            await ws.send(json.dumps({"action": "undo"}))
            return json.loads(await ws.recv())

    msg = run(_test())
    assert msg["type"] == "error"
    assert "not permitted" in msg["reason"]


def test_undo_sends_players_the_snapshot_but_not_what_was_undone(bridge):
    async def _test():
        async with (
            websockets.connect(ws_url(bridge)) as dm,
            websockets.connect(ws_url(bridge)) as player,
        ):
            await dm_hello(dm)
            await player_hello(player, "Thorin")
            await dm.send(
                json.dumps(
                    {
                        "action": "add_combatant",
                        "combatant": {"name": "Goblin", "initiative": 5, "hp": 7},
                    }
                )
            )
            await dm.send(json.dumps({"action": "undo"}))
            # marks the end: for the DM a turn, for the player a word from the DM
            await dm.send(json.dumps({"action": "advance_turn"}))
            await dm.send(json.dumps({"action": "chat_message", "to": "Thorin", "text": "end"}))

            async def until(ws, action):
                seen = []
                while True:
                    msg = json.loads(await asyncio.wait_for(ws.recv(), timeout=2.0))
                    seen.append(msg)
                    if msg.get("action") == action:
                        return seen

            return await until(dm, "turn_advanced"), await until(player, "chat_message")

    dm_msgs, player_msgs = run(_test())

    def undo_snapshots(msgs):
        return [m for m in msgs if m.get("type") == "snapshot" and "forget_tiles" in m["state"]]

    assert len(undo_snapshots(dm_msgs)) == 1
    assert len(undo_snapshots(player_msgs)) == 1
    assert undo_snapshots(player_msgs)[0]["state"]["combatants"] == []
    assert any(m.get("action") == "history_applied" for m in dm_msgs)
    assert not any(m.get("action") == "history_applied" for m in player_msgs)
    # nor is the player told of the Goblin, or of the turns
    assert not any(
        m.get("action") in ("combatant_added", "turn_advanced") for m in player_msgs
    )
    assert "Goblin" not in json.dumps(player_msgs)


# ---------------------------------------------------------------------------
# Darkness: only the DM places it; players get plain colours
# ---------------------------------------------------------------------------

_AOE = {
    "action": "aoe_add",
    "anchor": [2.0, 2.0],
    "shape": "sphere",
    "size": 2,
    "angle": 0.0,
    "aperture": 53.0,
}


def _player_with_aoe_permission(bridge, ws_server, intents, name="Thorin"):
    """Connect *name* (with a token on the map and the AoE lock on), send
    *intents*, return the reply to each: an error, or the player's refreshed
    view, which lists their own AoEs (``own_aoes``).  A player is not sent
    AoE events: those tell of every AoE on the map."""
    from Core.combatant import Combatant

    if not any(c.name == name for c in ws_server.combatants):
        ws_server.combatants.append(Combatant(name, 10, pos=[0, 0]))

    async def _test():
        async with websockets.connect(ws_url(bridge)) as ws:
            await player_hello(ws, name)
            ws_server.player_aoe_locks[name] = True
            try:  # what follows the connection (the first view) is not a reply
                while True:
                    await asyncio.wait_for(ws.recv(), timeout=0.2)
            except asyncio.TimeoutError:
                pass
            replies = []
            for intent in intents:
                await ws.send(json.dumps(intent))
                replies.append(json.loads(await asyncio.wait_for(ws.recv(), timeout=2.0)))
            return replies

    return run(_test())


def test_player_cannot_place_darkness(bridge, ws_server):
    (reply,) = _player_with_aoe_permission(
        bridge, ws_server, [{**_AOE, "color": "darkness"}]
    )
    assert reply["type"] == "error"
    assert "only the DM" in reply["reason"]
    assert ws_server.aoe_areas == []


def test_player_can_place_a_black_aoe(bridge, ws_server):
    (reply,) = _player_with_aoe_permission(
        bridge, ws_server, [{**_AOE, "color": "black", "owner": "Thorin"}]
    )
    assert reply["action"] == "view_updated"
    assert [a["color"] for a in reply["own_aoes"]] == ["black"]
    assert ws_server.aoe_areas[0]["color"] == "black"


def test_player_can_update_only_their_own_aoe(bridge, ws_server):
    ws_server.process_intent({**_AOE, "color": "darkness", "owner": None})  # the DM's
    dm_aoe = ws_server.aoe_areas[0]["id"]
    own, denied = _player_with_aoe_permission(
        bridge,
        ws_server,
        [
            {**_AOE, "color": "red", "owner": "Thorin"},
            {"action": "aoe_update", "id": dm_aoe, "fields": {"hidden": True}},
        ],
    )
    assert own["action"] == "view_updated"
    (own_aoe,) = own["own_aoes"]  # theirs, in full — and not the DM's Darkness
    assert own_aoe["color"] == "red"
    assert denied["type"] == "error" and "their own" in denied["reason"]
    assert ws_server.aoe_areas[0]["hidden"] is False

    (moved,) = _player_with_aoe_permission(
        bridge,
        ws_server,
        [
            {
                "action": "aoe_update",
                "id": own_aoe["id"],
                "fields": {"anchor": [4.0, 4.0]},
            }
        ],
    )
    assert moved["action"] == "view_updated"
    assert moved["own_aoes"][0]["anchor"] == [4.0, 4.0]


def test_player_cannot_place_magical_light(bridge, ws_server):
    (reply,) = _player_with_aoe_permission(
        bridge, ws_server, [{**_AOE, "color": "magical_light"}]
    )
    assert reply["type"] == "error"
    assert "only the DM" in reply["reason"]
    assert ws_server.aoe_areas == []
