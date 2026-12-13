"""Tests for the chat history: kept by the DM's server, saved with the
session, and given back to each player (their own conversation only) when
they connect, from any computer."""

import asyncio
import json

import pytest
import websockets

from Core.chat_window import ChatWindow
from Core.player_chat_window import PlayerChatWindow
from Core.player_client import PlayerClient
from Core.server import CHAT_LOG_LIMIT, GameServer
from Core.ws_bridge import WSBridge


def do(server, action, **fields):
    return server.process_intent({"action": action, **fields})


def said(server, player):
    return [(m["from"], m["text"]) for m in server.chat_log.get(player, [])]


# ------------------------------------------------------------------ server


@pytest.fixture
def server():
    srv = GameServer(snapshot_interval=0)
    do(srv, "chat_message", to="Alice", text="Roll for stealth.")  # DM → Alice
    do(srv, "chat_message", **{"from": "Alice"}, text="17!")  # Alice → DM
    do(srv, "chat_message", to="Bob", text="You hear footsteps.")  # DM → Bob
    return srv


def test_each_conversation_is_kept_in_order(server):
    assert said(server, "Alice") == [("DM", "Roll for stealth."), ("Alice", "17!")]
    assert said(server, "Bob") == [("DM", "You hear footsteps.")]


def test_empty_messages_and_ones_to_nobody_are_not_kept(server):
    do(server, "chat_message", to="Alice", text="   ")
    do(server, "chat_message", text="talking to myself")  # the DM, to nobody
    assert len(server.chat_log["Alice"]) == 2
    assert set(server.chat_log) == {"Alice", "Bob"}


def test_a_conversation_keeps_its_latest_messages_only(server):
    for i in range(CHAT_LOG_LIMIT + 10):
        do(server, "chat_message", to="Bob", text=f"line {i}")
    assert len(server.chat_log["Bob"]) == CHAT_LOG_LIMIT
    assert server.chat_log["Bob"][-1]["text"] == f"line {CHAT_LOG_LIMIT + 9}"
    assert server.chat_log["Bob"][0]["text"] == "line 10"


def test_a_players_snapshot_holds_their_own_conversation_only(server):
    state = server.get_snapshot(player_name="Alice")["state"]
    assert [m["text"] for m in state["chat_log"]] == ["Roll for stealth.", "17!"]
    assert "footsteps" not in json.dumps(state)
    assert server.get_snapshot(player_name="Carol")["state"]["chat_log"] == []


def test_a_snapshot_for_everyone_carries_no_chat_at_all(server):
    state = server.get_snapshot()["state"]
    assert "chat_log" not in state
    text = json.dumps(state)
    assert "stealth" not in text and "footsteps" not in text


def test_the_chat_is_saved_and_loaded_with_the_session(server, tmp_path):
    path = str(tmp_path / "save.json")
    server.save_to_file(path)
    loaded = GameServer(snapshot_interval=0)
    do(loaded, "chat_message", to="Zed", text="from an earlier session")
    do(loaded, "load", path=path)
    assert said(loaded, "Alice") == [("DM", "Roll for stealth."), ("Alice", "17!")]
    assert "Zed" not in loaded.chat_log  # replaced by the save's


def test_a_save_without_chat_or_with_a_damaged_one_still_loads(server, tmp_path):
    path = tmp_path / "save.json"
    server.save_to_file(str(path))
    data = json.loads(path.read_text())
    data["chat_log"] = {
        "Alice": [{"from": "DM", "text": "kept"}, {"from": 3, "text": "no"}, "junk"],
        "Bob": "not a list",
        "Carol": [],
    }
    path.write_text(json.dumps(data))
    loaded = GameServer(snapshot_interval=0)
    loaded.load_from_file(str(path))
    assert loaded.chat_log == {"Alice": [{"from": "DM", "text": "kept"}]}

    del data["chat_log"]
    path.write_text(json.dumps(data))
    loaded.load_from_file(str(path))
    assert loaded.chat_log == {}


def test_a_new_map_keeps_the_conversations_and_undo_never_touches_them(server, tmp_path):
    map_file = tmp_path / "map.txt"
    map_file.write_text("1111\n")
    do(server, "load_map", path=str(map_file))
    assert len(server.chat_log["Alice"]) == 2
    do(server, "add_combatant", combatant={"name": "Orc", "initiative": 3, "hp": 5})
    do(server, "chat_message", to="Alice", text="An orc!")
    do(server, "undo")  # takes back the orc, not the message
    assert said(server, "Alice")[-1] == ("DM", "An orc!")


# ------------------------------------------------------------ over the wire


def test_a_player_connecting_gets_their_history_and_nobody_elses(server):
    bridge = WSBridge(server, host="localhost", port=0)
    bridge.start()

    async def connect(name):
        async with websockets.connect(f"ws://{bridge.host}:{bridge.port}") as ws:
            await ws.send(json.dumps({"type": "hello", "role": "player", "name": name}))
            await ws.recv()  # hello_ack
            return json.loads(await asyncio.wait_for(ws.recv(), 2))["state"]

    try:
        alice = asyncio.run(connect("Alice"))
        bob = asyncio.run(connect("Bob"))
    finally:
        bridge.stop()
    assert [m["text"] for m in alice["chat_log"]] == ["Roll for stealth.", "17!"]
    assert [m["text"] for m in bob["chat_log"]] == ["You hear footsteps."]


def test_a_real_player_client_on_a_fresh_machine_ends_up_with_the_history(server):
    bridge = WSBridge(server, host="localhost", port=0)
    bridge.start()
    mirror = GameServer(snapshot_interval=0)  # nothing local: "another computer"
    window = PlayerChatWindow("Alice", submit_fn=lambda intent: None)
    mirror.subscribe(window.handle_server_event)
    client = PlayerClient(server=mirror, host=bridge.host, port=bridge.port, name="Alice")
    client.start()
    try:
        assert client._first_snapshot_ready.wait(5)
        # written to the DM by this player from the new machine: logged there too
        client.submit({"action": "chat_message", "text": "I am back."})
        for _ in range(50):
            if len(server.chat_log["Alice"]) == 3:
                break
            asyncio.run(asyncio.sleep(0.05))
    finally:
        client.stop()
        bridge.stop()
    assert window._history == ["DM: Roll for stealth.", "You: 17!"]
    assert said(mirror, "Alice") == [("DM", "Roll for stealth."), ("Alice", "17!")]
    assert said(server, "Alice")[-1] == ("Alice", "I am back.")


# ---------------------------------------------------------- player's side


def test_player_mirror_takes_the_chat_from_its_own_snapshot_only():
    mirror = GameServer(snapshot_interval=0)
    client = PlayerClient(server=mirror, host="localhost", port=0, name="Alice")
    client._apply_snapshot({"chat_log": [{"from": "DM", "text": "hi"}]})
    assert mirror.chat_log == {"Alice": [{"from": "DM", "text": "hi"}]}
    client._apply_snapshot({})  # a snapshot for everyone: the chat stays
    assert mirror.chat_log == {"Alice": [{"from": "DM", "text": "hi"}]}


def test_player_window_starts_from_the_servers_history():
    window = PlayerChatWindow("Alice", submit_fn=lambda intent: None)
    window.handle_server_event(
        {
            "type": "snapshot",
            "state": {
                "chat_log": [{"from": "DM", "text": "Roll."}, {"from": "Alice", "text": "17!"}]
            },
        }
    )
    assert window._history == ["DM: Roll.", "You: 17!"]  # before any window exists


def test_player_window_history_is_replaced_on_reconnecting_not_doubled():
    window = PlayerChatWindow("Alice", submit_fn=lambda intent: None)
    snapshot = {"type": "snapshot", "state": {"chat_log": [{"from": "DM", "text": "Roll."}]}}
    window.handle_server_event(snapshot)
    window._history.append("You: never reached the DM")  # typed while offline
    window.handle_server_event(snapshot)  # reconnected
    assert window._history == ["DM: Roll."]
    window.handle_server_event({"type": "snapshot", "state": {}})  # for everyone
    assert window._history == ["DM: Roll."]


# --------------------------------------------------------------- DM's side


def test_dm_window_shows_the_conversations_of_a_loaded_session(server):
    chat = ChatWindow(submit_fn=lambda intent: None)
    assert chat.load_history(server.chat_log) is True
    assert chat._history == {
        "Alice": ["DM: Roll for stealth.", "Alice: 17!"],
        "Bob": ["DM: You hear footsteps."],
    }
    assert chat.load_history(server.chat_log) is False  # nothing new: left alone
    assert chat._unread == set()  # old messages are not "new"


def test_dm_window_never_shows_a_message_twice(server):
    chat = ChatWindow(submit_fn=lambda intent: None)
    # A message arrives; its event and a reload of the history can reach the
    # window in either order.
    do(server, "chat_message", **{"from": "Alice"}, text="Still there?")
    chat.load_history(server.chat_log)  # the reload first...
    chat.receive("Alice", "Alice", server.chat_log["Alice"])  # ...then the event
    assert chat._history["Alice"] == [
        "DM: Roll for stealth.", "Alice: 17!", "Alice: Still there?",
    ]
    assert chat._unread == {"Alice"}  # and the DM is told about it
