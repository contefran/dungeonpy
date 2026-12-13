"""Tests for the handle on placed lights: drag it to move the light, click
it to remove it (DM only), and the move_light_source intent behind it."""

import asyncio
import json

import pygame
import pytest
import websockets

from Core.combatant import Combatant
from Core.map_manager import TOOLBAR_WIDTH, MapManager, _light_handle_rect
from Core.player_client import PlayerClient
from Core.protocol import validate_intent
from Core.server import GameServer
from Core.ws_bridge import WSBridge

WIDTH = 30


def cols(tiles):
    return sorted(col for col, _row in tiles)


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
            "combatant": {"name": "Watcher", "initiative": 10, "hp": 10, "is_pc": True},
        }
    )
    srv.process_intent({"action": "place_token", "name": "Watcher", "pos": [0, 0]})
    srv.process_intent(
        {"action": "add_light_source", "pos": [10, 0], "radius": 2, "color": "cool",
         "alpha": 90}
    )
    return srv


def do(server, action, **fields):
    return server.process_intent({"action": action, **fields})


def explored(server, name="Watcher"):
    return cols(server.explored_tiles.get(name, set()))


def test_the_intent_needs_both_tiles():
    assert validate_intent({"action": "move_light_source", "pos": [1, 0], "to": [2, 0]})[0]
    assert not validate_intent({"action": "move_light_source", "pos": [1, 0]})[0]


def test_moving_a_light_keeps_it_as_it_was_and_lights_the_new_place(server):
    assert explored(server) == [8, 9, 10, 11, 12]
    events = do(server, "move_light_source", pos=[10, 0], to=[20, 0])
    assert server.light_sources == [
        {"pos": [20, 0], "radius": 2, "color": "cool", "alpha": 90}
    ]
    assert events[0] == {
        "type": "event", "action": "light_source_moved", "pos": [10, 0], "to": [20, 0],
    }
    assert explored(server) == [8, 9, 10, 11, 12, 18, 19, 20, 21, 22]
    assert any(e.get("action") == "explored_updated" for e in events)


def test_undo_puts_the_light_back_and_takes_back_what_it_showed(server):
    do(server, "move_light_source", pos=[10, 0], to=[20, 0])
    undone = do(server, "undo")
    assert server.light_sources[0]["pos"] == [10, 0]
    assert explored(server) == [8, 9, 10, 11, 12]
    assert undone[-1]["label"] == "move light"
    do(server, "redo")
    assert server.light_sources[0]["pos"] == [20, 0]


@pytest.mark.parametrize(
    "to", [[30, 0], [-1, 0], [5, 1], [5, -1], "there", [5], None, ["a", "b"]]
)
def test_a_light_cannot_be_moved_off_the_map_or_nowhere(server, to):
    assert do(server, "move_light_source", pos=[10, 0], to=to) == []
    assert server.light_sources[0]["pos"] == [10, 0]


def test_moving_no_light_or_to_its_own_tile_does_nothing_and_is_no_step(server):
    steps = len(server._undo_stack)
    assert do(server, "move_light_source", pos=[3, 0], to=[4, 0]) == []  # no light there
    assert do(server, "move_light_source", pos=[10, 0], to=[10, 0]) == []
    assert len(server._undo_stack) == steps


def test_of_two_lights_on_one_tile_only_one_moves(server):
    do(server, "add_light_source", pos=[10, 0], radius=5, color="warm")
    do(server, "move_light_source", pos=[10, 0], to=[15, 0])
    assert sorted(ls["pos"] for ls in server.light_sources) == [[10, 0], [15, 0]]


def test_player_mirror_follows_a_moved_light():
    mirror = GameServer(snapshot_interval=0)
    client = PlayerClient(server=mirror, host="localhost", port=0, name="Alice")
    mirror.light_sources = [{"pos": [10, 0], "radius": 2}, {"pos": [3, 0], "radius": 1}]
    client._apply_incremental(
        {"action": "light_source_moved", "pos": [10, 0], "to": [20, 0]}
    )
    assert [ls["pos"] for ls in mirror.light_sources] == [[20, 0], [3, 0]]


def test_a_player_cannot_move_a_light():
    srv = GameServer()
    srv.light_sources.append({"pos": [10, 0], "radius": 2, "color": "warm", "alpha": 60})
    bridge = WSBridge(srv, host="localhost", port=0)
    bridge.start()

    async def _test():
        async with websockets.connect(f"ws://{bridge.host}:{bridge.port}") as ws:
            await ws.send(json.dumps({"type": "hello", "role": "player", "name": "Alice"}))
            await ws.recv()
            await ws.recv()
            await ws.send(
                json.dumps({"action": "move_light_source", "pos": [10, 0], "to": [20, 0]})
            )
            while True:
                msg = json.loads(await asyncio.wait_for(ws.recv(), 2))
                if msg.get("type") == "error":
                    return msg

    try:
        error = asyncio.run(_test())
    finally:
        bridge.stop()
    assert "not permitted" in error["reason"]
    assert srv.light_sources[0]["pos"] == [10, 0]


# ------------------------------------------------------------ the DM's map


TS = 20  # tile size in the tests


@pytest.fixture
def dm_map(monkeypatch):
    server = GameServer(snapshot_interval=0)
    server.light_sources.append({"pos": [10, 0], "radius": 2, "color": "warm", "alpha": 60})
    mm = MapManager(server, "", map_data=[[1] * WIDTH])
    mm.tile_size = TS
    mm.sent = []
    mm._submit = mm.sent.append
    window = pygame.Surface((WIDTH * TS + TOOLBAR_WIDTH, TS))
    monkeypatch.setattr(pygame.display, "get_surface", lambda: window)
    mm.window = window
    return mm


def centre(col):
    return (col * TS + TS // 2, TS // 2)


def press(mm, col):
    mm.handle_click(centre(col), 1)


def test_the_handle_sits_in_the_middle_of_the_lights_tile():
    rect = _light_handle_rect([10, 0], TS, 0, 0)
    assert rect.center == centre(10) and rect.size == (16, 16)


def test_a_click_on_the_handle_removes_the_light(dm_map):
    press(dm_map, 10)
    assert dm_map._dragging_light is dm_map.server.light_sources[0]
    assert dm_map.sent == []  # decided on release
    dm_map._drop_light(*centre(10))
    assert dm_map.sent == [{"action": "remove_light_source", "pos": [10, 0]}]
    assert dm_map._dragging_light is None


def test_a_tiny_shake_of_the_mouse_is_still_a_click(dm_map):
    press(dm_map, 10)
    x, y = centre(10)
    dm_map._drag_light(x + 3, y + 2)
    dm_map._drop_light(x + 3, y + 2)
    assert dm_map.sent == [{"action": "remove_light_source", "pos": [10, 0]}]


def test_dragging_the_handle_moves_the_light_to_the_tile_under_the_cursor(dm_map):
    press(dm_map, 10)
    dm_map._drag_light(*centre(14))
    assert dm_map._dragging_light_committed
    dm_map._drop_light(*centre(17))
    assert dm_map.sent == [
        {"action": "move_light_source", "pos": [10, 0], "to": [17, 0]}
    ]


def test_dropping_it_off_the_map_or_back_on_its_tile_changes_nothing(dm_map):
    press(dm_map, 10)
    dm_map._drag_light(*centre(14))
    dm_map._drop_light(centre(14)[0], TS * 5)  # below the one-row map
    press(dm_map, 10)
    dm_map._drag_light(*centre(14))
    dm_map._drop_light(*centre(10))  # dragged away and brought back
    assert dm_map.sent == []
    assert dm_map._dragging_light is None


def test_the_handle_wins_over_a_token_on_the_same_tile(dm_map):
    dm_map.server.combatants.append(Combatant("Orc", 5, pos=[10, 0]))
    press(dm_map, 10)
    assert dm_map._dragging_light is not None
    assert dm_map.sent == []  # the Orc was not selected


def test_a_click_beside_the_handle_is_an_ordinary_click(dm_map):
    dm_map.server.combatants.append(Combatant("Orc", 5, pos=[10, 0]))
    dm_map.handle_click((10 * TS + 1, 1), 1)  # the tile's corner, off the disc
    assert dm_map._dragging_light is None
    assert dm_map.sent == [{"action": "select", "name": "Orc"}]


@pytest.mark.parametrize("tool", ["highlight", "add_light", "remove_light", "ruler"])
def test_the_handle_reacts_with_the_select_tool_only(dm_map, tool):
    dm_map.active_tool = tool
    dm_map._pending_light = (3, "warm", 60)
    press(dm_map, 10)
    assert dm_map._dragging_light is None


def test_a_gesture_on_a_handle_blocks_undo_until_it_ends(dm_map):
    assert not dm_map._gesture_in_progress()
    press(dm_map, 10)
    assert dm_map._gesture_in_progress()
    dm_map._drop_light(*centre(10))
    assert not dm_map._gesture_in_progress()


def test_players_have_no_handles(dm_map):
    dm_map._player_name = "Alice"
    press(dm_map, 10)
    assert dm_map._dragging_light is None
    surface = pygame.Surface((WIDTH * TS + TOOLBAR_WIDTH, TS))
    dm_map.draw_light_handles(surface)
    assert surface.get_at(centre(10))[:3] == (0, 0, 0)


def test_carried_lights_have_no_handle(dm_map):
    dm_map.server.light_sources.clear()
    dm_map.server.combatants.append(Combatant("Bearer", 5, pos=[10, 0], carried_light=4))
    assert dm_map.server.all_lights()  # there is a light on that tile
    assert dm_map._light_at_handle(*centre(10)) is None


def painted(surface, col):
    x, y = centre(col)
    return surface.get_at((x + 5, y))[:3] != (0, 0, 0)  # inside the disc, off the ×


def test_the_dm_sees_a_handle_on_each_placed_light(dm_map):
    dm_map.server.light_sources.append({"pos": [20, 0], "radius": 1, "color": "black"})
    surface = pygame.Surface((WIDTH * TS + TOOLBAR_WIDTH, TS))
    dm_map.draw_light_handles(surface)
    assert [c for c in range(WIDTH) if painted(surface, c)] == [10, 20]
    assert surface.get_at((centre(10)[0] + 5, centre(10)[1]))[:3] == (255, 180, 60)  # warm


def test_a_dragged_handle_follows_the_cursor(dm_map):
    press(dm_map, 10)
    dm_map._drag_light(*centre(14))
    surface = pygame.Surface((WIDTH * TS + TOOLBAR_WIDTH, TS))
    dm_map.draw_light_handles(surface, centre(14))
    assert painted(surface, 14) and not painted(surface, 10)
