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
# What a player's map is sent to draw from
# ---------------------------------------------------------------------------
# The DM's server works out, for each player, everything their map draws
# that depends on the whole map, and sends it to that player only
# ("view_updated" events, and "view" in a snapshot made for that player).
#
# Two structures, both plain dicts that must not be modified once made:
#
# * the *sight* of a character, internal to the server (GameServer.view_of):
#     {"visible": frozenset of (col, row), "dark_seen": frozenset of (col, row),
#      "levels": {(col, row): light level}}
#
# * the *player view* built from it (GameServer.player_view_of), which is what
#   travels and what MapManager draws a player's map from:
#     {"visible":    frozenset of tiles in sight,
#      "levels":     {tile: light level} for those tiles,
#      "dark_shown": frozenset of tiles to paint as solid Darkness,
#      "blind":      True if the character stands in Darkness it cannot see through,
#      "lights":     [(light, tiles)] — each light with a glow in sight:
#                    {"pos", "radius", "color", "alpha"} and the tiles in
#                    sight its glow falls on,
#      "aoes":       [(aoe, tiles)] — each AoE to draw: {"id", "color",
#                    "hidden"} and the tiles to tint}
#   Lights and AoEs with nothing in the player's sight are not in it.
#
# On the wire the tiles are flat lists of numbers, and only the light levels
# below 1 are listed: a tile in sight that is not listed is fully lit.

EMPTY_VIEW = {"visible": frozenset(), "dark_seen": frozenset(), "levels": {}}

EMPTY_PLAYER_VIEW = {
    "visible": frozenset(),
    "levels": {},
    "dark_shown": frozenset(),
    "blind": False,
    "lights": [],
    "aoes": [],
}


def _flat(tiles) -> list:
    return [v for tile in sorted(tiles) for v in tile]


def _tiles(flat) -> frozenset:
    return frozenset(zip(flat[0::2], flat[1::2]))


def encode_view(view: dict) -> dict:
    """A player view as JSON-compatible lists."""
    levels = view["levels"]
    dim = []
    for tile in sorted(view["visible"]):
        level = levels.get(tile, 1.0)
        if level < 1.0:
            dim += [tile[0], tile[1], round(level, 3)]
    return {
        "visible": _flat(view["visible"]),
        "dim": dim,
        "dark_shown": _flat(view.get("dark_shown", ())),
        "blind": bool(view.get("blind", False)),
        "lights": [
            {**light, "tiles": _flat(tiles)} for light, tiles in view.get("lights", ())
        ],
        "aoes": [{**aoe, "tiles": _flat(tiles)} for aoe, tiles in view.get("aoes", ())],
    }


def decode_view(data) -> dict:
    """The reverse of ``encode_view()``.  Junk decodes to an empty view."""
    try:
        visible = _tiles(data["visible"])
        levels = dict.fromkeys(visible, 1.0)
        dim = data.get("dim", [])
        for col, row, level in zip(dim[0::3], dim[1::3], dim[2::3]):
            if (col, row) in levels:
                levels[(col, row)] = float(level)
        lights = [
            ({k: v for k, v in light.items() if k != "tiles"}, _tiles(light["tiles"]))
            for light in data.get("lights", [])
        ]
        aoes = [
            ({k: v for k, v in aoe.items() if k != "tiles"}, _tiles(aoe["tiles"]))
            for aoe in data.get("aoes", [])
        ]
        return {
            "visible": visible,
            "levels": levels,
            "dark_shown": _tiles(data.get("dark_shown", [])),
            "blind": bool(data.get("blind", False)),
            "lights": lights,
            "aoes": aoes,
        }
    except (TypeError, KeyError, ValueError, AttributeError):
        return dict(EMPTY_PLAYER_VIEW)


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
