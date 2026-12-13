"""
los.py — Line-of-sight computation for DungeonPy.

compute_los(map_grid, pos, radius, door_states, iron_door_states, secret_door_states)
    → set of (col, row) tuples the origin can see.

Algorithm:
  Pass 1 — standard Bresenham LOS for every tile within the circular radius.
  Pass 2 — reveal opaque boundary tiles (walls, closed doors) that have at
            least one visible transparent (floor/trap) neighbour.  This fixes
            Bresenham corner-clipping that can hide nearby room walls, and also
            extends wall visibility up to WALL_BONUS tiles beyond the radius so
            that room boundaries never disappear just past the sight circle.
            Because pass 2 only ever adds opaque tiles it cannot cause
            see-through artefacts.

Tile opacity rules  (must match draw_map numbering):
  0  void/outside — opaque
  1  floor        — transparent
  2  wall         — opaque
  3  wooden door  — opaque when closed, transparent when open
  4  iron door    — opaque when closed, transparent when open
  5  secret door  — opaque when closed, transparent when open
  6  trap         — transparent (floor-like)
"""

import math

WALL_BONUS = 4  # extra tiles of radius granted to opaque boundary tiles

# Light spill: within its radius a light also reaches tiles in the shadow of
# an obstacle, a little.  Each step away from a tile the light reaches gets
# LIGHT_SPILL_SHARE of that tile's level, for LIGHT_SPILL_STEPS steps (0 = no
# spill: hard shadows).  It never goes through a wall, a shut door or
# Darkness, and never beyond the light's radius.
LIGHT_SPILL_STEPS = 2
LIGHT_SPILL_SHARE = 0.5

# The eight tiles around one (corners included: a room's corner wall has
# no floor beside it except diagonally).
_AROUND = tuple(
    (dc, dr) for dc in (-1, 0, 1) for dr in (-1, 0, 1) if (dc, dr) != (0, 0)
)
# The same eight, the four that share an edge first.
_AROUND_EDGES_FIRST = tuple(sorted(_AROUND, key=lambda d: abs(d[0]) + abs(d[1])))


def compute_los(
    map_grid,
    pos,
    radius,
    door_states=None,
    iron_door_states=None,
    secret_door_states=None,
    blocked=None,
):
    """
    Return a set of (col, row) tiles visible from *pos* within *radius*.

    Parameters
    ----------
    map_grid : list[list[int]]
        2-D tile grid, row-major (map_grid[row][col]).
    pos : (int, int)
        (col, row) of the viewer.
    radius : int
        Maximum sight distance in tiles (floor tiles beyond this are hidden).
    door_states / iron_door_states / secret_door_states : dict | None
        {(row, col): "open"|"closed"} — current door states.
    blocked : set | None
        Extra (col, row) tiles that stop sight like a wall, whatever their
        type (magical Darkness).  As with a wall, the first one a line meets
        is in the result; nothing behind it is.
    """
    if not map_grid or radius <= 0:
        return set()

    n_rows = len(map_grid)
    n_cols = len(map_grid[0]) if n_rows else 0
    ox, oy = pos
    is_opaque = _opacity(
        map_grid, door_states, iron_door_states, secret_door_states, blocked
    )

    # ------------------------------------------------------------------
    # Pass 1: standard Bresenham LOS within normal radius
    # ------------------------------------------------------------------
    visible = set()
    r2 = radius * radius

    # Offsets are cut to the map: a radius far larger than the map (daylight)
    # must not cost more than the map itself.
    def offsets(reach):
        return (
            range(max(-reach, -ox), min(reach, n_cols - 1 - ox) + 1),
            range(max(-reach, -oy), min(reach, n_rows - 1 - oy) + 1),
        )

    dcs, drs = offsets(radius)
    for dc in dcs:
        for dr in drs:
            if dc * dc + dr * dr > r2:
                continue
            tc, tr = ox + dc, oy + dr
            if _clear_line(ox, oy, tc, tr, is_opaque):
                visible.add((tc, tr))

    # ------------------------------------------------------------------
    # Pass 2: clipping fix — reveal walls/closed-doors within the normal
    # radius whose Bresenham ray was blocked by an adjacent void tile.
    # A wall is revealed if any cardinal floor neighbour is already visible.
    # (Safe: only adds opaque tiles, so no see-through is possible.)
    # ------------------------------------------------------------------
    for dc in dcs:
        for dr in drs:
            if dc * dc + dr * dr > r2:
                continue
            tc, tr = ox + dc, oy + dr
            if (tc, tr) in visible:
                continue
            tile_type = map_grid[tr][tc]
            if tile_type not in (2, 3, 4, 5):
                continue
            if not is_opaque(tc, tr):
                continue  # open door
            for nc, nr in ((tc + 1, tr), (tc - 1, tr), (tc, tr + 1), (tc, tr - 1)):
                if (nc, nr) in visible and not is_opaque(nc, nr):
                    visible.add((tc, tr))
                    break

    # ------------------------------------------------------------------
    # Pass 3: wall-radius bonus — walls/closed-doors beyond the normal
    # radius (up to +WALL_BONUS) that have a clear line of sight.
    # ------------------------------------------------------------------
    r2_wall = (radius + WALL_BONUS) * (radius + WALL_BONUS)

    wall_dcs, wall_drs = offsets(radius + WALL_BONUS)
    for dc in wall_dcs:
        for dr in wall_drs:
            dist2 = dc * dc + dr * dr
            if dist2 <= r2 or dist2 > r2_wall:
                continue
            tc, tr = ox + dc, oy + dr
            if (tc, tr) in visible:
                continue
            tile_type = map_grid[tr][tc]
            if tile_type not in (2, 3, 4, 5):
                continue
            if not is_opaque(tc, tr):
                continue  # open door
            if _clear_line(ox, oy, tc, tr, is_opaque):
                visible.add((tc, tr))

    return visible


def light_level(light: dict, col: int, row: int) -> float:
    """How well *light* lights tile (col, row), walls aside: 1.0 at the light,
    falling steadily to 0.0 at its radius.  The levels of several lights add
    up; a player's map shades a tile by its total (see compute_vision)."""
    lc, lr = light["pos"]
    radius = light.get("radius", 4)
    if radius <= 0:
        return 0.0
    return max(0.0, 1.0 - math.hypot(col - lc, row - lr) / radius)


def extend_with_lights(
    visible,
    map_grid,
    origin,
    light_sources,
    door_states=None,
    iron_door_states=None,
    secret_door_states=None,
    light_door_states=None,
    blocked=None,
    light_blocked=None,
    dark_seen=None,
    levels=None,
    light_zones=(),
):
    """
    Add to *visible* the lit tiles that the viewer at *origin* has a clear
    line to, however far away they are.

    A light reaches every tile it has a straight line to within its radius,
    and spills a little into the shadows beside them (LIGHT_SPILL_STEPS).

    Light extends how far one sees, never around what one sees: a tile lit by
    a light source counts only if nothing stands between the viewer and that
    tile.  Whether the source itself is in sight does not matter.  A lit wall
    is seen from the side the light falls on: when a tile beside it is lit by
    the same light and in sight.  So lit rooms keep their walls, and a wall
    lit from the next room stays dark.

    *door_states* / *iron_door_states* / *secret_door_states* are the door
    states the viewer's lines are tested against.  *light_door_states* is an
    optional ``(doors, iron, secret)`` triple deciding how far each light
    spreads; it defaults to the same states.  (A player's map tests its own
    lines against the doors as it last saw them, and the lights against the
    true states.)

    *blocked* are tiles that stop the viewer's lines (see compute_los).
    *light_blocked* are tiles that swallow light: a source standing on one
    lights nothing, no light passes through them, and they are never lit.
    Both are magical Darkness; they differ only for a viewer who sees through
    it, whose lines are not blocked while the light still is.

    *dark_seen*, if given, is a set that receives the Darkness tiles the
    viewer sees a light fall on: the lit face of a zone, which shows as
    blackness against the light (only for a viewer the Darkness blocks).

    *levels*, if given, is a dict that receives the light level of each tile
    in sight: the sum of light_level() over the lights that reach it (it can
    exceed 1.0).  A tile at the very edge of a light's radius is still seen,
    with a level of 0.

    *light_zones* are Magical Light zones (see aoe.sight_zones): each lights
    a given set of tiles instead of what a point reaches, fading from "pos"
    to "radius" like a light source, and spills like one, except onto its
    "unlit" tiles.  Darkness does not stop one; what it cancelled is already
    taken out of *blocked* / *light_blocked* by the caller.

    Mutates and returns *visible*.
    """
    if not map_grid:
        return visible
    viewer_doors = (door_states, iron_door_states, secret_door_states)
    is_opaque = _opacity(map_grid, *viewer_doors, blocked)
    light_blocked = light_blocked or frozenset()
    light_doors = light_door_states or viewer_doors
    light_opaque = _opacity(map_grid, *light_doors, light_blocked)
    n_cols, n_rows = len(map_grid[0]), len(map_grid)
    ox, oy = origin

    def face_of_darkness(tile):
        """Note a Darkness tile the viewer sees a light fall on."""
        if dark_seen is not None and blocked and tile in blocked:
            if _clear_line(ox, oy, tile[0], tile[1], is_opaque):
                dark_seen.add(tile)

    def see(level_of):
        """Add what the viewer sees of one light, given the level of every
        tile that light reaches."""
        lit = set(level_of)
        lit_walls = []
        for tile in lit:
            if is_opaque(*tile):
                lit_walls.append(tile)
            elif tile in visible or _clear_line(ox, oy, tile[0], tile[1], is_opaque):
                visible.add(tile)
                if levels is not None:
                    levels[tile] = levels.get(tile, 0.0) + level_of[tile]
        # A wall (or shut door) has two sides, and this light falls on one.
        # It is seen only from that side: when a tile beside it is lit by
        # this same light and in the viewer's sight.  Otherwise a wall lit
        # from the next room would glow in a dark one.
        # Its light level is not its own (the far face of the same wall may
        # be much better lit) but that of the lit floor in front of it on the
        # viewer's side: a tile sharing an edge with it if there is one (a
        # corner has only diagonal ones), and of those the nearest the viewer.
        for tc, tr in lit_walls:
            if levels is None and (tc, tr) in visible:
                continue
            face = None  # (diagonal?, distance² to the viewer, level)
            for dc, dr in _AROUND_EDGES_FIRST:
                beside = (tc + dc, tr + dr)
                if beside in lit and beside in visible and not is_opaque(*beside):
                    rank = (
                        bool(dc and dr),
                        (beside[0] - ox) ** 2 + (beside[1] - oy) ** 2,
                    )
                    if face is None or rank < face[:2]:
                        face = (*rank, level_of[beside])
                    if levels is None:
                        break
            if face is not None:
                visible.add((tc, tr))
                if levels is not None:
                    levels[(tc, tr)] = levels.get((tc, tr), 0.0) + face[2]

    for light in light_sources:
        lpos = light.get("pos")
        if not lpos or (lpos[0], lpos[1]) in light_blocked:
            continue
        lit = compute_los(
            map_grid, lpos, light.get("radius", 4), *light_doors, blocked=light_blocked
        )
        for tile in lit & light_blocked:  # where this light stops at a zone
            face_of_darkness(tile)
        lit -= light_blocked
        # How well this light lights each tile it reaches: by distance where
        # it has a straight line, weaker where it only spills into a shadow.
        level_of = {tile: light_level(light, *tile) for tile in lit}
        _spill(level_of, light, light_opaque, n_cols, n_rows, light_blocked)
        see(level_of)

    for zone in light_zones:
        level_of = {
            tile: light_level(zone, *tile)
            for tile in zone["tiles"]
            if tile not in light_blocked
        }
        if not level_of:
            continue
        # A zone covers floor only: take in the walls around it, so that they
        # show, and note the Darkness it borders.
        walls = set()
        for col, row in level_of:
            for dc, dr in _AROUND:
                beside = (col + dc, row + dr)
                if beside in level_of:
                    continue
                if not (0 <= beside[0] < n_cols and 0 <= beside[1] < n_rows):
                    continue
                if beside in light_blocked:
                    face_of_darkness(beside)
                elif light_opaque(*beside):
                    walls.add(beside)
        _spill(
            level_of,
            zone,
            light_opaque,
            n_cols,
            n_rows,
            light_blocked | zone.get("unlit", frozenset()),
        )
        for wall in walls:
            level_of.setdefault(wall, 0.0)
        see(level_of)
    return visible


def _spill(level_of, light, is_opaque, n_cols, n_rows, unlit=frozenset()):
    """Let *light* spill into the shadows next to the tiles it reaches.

    *level_of* maps each tile the light reaches to its level, and is extended
    in place: a tile beside a floor tile the light reaches gets
    LIGHT_SPILL_SHARE of that tile's level (of the best-lit one), and so on
    for LIGHT_SPILL_STEPS steps.  Only floor carries the spill further (walls
    receive it, so that a dimly lit corner still shows its wall); a diagonal
    step does not squeeze between two walls; nothing spills beyond the
    light's radius, where it would only lengthen the light.  *is_opaque* is
    the light's own view of walls, doors and Darkness; tiles in *unlit*
    (Darkness) never receive any.
    """
    lc, lr = light["pos"]
    radius = light.get("radius", 4)
    frontier = {t: lvl for t, lvl in level_of.items() if not is_opaque(*t)}
    for _ in range(LIGHT_SPILL_STEPS):
        reached = {}
        for (col, row), level in frontier.items():
            spilled = level * LIGHT_SPILL_SHARE
            if spilled <= 0:
                continue
            for dc, dr in _AROUND:
                tile = (col + dc, row + dr)
                if tile in level_of or tile in unlit:
                    continue
                if spilled <= reached.get(tile, 0.0):
                    continue
                if not (0 <= tile[0] < n_cols and 0 <= tile[1] < n_rows):
                    continue
                if math.hypot(tile[0] - lc, tile[1] - lr) > radius:
                    continue
                if dc and dr and is_opaque(col + dc, row) and is_opaque(col, row + dr):
                    continue  # a closed corner
                reached[tile] = spilled
        level_of.update(reached)
        frontier = {t: lvl for t, lvl in reached.items() if not is_opaque(*t)}


def in_range(origin, tile, radius) -> bool:
    """True if *tile* is within *radius* tiles of *origin*, measured as line
    of sight measures a sight radius."""
    dc, dr = tile[0] - origin[0], tile[1] - origin[1]
    return dc * dc + dr * dr <= radius * radius


def hidden_darkness(darkness, origin, true_sight_radius=0) -> frozenset:
    """The Darkness tiles a viewer at *origin* cannot see through: all of
    them, or with True Sight those beyond its range."""
    if not darkness:
        return frozenset()
    if true_sight_radius <= 0:
        return frozenset(darkness)
    return frozenset(
        tile for tile in darkness if not in_range(origin, tile, true_sight_radius)
    )


def compute_vision(
    map_grid,
    origin,
    radius,
    light_sources=(),
    door_states=None,
    iron_door_states=None,
    secret_door_states=None,
    light_door_states=None,
    darkness=frozenset(),
    true_sight_radius=0,
    levels=None,
    light_zones=(),
):
    """
    Everything a viewer at *origin* sees: line of sight within *radius*, plus
    lit tiles in line beyond it, minus what magical Darkness hides.

    *radius* is how far the viewer sees without the help of light.  With 0
    (a dark map, no Darkvision) only lit tiles are seen: patches of light.

    *true_sight_radius* is the range of the viewer's True Sight (0 = none).
    Within it the viewer sees in the dark as if *radius* reached that far,
    and Darkness is not there for it.  Beyond it the ordinary rules hold.

    Returns ``(visible, dark_seen)``:
      visible   — tiles in sight.  Never a Darkness tile, except those within
                  the True Sight range.
      dark_seen — Darkness tiles the viewer is looking at and cannot see
                  through: the face of a zone (shown as blackness, their
                  content hidden).

    *darkness* is the set of tiles still under Darkness, and *light_zones*
    the Magical Light zones, both after cancelling each other (see
    aoe.sight_zones; a Magical Light zone is a light like any other here).
    Darkness the viewer does not see through (hidden_darkness) blocks sight
    like a wall, and a viewer standing in it sees nothing at all
    (``dark_seen`` is then just its own tile).  For every viewer, Darkness
    swallows light (see extend_with_lights).

    *levels*, if given, is a dict that receives the light level of every tile
    in *visible*: 1.0 for what the viewer sees by its own sight (daylight
    within its radius), otherwise the summed level of the lights reaching it.
    Only the player's map needs it, to shade tiles; what is seen does not
    depend on it.

    The one entry point shared by the player's map and the server's
    explored-tile record; door states as in extend_with_lights.
    """
    origin = (origin[0], origin[1])
    darkness = darkness or frozenset()
    true_sight_radius = max(0, int(true_sight_radius or 0))
    blocked = hidden_darkness(darkness, origin, true_sight_radius)
    if origin in blocked:
        return set(), {origin}
    radius = max(radius, true_sight_radius)
    doors = (door_states, iron_door_states, secret_door_states)
    visible = compute_los(map_grid, origin, radius, *doors, blocked=blocked)
    dark_seen = visible & blocked
    visible -= dark_seen
    if levels is not None:
        for tile in visible:
            levels[tile] = 1.0
    extend_with_lights(
        visible,
        map_grid,
        origin,
        light_sources,
        *doors,
        light_door_states=light_door_states,
        blocked=blocked,
        light_blocked=darkness,
        dark_seen=dark_seen,
        levels=levels,
        light_zones=light_zones,
    )
    return visible, dark_seen


def looked_through(
    map_grid,
    origin,
    visible,
    candidates,
    door_states=None,
    iron_door_states=None,
    secret_door_states=None,
    blocked=None,
) -> set:
    """Of the tiles in *candidates*, those a viewer at *origin* looks over to
    see something: the ones lying on a clear straight line from *origin* to a
    tile in *visible*.

    Used for open doors standing in the dark: the doorway itself is not lit,
    so it is not in sight, but whoever sees the lit room behind it knows the
    door is open.  Door states and *blocked* as for compute_los.
    """
    origin = (origin[0], origin[1])
    pending = set(candidates) - set(visible) - {origin}
    found = set()
    if not pending:
        return found
    is_opaque = _opacity(
        map_grid, door_states, iron_door_states, secret_door_states, blocked
    )
    ox, oy = origin
    for tx, ty in visible:
        lo_c, hi_c = (ox, tx) if ox <= tx else (tx, ox)
        lo_r, hi_r = (oy, ty) if oy <= ty else (ty, oy)
        on_the_way = [
            t for t in pending if lo_c <= t[0] <= hi_c and lo_r <= t[1] <= hi_r
        ]
        if not on_the_way:
            continue
        passed = _tiles_between(ox, oy, tx, ty)
        hits = [t for t in on_the_way if t in passed]
        if hits and not any(is_opaque(c, r) for c, r in passed):
            found.update(hits)
            pending.difference_update(hits)
            if not pending:
                break
    return found


def _tiles_between(x0, y0, x1, y1) -> list:
    """The tiles a sight line from (x0, y0) to (x1, y1) passes over, both ends
    left out: the very walk of _clear_line, which is clear exactly when none
    of these is opaque."""
    tiles = []
    if (x0, y0) == (x1, y1):
        return tiles
    dx, dy = abs(x1 - x0), abs(y1 - y0)
    sx = 1 if x1 > x0 else -1
    sy = 1 if y1 > y0 else -1
    err = dx - dy
    cx, cy = x0, y0
    while True:
        e2 = 2 * err
        if e2 > -dy:
            err -= dy
            cx += sx
        if e2 < dx:
            err += dx
            cy += sy
        if cx == x1 and cy == y1:
            return tiles
        tiles.append((cx, cy))


def _opacity(
    map_grid,
    door_states=None,
    iron_door_states=None,
    secret_door_states=None,
    blocked=None,
):
    """Return ``is_opaque(col, row)`` for *map_grid* with the given door states.

    Outside the map, void and walls block sight; floor and traps never do;
    a door blocks it unless its state is "open" (no state = closed).  Tiles
    in *blocked* block it whatever they are.
    """
    n_rows = len(map_grid)
    n_cols = len(map_grid[0]) if n_rows else 0
    ds = door_states or {}
    ids = iron_door_states or {}
    sds = secret_door_states or {}
    blocked = blocked or frozenset()

    def is_opaque(c, r):
        if (c, r) in blocked:
            return True
        if not (0 <= r < n_rows and 0 <= c < n_cols):
            return True
        t = map_grid[r][c]
        if t == 0:
            return True
        if t in (1, 6):
            return False
        if t == 2:
            return True
        if t == 3:
            return ds.get((r, c), "closed") != "open"
        if t == 4:
            return ids.get((r, c), "closed") != "open"
        if t == 5:
            return sds.get((r, c), "closed") != "open"
        return False

    return is_opaque


def _clear_line(x0, y0, x1, y1, is_opaque):
    """
    Bresenham line walk from (x0,y0) to (x1,y1).
    Returns True if the destination is reachable without hitting an opaque tile.
    The origin tile is never tested; the destination tile IS tested (a wall tile
    is visible — you can see the wall — but blocks further sight).
    """
    dx, dy = abs(x1 - x0), abs(y1 - y0)
    sx = 1 if x1 > x0 else -1
    sy = 1 if y1 > y0 else -1
    err = dx - dy
    cx, cy = x0, y0

    while True:
        e2 = 2 * err
        if e2 > -dy:
            err -= dy
            cx += sx
        if e2 < dx:
            err += dx
            cy += sy
        if cx == x1 and cy == y1:
            return True  # reached destination — always visible
        if is_opaque(cx, cy):
            return False  # path blocked
