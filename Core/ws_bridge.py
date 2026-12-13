"""
WebSocket bridge — exposes the authoritative GameServer over ws(s)://<host>:<port>.

All intents funnel through a single asyncio.Queue and are processed sequentially
on the asyncio event loop thread, eliminating shared-state races without locking.

Handshake (every new connection must complete this before sending intents):

  Client → Server:  {"type": "hello", "role": "dm"|"player",
                      "name": "...", "password": "..."}   # if the session has one
  Server → Client:  {"type": "hello_ack", "ok": true, "role": "..."}
                 OR {"type": "hello_ack", "ok": false, "reason": "..."}  → connection closed
  Server → Client:  <initial snapshot>

Permission model:
  - DM connections (or in-process GUI submits): all intents allowed.
  - Player connections: only "select", "clear_selection", "move_token"
    (own token, and only when DM has unlocked that player).
  - The session password, when the DM set one, is asked of every player
    before anything else is sent to it.  If it is None, players are accepted
    without one (local play / tests).
  - A DM over the network is refused, unless the bridge was given a separate
    dm_password, and then that is the password such a connection must give.
    The application never sets one: its own tracker and map submit in-process.
    The session password is known to the players, so it must never be what
    opens the DM role.

Queue items are (ws, intent) tuples.  ws=None means in-process (always allowed).
"""

import asyncio
import hmac
import json
import random
import threading

import websockets

from Core.aoe import DM_ONLY_COLORS


class WSBridge:
    def __init__(
        self,
        server,
        host: str = "localhost",
        port: int = 8765,
        password: str | None = None,
        ssl_context=None,
        dm_password: str | None = None,
    ):
        if dm_password and dm_password == password:
            raise ValueError(
                "the DM password must differ from the session password, "
                "which the players know"
            )
        self.server = server
        self.host = host
        self.port = port  # updated to actual OS-assigned port after start()
        self._password = password  # asked of players; None = open session
        self._dm_password = dm_password  # None = no DM over the network at all
        self._ssl_context = ssl_context
        self._connections: set = set()
        self._clients: dict = {}  # ws → {"role": str, "name": str}
        self._loop: asyncio.AbstractEventLoop | None = None
        self._queue: asyncio.Queue | None = None
        self._stop_event: asyncio.Event | None = None

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def start(self):
        """
        Start the WS server in a background daemon thread.
        Blocks until the server socket is bound and listening.
        """
        self.server.subscribe(self._on_server_event)
        ready = threading.Event()
        threading.Thread(
            target=self._run, args=(ready,), daemon=True, name="ws-bridge"
        ).start()
        ready.wait()

    def _run(self, ready: threading.Event):
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        self._queue = asyncio.Queue()
        self._loop.run_until_complete(self._serve(ready))

    async def _serve(self, ready: threading.Event):
        self._stop_event = asyncio.Event()
        async with websockets.serve(
            self._handler, self.host, self.port, ssl=self._ssl_context
        ) as srv:
            self.port = srv.sockets[0].getsockname()[1]
            ready.set()
            process_task = asyncio.create_task(self._process_loop())
            await self._stop_event.wait()
            process_task.cancel()
            try:
                await process_task
            except asyncio.CancelledError:
                pass

    def stop(self):
        if self._loop and self._stop_event:
            self._loop.call_soon_threadsafe(self._stop_event.set)

    @staticmethod
    def _password_matches(given, expected: str) -> bool:
        """True if *given* (whatever the client sent) is the password *expected*."""
        if not isinstance(given, str):
            return False
        return hmac.compare_digest(given.encode("utf-8"), expected.encode("utf-8"))

    # ------------------------------------------------------------------
    # Per-connection handler
    # ------------------------------------------------------------------

    async def _handler(self, ws):
        # Step 1: wait for hello (10 s timeout)
        try:
            raw = await asyncio.wait_for(ws.recv(), timeout=10.0)
            hello = json.loads(raw)
        except (
            asyncio.TimeoutError,
            json.JSONDecodeError,
            websockets.exceptions.ConnectionClosed,
        ):
            return

        if hello.get("type") != "hello":
            await ws.send(
                json.dumps(
                    {
                        "type": "hello_ack",
                        "ok": False,
                        "reason": "expected hello message",
                    }
                )
            )
            return

        role = hello.get("role", "player")
        name = hello.get("name", "Unknown")
        color = hello.get("color", "red")

        # Step 2: validate
        # The password comes first: nothing about the session, not even
        # whether a name is taken, reaches a connection that does not have it.
        given = hello.get("password")
        if role == "dm":
            # Never the session password: the players know that one.
            if not self._dm_password:
                refusal = "DM connections over the network are disabled"
            elif not self._password_matches(given, self._dm_password):
                refusal = "wrong password"
            else:
                refusal = None
        elif self._password and not self._password_matches(given, self._password):
            refusal = "wrong password"
        else:
            refusal = None
        if refusal:
            await ws.send(
                json.dumps({"type": "hello_ack", "ok": False, "reason": refusal})
            )
            return

        if role == "dm":
            pass  # its password was all a remote DM had to show
        elif role == "player":
            taken = any(
                c["role"] == "player" and c["name"] == name
                for c in self._clients.values()
            )
            if taken:
                await ws.send(
                    json.dumps(
                        {
                            "type": "hello_ack",
                            "ok": False,
                            "reason": f"name '{name}' is already connected",
                        }
                    )
                )
                return
            used_colors = {
                c["color"] for c in self._clients.values() if c["role"] == "player"
            }
            if color in used_colors:
                _ALL_COLORS = [
                    "red",
                    "orange",
                    "amber",
                    "lime",
                    "green",
                    "teal",
                    "sky",
                    "blue",
                    "purple",
                    "pink",
                ]
                free = [c for c in _ALL_COLORS if c not in used_colors]
                color = random.choice(free) if free else color
        else:
            await ws.send(
                json.dumps(
                    {
                        "type": "hello_ack",
                        "ok": False,
                        "reason": f"unknown role '{role}'",
                    }
                )
            )
            return

        # Step 3: register + greet
        self._clients[ws] = {"role": role, "name": name, "color": color}
        self._connections.add(ws)
        await ws.send(
            json.dumps({"type": "hello_ack", "ok": True, "role": role, "color": color})
        )
        # Players get a personalised snapshot (fog-of-war filtered)
        snap = self.server.get_snapshot(player_name=name if role == "player" else None)
        await ws.send(json.dumps(snap))

        # Step 4: notify DM tracker of player arrival
        if role == "player":
            ip = ws.remote_address[0] if ws.remote_address else "unknown"
            print(f"[DungeonPy] Player '{name}' connected from {ip}.")
            await self._queue.put(
                (None, {"action": "player_connected", "name": name, "color": color})
            )

        # Step 5: normal intent loop
        try:
            async for raw in ws:
                try:
                    intent = json.loads(raw)
                    await self._queue.put((ws, intent))
                except (json.JSONDecodeError, TypeError):
                    pass
        except websockets.exceptions.ConnectionClosed:
            if role == "player":
                print(f"[DungeonPy] Player '{name}' lost connection.")
        finally:
            self._connections.discard(ws)
            self._clients.pop(ws, None)
            if role == "player":
                # Fire-and-forget: notify after handler exits
                self._loop.create_task(
                    self._queue.put(
                        (None, {"action": "player_disconnected", "name": name})
                    )
                )

    # ------------------------------------------------------------------
    # Permission check
    # ------------------------------------------------------------------

    def _check_permission(self, ws, intent: dict) -> tuple[bool, str | None]:
        client = self._clients.get(ws)
        if client is None:
            return False, "not authenticated"
        if client["role"] == "dm":
            return True, None

        # Player rules
        action = intent.get("action")
        _PLAYER_ALLOWED = {
            "select",
            "clear_selection",
            "move_token",
            "chat_message",
            "dice_roll",
            "highlight_tile",
            "clear_highlights",
            "aoe_add",
            "aoe_update",
            "aoe_remove",
            "claim_identity",
        }
        if action not in _PLAYER_ALLOWED:
            return False, f"action '{action}' not permitted for players"
        # Players can only claim their own identity
        if action == "claim_identity" and intent.get("name") != client["name"]:
            return False, "players may only claim their own identity"
        if action in ("select", "highlight_tile"):
            if not self.server.player_selection_locks.get(client["name"]):
                return (
                    False,
                    "selection not currently allowed — wait for the DM to enable you",
                )
        if action == "move_token":
            if intent.get("name") != client["name"]:
                return False, "players may only move their own token"
            if not self.server.player_move_locks.get(client["name"]):
                return (
                    False,
                    "movement not currently allowed — wait for the DM to enable you",
                )
            if not self.server.player_may_stand(client["name"], intent.get("pos")):
                return False, "you can only move where your character has been able to see"
        if action == "select":
            if intent.get("name") not in self.server._shown_names(client["name"]):
                return False, "players may only select a token they can see"
        if action == "aoe_add":
            if not self.server.player_aoe_locks.get(client["name"]):
                return (
                    False,
                    "AoE placement not currently allowed — wait for the DM to enable you",
                )
            if intent.get("color") in DM_ONLY_COLORS:
                return False, "only the DM can place Darkness or Magical Light"
        if action in ("aoe_update", "aoe_remove"):
            aoe_id = intent.get("id")
            aoe = next((a for a in self.server.aoe_areas if a["id"] == aoe_id), None)
            if aoe is None or aoe.get("owner") != client["name"]:
                return False, "players may only change or remove their own AoEs"
        if action == "aoe_update":
            if not self.server.player_aoe_locks.get(client["name"]):
                return (
                    False,
                    "AoE changes not currently allowed — wait for the DM to enable you",
                )
        return True, None

    # ------------------------------------------------------------------
    # Single intent-processing loop
    # ------------------------------------------------------------------

    async def _process_loop(self):
        while True:
            ws, intent = await self._queue.get()
            # Permission check for WS-sourced intents (ws=None means in-process, always OK)
            if ws is not None:
                ok, reason = self._check_permission(ws, intent)
                if not ok:
                    err = json.dumps({"type": "error", "seq": 0, "reason": reason})
                    try:
                        await ws.send(err)
                    except Exception:
                        pass
                    continue
            # Inject identity fields into WS-sourced intents
            if ws is not None:
                client = self._clients.get(ws)
                if client:
                    if intent.get("action") in ("select", "clear_selection"):
                        intent = dict(intent)
                        intent["selector"] = client["name"]
                        intent["color"] = client.get("color", "red")
                    elif intent.get("action") in ("highlight_tile", "clear_highlights"):
                        intent = dict(intent)
                        intent["owner"] = client["name"]
                        intent["color"] = client.get("color", "red")
                    elif intent.get("action") == "chat_message":
                        intent = dict(intent)
                        intent["from"] = client["name"]
                    elif intent.get("action") == "aoe_add":
                        # A player's AoE is that player's, whatever the
                        # program that sent it says.
                        intent = dict(intent)
                        intent["owner"] = client["name"]
                    elif intent.get("action") == "dice_roll":
                        intent = dict(intent)
                        intent["from"] = client["name"]
                        intent["color"] = client.get("color", "red")
            try:
                self.server.submit(intent)
            except Exception as e:
                print(
                    f"[WSBridge] Error processing intent {intent.get('action')!r}: {e}"
                )

    # ------------------------------------------------------------------
    # Server event → WS broadcast
    # ------------------------------------------------------------------

    _DM_ONLY_EVENTS = frozenset(
        {
            "door_toggled",
            "light_source_added",
            "light_source_removed",
            "light_source_moved",
            "light_source_switched",
            "aoe_added",
            "aoe_updated",
            "aoe_removed",
            "map_object_added",
            "map_object_removed",
            # The creatures and the turn order: a player is sent the tokens
            # their character sees, with their view (GameServer.tokens_for).
            "combatant_added",
            "combatant_updated",
            "combatant_removed",
            "token_placed",
            "token_moved",
            "turn_advanced",
            "selection_changed",
            "selection_cleared",
        }
    )

    def _on_server_event(self, event: dict):
        """Sync callback registered with server.subscribe(). Runs on the asyncio thread."""
        if event.get("type") == "snapshot":
            self._send_snapshot(event)
            return
        action = event.get("action")
        if action == "identity_claimed":
            # Update the live client record so highlight_tile injections use the new color
            name = event.get("name")
            color = event.get("color", "")
            for info in self._clients.values():
                if info.get("name") == name:
                    info["color"] = color
                    break
            portrait = event.get("portrait_source", "")
            print(f"[DungeonPy] Player '{name}' claimed identity — chosen color: {color}, portrait: {portrait}")
            # To the DM, and to the player whose claim it is (who waits for it)
            message = json.dumps(event)
            self._loop.create_task(self._broadcast_dm_only(message))
            self._loop.create_task(self._send_to_player(message, name))
        elif action == "player_lock_changed":
            # A permission concerns the DM and the player it is given to
            message = json.dumps(event)
            self._loop.create_task(self._broadcast_dm_only(message))
            self._loop.create_task(self._send_to_player(message, event.get("name")))
        elif action == "history_applied":
            # What was undone is the DM's business; players just get the snapshot.
            self._loop.create_task(self._broadcast_dm_only(json.dumps(event)))
        elif action in ("player_connected", "player_disconnected"):
            if action == "player_connected":
                # Sync the live client record with the server's resolved color (reconnect case)
                name = event.get("name")
                color = event.get("color", "")
                for info in self._clients.values():
                    if info.get("name") == name:
                        info["color"] = color
                        break
            # DM-only notifications
            self._loop.create_task(self._broadcast_dm_only(json.dumps(event)))
        elif action == "chat_message":
            to_name = event.get("to")
            if to_name:
                # DM → specific player: send only to that player's WS connection
                self._loop.create_task(self._send_to_player(json.dumps(event), to_name))
            # player → DM (to=None): DM is an in-process subscriber — no WS send needed
        elif action == "dice_rolled":
            # A throw goes to the DM and back to whoever threw it — not to
            # the other players.  The local DM is an in-process subscriber.
            message = json.dumps(event)
            self._loop.create_task(self._broadcast_dm_only(message))
            roller = event.get("from")
            if roller and roller != "DM":
                self._loop.create_task(self._send_to_player(message, roller))
        elif action == "map_loaded":
            # Players are told there is a new map, not where the DM keeps it
            # (their part of it comes in the snapshot that follows).
            self._loop.create_task(self._broadcast_dm_only(json.dumps(event)))
            self._loop.create_task(
                self._broadcast_players(json.dumps({**event, "path": None}))
            )
        elif action in self._DM_ONLY_EVENTS:
            # What a door, a light or an AoE is and where: the players are
            # sent what their own character sees of it instead (view_updated,
            # doors_seen), never the thing itself.
            self._loop.create_task(self._broadcast_dm_only(json.dumps(event)))
        elif action in ("explored_updated", "view_updated", "doors_seen"):
            # Only the named player gets what their own character has
            # explored, what it sees right now, and the doors it has seen
            target = event.get("target")
            if target:
                self._loop.create_task(self._send_to_player(json.dumps(event), target))
        else:
            self._loop.create_task(self._broadcast(json.dumps(event)))

    def _send_snapshot(self, snapshot: dict):
        """A snapshot goes to each player with that player's own part in it
        (explored tiles, current view, chat, tiles to forget) and nobody
        else's; a DM connection gets it as the server made it.

        The messages are built here and now, while the state is the one the
        snapshot describes; only the sending is left for later."""
        messages = []
        for ws, info in list(self._clients.items()):
            if info.get("role") == "player":
                personal = self.server.personal_snapshot(snapshot, info.get("name"))
                messages.append((ws, json.dumps(personal)))
            else:
                messages.append((ws, json.dumps(snapshot)))
        if messages:
            self._loop.create_task(self._send_each(messages))

    async def _send_each(self, messages: list):
        """Send each (connection, message) pair; drop connections that fail."""
        results = await asyncio.gather(
            *(ws.send(message) for ws, message in messages), return_exceptions=True
        )
        for (ws, _message), result in zip(messages, results):
            if isinstance(result, Exception):
                self._connections.discard(ws)

    async def _broadcast(self, message: str):
        if not self._connections:
            return
        results = await asyncio.gather(
            *(ws.send(message) for ws in list(self._connections)),
            return_exceptions=True,
        )
        for ws, result in zip(list(self._connections), results):
            if isinstance(result, Exception):
                self._connections.discard(ws)

    async def _send_to_player(self, message: str, player_name: str):
        """Send a message to a single named player connection."""
        target = next(
            (
                ws
                for ws, info in self._clients.items()
                if info.get("name") == player_name and info.get("role") == "player"
            ),
            None,
        )
        if target:
            try:
                await target.send(message)
            except Exception:
                self._connections.discard(target)

    async def _broadcast_players(self, message: str):
        players = [
            ws for ws, info in self._clients.items() if info.get("role") == "player"
        ]
        if players:
            await asyncio.gather(
                *(ws.send(message) for ws in players), return_exceptions=True
            )

    async def _broadcast_dm_only(self, message: str):
        dm_connections = [
            ws for ws, info in self._clients.items() if info.get("role") == "dm"
        ]
        if not dm_connections:
            return
        await asyncio.gather(
            *(ws.send(message) for ws in dm_connections),
            return_exceptions=True,
        )

    # ------------------------------------------------------------------
    # Thread-safe submit — called from GUI threads (Tracker, MapManager)
    # ------------------------------------------------------------------

    def submit(self, intent: dict):
        """Queue an intent from any thread as a trusted (DM) in-process call."""
        asyncio.run_coroutine_threadsafe(self._queue.put((None, intent)), self._loop)
