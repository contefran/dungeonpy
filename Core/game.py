"""
game.py — Top-level orchestrator for DungeonPy.

Instantiates and wires together all subsystems (GameServer, WSBridge, Tracker,
MapManager, PlayerClient) according to the selected run mode, then delegates
to the appropriate blocking entry point.

Run modes
---------
dm
    Full DM interface (tracker + map) + TLS WebSocket server.  Remote players
    connect as clients and receive a fog-of-war filtered view of the map.
player
    Remote client only — map window + chat window.  All state is received
    from the DM server; no local files are needed.
"""

import json
import os
import ssl
import subprocess
import sys
import threading
import time

from Core.server import GameServer
from Core.ws_bridge import WSBridge
from Core.map_manager import MapManager
from Core.tracker import Tracker
from Core.log_utils import log_msg

DEFAULT_SAVE_FILE = "Savegames/combat_tracker_example.json"
AUTOSAVE_INTERVAL = 120  # seconds between autosaves
AUTOSAVE_SLOTS = 4  # number of rotating autosave files


class Game:
    """Wires together all DungeonPy subsystems and owns the run loop.

    Args:
        dir_path: Base directory for ``Assets/``, ``Maps/``, ``Data/``, etc.
        mode: One of ``dm`` or ``player``.
        verbose: Enable timestamped event logging.
        super_verbose: Enable per-combatant comparison logs (very noisy).
        host: Bind address for DM mode, or DM's IP/hostname for player mode.
        port: WebSocket port (default 8765).
        player_name: Character name — required for player mode.
        password: Session password.  DM mode: the one players must give
            (``None`` = none).  Player mode: the one to give to the DM's server.
        insecure: Skip TLS certificate verification in player mode.
        cert: Path to a custom TLS certificate for DM mode.
        key: Path to the matching TLS private key for DM mode.
    """

    def __init__(
        self,
        dir_path,
        mode="dm",
        verbose=False,
        super_verbose=False,
        host=None,
        port=8765,
        player_name=None,
        password=None,
        insecure=False,
        cert=None,
        key=None,
        load_path=None,
    ):
        self.mode = mode
        self.dir_path = dir_path
        self.verbose = verbose
        self.super_verbose = super_verbose

        self.load_path = load_path
        self.server = None
        self.bridge = None
        self.tracker = None
        self.map_manager = None
        self.player_client = None

        # Map thread state
        self._map_thread: threading.Thread | None = None
        self._programmatic_map_close = (
            False  # True when WE close the window, not the user
        )
        self._quit_event = (
            threading.Event()
        )  # used in player mode to keep main thread alive

        if mode == "player":
            self._init_player(host, port, player_name, insecure, password)
        else:
            self._init_dm(host, port, password, cert, key)

    # ------------------------------------------------------------------
    # Mode initialisers
    # ------------------------------------------------------------------

    def _init_dm(self, host, port, password, cert, key):
        """--mode dm — full DM GUI + TLS WebSocket server for remote players."""
        from Core.cert_utils import ensure_cert

        cert_path, key_path = ensure_cert(
            cert_path=cert or "dm_cert.pem",
            key_path=key or "dm_key.pem",
        )
        ssl_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ssl_ctx.load_cert_chain(cert_path, key_path)

        self.server = GameServer(
            combatants_dir=os.path.join(self.dir_path, "Assets", "Combatants"),
            base_dir=self.dir_path,
        )
        self.bridge = WSBridge(
            self.server,
            host=host,
            port=port,
            password=password,
            ssl_context=ssl_ctx,
        )
        self.bridge.start()

        print(f"[DungeonPy] DM server listening on wss://*:{self.bridge.port}")
        print("[DungeonPy] Share your public IP + port with players.")
        if self.verbose:
            log_msg(f"[Game] DM bridge on wss://{host}:{self.bridge.port}")

        self.tracker = Tracker(
            server=self.server,
            submit=self.bridge.submit,
            dir_path=self.dir_path,
            verbose=self.verbose,
            super_verbose=self.super_verbose,
        )
        self.map_manager = MapManager(
            server=self.server,
            dir_path=self.dir_path,
            map_path=None,
            submit=self.bridge.submit,
            verbose=self.verbose,
            super_verbose=self.super_verbose,
        )
        self.map_manager._window_title = "D&D Map Grid — DM"

        self.server.subscribe(self.tracker.handle_server_event)
        self.server.subscribe(self.map_manager.handle_server_event)
        self.server.subscribe(self._handle_map_events)

        if self.tracker and self.tracker._chat:
            mm = self.map_manager
            self.tracker._chat._ping_fn = lambda: (
                mm._ping_sound and mm._ping_sound.play()
            )

    def _init_player(self, host, port, player_name, insecure, password=None):
        """--mode player — remote map-only client; no local files needed."""
        from Core.player_client import PlayerClient
        from Core.player_chat_window import PlayerChatWindow

        if not player_name:
            raise ValueError("--name is required for --mode player")

        ssl_ctx = ssl.create_default_context()
        if insecure:
            ssl_ctx.check_hostname = False
            ssl_ctx.verify_mode = ssl.CERT_NONE

        self.server = GameServer()  # mirror — filled from server snapshots

        self.map_manager = MapManager(
            server=self.server,
            dir_path=self.dir_path,
            map_path=None,  # grid arrives via snapshot
            verbose=self.verbose,
            super_verbose=self.super_verbose,
        )

        self.player_client = PlayerClient(
            server=self.server,
            host=host,
            port=port,
            name=player_name,
            # No colour of the player's choosing here: it comes from the
            # identity claim (token composer), or from the save for a
            # returning player, right after the handshake.
            color="",
            ssl_context=ssl_ctx,
            password=password,
        )
        self._player_chat = PlayerChatWindow(
            player_name=player_name,
            submit_fn=self.player_client.submit,
        )

        self.map_manager._submit = self.player_client.submit
        self.map_manager._center_on_player = player_name
        self.map_manager._player_name = player_name
        self.map_manager._chat_toggle_fn = self._player_chat.toggle
        self.map_manager._window_title = f"D&D Map Grid — {player_name}"

        self.server.subscribe(self.map_manager.handle_server_event)
        self.server.subscribe(self._handle_player_map_events)
        self.server.subscribe(self._player_chat.handle_server_event)
        self.player_client.start()  # blocks until handshake or all attempts exhausted

        if not self.player_client._running:
            reason = self.player_client.reject_reason
            if reason:
                # The server answered and said no (wrong password, name already
                # connected).  A player started from the launcher has no
                # console to read, so say it in a window too.
                print(f"[DungeonPy] The DM's server refused the connection: {reason}.")
                self._show_error(f"The DM's server refused the connection:\n{reason}.")
            else:
                print("[DungeonPy] Could not connect to the DM server — exiting.")
            raise SystemExit(1)

        if self.verbose:
            log_msg(f"[Game] Player '{player_name}' connected to {host}:{port}")

        self._claim_identity_if_needed(player_name)

    @staticmethod
    def _show_error(message: str):
        """Tell the user in a window; never let a missing display hide the exit."""
        try:
            import PySimpleGUI as sg

            sg.popup_error(message, title="DungeonPy", keep_on_top=True)
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Identity claim (player mode — new adventure)
    # ------------------------------------------------------------------

    def _claim_identity_if_needed(self, player_name: str):
        """If the player's combatant has no color yet, run the token composer and
        send claim_identity. Retries until the server accepts or the player quits."""
        if not self.player_client._first_snapshot_ready.wait(timeout=10.0):
            print("[DungeonPy] Warning: timed out waiting for initial snapshot.")
            return

        combatant = next(
            (c for c in self.server.combatants if c.name == player_name), None
        )
        if combatant is None:
            print(
                f"[DungeonPy] Warning: no combatant named '{player_name}' found in session."
            )
            return
        if combatant.color:
            # Returning player — inherit existing identity; update local client color
            self.player_client.color = combatant.color
            return

        assets_dir = os.path.join(self.dir_path, "Assets")

        if getattr(sys, "frozen", False):
            composer_cmd = [sys.executable, "--_picker", "token_composer", assets_dir]
        else:
            composer = os.path.join(os.path.dirname(__file__), "..", "Tools", "token_composer.py")
            composer_cmd = [sys.executable, composer, "--assets-dir", assets_dir]

        while True:
            print("[DungeonPy] No identity found — opening token composer …")
            proc = subprocess.run(
                composer_cmd,
                capture_output=False,
                stdout=subprocess.PIPE,
                text=True,
            )
            raw = proc.stdout.strip()
            if not raw:
                print("[DungeonPy] Token composer was closed without saving — exiting.")
                raise SystemExit(0)

            try:
                result = json.loads(raw.splitlines()[-1])
                icon = result["icon"]
                color = result["color"]
                portrait_source = result["portrait_source"]
            except (json.JSONDecodeError, KeyError) as e:
                print(f"[DungeonPy] Could not parse composer output: {e}")
                continue

            ok, event = self.player_client.submit_and_wait(
                intent={
                    "action": "claim_identity",
                    "name": player_name,
                    "color": color,
                    "icon": icon,
                    "portrait_source": portrait_source,
                },
                match=lambda ev: (
                    ev.get("action") == "identity_claimed" and ev.get("name") == player_name
                ) or ev.get("type") == "error",
            )

            if ok and event.get("action") == "identity_claimed":
                self.player_client.color = color
                print(f"[DungeonPy] Identity claimed: {player_name} — chosen color: {color}, portrait: {icon}")
                return

            reason = event.get("reason", "unknown error") if event else "timeout"
            print(f"[DungeonPy] claim_identity rejected: {reason} — re-opening composer …")

    # ------------------------------------------------------------------
    # Map window lifecycle
    # ------------------------------------------------------------------

    def _open_map(self):
        """Start the map window on a daemon thread (no-op if already open)."""
        if self._map_thread and self._map_thread.is_alive():
            return
        self.map_manager.running = True
        self._map_thread = threading.Thread(
            target=self._run_map_thread, daemon=True, name="map-window"
        )
        self._map_thread.start()

    def _close_map(self):
        """Signal the map window to close (the thread stops itself)."""
        self._programmatic_map_close = True
        self.map_manager.running = False

    def _run_map_thread(self):
        """Entry point for the map daemon thread."""
        screen = self.map_manager.init_pygame()
        self.map_manager.run_loop(screen)
        # run_loop has exited — determine why
        if not self._programmatic_map_close:
            # User closed the pygame window manually
            if self.mode == "player":
                self._quit_event.set()  # causes chat window loop to exit too
            else:
                # Treat window close as toggling the map off for everyone
                self.bridge.submit({"action": "set_map_visible", "visible": False})
        self._programmatic_map_close = False

    def _handle_map_events(self, event):
        """DM/both mode: open or close the map window in response to server events."""
        action = event.get("action")
        if action == "map_loaded":
            self._open_map()
        elif action == "map_visibility_changed":
            if event.get("visible"):
                self._open_map()
            else:
                self._close_map()

    def _handle_player_map_events(self, event):
        """Player mode: open map when placed + visible; close when toggled off."""
        player_name = self.player_client.name

        if event.get("type") == "snapshot":
            # Only act on the first snapshot after connect (initial state restore)
            if not getattr(self, "_player_first_snapshot_done", False):
                self._player_first_snapshot_done = True
                if self.server.map_visible:
                    token = next(
                        (
                            c
                            for c in self.server.combatants
                            if c.name == player_name and c.pos
                        ),
                        None,
                    )
                    if token:
                        self._open_map()
            return

        action = event.get("action")
        if action == "map_visibility_changed":
            if event.get("visible"):
                token = next(
                    (
                        c
                        for c in self.server.combatants
                        if c.name == player_name and c.pos
                    ),
                    None,
                )
                if token:
                    self._open_map()
            else:
                self._close_map()

        elif action in ("token_placed", "token_moved", "view_updated"):
            # The player's token has been placed (it comes with their view):
            # the map can open.
            placed = any(
                c.name == player_name and c.pos for c in self.server.combatants
            )
            if placed and self.server.map_visible:
                self._open_map()

    # ------------------------------------------------------------------
    # Autosave
    # ------------------------------------------------------------------

    def _start_autosave(self):
        slot = [0]  # mutable container so the closure can mutate it

        def _loop():
            while True:
                time.sleep(AUTOSAVE_INTERVAL)
                slot[0] = (slot[0] % AUTOSAVE_SLOTS) + 1
                path = os.path.join(
                    self.dir_path, "Savegames", f"autosave_{slot[0]}.json"
                )
                self.server.submit({"action": "save", "path": path})
                if self.verbose:
                    log_msg(f"[Game] Autosaved to {path}")

        threading.Thread(target=_loop, daemon=True, name="autosave").start()

    # ------------------------------------------------------------------
    # Save / load helpers
    # ------------------------------------------------------------------

    def _resolve_load_path(self) -> str:
        """Return the default example save path."""
        return os.path.join(self.dir_path, DEFAULT_SAVE_FILE)

    # ------------------------------------------------------------------
    # Run
    # ------------------------------------------------------------------

    def run(self):
        """Start the appropriate blocking entry point for the selected mode."""
        if self.verbose:
            log_msg(f"[Game] Launching in {self.mode} mode...")

        if self.mode == "player":
            self._player_chat.run(self._quit_event)  # blocks until chat window closes

        else:  # dm
            if self.load_path is False:
                pass  # new game — start empty
            else:
                save_path = self.load_path or self._resolve_load_path()
                if os.path.isfile(save_path):
                    self.server.submit({"action": "load", "path": save_path})
            self._start_autosave()
            self.tracker.run_gui(self.dir_path)

        self.shutdown()

    def shutdown(self):
        """Tear down all subsystems cleanly — called automatically at the end of run()."""
        if self.verbose:
            log_msg("[Game] Shutting down.")
        # Close the map window and wait for the thread to finish cleanly.
        # On Windows, SDL requires the pygame window to be destroyed on its own
        # thread before the process exits — otherwise the window lingers.
        self._close_map()
        if self._map_thread and self._map_thread.is_alive():
            self._map_thread.join(timeout=3.0)
        if self.bridge:
            self.bridge.stop()
        if self.player_client:
            self.player_client.stop()
