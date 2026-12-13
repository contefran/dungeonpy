"""
server.py — Authoritative game server for DungeonPy.

Pure state machine — no networking.  Clients submit intent dicts; the server
validates them, mutates its internal state, and broadcasts the resulting event
dicts to all registered subscribers (Tracker, MapManager, WSBridge).

Message shapes
--------------
Intent   (client → server):  ``{"action": "...", ...fields}``
Event    (server → client):  ``{"type": "event",    "action": "...", "seq": int, ...fields}``
Snapshot (server → client):  ``{"type": "snapshot", "seq": int,     "state": {...}}``
Error    (server → client):  ``{"type": "error",    "seq": int,     "reason": str}``
"""

import copy
import json
import os
import re
import time
from Core.combatant import (
    Combatant,
    DAYLIGHT_SIGHT_RADIUS,
    DEFAULT_SIGHT_RADIUS,
    SIGHT_RADIUS_MAX,
    SIGHT_RADIUS_MIN,
    normalize_carried_light,
    normalize_sight_radius,
    normalize_true_sight_radius,
    normalize_temp_hp,
)
from Core.aoe import (
    aoe_tiles,
    is_active_darkness,
    is_active_magical_light,
    sight_zones,
    zone_signature,
)
from Core.protocol import EMPTY_PLAYER_VIEW, EMPTY_VIEW, encode_view
from Core.protocol import validate_intent, make_event, make_snapshot, make_error
from Core.los import (
    compute_los,
    compute_vision,
    hidden_darkness,
    in_range,
    looked_through,
)
from Core.dice import normalize_counts, roll_dice


UNDO_LIMIT = 50  # steps kept in the undo history

# Intents that become one undo step each.  Anything else is outside the
# history: it is neither undone nor disturbed by an undo.
UNDOABLE_ACTIONS = frozenset(
    {
        "apply_damage",
        "apply_heal",
        "add_combatant",
        "duplicate_combatant",
        "update_combatant",
        "delete_combatant",
        "move_up",
        "move_down",
        "advance_turn",
        "retreat_turn",
        "place_token",
        "move_token",
        "toggle_door",
        "add_map_object",
        "remove_map_object",
        "add_light_source",
        "remove_light_source",
        "move_light_source",
        "set_light_source_on",
        "aoe_add",
        "aoe_update",
        "aoe_remove",
        "set_map_lit",
    }
)

# Intents that can change what a placed character sees without moving it; the
# explored tiles of every tracked character are brought up to date after them.
_SIGHT_ACTIONS = frozenset(
    {
        "toggle_door",
        "add_light_source",
        "remove_light_source",
        "move_light_source",
        "set_light_source_on",
        "add_combatant",
        "update_combatant",
        "set_visibility_radius",
        "set_map_lit",
    }
)

# Two intents sent as one gesture arrive within this many seconds and are
# merged into a single undo step (see GameServer._record_step).
_MERGE_WINDOW = 1.0


def _describe_intent(intent: dict) -> str:
    """Short human-readable name of an undoable intent, e.g. ``"move Gale"``."""
    action = intent.get("action")
    name = intent.get("name")
    if action == "apply_damage":
        return f"{intent.get('amount', 0)} damage to {name}"
    if action == "apply_heal":
        return f"heal {name} by {intent.get('amount', 0)}"
    if action == "add_combatant":
        return f"add {intent.get('combatant', {}).get('name')}"
    if action == "toggle_door":
        return "trap" if intent.get("tile_type") == 6 else "door"
    if action == "set_map_lit":
        return "light the map" if intent.get("lit") else "darken the map"
    return {
        "duplicate_combatant": f"duplicate {name}",
        "update_combatant": f"edit {name}",
        "delete_combatant": f"delete {name}",
        "move_up": f"reorder {name}",
        "move_down": f"reorder {name}",
        "advance_turn": "next turn",
        "retreat_turn": "previous turn",
        "place_token": f"place {name}",
        "move_token": f"move {name}",
        "add_map_object": "add object",
        "remove_map_object": "remove object",
        "add_light_source": "add light",
        "remove_light_source": "remove light",
        "move_light_source": "move light",
        "set_light_source_on": "light or put out a light",
        "aoe_add": "add AoE",
        "aoe_update": "change AoE",
        "aoe_remove": "remove AoE",
    }.get(action, str(action))


def _explored_in(events: list) -> dict:
    """Collect ``{name: {(col, row), ...}}`` from the explored_updated events in *events*."""
    found: dict[str, set] = {}
    for event in events:
        if event.get("action") == "explored_updated":
            found.setdefault(event["target"], set()).update(
                tuple(t) for t in event["new_tiles"]
            )
    return found


def _states_to_json(states: dict) -> dict:
    """Door or trap states as JSON: ``{(row, col): state}`` → ``{"row,col": state}``."""
    return {f"{r},{c}": v for (r, c), v in states.items()}


def _states_from_json(data) -> dict:
    """The reverse of ``_states_to_json()``, for a save file.

    A save is edited by hand now and then, so anything that is not a
    ``"row,col": "open"|"closed"`` pair is left out rather than trusted.
    """
    states = {}
    if not isinstance(data, dict):
        return states
    for key, value in data.items():
        if value not in ("open", "closed"):
            continue
        try:
            row, col = (int(part) for part in str(key).split(","))
        except ValueError:
            continue
        states[(row, col)] = value
    return states


# How many messages of one player's conversation with the DM are kept.
CHAT_LOG_LIMIT = 500


def _chat_log_from_json(data) -> dict:
    """The chat log of a save file: ``{player: [{"from", "text"}, ...]}``.
    Anything that does not have that shape is left out."""
    log = {}
    if not isinstance(data, dict):
        return log
    for player, messages in data.items():
        if not isinstance(player, str) or not isinstance(messages, list):
            continue
        kept = [
            {"from": m["from"], "text": m["text"]}
            for m in messages
            if isinstance(m, dict)
            and isinstance(m.get("from"), str)
            and isinstance(m.get("text"), str)
        ]
        if kept:
            log[player] = kept[-CHAT_LOG_LIMIT:]
    return log


def _load_map_grid(filepath: str) -> list:
    """Parse a dungeon .txt file into a 2D list of ints."""

    def _parse(ch):
        if ch.isdigit():
            return int(ch)
        if ch.isalpha():
            return ord(ch.lower()) - ord("a") + 10
        return 0

    with open(filepath, "r") as f:
        lines = f.readlines()
    return [[_parse(ch) for ch in line.strip()] for line in lines if line.strip()]


class GameServer:
    """Owns all canonical game state and processes intents submitted by clients.

    This is a pure state machine — it has no knowledge of networking or GUI.
    Callers submit intent dicts; the server validates them, mutates its state,
    and broadcasts the resulting event dicts to all registered subscribers.

    All mutations go through ``submit()`` → ``process_intent()`` → subscribers,
    so subscribers always see a consistent, fully-applied state.

    Attributes:
        combatants: Initiative-ordered list of all combatants.
        active_index: Index into ``combatants`` of the current-turn combatant.
        turn: Current round number (increments when initiative wraps around).
        door_states: ``{(row, col): "open"|"closed"}`` for wooden doors (tile 3).
        iron_door_states: Same for iron doors (tile 4).
        secret_door_states: Same for secret doors (tile 5).
        trap_states: Same for traps (tile 6).
        player_selection_locks: ``{player_name: bool}`` — whether the player may select tokens.
        player_move_locks: ``{player_name: bool}`` — whether the player may move their token.
        tile_highlights: List of ``{"pos", "color", "owner"}`` highlight dicts.
        map_objects: List of ``{"pos", "icon", "width", "height"}`` decoration dicts.
        light_sources: List of ``{"pos", "radius", "color", "alpha"}`` light dicts,
            the lights placed on the map.  One with ``"off": True`` is put out:
            it stays where it is but lights nothing (see ``all_lights()``).
        map_grid: 2-D tile grid loaded from the active ``.txt`` map file.
        map_path: Absolute path to the loaded map file.  In a save file it is
            written relative to ``base_dir`` when the map is inside it.
        map_visible: Whether the map window is currently shown to players.
        map_lit: False (the default) = a dark map: a character sees what a
            light falls on, and with Darkvision whatever is within its range.
            True = the map is lit (daylight): characters see everything in line.
        visibility_radius: Default Darkvision range in tiles (DM-configurable,
            default 12).  A combatant with its own ``sight_radius`` overrides it.
        explored_tiles: ``{player_name: {(col, row), ...}}`` — permanently revealed tiles.
    """

    def __init__(
        self,
        snapshot_interval: int = 50,
        combatants_dir: str = "",
        clock=time.monotonic,
        base_dir: str | None = None,
    ):
        self._combatants_dir = combatants_dir  # used to check icon filename uniqueness
        # The program's folder (the one holding Maps/, Savegames/, Assets/).
        # A save names its map relative to it, so that it loads wherever the
        # program is started from and on another machine.  None: no such
        # folder is known and paths are taken as they are.
        self.base_dir = base_dir
        self._clock = clock  # seconds; only used to merge gestures into one undo step
        # Undo history: each step holds the state to go back (or forward) to.
        self._undo_stack: list[dict] = []
        self._redo_stack: list[dict] = []
        self.combatants: list[Combatant] = []
        self.active_index: int = 0
        self.turn: int = 1
        self.door_states: dict[
            tuple, str
        ] = {}  # (row, col) → 'open'|'closed'  tile 3 wooden
        self.iron_door_states: dict[
            tuple, str
        ] = {}  # (row, col) → 'open'|'closed'  tile 4 iron
        self.secret_door_states: dict[
            tuple, str
        ] = {}  # (row, col) → 'open'|'closed'  tile 5 secret
        self.trap_states: dict[
            tuple, str
        ] = {}  # (row, col) → 'open'|'closed'  tile 6 trap
        self.player_selection_locks: dict[
            str, bool
        ] = {}  # player name → allowed to select
        self.player_move_locks: dict[
            str, bool
        ] = {}  # player name → allowed to move token
        self.player_aoe_locks: dict[
            str, bool
        ] = {}  # player name → allowed to place AoEs
        self.tile_highlights: list[
            dict
        ] = []  # [{"pos":[c,r],"color":"gold","owner":"DM"}, ...]
        self.map_objects: list[
            dict
        ] = []  # [{"pos":[c,r],"icon":"chest.png","width":1,"height":1}, ...]
        self.light_sources: list[
            dict
        ] = []  # [{"pos":[c,r],"radius":4,"color":"warm"}, ...]
        self.aoe_areas: list[
            dict
        ] = []  # [{"id":int,"shape":str,"anchor":[c,r],...}, ...]
        self._aoe_id_seq: int = 0
        self.map_grid: list | None = None  # 2-D tile grid; included in snapshots
        self.map_path: str | None = None  # absolute path to the loaded .txt map file
        self.map_visible: bool = False  # whether the map window is shown to everyone
        self.map_lit: bool = False  # dark unless the DM lights it (daylight)
        # Default Darkvision range in tiles (DM-configurable)
        self.visibility_radius: int = DEFAULT_SIGHT_RADIUS
        self.explored_tiles: dict[str, set] = {}  # {player_name: {(col,row), ...}}
        # The chat, one conversation per player with the DM:
        # {player_name: [{"from": "DM" or the player, "text": ...}, ...]}.
        # Kept here and saved, so a player gets it back on connecting from
        # anywhere.  A conversation is only ever sent to its own player.
        self.chat_log: dict[str, list[dict]] = {}
        # What each player knows of the doors and traps: the state each had
        # when their character last saw it, {name: {(row, col): "open" |
        # "closed"}} (for a trap, open = revealed).  A door never seen has no
        # entry.  Kept here, saved, and sent only to its own player: it is
        # what that player's map draws doors from.  See learn_doors().
        self.known_doors: dict[str, dict] = {}
        self._door_tiles_cache: tuple | None = None  # (grid, [((col, row), tile)])
        # What each character sees right now, as last worked out:
        # {name: (signature, map grid, view, open doors looked through)} —
        # see view_of().  The grid is held so that its id, part of the
        # signature, cannot be reused.
        self._view_cache: dict[str, tuple] = {}
        # The player view last sent to each player (see _view_events()).
        self._views_sent: dict[str, dict] = {}
        # Who has which token selected: {selector: (token name, colour)},
        # with "" for the DM.  Kept only to tell each player of the
        # selections on tokens they can see; not saved.
        self.selections: dict[str, tuple] = {}
        # On a player's mirror only: those selections as the DM's server sent
        # them, {"dm": name | None, "players": {selector: [name, colour]}}.
        self.player_selections: dict | None = None
        # What players' maps draw from, worked out once and kept while the
        # world they depend on (the map, the doors, the zones in effect) is
        # the same — see _world() and player_view_of():
        self._world_cache: tuple | None = None  # (key, grid, zones, reach, aoe tiles)
        self._player_view_cache: dict[str, tuple] = {}  # name → (signature, refs, view)
        # On a player's mirror only: the view the DM's server sent for this
        # player (None on the DM's own server, and until the first one comes).
        self.player_view: dict | None = None
        self._subscribers: list = []
        self._seq: int = 0
        self._snapshot_interval: int = snapshot_interval

    # ------------------------------------------------------------------
    # Pub/sub
    # ------------------------------------------------------------------

    def subscribe(self, callback):
        """Register a callback(event: dict) to receive all broadcast events."""
        self._subscribers.append(callback)

    def unsubscribe(self, callback):
        """Remove a previously registered callback."""
        try:
            self._subscribers.remove(callback)
        except ValueError:
            pass

    def submit(self, intent: dict):
        """
        Submit an intent: validate → process → stamp seq → echo client_req_id
        → broadcast → maybe append periodic snapshot.
        """
        client_req_id = intent.get("client_req_id")

        ok, reason = validate_intent(intent)
        if not ok:
            self._seq += 1
            error = make_error(reason, self._seq, client_req_id)
            for cb in self._subscribers:
                cb(error)
            return

        raw_events = self.process_intent(intent)

        stamped: list[dict] = []
        for raw in raw_events:
            self._seq += 1
            if raw.get("type") == "snapshot":
                msg = make_snapshot(raw["state"], self._seq, client_req_id)
            elif raw.get("type") == "error":
                msg = make_error(raw["reason"], self._seq, client_req_id)
            else:
                fields = {k: v for k, v in raw.items() if k not in ("type", "action", "seq")}
                msg = make_event(raw["action"], self._seq, client_req_id, **fields)
            stamped.append(msg)

        # Periodic full snapshot: append one after the last stamped event
        # if _seq crossed a multiple of _snapshot_interval during this submit.
        if stamped and self._snapshot_interval > 0:
            if self._seq % self._snapshot_interval == 0:
                self._seq += 1
                stamped.append(make_snapshot(self.get_snapshot()["state"], self._seq))

        for cb in self._subscribers:
            for msg in stamped:
                cb(msg)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _get(self, name: str) -> Combatant | None:
        for c in self.combatants:
            if c.name == name:
                return c
        return None

    def _copy_name(self, name: str) -> str:
        """First free name for a copy of *name*: "Goblin" → "Goblin 2",
        "Goblin 2" → "Goblin 3", skipping numbers already taken."""
        match = re.match(r"^(.*\D)(\d+)$", name)
        if match:
            prefix, number = match.group(1), int(match.group(2))
        else:
            prefix, number = f"{name} ", 1
        taken = {c.name for c in self.combatants}
        while True:
            number += 1
            if f"{prefix}{number}" not in taken:
                return f"{prefix}{number}"

    def _sort(self):
        active = self.get_active()
        self.combatants.sort(key=lambda c: c.initiative, reverse=True)
        # Keep active_index pointing at the same combatant after a sort
        if active:
            for i, c in enumerate(self.combatants):
                if c is active:
                    self.active_index = i
                    break

    def get_active(self) -> Combatant | None:
        if 0 <= self.active_index < len(self.combatants):
            return self.combatants[self.active_index]
        return None

    def get_snapshot(self, player_name: str | None = None) -> dict:
        """
        Return a raw snapshot dict (no seq stamp — stamping is done in submit()).

        If *player_name* is given, the snapshot also carries that player's own
        part (see ``_personal_state()``): explored tiles, current view, the
        doors as last seen, chat.  The whole map and the true door states are
        still in every snapshot for now (see "Views" in CLAUDE.md).
        """
        state = {
            "combatants": [c.to_dict() for c in self.combatants],
            "active_index": self.active_index,
            "turn": self.turn,
            "door_states": _states_to_json(self.door_states),
            "iron_door_states": _states_to_json(self.iron_door_states),
            "secret_door_states": _states_to_json(self.secret_door_states),
            "trap_states": _states_to_json(self.trap_states),
            "player_selection_locks": dict(self.player_selection_locks),
            "player_move_locks": dict(self.player_move_locks),
            "player_aoe_locks": dict(self.player_aoe_locks),
            "map_grid": self.map_grid,
            "map_path": self.map_path,
            "map_visible": self.map_visible,
            "map_lit": self.map_lit,
            "tile_highlights": list(self.tile_highlights),
            "map_objects": list(self.map_objects),
            "light_sources": list(self.light_sources),
            "aoe_areas": list(self.aoe_areas),
            "visibility_radius": self.visibility_radius,
            "explored_tiles": [
                list(t) for t in self.explored_tiles.get(player_name, set())
            ]
            if player_name
            else {},
        }
        if player_name:
            state.update(self._personal_state(player_name))
        return {"type": "snapshot", "seq": self._seq, "state": state}

    def _personal_state(self, player_name: str) -> dict:
        """The part of a snapshot that is one player's own: what the
        character has explored, what it sees right now, and the player's
        conversation with the DM.  A snapshot made for nobody in particular
        carries none of it."""
        return {
            "explored_tiles": [
                list(t) for t in self.explored_tiles.get(player_name, set())
            ],
            "view": encode_view(self.player_view_of(self._get(player_name))),
            "known_doors": _states_to_json(self.known_doors.get(player_name, {})),
            "chat_log": list(self.chat_log.get(player_name, [])),
            # The map: only the tiles the character has seen (see
            # known_tile), not the grid, nor where the DM keeps the file.
            "map_grid": None,
            "map_path": None,
            "map_size": (
                [len(self.map_grid[0]), len(self.map_grid)] if self.map_grid else None
            ),
            "map_tiles": self._known_tiles(
                player_name, self.explored_tiles.get(player_name, ())
            ),
            "map_objects": self._objects_for(player_name),
            # Of the lights, the AoEs and the doors a player is sent what
            # the view and known_doors hold, and the AoEs that are their own
            # (to move, turn, hide or remove them): not the lists themselves,
            # which tell of rooms the character has not seen.
            "aoe_areas": self._own_aoes(player_name),
            "light_sources": [],
            "door_states": {},
            "iron_door_states": {},
            "secret_door_states": {},
            "trap_states": {},
            # The creatures: the player's own character and the tokens it
            # sees, not the list (see tokens_for).  The turn order with them.
            "combatants": self.tokens_for(player_name),
            "active": self._active_for(player_name),
            "active_index": -1,
            "selections": self._selections_for(player_name),
            # The permissions: the player's own.
            "player_selection_locks": self._own_lock(self.player_selection_locks, player_name),
            "player_move_locks": self._own_lock(self.player_move_locks, player_name),
            "player_aoe_locks": self._own_lock(self.player_aoe_locks, player_name),
        }

    @staticmethod
    def _own_lock(locks: dict, player_name: str) -> dict:
        return {player_name: locks[player_name]} if player_name in locks else {}

    # Conditions of a creature that show on its token: sent with a token a
    # player sees.  The others are the DM's to tell.
    _VISIBLE_CONDITIONS = ("Invisible", "Dead")

    def _sees_token(self, viewer, other, visible) -> bool:
        """True if *viewer*'s player is shown *other*'s token: it stands on a
        tile in sight (*visible*), is not Hidden, and if Invisible the viewer
        has See-invisible, or True Sight reaching it."""
        if not other.pos or "Hidden" in other.conditions:
            return False
        if not any(
            (other.pos[0] + dc, other.pos[1] + dr) in visible
            for dc in range(other.size)
            for dr in range(other.size)
        ):
            return False
        if "Invisible" in other.conditions:
            if "See-invisible" in viewer.conditions:
                return True
            reach = viewer.true_sight_range()
            if not reach or not viewer.pos:
                return False
            half = viewer.size // 2
            origin = (viewer.pos[0] + half, viewer.pos[1] + half)
            return any(
                in_range(origin, (other.pos[0] + dc, other.pos[1] + dr), reach)
                for dc in range(other.size)
                for dr in range(other.size)
            )
        return True

    def tokens_for(self, player_name: str) -> list:
        """The creatures *player_name*'s program is told of, as combatant
        dicts: the player's own character (in full, bar the DM's notes) and
        the tokens that character sees right now, each reduced to what shows
        on the map: name, position, size, icon, colour, and whether it is
        Invisible (drawn faded) or Dead.  No hit points, no initiative, no
        notes; and nothing at all of a creature out of sight, the other
        player characters included.  Sorted by name: the order of the
        tracker is the turn order."""
        me = self._get(player_name)
        if me is None:
            return []
        visible = self.player_view_of(me)["visible"]
        tokens = []
        for other in self.combatants:
            if other is me:
                own = other.to_dict()
                own["notes"] = ""
                tokens.append(own)
            elif self._sees_token(me, other, visible):
                tokens.append(
                    {
                        "name": other.name,
                        "pos": list(other.pos),
                        "size": other.size,
                        "icon": other.icon,
                        "color": other.color,
                        "conditions": [
                            cond for cond in self._VISIBLE_CONDITIONS if cond in other.conditions
                        ],
                    }
                )
        return sorted(tokens, key=lambda t: t["name"])

    def _shown_names(self, player_name: str) -> set:
        return {t["name"] for t in self.tokens_for(player_name)}

    def _active_for(self, player_name: str):
        """The name of the combatant whose turn it is, if *player_name* sees
        its token; None otherwise (the turn order is not the players')."""
        active = self.get_active()
        if active is not None and active.name in self._shown_names(player_name):
            return active.name
        return None

    def _selections_for(self, player_name: str) -> dict:
        """The selections on tokens *player_name* sees:
        ``{"dm": name | None, "players": {selector: [name, colour]}}``."""
        shown = self._shown_names(player_name)
        dm = self.selections.get("")
        return {
            "dm": dm[0] if dm and dm[0] in shown else None,
            "players": {
                selector: [name, colour]
                for selector, (name, colour) in self.selections.items()
                if selector and name in shown
            },
        }

    def _note_selections(self, events: list):
        """Keep ``selections`` in step with the events of an intent."""
        for event in events:
            action = event.get("action")
            if action == "selection_changed":
                self.selections[event.get("selector", "")] = (
                    event["name"],
                    event.get("color", "white"),
                )
            elif action == "selection_cleared":
                self.selections.pop(event.get("selector", ""), None)
            elif action == "turn_advanced":
                self.selections.pop("", None)  # a new turn deselects the DM's token
            elif event.get("type") == "snapshot":
                names = {c.name for c in self.combatants}
                self.selections = {
                    who: sel for who, sel in self.selections.items() if sel[0] in names
                }

    def player_may_stand(self, player_name: str, pos) -> bool:
        """True if *player_name* may move their token to *pos*: every tile of
        its footprint is one the character has explored, is neither wall nor
        void as the player knows it, and if a door one last seen open.  (The
        same rule the player's own map applies; here it cannot be skipped.)"""
        me = self._get(player_name)
        if me is None:
            return False
        if not self.map_grid:
            return True  # no map: positions mean nothing yet
        try:
            col0, row0 = int(pos[0]), int(pos[1])
        except (TypeError, ValueError, IndexError):
            return False
        explored = self.explored_tiles.get(player_name, set())
        known = self.known_doors.get(player_name, {})
        rows, cols = len(self.map_grid), len(self.map_grid[0])
        for col in range(col0, col0 + me.size):
            for row in range(row0, row0 + me.size):
                if not (0 <= row < rows and 0 <= col < cols) or (col, row) not in explored:
                    return False
                tile = self.known_tile(player_name, col, row)
                if tile in (0, 2):
                    return False
                if tile in (3, 4, 5) and known.get((row, col)) != "open":
                    return False
        return True

    def known_tile(self, player_name: str, col: int, row: int) -> int:
        """The tile at (col, row) as *player_name* knows it: what it is,
        except that a secret door is a wall and a trap is plain floor until
        the character has seen it open (revealed) — see learn_doors()."""
        tile = self.map_grid[row][col]
        if tile in (5, 6) and (row, col) not in self.known_doors.get(player_name, {}):
            return 2 if tile == 5 else 1
        return tile

    def _known_tiles(self, player_name: str, tiles) -> list:
        """*tiles* (col, row) as a flat ``[col, row, tile, ...]`` list of what
        *player_name* knows them to be.  This is how map tiles are sent."""
        if not self.map_grid:
            return []
        rows, cols = len(self.map_grid), len(self.map_grid[0])
        flat = []
        for col, row in sorted(tiles):
            if 0 <= row < rows and 0 <= col < cols:
                flat += [col, row, self.known_tile(player_name, col, row)]
        return flat

    def _objects_for(self, player_name: str) -> list:
        """The map objects *player_name* knows of: those standing on at
        least one tile the character has explored."""
        explored = self.explored_tiles.get(player_name)
        if not explored:
            return []
        known = []
        for obj in self.map_objects:
            pos = obj.get("pos")
            if not pos:
                continue
            side = obj.get("size", 1)  # older saves: square objects
            width, height = obj.get("width", side), obj.get("height", side)
            if any(
                (pos[0] + dc, pos[1] + dr) in explored
                for dc in range(width)
                for dr in range(height)
            ):
                known.append(dict(obj))
        return known

    def _own_aoes(self, player_name: str) -> list:
        """The AoEs *player_name* placed, in full."""
        return [dict(a) for a in self.aoe_areas if a.get("owner") == player_name]

    def personal_snapshot(self, snapshot: dict, player_name: str) -> dict:
        """*snapshot* (one made for nobody in particular, as the server
        emits them) as *player_name* should receive it: with that player's
        own part added, and only that player's tiles to forget."""
        state = dict(snapshot["state"])
        state.update(self._personal_state(player_name))
        if "forget_tiles" in state:
            mine = state["forget_tiles"].get(player_name)
            state["forget_tiles"] = {player_name: mine} if mine else {}
        return {**snapshot, "state": state}

    # ------------------------------------------------------------------
    # Damage / heal
    # ------------------------------------------------------------------

    def _apply_damage(self, combatant: Combatant, amount: int):
        # Temporary hit points go first; only what gets through reaches HP.
        absorbed = min(combatant.temp_hp, max(0, amount))
        if absorbed:
            combatant.temp_hp -= absorbed
            amount -= absorbed
            if amount == 0:
                return
        current = combatant.hp if combatant.hp is not None else 0
        combatant.hp = max(0, current - amount)
        if combatant.hp == 0 and "Unconscious" not in combatant.conditions:
            combatant.conditions.append("Unconscious")

    def _apply_heal(self, combatant: Combatant, amount: int):
        current = combatant.hp if combatant.hp is not None else 0
        new_hp = current + amount
        if combatant.max_hp is not None:
            new_hp = min(new_hp, combatant.max_hp)
        combatant.hp = new_hp
        if combatant.hp > 0 and "Unconscious" in combatant.conditions:
            combatant.conditions.remove("Unconscious")

    # ------------------------------------------------------------------
    # Turn management
    # ------------------------------------------------------------------

    def _next(self):
        if not self.combatants:
            return
        if all("Dead" in c.conditions for c in self.combatants):
            return
        n = len(self.combatants)
        while True:
            self.active_index = (self.active_index + 1) % n
            if self.active_index == 0:
                self.turn += 1
            if "Dead" not in self.combatants[self.active_index].conditions:
                break

    def _previous(self):
        if not self.combatants:
            return
        if all("Dead" in c.conditions for c in self.combatants):
            return
        n = len(self.combatants)
        while True:
            if self.active_index == 0:
                self.active_index = n - 1
                self.turn = max(1, self.turn - 1)
            else:
                self.active_index -= 1
            if "Dead" not in self.combatants[self.active_index].conditions:
                break

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------

    def load_from_file(self, filepath: str):
        """Load a session from a JSON save file, replacing all current state.

        Args:
            filepath: Path to a ``.json`` save file produced by ``save_to_file()``.

        Note:
            ``map_visible`` is always reset to ``False`` on load so the DM can
            place tokens before revealing the map to players.
        """
        with open(filepath, "r", encoding="utf-8") as f:
            data = json.load(f)
        self.combatants = [Combatant.from_dict(c) for c in data.get("initiative", [])]
        self.active_index = data.get("active_index", 0)
        self.turn = data.get("turn", 1)
        self.map_path = self._resolve_map_path(data.get("map_path"))
        self.map_visible = False  # always start hidden on session resume
        self.visibility_radius = data.get("visibility_radius", DEFAULT_SIGHT_RADIUS)
        self.map_lit = bool(data.get("map_lit", False))
        # Doors and traps: as saved.  A save from before they were stored has
        # none, which reads as every door shut and every trap unrevealed.
        self.door_states = _states_from_json(data.get("door_states"))
        self.iron_door_states = _states_from_json(data.get("iron_door_states"))
        self.secret_door_states = _states_from_json(data.get("secret_door_states"))
        self.trap_states = _states_from_json(data.get("trap_states"))
        self.map_objects = list(data.get("map_objects", []))
        self.light_sources = list(data.get("light_sources", []))
        self.aoe_areas = list(data.get("aoe_areas", []))
        self._aoe_id_seq = max((a["id"] for a in self.aoe_areas), default=0)
        self.explored_tiles = {
            name: {tuple(t) for t in tiles}
            for name, tiles in data.get("explored_tiles", {}).items()
        }
        self.chat_log = _chat_log_from_json(data.get("chat_log"))
        known = data.get("known_doors")
        self.known_doors = (
            {
                name: _states_from_json(doors)
                for name, doors in known.items()
                if isinstance(name, str)
            }
            if isinstance(known, dict)
            else {}
        )
        if self.map_path and os.path.isfile(self.map_path):
            self.map_grid = _load_map_grid(self.map_path)
        else:
            self.map_grid = None

    def _resolve_map_path(self, saved) -> str | None:
        """Where the map a save names is on this machine.

        A relative path is taken from the program's folder (``base_dir``),
        then, as before, from the folder the program was started in.  A path
        that leads nowhere (an absolute path written on another machine, or
        before the folder was moved) is looked for by its file name in the
        program's ``Maps/`` folder.  If the map is not found anywhere the
        saved path is kept, so that saving again does not lose it.
        """
        if not saved or not isinstance(saved, str):
            return None
        candidates = []
        if os.path.isabs(saved):
            candidates.append(saved)
        else:
            if self.base_dir:
                candidates.append(os.path.join(self.base_dir, saved))
            candidates.append(saved)
        if self.base_dir:
            # the file name alone, whichever kind of slashes the path was written with
            name = saved.replace("\\", "/").rsplit("/", 1)[-1]
            candidates.append(os.path.join(self.base_dir, "Maps", name))
        for candidate in candidates:
            if os.path.isfile(candidate):
                return os.path.abspath(candidate)
        return saved

    def _portable_map_path(self) -> str | None:
        """The map path as a save should hold it: relative to the program's
        folder, with forward slashes, when the map is inside that folder;
        otherwise as it is."""
        path = self.map_path
        if not path or not self.base_dir:
            return path
        try:
            relative = os.path.relpath(os.path.abspath(path), os.path.abspath(self.base_dir))
        except ValueError:  # on another drive (Windows)
            return path
        if relative == os.pardir or relative.startswith(os.pardir + os.sep):
            return path  # outside the program's folder
        return relative.replace(os.sep, "/")

    def save_to_file(self, filepath: str):
        """Persist the current session state to a JSON file.

        Args:
            filepath: Destination path.  Parent directory must exist.
        """
        data = {
            "initiative": [c.to_dict() for c in self.combatants],
            "active_index": self.active_index,
            "turn": self.turn,
            "map_path": self._portable_map_path(),
            "visibility_radius": self.visibility_radius,
            "map_lit": self.map_lit,
            "door_states": _states_to_json(self.door_states),
            "iron_door_states": _states_to_json(self.iron_door_states),
            "secret_door_states": _states_to_json(self.secret_door_states),
            "trap_states": _states_to_json(self.trap_states),
            "map_objects": list(self.map_objects),
            "light_sources": list(self.light_sources),
            "aoe_areas": list(self.aoe_areas),
            "explored_tiles": {
                name: [list(t) for t in tiles]
                for name, tiles in self.explored_tiles.items()
            },
            "chat_log": self.chat_log,
            "known_doors": {
                name: _states_to_json(doors)
                for name, doors in self.known_doors.items()
                if doors
            },
        }
        with open(filepath, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)

    # ------------------------------------------------------------------
    # LOS / explored tiles helpers
    # ------------------------------------------------------------------

    def sight_radius_for(self, combatant) -> int:
        """Return *combatant*'s Darkvision range: its own, or the default if it
        has none.  Whether it has Darkvision at all is ``combatant.darkvision``."""
        own = getattr(combatant, "sight_radius", None)
        return self.visibility_radius if own is None else own

    def unaided_sight_for(self, combatant) -> int:
        """How far *combatant* sees without the help of light, on this map.

        On a lit map that is as far as the map goes (daylight; no character's
        normal sight is limited).  On a dark map it is its Darkvision range if
        it has Darkvision, and nothing otherwise: then only what a light falls
        on is seen.  Use this, not sight_radius_for(), to compute what a
        character sees.
        """
        if self.map_lit:
            return DAYLIGHT_SIGHT_RADIUS
        if getattr(combatant, "darkvision", False):
            return self.sight_radius_for(combatant)
        return 0

    def carried_lights(self) -> list[dict]:
        """The lights carried by the tokens on the map, as light sources."""
        lights = (c.carried_light_source() for c in self.combatants)
        return [light for light in lights if light]

    def all_lights(self) -> list[dict]:
        """Every light in effect: the placed sources that are not put out,
        and the carried ones.  This, not ``light_sources``, is what sight and
        the glows are made of."""
        placed = [ls for ls in self.light_sources if not ls.get("off")]
        return placed + self.carried_lights()

    def _carried_light_signature(self) -> tuple:
        """Where the carried lights are and how far they reach."""
        return tuple((tuple(ls["pos"]), ls["radius"]) for ls in self.carried_lights())

    def _sight_zones(self, map_grid=None) -> dict:
        """The Darkness and Magical Light in effect (see aoe.sight_zones)."""
        return sight_zones(
            self.aoe_areas,
            map_grid if map_grid is not None else self.map_grid,
            self.door_states,
            self.iron_door_states,
            self.secret_door_states,
        )

    def _is_tracked(self, c) -> bool:
        """True if what *c* sees is followed: a PC, or a connected player's
        character, with a token on the map."""
        return bool(c.pos) and (c.is_pc or c.name in self.player_move_locks)

    def _view_inputs(self) -> tuple:
        """Everything a view depends on that is the same for every character:
        doors, lights, the Darkness and Magical Light in effect, daylight."""
        return (
            tuple(sorted(self.door_states.items())),
            tuple(sorted(self.iron_door_states.items())),
            tuple(sorted(self.secret_door_states.items())),
            tuple(
                (tuple(ls["pos"]), ls.get("radius", 4))
                for ls in self.all_lights()
                if ls.get("pos")
            ),
            zone_signature(self.aoe_areas),
            self.map_lit,
        )

    def view_of(self, c, zones=None, inputs=None, map_grid=None) -> dict:
        """What combatant *c* sees right now: line of sight, lights, Darkness,
        Magical Light, Darkvision, True Sight — the one place it is worked out.

        Returns ``{"visible": frozenset of tiles, "dark_seen": frozenset (the
        face of the Darkness it is looking at), "levels": {tile: light level}}``
        (see los.compute_vision).  Do not modify it: it is kept, and returned
        again as the same object for as long as nothing it depends on has
        changed.  The DM's server sends it to the character's player; the
        fog record (explored tiles) is built from it.

        *zones* and *inputs* (from _sight_zones and _view_inputs) save working
        them out again for several characters.  *map_grid* is for a map that
        holds its own grid (a map window with no server behind it).
        """
        grid = map_grid if map_grid is not None else self.map_grid
        if c is None or not c.pos or not grid:
            return EMPTY_VIEW
        half = c.size // 2
        origin = (c.pos[0] + half, c.pos[1] + half)
        if inputs is None:
            inputs = self._view_inputs()
        signature = (
            id(grid),
            origin,
            self.unaided_sight_for(c),
            c.true_sight_range(),
            inputs,
        )
        cached = self._view_cache.get(c.name)
        if cached is not None and cached[0] == signature:
            return cached[2]
        if zones is None:
            zones = self._sight_zones(grid)
        levels = {}
        visible, dark_seen = compute_vision(
            grid,
            origin,
            self.unaided_sight_for(c),
            self.all_lights(),
            self.door_states,
            self.iron_door_states,
            self.secret_door_states,
            darkness=zones["darkness"],
            true_sight_radius=c.true_sight_range(),
            levels=levels,
            light_zones=zones["light_zones"],
        )
        view = {
            "visible": frozenset(visible),
            "dark_seen": frozenset(dark_seen),
            "levels": levels,
        }
        # Open doors standing in the dark between the character and something
        # it sees: not in sight themselves, but known to be open.
        open_doors = [
            tile
            for tile, kind in self._door_tiles(grid)
            if kind != 6 and tile not in visible and self._true_door_state(kind, tile) == "open"
        ]
        through = frozenset()
        if open_doors:
            through = frozenset(
                looked_through(
                    grid,
                    origin,
                    visible,
                    open_doors,
                    self.door_states,
                    self.iron_door_states,
                    self.secret_door_states,
                    blocked=hidden_darkness(
                        zones["darkness"], origin, c.true_sight_range()
                    ),
                )
            )
        self._view_cache[c.name] = (signature, grid, view, through)
        return view

    # Tile types that have a state a player learns by seeing them: wooden,
    # iron and secret doors, and traps (open = revealed).
    _DOOR_TILE_TYPES = (3, 4, 5, 6)

    def _door_tiles(self, grid) -> list:
        """``[((col, row), tile type)]`` for every door and trap of *grid*."""
        cached = self._door_tiles_cache
        if cached is None or cached[0] is not grid:
            tiles = [
                ((col, row), tile)
                for row, line in enumerate(grid)
                for col, tile in enumerate(line)
                if tile in self._DOOR_TILE_TYPES
            ]
            cached = self._door_tiles_cache = (grid, tiles)
        return cached[1]

    def _true_door_state(self, kind: int, tile) -> str:
        """The state the door or trap of type *kind* on *tile* (col, row) is
        really in; one the server holds no state for is closed."""
        states = {
            3: self.door_states,
            4: self.iron_door_states,
            5: self.secret_door_states,
            6: self.trap_states,
        }[kind]
        return states.get((tile[1], tile[0]), "closed")

    def learn_doors(self, c, map_grid=None, view=None) -> dict:
        """Bring what *c*'s player knows of the doors up to date with what
        the character sees right now, and return what changed:
        ``{(row, col): state}``.

        A door or trap in sight is known as it is.  An open door the
        character looks through (see view_of) is known to be open.  Nothing
        else changes: a door out of sight stays as it was last seen.

        A secret door looks like a wall, and a trap like the floor, until
        seen open (revealed): before that, seeing the tile teaches nothing,
        and nothing is recorded — an entry would give away that it is there.
        """
        grid = map_grid if map_grid is not None else self.map_grid
        if c is None or not c.pos or not grid:
            return {}
        if view is None:  # (the caller may already hold it)
            view = self.view_of(c, map_grid=map_grid)
        cached = self._view_cache.get(c.name)
        through = cached[3] if cached is not None and cached[2] is view else frozenset()
        visible = view["visible"]
        known = self.known_doors.setdefault(c.name, {})
        changes = {}
        for tile, kind in self._door_tiles(grid):
            if tile in visible:
                state = self._true_door_state(kind, tile)
            elif tile in through:
                state = "open"
            else:
                continue
            key = (tile[1], tile[0])
            if kind in (5, 6) and state == "closed" and key not in known:
                continue  # a wall, a floor tile: nothing to know yet
            if known.get(key) != state:
                known[key] = state
                changes[key] = state
        return changes

    def _world(self, grid) -> tuple:
        """``(zones, reach, aoe tiles)`` for the map as it stands: the
        Darkness and Magical Light in effect (see aoe.sight_zones), and two
        dicts filled on demand by _light_reach() and _aoe_tiles_of().  They
        are kept until a door, a zone or the map changes."""
        key = (
            id(grid),
            tuple(sorted(self.door_states.items())),
            tuple(sorted(self.iron_door_states.items())),
            tuple(sorted(self.secret_door_states.items())),
            zone_signature(self.aoe_areas),
        )
        cached = self._world_cache
        if cached is None or cached[0] != key or cached[1] is not grid:
            cached = self._world_cache = (key, grid, self._sight_zones(grid), {}, {})
        return cached[2], cached[3], cached[4]

    def _light_reach(self, light: dict, grid) -> frozenset:
        """The tiles the glow of *light* falls on: what it has a straight
        line to within its radius, walls and void left out.  Darkness
        swallows it: a light inside a zone has no glow, and no glow enters
        one."""
        zones, reach, _aoes = self._world(grid)
        pos = tuple(light["pos"])
        key = (pos, light.get("radius", 4))
        tiles = reach.get(key)
        if tiles is None:
            darkness = zones["darkness"]
            if pos in darkness:
                tiles = frozenset()
            else:
                lit = compute_los(
                    grid,
                    pos,
                    key[1],
                    self.door_states,
                    self.iron_door_states,
                    self.secret_door_states,
                    blocked=darkness,
                )
                tiles = frozenset(
                    t for t in lit if t not in darkness and grid[t[1]][t[0]] not in (0, 2)
                )
            reach[key] = tiles
        return tiles

    def _aoe_tiles_of(self, aoe: dict, grid) -> frozenset:
        """The tiles *aoe* covers (see aoe.aoe_tiles)."""
        _zones, _reach, aoes = self._world(grid)
        key = (
            aoe["shape"],
            tuple(aoe["anchor"]),
            aoe["size"],
            aoe.get("angle", 0),
            aoe.get("aperture", 53),
        )
        tiles = aoes.get(key)
        if tiles is None:
            tiles = aoes[key] = frozenset(
                aoe_tiles(
                    aoe,
                    len(grid),
                    len(grid[0]),
                    grid,
                    self.door_states,
                    self.iron_door_states,
                    self.secret_door_states,
                )
            )
        return tiles

    def player_view_of(self, c, map_grid=None, explored=None) -> dict:
        """Everything the map of *c*'s player draws that depends on the whole
        map (see "What a player's map is sent to draw from" in protocol.py):
        the tiles in sight and their light, the glow of each light on them,
        the tiles of each AoE to tint, the Darkness to paint.

        Built from view_of(c).  Lights and AoEs are cut to what is in sight
        (the player's own AoEs to what the character has explored): a light
        or an AoE with nothing there is left out altogether, and so is an
        AoE hidden from the players that is not their own.

        Do not modify the result: it is kept, and returned again as the same
        object while nothing it depends on has changed.  *map_grid* and
        *explored* are for a map that holds its own grid and fog (a map
        window with no server behind it).
        """
        grid = map_grid if map_grid is not None else self.map_grid
        sight = self.view_of(c, map_grid=map_grid)
        if sight is EMPTY_VIEW:
            return EMPTY_PLAYER_VIEW
        known = explored if explored is not None else self.explored_tiles.get(c.name)
        if known is None:
            known = frozenset()
        zones, _reach, _aoes = self._world(grid)
        lights = self.all_lights()
        signature = (
            len(known),
            tuple(
                (tuple(ls["pos"]), ls.get("radius", 4), ls.get("color"), ls.get("alpha"))
                for ls in lights
                if ls.get("pos")
            ),
            tuple(
                (
                    a["id"], a["shape"], tuple(a["anchor"]), a["size"], a.get("angle", 0),
                    a.get("aperture", 53), a.get("color"), a.get("owner"),
                    bool(a.get("hidden")),
                )
                for a in self.aoe_areas
            ),
        )
        cached = self._player_view_cache.get(c.name)
        if (
            cached is not None
            and cached[0] == signature
            and cached[1][0] is sight
            and cached[1][1] is zones
            and cached[1][2] is known
        ):
            return cached[2]

        visible = sight["visible"]
        half = c.size // 2
        origin = (c.pos[0] + half, c.pos[1] + half)
        hidden = hidden_darkness(zones["darkness"], origin, c.true_sight_range())
        # A zone the character is looking at is painted whole, except what
        # True Sight sees through.
        dark_shown = set()
        for zone in zones["darkness_zones"]:
            if zone & sight["dark_seen"]:
                dark_shown |= zone & hidden

        glows = []
        for ls in lights:
            if not ls.get("pos"):
                continue
            tiles = self._light_reach(ls, grid) & visible
            if tiles:
                glows.append(
                    (
                        {
                            "pos": list(ls["pos"]),
                            "radius": ls.get("radius", 4),
                            "color": ls.get("color", "warm"),
                            "alpha": ls.get("alpha", 60),
                        },
                        tiles,
                    )
                )

        tints = []
        for aoe in self.aoe_areas:
            mine = aoe.get("owner") == c.name
            if aoe.get("hidden", False) and not mine:
                continue  # not shown to the players yet
            tiles = self._aoe_tiles_of(aoe, grid)
            if is_active_darkness(aoe):
                # the overlay only where the character sees through the zone;
                # the rest of it is dark_shown
                tiles = (tiles - zones["cancelled"] - hidden) & visible
            elif is_active_magical_light(aoe):
                tiles = (tiles - zones["cancelled"]) & visible
            elif mine:
                tiles = tiles & (known | visible)
            else:
                tiles = tiles & visible
            if tiles:
                tints.append(
                    (
                        {
                            "id": aoe["id"],
                            "color": aoe.get("color", "red"),
                            "hidden": bool(aoe.get("hidden", False)),
                        },
                        frozenset(tiles),
                    )
                )

        view = {
            "visible": visible,
            "levels": sight["levels"],
            "dark_shown": frozenset(dark_shown),
            "blind": origin in hidden,
            "lights": glows,
            "aoes": tints,
        }
        self._player_view_cache[c.name] = (signature, (sight, zones, known), view)
        return view

    def _view_events(self) -> list[dict]:
        """A ``view_updated`` event for every followed character whose view
        is not the one its player was last sent (and an empty view for one
        that is no longer on the map), and a ``doors_seen`` event for every
        player who has just learned the state of a door or a trap.  Called
        after every intent: a view can change for many reasons, and comparing
        it is cheaper and safer than listing them."""
        events = []
        zones = inputs = None
        followed = set()
        for c in self.combatants:
            if not self._is_tracked(c):
                continue
            followed.add(c.name)
            if inputs is None:
                inputs, zones = self._view_inputs(), self._sight_zones()
            view = self.view_of(c, zones, inputs)
            # Doors first: a trap revealed in sight changes what the player
            # knows without changing the view.
            learned = self.learn_doors(c, view=view)
            if learned:
                events.append(
                    {
                        "type": "event",
                        "action": "doors_seen",
                        "target": c.name,
                        "doors": _states_to_json(learned),
                        # the tiles themselves: a secret door or a trap seen
                        # for what it is was a wall or plain floor until now
                        "tiles": self._known_tiles(
                            c.name, [(col, row) for row, col in learned]
                        ),
                    }
                )
            # A tile in sight is a tile explored, and its player has been
            # sent it.  The fog record is normally up to date by now (see
            # _refresh_explored); this is the net under it.
            events += self._update_explored(c.name, c.pos, zones)
            player_view = self.player_view_of(c)
            mine = self._personal_extras(c.name)
            sent = self._views_sent.get(c.name)
            if sent is not None and sent[0] is player_view and sent[1] == mine:
                continue
            self._views_sent[c.name] = (player_view, mine)
            if sent is not None and sent[0] == player_view and sent[1] == mine:
                continue  # worked out again, and the same as before
            events.append(self._view_event(c.name, player_view, mine))
        for name in [n for n in self._views_sent if n not in followed]:
            del self._views_sent[name]
            self._view_cache.pop(name, None)
            self._player_view_cache.pop(name, None)
            events.append(
                self._view_event(name, EMPTY_PLAYER_VIEW, self._personal_extras(name))
            )
        return events

    def _personal_extras(self, name: str) -> dict:
        """What goes to a player with their view, each cut to what their
        character knows: their own AoEs (in full: theirs to move, turn, hide,
        remove), the map objects on explored tiles, the tokens in sight, and
        of the turn order and the selections what concerns those tokens."""
        return {
            "own_aoes": self._own_aoes(name),
            "map_objects": self._objects_for(name),
            "tokens": self.tokens_for(name),
            "active": self._active_for(name),
            "selections": self._selections_for(name),
        }

    @staticmethod
    def _view_event(name: str, view: dict, extras: dict) -> dict:
        return {
            "type": "event",
            "action": "view_updated",
            "target": name,
            "view": encode_view(view),
            **extras,
        }

    def _update_explored(self, name: str, pos, zones=None) -> list[dict]:
        """
        Add what *name* sees right now (see view_of) to explored_tiles[name],
        and return a targeted explored_updated event if any new tiles were
        found.  *zones* (from _sight_zones) saves recomputing them for
        several characters.
        """
        if not self.map_grid or not pos:
            return []
        seen = self.view_of(self._get(name), zones)["visible"]
        already = self.explored_tiles.get(name, set())
        new_tiles = seen - already
        if not new_tiles:
            return []
        self.explored_tiles.setdefault(name, set()).update(new_tiles)
        return [
            {
                "type": "event",
                "action": "explored_updated",
                "target": name,
                "new_tiles": [list(t) for t in new_tiles],
                # what those tiles are, as the player knows them: the only
                # way map tiles reach a player's program
                "tiles": self._known_tiles(name, new_tiles),
            }
        ]

    def _refresh_explored(self) -> list[dict]:
        """
        Bring the explored tiles of every tracked character up to date with
        what it can see right now.  Tracked: PCs and connected players that
        have a token on the map.  Returns the explored_updated events.
        """
        events = []
        zones = self._sight_zones()
        for c in self.combatants:
            if self._is_tracked(c):
                events += self._update_explored(c.name, c.pos, zones)
        return events

    # ------------------------------------------------------------------
    # Undo history
    # ------------------------------------------------------------------

    def _history_state(self) -> dict:
        """Copy of everything an undo step restores.  Explored tiles are not
        in it: each step records the tiles it revealed instead."""
        return copy.deepcopy(
            {
                "combatants": [c.to_dict() for c in self.combatants],
                "active_index": self.active_index,
                "turn": self.turn,
                "door_states": self.door_states,
                "iron_door_states": self.iron_door_states,
                "secret_door_states": self.secret_door_states,
                "trap_states": self.trap_states,
                "map_objects": self.map_objects,
                "light_sources": self.light_sources,
                "aoe_areas": self.aoe_areas,
                "aoe_id_seq": self._aoe_id_seq,
                "map_lit": self.map_lit,
            }
        )

    def _restore_history_state(self, state: dict):
        state = copy.deepcopy(state)
        self.combatants = [Combatant.from_dict(d) for d in state["combatants"]]
        self.active_index = state["active_index"]
        self.turn = state["turn"]
        self.door_states = state["door_states"]
        self.iron_door_states = state["iron_door_states"]
        self.secret_door_states = state["secret_door_states"]
        self.trap_states = state["trap_states"]
        self.map_objects = state["map_objects"]
        self.light_sources = state["light_sources"]
        self.aoe_areas = state["aoe_areas"]
        self._aoe_id_seq = state["aoe_id_seq"]
        self.map_lit = state["map_lit"]

    def _clear_history(self):
        self._undo_stack.clear()
        self._redo_stack.clear()

    def _record_step(self, intent: dict, before: dict, events: list):
        """Push an undo step for an intent that has just been applied.

        *before* is the state captured before it.  Nothing is recorded if the
        intent changed nothing.  A sight-radius slider being dragged sends a
        stream of updates to the same combatant: one gesture on screen, so
        they are merged into a single step.
        """
        explored = _explored_in(events)
        if not explored and self._history_state() == before:
            return
        action = intent.get("action")
        key = None
        # A range slider being dragged sends a stream of these: one step.
        fields = set(intent.get("fields", {}))
        if action == "update_combatant" and fields in (
            {"sight_radius"},
            {"true_sight_radius"},
            {"carried_light"},
        ):
            key = (next(iter(fields)), intent.get("name"))
        now = self._clock()
        self._redo_stack.clear()

        top = self._undo_stack[-1] if self._undo_stack else None
        if top is not None and now - top["time"] <= _MERGE_WINDOW:
            if key is not None and key == top["key"]:
                for name, tiles in explored.items():
                    top["explored"].setdefault(name, set()).update(tiles)
                top["time"] = now
                return

        self._undo_stack.append(
            {
                "action": action,
                "label": _describe_intent(intent),
                "state": before,
                "explored": explored,
                "key": key,
                "time": now,
            }
        )
        del self._undo_stack[:-UNDO_LIMIT]

    def _patch_history_identity(self, name, color, icon, portrait_source):
        """A player's claimed identity is outside the history: write it into
        every stored state so that no undo or redo takes it away."""
        for step in self._undo_stack + self._redo_stack:
            for d in step["state"]["combatants"]:
                if d.get("name") == name:
                    d["color"] = color
                    d["icon"] = icon
                    d["portrait_source"] = portrait_source

    def _history_event(self, kind: str, label) -> dict:
        return {
            "type": "event",
            "action": "history_applied",
            "kind": kind,  # "undo" | "redo"
            "label": label,  # None → there was nothing to undo / redo
            "can_undo": bool(self._undo_stack),
            "can_redo": bool(self._redo_stack),
        }

    def _undo(self) -> list[dict]:
        if not self._undo_stack:
            return [self._history_event("undo", None)]
        step = self._undo_stack.pop()
        current = self._history_state()
        self._restore_history_state(step["state"])
        # Fog: take back the tiles this step revealed, except those that are
        # in sight from the restored state anyway.
        for name, tiles in step["explored"].items():
            if name in self.explored_tiles:
                self.explored_tiles[name] -= tiles
        self._refresh_explored()
        forget = {}
        for name, tiles in step["explored"].items():
            gone = tiles - self.explored_tiles.get(name, set())
            if gone:
                forget[name] = [list(t) for t in sorted(gone)]
                # ...and with the tiles, what was seen of the doors on them
                known = self.known_doors.get(name, {})
                for col, row in gone:
                    known.pop((row, col), None)
        self._redo_stack.append({**step, "state": current})
        if self._undo_stack:
            self._undo_stack[-1]["time"] = float("-inf")  # closed: never merged into
        snapshot = self.get_snapshot()
        snapshot["state"]["forget_tiles"] = forget
        return [snapshot, self._history_event("undo", step["label"])]

    def _redo(self) -> list[dict]:
        if not self._redo_stack:
            return [self._history_event("redo", None)]
        step = self._redo_stack.pop()
        current = self._history_state()
        self._restore_history_state(step["state"])
        explored_events = self._refresh_explored()
        self._undo_stack.append(
            {
                **step,
                "state": current,
                "explored": _explored_in(explored_events),
                "time": float("-inf"),  # closed: never merged into
            }
        )
        return [
            self.get_snapshot(),
            *explored_events,
            self._history_event("redo", step["label"]),
        ]

    # ------------------------------------------------------------------
    # Intent processing — the single entry point for all state changes
    # ------------------------------------------------------------------

    def process_intent(self, intent: dict) -> list[dict]:
        """Apply a validated intent and return the resulting raw event list.

        This is the single point of truth for all state mutations.  Callers
        should normally use ``submit()`` rather than calling this directly, as
        ``submit()`` handles sequence-stamping and subscriber notification.

        Around the intent itself (``_apply_intent``) it keeps the explored
        tiles and the undo history up to date.

        Args:
            intent: A validated intent dict with at minimum an ``"action"`` key.

        Returns:
            A list of raw event/snapshot dicts (no ``seq`` stamps yet).
        """
        # Whatever the intent was, a player whose character now sees
        # something else is sent the new view.
        events = self._handle_intent(intent)
        self._note_selections(events)
        return events + self._view_events()

    def _handle_intent(self, intent: dict) -> list[dict]:
        """process_intent() without the views: the intent, its undo step,
        the fog record."""
        action = intent.get("action")
        if action == "undo":
            return self._undo()
        if action == "redo":
            return self._redo()

        undoable = action in UNDOABLE_ACTIONS
        before = self._history_state() if undoable else None
        is_aoe = action in ("aoe_add", "aoe_update", "aoe_remove")
        zones_before = zone_signature(self.aoe_areas) if is_aoe else None
        carried_before = self._carried_light_signature()
        events = self._apply_intent(intent)
        # An AoE matters to sight only if it changed the Darkness or the
        # Magical Light in effect.  A token that carries a light changes what
        # everybody sees when it moves, appears or goes.
        if (
            action in _SIGHT_ACTIONS
            or (is_aoe and zone_signature(self.aoe_areas) != zones_before)
            or self._carried_light_signature() != carried_before
        ):
            events = events + self._refresh_explored()

        if undoable:
            self._record_step(intent, before, events)
        elif action in ("load", "load_map") and events:
            self._clear_history()  # a different session: nothing to go back to
        elif action == "claim_identity":
            for event in events:
                if event.get("action") == "identity_claimed":
                    self._patch_history_identity(
                        event["name"],
                        event["color"],
                        event["icon"],
                        event["portrait_source"],
                    )
        return events

    def _apply_intent(self, intent: dict) -> list[dict]:
        """Mutate the state for one intent and return its raw events.
        Called only by ``process_intent()``."""
        action = intent.get("action")

        # --- Selection ---
        if action == "select":
            name = intent.get("name")
            if self._get(name):
                event = {"type": "event", "action": "selection_changed", "name": name}
                if "selector" in intent:
                    event["selector"] = intent["selector"]
                    event["color"] = intent.get("color", "white")
                return [event]
            return []

        if action == "clear_selection":
            event = {"type": "event", "action": "selection_cleared"}
            if "selector" in intent:
                event["selector"] = intent["selector"]
            return [event]

        # --- Turn ---
        if action == "advance_turn":
            self._next()
            active = self.get_active()
            events = [
                {
                    "type": "event",
                    "action": "turn_advanced",
                    "active": active.name if active else None,
                    "turn": self.turn,
                }
            ]
            current_init = active.initiative if active else 0
            for c in self.combatants:
                if not c.condition_timers:
                    continue
                expired = []
                for cond, timing in list(c.condition_timers.items()):
                    exp_round, exp_init = timing
                    if self.turn > exp_round or (
                        self.turn == exp_round and current_init <= exp_init
                    ):
                        expired.append(cond)
                if expired:
                    for cond in expired:
                        c.conditions = [x for x in c.conditions if x != cond]
                        del c.condition_timers[cond]
                    events.append(
                        {
                            "type": "event",
                            "action": "combatant_updated",
                            "combatant": c.to_dict(),
                        }
                    )
            return events

        if action == "retreat_turn":
            self._previous()
            active = self.get_active()
            return [
                {
                    "type": "event",
                    "action": "turn_advanced",
                    "active": active.name if active else None,
                    "turn": self.turn,
                }
            ]

        # --- HP ---
        if action == "apply_damage":
            c = self._get(intent.get("name"))
            if c:
                self._apply_damage(c, intent.get("amount", 0))
                return [
                    {
                        "type": "event",
                        "action": "combatant_updated",
                        "combatant": c.to_dict(),
                    }
                ]
            return []

        if action == "apply_heal":
            c = self._get(intent.get("name"))
            if c:
                self._apply_heal(c, intent.get("amount", 0))
                return [
                    {
                        "type": "event",
                        "action": "combatant_updated",
                        "combatant": c.to_dict(),
                    }
                ]
            return []

        # --- Combatant list ---
        if action == "add_combatant":
            c = Combatant.from_dict(intent.get("combatant", {}))
            self.combatants.append(c)
            self._sort()
            return [
                {"type": "event", "action": "combatant_added", "combatant": c.to_dict()}
            ]

        if action == "duplicate_combatant":
            source = self._get(intent.get("name"))
            if not source:
                return []
            # A fresh copy of the creature, not of its current condition: full
            # HP, no conditions, not yet on the map.  Never a PC: a player's
            # identity (colour, portrait) belongs to one combatant only.
            data = source.to_dict()
            data.update(
                name=self._copy_name(source.name),
                hp=source.hp if source.max_hp is None else source.max_hp,
                temp_hp=0,
                conditions=[],
                condition_timers={},
                pos=None,
                is_pc=False,
                color=None,
                portrait_source=None,
            )
            c = Combatant.from_dict(data)
            self.combatants.append(c)
            self._sort()
            return [
                {"type": "event", "action": "combatant_added", "combatant": c.to_dict()}
            ]

        if action == "update_combatant":
            c = self._get(intent.get("name"))
            if c:
                fields = intent.get("fields", {})
                initiative_changed = (
                    "initiative" in fields and fields["initiative"] != c.initiative
                )
                for key, value in fields.items():
                    if key == "sight_radius":
                        value = normalize_sight_radius(value)
                    elif key == "temp_hp":
                        value = normalize_temp_hp(value)
                    elif key == "darkvision":
                        value = bool(value)
                    elif key == "true_sight_radius":
                        value = normalize_true_sight_radius(value)
                    elif key == "carried_light":
                        value = normalize_carried_light(value)
                    if hasattr(c, key):
                        setattr(c, key, value)
                if "Dead" in c.conditions:
                    c.conditions = ["Dead"]
                    c.condition_timers = {}
                if initiative_changed:
                    self._sort()
                    return [self.get_snapshot()]
                return [
                    {
                        "type": "event",
                        "action": "combatant_updated",
                        "combatant": c.to_dict(),
                    }
                ]
            return []

        if action == "delete_combatant":
            name = intent.get("name")
            for i, c in enumerate(self.combatants):
                if c.name == name:
                    self.combatants.pop(i)
                    if not self.combatants:
                        self.active_index = 0
                    elif i == self.active_index:
                        self.active_index = min(
                            self.active_index, len(self.combatants) - 1
                        )
                    elif i < self.active_index:
                        self.active_index -= 1
                    return [
                        {"type": "event", "action": "combatant_removed", "name": name}
                    ]
            return []

        if action in ("move_up", "move_down"):
            name = intent.get("name")
            i = next(
                (idx for idx, c in enumerate(self.combatants) if c.name == name), None
            )
            if i is None:
                return []
            j = i - 1 if action == "move_up" else i + 1
            if j < 0 or j >= len(self.combatants):
                return []
            if self.combatants[i].initiative != self.combatants[j].initiative:
                return []
            self.combatants[i], self.combatants[j] = (
                self.combatants[j],
                self.combatants[i],
            )
            if self.active_index == i:
                self.active_index = j
            elif self.active_index == j:
                self.active_index = i
            return [self.get_snapshot()]

        # --- Map: tokens ---
        if action == "place_token":
            name, pos = intent.get("name"), intent.get("pos")
            c = self._get(name)
            if c:
                c.pos = pos
                events = [
                    {
                        "type": "event",
                        "action": "token_placed",
                        "name": name,
                        "pos": pos,
                    }
                ]
                events += self._update_explored(name, pos)
                return events
            return []

        if action == "move_token":
            name, pos = intent.get("name"), intent.get("pos")
            c = self._get(name)
            if c:
                c.pos = pos
                events = [
                    {"type": "event", "action": "token_moved", "name": name, "pos": pos}
                ]
                events += self._update_explored(name, pos)
                return events
            return []

        # --- Map: doors ---
        if action == "toggle_door":
            x, y, tile_type = (
                intent.get("x"),
                intent.get("y"),
                intent.get("tile_type", 3),
            )
            key = (y, x)
            if tile_type == 4:
                states = self.iron_door_states
            elif tile_type == 5:
                states = self.secret_door_states
            elif tile_type == 6:
                states = self.trap_states
            else:
                states = self.door_states
            new = "open" if states.get(key, "closed") == "closed" else "closed"
            states[key] = new
            return [
                {
                    "type": "event",
                    "action": "door_toggled",
                    "x": x,
                    "y": y,
                    "tile_type": tile_type,
                    "state": new,
                }
            ]

        # --- Player management ---
        if action == "set_player_lock":
            name = intent.get("name")
            lock_type = intent.get("lock_type", "move")  # "select" or "move"
            locked = bool(intent.get("locked", False))
            if lock_type == "select":
                self.player_selection_locks[name] = locked
                events = [
                    {
                        "type": "event",
                        "action": "player_lock_changed",
                        "name": name,
                        "lock_type": "select",
                        "locked": locked,
                    }
                ]
                if not locked:
                    events.append(
                        {
                            "type": "event",
                            "action": "selection_cleared",
                            "selector": name,
                        }
                    )
                    self.tile_highlights = [
                        h for h in self.tile_highlights if h["owner"] != name
                    ]
                    events.append(
                        {
                            "type": "event",
                            "action": "highlights_changed",
                            "highlights": list(self.tile_highlights),
                        }
                    )
                return events
            elif lock_type == "aoe":
                self.player_aoe_locks[name] = locked
                return [
                    {
                        "type": "event",
                        "action": "player_lock_changed",
                        "name": name,
                        "lock_type": "aoe",
                        "locked": locked,
                    }
                ]
            else:
                self.player_move_locks[name] = locked
                return [
                    {
                        "type": "event",
                        "action": "player_lock_changed",
                        "name": name,
                        "lock_type": "move",
                        "locked": locked,
                    }
                ]

        if action == "player_connected":
            name = intent.get("name")
            color = intent.get("color", "white")
            # Prefer the previously-claimed color stored on the combatant (reconnect case)
            for c in self.combatants:
                if c.name == name and c.color:
                    color = c.color
                    print(f"[DungeonPy] Player '{name}' reconnected — restoring identity: chosen color: {color}, portrait: {c.portrait_source or 'unknown'}")
                    break
            self.player_selection_locks.setdefault(name, False)
            self.player_move_locks.setdefault(name, False)
            self.player_aoe_locks.setdefault(name, False)
            return [
                {
                    "type": "event",
                    "action": "player_connected",
                    "name": name,
                    "color": color,
                }
            ]

        if action == "player_disconnected":
            name = intent.get("name")
            self.player_selection_locks.pop(name, None)
            self.player_move_locks.pop(name, None)
            self.player_aoe_locks.pop(name, None)
            return [{"type": "event", "action": "player_disconnected", "name": name}]

        if action == "claim_identity":
            name = intent.get("name")
            color = intent.get("color")
            icon = intent.get("icon")
            portrait_source = intent.get("portrait_source")

            combatant = next((c for c in self.combatants if c.name == name), None)
            if combatant is None:
                return [{"type": "error", "reason": f"No combatant named '{name}' in this session."}]

            # Uniqueness checks are scoped to PCs only — NPCs may legitimately share icons/portraits
            other_pcs = [c for c in self.combatants if c.name != name and c.is_pc]

            if any(c.color and c.color.lower() == color.lower() for c in other_pcs):
                return [{"type": "error", "reason": f"Color {color} is already taken."}]

            if any(c.portrait_source and c.portrait_source == portrait_source for c in other_pcs):
                return [{"type": "error", "reason": f"Portrait '{portrait_source}' is already taken."}]

            if any(c.icon and c.icon == icon for c in other_pcs):
                return [{"type": "error", "reason": f"Icon name '{icon}' is already in use."}]

            combatant.color = color
            combatant.icon = icon
            combatant.portrait_source = portrait_source
            return [{"type": "event", "action": "identity_claimed",
                     "name": name, "color": color, "icon": icon, "portrait_source": portrait_source}]

        # --- Map lifecycle ---
        if action == "load_map":
            path = intent.get("path")
            if not path or not os.path.isfile(path):
                return []
            path = os.path.abspath(path)
            self.map_path = path
            self.map_grid = _load_map_grid(path)
            # Keep PCs only, reset their state for the new map
            self.combatants = [c for c in self.combatants if c.is_pc]
            for c in self.combatants:
                c.initiative = 1
                c.pos = None
            self.active_index = 0
            self.turn = 1
            self.door_states = {}
            self.iron_door_states = {}
            self.secret_door_states = {}
            self.trap_states = {}
            self.known_doors = {}  # a new map: nothing is known of its doors
            self.tile_highlights = []
            self.map_objects = []
            self.light_sources = []
            self.aoe_areas = []
            self.explored_tiles = {}
            self.map_lit = False  # a new map starts dark; the DM lights it
            self.map_visible = True  # auto-open so DM can place tokens
            return [
                {"type": "event", "action": "map_loaded", "path": path},
                self.get_snapshot(),
            ]

        if action == "set_map_visible":
            visible = bool(intent.get("visible", False))
            self.map_visible = visible
            return [
                {
                    "type": "event",
                    "action": "map_visibility_changed",
                    "visible": visible,
                }
            ]

        # --- Tile highlights ---
        if action == "highlight_tile":
            pos = intent.get("pos")
            color = intent.get("color", "gold")
            owner = intent.get("owner", "DM")
            existing = next(
                (
                    h
                    for h in self.tile_highlights
                    if h["pos"] == pos and h["owner"] == owner
                ),
                None,
            )
            if existing:
                self.tile_highlights.remove(existing)
            else:
                self.tile_highlights.append(
                    {"pos": pos, "color": color, "owner": owner}
                )
            return [
                {
                    "type": "event",
                    "action": "highlights_changed",
                    "highlights": list(self.tile_highlights),
                }
            ]

        if action == "clear_highlights":
            owner = intent.get("owner", "DM")
            self.tile_highlights = [
                h for h in self.tile_highlights if h["owner"] != owner
            ]
            return [
                {
                    "type": "event",
                    "action": "highlights_changed",
                    "highlights": list(self.tile_highlights),
                }
            ]

        if action == "add_map_object":
            pos = intent.get("pos")
            icon = intent.get("icon")
            width = max(1, int(intent.get("width", intent.get("size", 1))))
            height = max(1, int(intent.get("height", intent.get("size", 1))))
            if pos and icon:
                obj = {"pos": pos, "icon": icon, "width": width, "height": height}
                self.map_objects.append(obj)
                return [{"type": "event", "action": "map_object_added", "object": obj}]
            return []

        if action == "remove_map_object":
            pos = intent.get("pos")  # top-left corner of the object to remove
            before = len(self.map_objects)
            self.map_objects = [o for o in self.map_objects if o["pos"] != pos]
            if len(self.map_objects) < before:
                return [{"type": "event", "action": "map_object_removed", "pos": pos}]
            return []

        if action == "add_light_source":
            pos = intent.get("pos")
            radius = max(1, int(intent.get("radius", 4)))
            color = intent.get("color", "warm")
            alpha = max(0, min(255, int(intent.get("alpha", 60))))
            if pos:
                ls = {"pos": pos, "radius": radius, "color": color, "alpha": alpha}
                self.light_sources.append(ls)
                return [{"type": "event", "action": "light_source_added", "light": ls}]
            return []

        if action == "move_light_source":
            # One step, and the light is never absent in between (a remove
            # followed by an add would make the players' view flicker).
            pos, to = intent.get("pos"), intent.get("to")
            try:
                to = [int(to[0]), int(to[1])]
            except (TypeError, ValueError, IndexError):
                return []
            if self.map_grid and not (
                0 <= to[1] < len(self.map_grid) and 0 <= to[0] < len(self.map_grid[0])
            ):
                return []  # off the map
            ls = next((s for s in self.light_sources if s["pos"] == pos), None)
            if ls is None or to == list(pos):
                return []
            ls["pos"] = to
            return [
                {"type": "event", "action": "light_source_moved", "pos": pos, "to": to}
            ]

        if action == "set_light_source_on":
            # Like remove_light_source, it acts on every light on that tile.
            pos, on = intent.get("pos"), bool(intent.get("on"))
            changed = False
            for ls in self.light_sources:
                if ls["pos"] == pos and bool(ls.get("off")) == on:
                    if on:
                        ls.pop("off", None)
                    else:
                        ls["off"] = True
                    changed = True
            if not changed:
                return []
            return [
                {"type": "event", "action": "light_source_switched", "pos": pos, "on": on}
            ]

        if action == "remove_light_source":
            pos = intent.get("pos")
            before = len(self.light_sources)
            self.light_sources = [ls for ls in self.light_sources if ls["pos"] != pos]
            if len(self.light_sources) < before:
                return [{"type": "event", "action": "light_source_removed", "pos": pos}]
            return []

        if action == "aoe_add":
            self._aoe_id_seq += 1
            aoe = {
                "id": self._aoe_id_seq,
                "shape": intent.get("shape", "sphere"),
                "anchor": intent["anchor"],
                "size": max(1, int(intent.get("size", 3))),
                "angle": float(intent.get("angle", 0)),
                "aperture": float(intent.get("aperture", 53)),
                "color": intent.get("color", "red"),
                "owner": intent.get("owner"),  # None = DM, str = player name
                "hidden": bool(intent.get("hidden", False)),
            }
            self.aoe_areas.append(aoe)
            return [{"type": "event", "action": "aoe_added", "aoe": aoe}]

        if action == "aoe_update":
            # Move, rotate or show/hide an AoE in one step: it keeps its id
            # and is never absent in between (a Darkness zone that vanished
            # for a moment would show the players what it hides).
            aoe = next(
                (a for a in self.aoe_areas if a["id"] == intent.get("id")), None
            )
            if aoe is None:
                return []
            fields = intent.get("fields", {})
            if "anchor" in fields:
                anchor = fields["anchor"]
                aoe["anchor"] = [float(anchor[0]), float(anchor[1])]
            if "angle" in fields:
                aoe["angle"] = float(fields["angle"])
            if "hidden" in fields:
                aoe["hidden"] = bool(fields["hidden"])
            return [{"type": "event", "action": "aoe_updated", "aoe": dict(aoe)}]

        if action == "aoe_remove":
            aoe_id = intent.get("id")
            before = len(self.aoe_areas)
            self.aoe_areas = [a for a in self.aoe_areas if a["id"] != aoe_id]
            if len(self.aoe_areas) < before:
                return [{"type": "event", "action": "aoe_removed", "id": aoe_id}]
            return []

        if action == "recenter_all":
            pos = intent.get("pos")
            if pos:
                return [{"type": "event", "action": "recenter_all", "pos": pos}]
            return []

        if action == "set_map_lit":
            self.map_lit = bool(intent.get("lit", False))
            return [
                {"type": "event", "action": "map_lit_changed", "lit": self.map_lit}
            ]

        if action == "set_visibility_radius":
            r = int(intent.get("radius", 10))
            r = max(SIGHT_RADIUS_MIN, min(r, SIGHT_RADIUS_MAX))
            self.visibility_radius = r
            return [
                {"type": "event", "action": "visibility_radius_changed", "radius": r}
            ]

        # --- Chat ---
        if action == "chat_message":
            text = intent.get("text", "").strip()
            if not text:
                return []
            sender, to = intent.get("from", "DM"), intent.get("to")
            # The conversation it belongs to: the player written to, or the
            # player who wrote (the bridge stamps "from" on a player's message).
            player = to if to else (sender if sender != "DM" else None)
            if isinstance(player, str) and player:
                log = self.chat_log.setdefault(player, [])
                log.append({"from": sender, "text": text})
                del log[:-CHAT_LOG_LIMIT]
            return [
                {
                    "type": "event",
                    "action": "chat_message",
                    "from": sender,
                    "to": to,
                    "text": text,
                }
            ]

        # --- Dice ---
        if action == "dice_roll":
            # The server rolls, never the client: a throw is as authoritative
            # as any other state change, and every viewer gets the same values.
            results = roll_dice(normalize_counts(intent.get("counts")))
            if not results:
                return []
            return [
                {
                    "type": "event",
                    "action": "dice_rolled",
                    "from": intent.get("from", "DM"),
                    "color": intent.get("color", "gold"),
                    "results": [[sides, values] for sides, values in results],
                }
            ]

        # --- Persistence ---
        if action == "save":
            path = intent.get("path")
            if path:
                self.save_to_file(path)
            return []

        if action == "load":
            path = intent.get("path")
            explored = []
            if path:
                self.load_from_file(path)
                # The save's record of what each character has seen may be
                # older than what it sees now (a save edited by hand, or made
                # under other sight rules): bring it up to date at once, as
                # the players' maps will on their first frame.
                explored = self._refresh_explored()
            return [self.get_snapshot()] + explored

        return []  # unknown intent — ignored
