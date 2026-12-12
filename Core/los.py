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

WALL_BONUS = 4  # extra tiles of radius granted to opaque boundary tiles

# The eight tiles around one (corners included: a room's corner wall has
# no floor beside it except diagonally).
_AROUND = tuple(
    (dc, dr) for dc in (-1, 0, 1) for dr in (-1, 0, 1) if (dc, dr) != (0, 0)
)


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

    for dc in range(-radius, radius + 1):
        for dr in range(-radius, radius + 1):
            if dc * dc + dr * dr > r2:
                continue
            tc, tr = ox + dc, oy + dr
            if not (0 <= tr < n_rows and 0 <= tc < n_cols):
                continue
            if _clear_line(ox, oy, tc, tr, is_opaque):
                visible.add((tc, tr))

    # ------------------------------------------------------------------
    # Pass 2: clipping fix — reveal walls/closed-doors within the normal
    # radius whose Bresenham ray was blocked by an adjacent void tile.
    # A wall is revealed if any cardinal floor neighbour is already visible.
    # (Safe: only adds opaque tiles, so no see-through is possible.)
    # ------------------------------------------------------------------
    for dc in range(-radius, radius + 1):
        for dr in range(-radius, radius + 1):
            if dc * dc + dr * dr > r2:
                continue
            tc, tr = ox + dc, oy + dr
            if (tc, tr) in visible:
                continue
            if not (0 <= tr < n_rows and 0 <= tc < n_cols):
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

    for dc in range(-(radius + WALL_BONUS), (radius + WALL_BONUS) + 1):
        for dr in range(-(radius + WALL_BONUS), (radius + WALL_BONUS) + 1):
            dist2 = dc * dc + dr * dr
            if dist2 <= r2 or dist2 > r2_wall:
                continue
            tc, tr = ox + dc, oy + dr
            if (tc, tr) in visible:
                continue
            if not (0 <= tr < n_rows and 0 <= tc < n_cols):
                continue
            tile_type = map_grid[tr][tc]
            if tile_type not in (2, 3, 4, 5):
                continue
            if not is_opaque(tc, tr):
                continue  # open door
            if _clear_line(ox, oy, tc, tr, is_opaque):
                visible.add((tc, tr))

    return visible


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
):
    """
    Add to *visible* the lit tiles that the viewer at *origin* has a clear
    line to, however far away they are.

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

    Mutates and returns *visible*.
    """
    if not map_grid:
        return visible
    viewer_doors = (door_states, iron_door_states, secret_door_states)
    is_opaque = _opacity(map_grid, *viewer_doors, blocked)
    light_blocked = light_blocked or frozenset()
    ox, oy = origin
    for light in light_sources:
        lpos = light.get("pos")
        if not lpos or (lpos[0], lpos[1]) in light_blocked:
            continue
        lit = compute_los(
            map_grid,
            lpos,
            light.get("radius", 4),
            *(light_door_states or viewer_doors),
            blocked=light_blocked,
        )
        if dark_seen is not None and blocked:
            for tile in lit & blocked:  # where this light stops at a zone
                if _clear_line(ox, oy, tile[0], tile[1], is_opaque):
                    dark_seen.add(tile)
        lit -= light_blocked
        lit_walls = []
        for tile in lit:
            if is_opaque(*tile):
                lit_walls.append(tile)
            elif tile not in visible and _clear_line(
                ox, oy, tile[0], tile[1], is_opaque
            ):
                visible.add(tile)
        # A wall (or shut door) has two sides, and this light falls on one.
        # It is seen only from that side: when a tile beside it is lit by
        # this same light and in the viewer's sight.  Otherwise a wall lit
        # from the next room would glow in a dark one.
        for tc, tr in lit_walls:
            if (tc, tr) in visible:
                continue
            for dc, dr in _AROUND:
                beside = (tc + dc, tr + dr)
                if beside in lit and beside in visible and not is_opaque(*beside):
                    visible.add((tc, tr))
                    break
    return visible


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
    true_sight=False,
):
    """
    Everything a viewer at *origin* sees: line of sight within *radius*, plus
    lit tiles in line beyond it, minus what magical Darkness hides.

    *radius* is how far the viewer sees without the help of light.  With 0
    (a dark map, no Darkvision) only lit tiles are seen: patches of light.

    Returns ``(visible, dark_seen)``:
      visible   — tiles in sight.  Never a Darkness tile, unless *true_sight*.
      dark_seen — Darkness tiles the viewer is looking at: the face of a zone
                  (shown as blackness, their content hidden).  Empty with
                  *true_sight*.

    *darkness* is the set of tiles under a Darkness zone in effect.  Without
    *true_sight* it blocks sight like a wall, and a viewer standing in it sees
    nothing at all (``dark_seen`` is then just its own tile).  With or without
    it, Darkness swallows light (see extend_with_lights).

    The one entry point shared by the player's map and the server's
    explored-tile record; door states as in extend_with_lights.
    """
    origin = (origin[0], origin[1])
    darkness = darkness or frozenset()
    blocked = frozenset() if true_sight else darkness
    if origin in blocked:
        return set(), {origin}
    doors = (door_states, iron_door_states, secret_door_states)
    visible = compute_los(map_grid, origin, radius, *doors, blocked=blocked)
    dark_seen = visible & blocked
    visible -= dark_seen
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
    )
    return visible, dark_seen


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
