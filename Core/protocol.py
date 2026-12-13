"""
DungeonPy wire protocol — schema definitions and message factories.

Intent  (client → server): {"action": "...", ...fields, "client_req_id": optional}
Event   (server → client): {"type": "event",    "action": "...", "seq": int, ...fields}
Snapshot(server → client): {"type": "snapshot", "seq": int, "state": {...}}
Error   (server → client): {"type": "error",    "seq": int, "reason": str, "client_req_id": optional}
"""

# ---------------------------------------------------------------------------
# Intent schema
# Each key is a valid action name; value is the list of required fields.
# ---------------------------------------------------------------------------

INTENTS: dict[str, list[str]] = {
    "add_combatant": ["combatant"],
    "duplicate_combatant": ["name"],  # DM only — fresh, unplaced copy; server names it
    "update_combatant": ["name", "fields"],
    "delete_combatant": ["name"],
    "move_up": ["name"],
    "move_down": ["name"],
    "apply_damage": ["name", "amount"],
    "apply_heal": ["name", "amount"],
    "advance_turn": [],
    "retreat_turn": [],
    "undo": [],  # DM only — go back one step in the server's history
    "redo": [],  # DM only — re-apply the step last undone
    "select": ["name"],
    "clear_selection": [],
    "place_token": ["name", "pos"],
    "move_token": ["name", "pos"],
    "toggle_door": ["x", "y"],
    "save": ["path"],
    "load": ["path"],
    "set_player_lock": ["name", "lock_type", "locked"],
    "player_connected": ["name"],
    "player_disconnected": ["name"],
    "load_map": ["path"],
    "set_map_visible": ["visible"],
    "chat_message": ["text"],
    # counts: {sides: n}.  The server rolls; from/color injected by bridge for players.
    "dice_roll": ["counts"],
    "highlight_tile": ["pos"],  # color/owner injected by bridge for players
    "clear_highlights": ["owner"],
    "recenter_all": ["pos"],  # DM only — broadcast view recenter to all players
    "set_visibility_radius": ["radius"],  # DM only
    "set_map_lit": ["lit"],  # DM only — True: daylight, False: only lit tiles are seen
    "add_map_object": ["pos", "icon", "width", "height"],  # DM only
    "remove_map_object": ["pos"],  # DM only — pos is the object's top-left
    "add_light_source": ["pos", "radius", "color"],  # DM only
    "remove_light_source": ["pos"],  # DM only
    "move_light_source": ["pos", "to"],  # DM only — the light at pos goes to tile "to"
    "set_light_source_on": ["pos", "on"],  # DM only — light the lights at pos, or put them out
    "aoe_add": ["anchor", "shape", "size", "angle", "aperture", "color"],  # DM only
    # Move / rotate / show or hide: fields may hold anchor, angle, hidden.
    "aoe_update": ["id", "fields"],
    "aoe_remove": ["id"],  # DM only
    # Sent once by a player on connect to claim their color, icon, and portrait source.
    # Server rejects if color or portrait_source is already taken by another combatant,
    # or if the icon filename already exists in Assets/Combatants/.
    "claim_identity": ["name", "color", "icon", "portrait_source"],
}


def validate_intent(intent: dict) -> tuple[bool, str | None]:
    """Return (True, None) if the intent is valid, else (False, reason)."""
    if not isinstance(intent, dict):
        return False, "intent must be a dict"

    action = intent.get("action")
    if action is None:
        return False, "missing 'action' field"

    if action not in INTENTS:
        return False, f"unknown action '{action}'"

    for field in INTENTS[action]:
        if field not in intent:
            return False, f"action '{action}' requires field '{field}'"

    return True, None


# ---------------------------------------------------------------------------
# A character's view, on the wire
# ---------------------------------------------------------------------------
# What a character sees right now is worked out by the DM's server and sent
# to that player only ("view_updated" events, and "view" in a snapshot made
# for that player).  In memory a view is
#     {"visible": frozenset of (col, row), "dark_seen": frozenset of (col, row),
#      "levels": {(col, row): light level}}
# (see GameServer.view_of).  On the wire the tiles are flat lists of numbers,
# and only the light levels below 1 are listed: a tile in sight that is not
# listed is fully lit.

EMPTY_VIEW = {"visible": frozenset(), "dark_seen": frozenset(), "levels": {}}


def encode_view(view: dict) -> dict:
    """A view as JSON-compatible lists."""
    levels = view["levels"]
    dim = []
    for tile in sorted(view["visible"]):
        level = levels.get(tile, 1.0)
        if level < 1.0:
            dim += [tile[0], tile[1], round(level, 3)]
    return {
        "visible": [v for tile in sorted(view["visible"]) for v in tile],
        "dim": dim,
        "dark_seen": [v for tile in sorted(view["dark_seen"]) for v in tile],
    }


def decode_view(data) -> dict:
    """The reverse of ``encode_view()``.  Junk decodes to an empty view."""
    try:
        flat = data["visible"]
        visible = frozenset(zip(flat[0::2], flat[1::2]))
        dark = data.get("dark_seen", [])
        dark_seen = frozenset(zip(dark[0::2], dark[1::2]))
        levels = dict.fromkeys(visible, 1.0)
        dim = data.get("dim", [])
        for col, row, level in zip(dim[0::3], dim[1::3], dim[2::3]):
            if (col, row) in levels:
                levels[(col, row)] = float(level)
    except (TypeError, KeyError, ValueError, AttributeError):
        return dict(EMPTY_VIEW)
    return {"visible": visible, "dark_seen": dark_seen, "levels": levels}


# ---------------------------------------------------------------------------
# Message factories
# ---------------------------------------------------------------------------


def make_event(action: str, seq: int, client_req_id=None, **fields) -> dict:
    """Build a server-to-client event message."""
    msg = {"type": "event", "action": action, "seq": seq}
    if client_req_id is not None:
        msg["client_req_id"] = client_req_id
    msg.update(fields)
    return msg


def make_snapshot(state: dict, seq: int, client_req_id=None) -> dict:
    """Build a full-state snapshot message."""
    msg = {"type": "snapshot", "seq": seq, "state": state}
    if client_req_id is not None:
        msg["client_req_id"] = client_req_id
    return msg


def make_error(reason: str, seq: int, client_req_id=None) -> dict:
    """Build an error message."""
    msg = {"type": "error", "seq": seq, "reason": reason}
    if client_req_id is not None:
        msg["client_req_id"] = client_req_id
    return msg
