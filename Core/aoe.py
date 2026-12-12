"""
aoe.py — Areas of effect: which tiles one covers, and the Darkness zone.

Pure logic shared by the map (drawing) and the server (what a character can
see).  An AoE is a dict: ``shape`` ("sphere" | "cone" | "line"), ``anchor``
(float tile coordinates), ``size``, ``angle``, ``aperture``, ``color``,
``owner``, ``hidden``.

``color`` is one of ``AOE_COLOR_NAMES`` — plain colours with no effect on the
game — or one of two zones only the DM can place, which do nothing while they
are hidden from the players:

``DARKNESS``       magical darkness: blocks sight and swallows light.
``MAGICAL_LIGHT``  a light that Darkness cannot stop.  Where the two overlap
                   they cancel each other: those tiles are neither dark nor
                   lit by it.  Elsewhere it lights its tiles like any light.

``sight_zones()`` works out what is left of each after the cancelling; that
is what the vision rule (Core/los.py) is given.
"""

import math

from Core.los import _clear_line

# Plain overlay colours, offered to everyone who may place an AoE.
AOE_COLOR_NAMES = (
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
    "black",
)

# The "colours" of the two zones.  Listed after the colours in the DM's picker.
DARKNESS = "darkness"
MAGICAL_LIGHT = "magical_light"
DM_ONLY_COLORS = (DARKNESS, MAGICAL_LIGHT)
ZONE_LABELS = {
    DARKNESS: "Darkness (blocks sight)",
    MAGICAL_LIGHT: "Magical Light (cancels Darkness)",
}


def aoe_tiles(
    aoe: dict,
    grid_rows: int,
    grid_cols: int,
    map_data=None,
    door_states=None,
    iron_door_states=None,
    secret_door_states=None,
) -> set:
    """Return floor tiles covered by *aoe*, respecting LOS from the anchor.
    Walls and void tiles are never included; closed doors block the effect."""
    ac, ar = aoe["anchor"]
    size = aoe["size"]
    shape = aoe["shape"]
    angle = aoe.get("angle", 0)
    half_ap = aoe.get("aperture", 53) / 2

    # Integer anchor tile used as LOS origin
    origin_c, origin_r = int(ac), int(ar)

    ds = door_states or {}
    ids = iron_door_states or {}
    sds = secret_door_states or {}

    def _is_opaque(c, r):
        if map_data is None:
            return False
        if not (0 <= r < grid_rows and 0 <= c < grid_cols):
            return True
        t = map_data[r][c]
        if t in (1, 6, 16):
            return False  # floor, trap, grass — transparent
        if t == 0:
            return True  # void
        if t == 2:
            return True  # wall
        if t == 3:
            return ds.get((r, c), "closed") != "open"
        if t == 4:
            return ids.get((r, c), "closed") != "open"
        if t == 5:
            return sds.get((r, c), "closed") != "open"
        return False

    tiles = set()
    for r in range(grid_rows):
        for c in range(grid_cols):
            # Only floor-like tiles are affected
            if map_data is not None and map_data[r][c] not in (1, 6, 16):
                continue
            dc = c - ac + 0.5  # vector from anchor to tile centre
            dr = r - ar + 0.5
            dist = math.sqrt(dc * dc + dr * dr)

            # Geometric shape test
            in_shape = False
            if shape == "sphere":
                in_shape = dist <= size + 0.5
            elif shape == "cone":
                if dist <= size + 0.5:
                    ta = math.degrees(math.atan2(dr, dc))
                    diff = (ta - angle + 180) % 360 - 180
                    in_shape = abs(diff) <= half_ap
            elif shape == "line":
                dx_ = math.cos(math.radians(angle))
                dy_ = math.sin(math.radians(angle))
                proj = dc * dx_ + dr * dy_
                perp = abs(dc * (-dy_) + dr * dx_)
                in_shape = 0 <= proj <= size + 0.5 and perp <= 0.5

            if not in_shape:
                continue

            # LOS test: effect can only reach tiles with an unobstructed path
            if map_data is not None and not _clear_line(
                origin_c, origin_r, c, r, _is_opaque
            ):
                continue

            tiles.add((c, r))
    return tiles


def is_active_darkness(aoe: dict) -> bool:
    """True for a Darkness zone that is in effect (not hidden from players)."""
    return aoe.get("color") == DARKNESS and not aoe.get("hidden", False)


def is_active_magical_light(aoe: dict) -> bool:
    """True for a Magical Light zone that is in effect (not hidden)."""
    return aoe.get("color") == MAGICAL_LIGHT and not aoe.get("hidden", False)


def zone_signature(aoe_areas) -> tuple:
    """What the Darkness and Magical Light in effect depend on — cheap to
    compare, so sight needs recomputing only when it changes (ids are left
    out: a zone removed and put back unchanged is the same zone)."""
    return tuple(
        (
            a["color"],
            a["shape"],
            tuple(a["anchor"]),
            a["size"],
            a.get("angle", 0),
            a.get("aperture", 53),
        )
        for a in aoe_areas
        if is_active_darkness(a) or is_active_magical_light(a)
    )


def sight_zones(
    aoe_areas,
    map_grid,
    door_states=None,
    iron_door_states=None,
    secret_door_states=None,
) -> dict:
    """The Darkness and Magical Light in effect, after they cancel each other.

    Returns a dict:
      "darkness"        frozenset of the tiles that are still Darkness
      "darkness_zones"  what is left of each Darkness zone, one set per zone
      "cancelled"       frozenset of the tiles where the two overlapped:
                        plain tiles now, neither dark nor lit by the zone
      "light_zones"     one dict per Magical Light zone, for the vision rule:
                        "tiles" it lights (cancelled ones left out), "pos" and
                        "radius" (its light fades from its anchor to its
                        size, like a light source), "unlit" (= cancelled:
                        its light does not spill there either)
    """
    empty = {
        "darkness": frozenset(),
        "darkness_zones": [],
        "cancelled": frozenset(),
        "light_zones": [],
    }
    if not map_grid:
        return empty
    rows, cols = len(map_grid), len(map_grid[0])
    doors = (door_states, iron_door_states, secret_door_states)
    dark = [
        aoe_tiles(a, rows, cols, map_grid, *doors)
        for a in aoe_areas
        if is_active_darkness(a)
    ]
    magical = [
        (a, aoe_tiles(a, rows, cols, map_grid, *doors))
        for a in aoe_areas
        if is_active_magical_light(a)
    ]
    if not dark and not magical:
        return empty
    all_dark = set().union(*dark) if dark else set()
    all_light = set().union(*(tiles for _a, tiles in magical)) if magical else set()
    cancelled = frozenset(all_dark & all_light)
    return {
        "darkness": frozenset(all_dark - cancelled),
        "darkness_zones": [zone - cancelled for zone in dark],
        "cancelled": cancelled,
        "light_zones": [
            {
                "tiles": tiles - cancelled,
                # the anchor is in tile-corner coordinates; "pos" is in
                # tile-centre ones, like a light source's
                "pos": [a["anchor"][0] - 0.5, a["anchor"][1] - 0.5],
                "radius": a["size"] + 0.5,
                "unlit": cancelled,
            }
            for a, tiles in magical
        ],
    }


def darkness_signature(aoe_areas) -> tuple:
    """What the Darkness in effect depends on — cheap to compare, so the
    tiles need recomputing only when it changes (ids are left out: a zone
    that is removed and put back unchanged is the same darkness)."""
    return tuple(
        (
            a["shape"],
            tuple(a["anchor"]),
            a["size"],
            a.get("angle", 0),
            a.get("aperture", 53),
        )
        for a in aoe_areas
        if is_active_darkness(a)
    )


def darkness_zones(
    aoe_areas,
    map_grid,
    door_states=None,
    iron_door_states=None,
    secret_door_states=None,
) -> list:
    """Tile set of each Darkness zone in effect, one per zone."""
    if not map_grid:
        return []
    rows, cols = len(map_grid), len(map_grid[0])
    return [
        aoe_tiles(
            a, rows, cols, map_grid, door_states, iron_door_states, secret_door_states
        )
        for a in aoe_areas
        if is_active_darkness(a)
    ]


def darkness_tiles(
    aoe_areas,
    map_grid,
    door_states=None,
    iron_door_states=None,
    secret_door_states=None,
) -> frozenset:
    """Every tile covered by a Darkness zone in effect."""
    tiles = set()
    for zone in darkness_zones(
        aoe_areas, map_grid, door_states, iron_door_states, secret_door_states
    ):
        tiles |= zone
    return frozenset(tiles)
