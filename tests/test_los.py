"""
Tests for Core.los.compute_los — line-of-sight computation.

Grid convention: map_grid[row][col], pos is (col, row).
Tile codes: 0=void (opaque), 1=floor (transparent), 2=wall (opaque),
            3=wooden door, 4=iron door, 5=secret door.
"""

from Core.los import WALL_BONUS, compute_los, extend_with_lights


# ---------------------------------------------------------------------------
# Grids used across multiple tests
# ---------------------------------------------------------------------------

# 5×5 walled room: walls on the border, floor inside.
ROOM = [
    [2, 2, 2, 2, 2],
    [2, 1, 1, 1, 2],
    [2, 1, 1, 1, 2],
    [2, 1, 1, 1, 2],
    [2, 2, 2, 2, 2],
]

# Single-row corridor with a wall in the middle.
# col:  0  1  2  3  4
CORRIDOR_WALL = [[1, 1, 2, 1, 1]]

# Single-row corridor with a wooden door in the middle.
CORRIDOR_DOOR = [[1, 1, 3, 1, 1]]

# Single-row corridor with an iron door in the middle.
CORRIDOR_IRON = [[1, 1, 4, 1, 1]]

# Single-row corridor with a secret door in the middle.
CORRIDOR_SECRET = [[1, 1, 5, 1, 1]]

# Single-row corridor with a void tile (tile 0) in the middle.
CORRIDOR_VOID = [[1, 1, 0, 1, 1]]


# ---------------------------------------------------------------------------
# Edge cases
# ---------------------------------------------------------------------------


def test_empty_grid_returns_empty():
    assert compute_los([], (0, 0), radius=5) == set()


def test_radius_zero_returns_empty():
    assert compute_los(ROOM, (2, 2), radius=0) == set()


def test_radius_negative_returns_empty():
    assert compute_los(ROOM, (2, 2), radius=-1) == set()


def test_origin_always_visible():
    result = compute_los(ROOM, (2, 2), radius=5)
    assert (2, 2) in result


def test_out_of_bounds_tiles_not_returned():
    result = compute_los(ROOM, (2, 2), radius=20)
    rows = len(ROOM)
    cols = len(ROOM[0])
    for col, row in result:
        assert 0 <= row < rows
        assert 0 <= col < cols


# ---------------------------------------------------------------------------
# Basic visibility
# ---------------------------------------------------------------------------


def test_all_floor_tiles_visible_in_small_room():
    result = compute_los(ROOM, (2, 2), radius=5)
    for col in range(1, 4):
        for row in range(1, 4):
            assert (col, row) in result, f"floor tile ({col}, {row}) should be visible"


def test_wall_tile_itself_is_visible():
    # The wall at the edge of the room should be visible from the centre.
    result = compute_los(ROOM, (2, 2), radius=5)
    assert (0, 2) in result  # left wall, same row


def test_radius_limits_range():
    # From (1,1) with radius=1, see-through tiles must lie within the radius.
    # Walls are exempt: they stay visible further out (see the test below).
    result = compute_los(ROOM, (1, 1), radius=1)
    floor = {(col, row) for col, row in result if ROOM[row][col] == 1}
    assert floor == {(1, 1), (2, 1), (1, 2)}


def test_walls_visible_up_to_wall_bonus_beyond_radius():
    # Single-row corridor, viewer at col 0, radius 2, wall at the far end.
    radius = 2
    reach = radius + WALL_BONUS

    # Wall exactly at the bonus limit: visible, but the floor leading to it
    # beyond the radius is not.
    corridor = [[1] * reach + [2]]
    result = compute_los(corridor, (0, 0), radius=radius)
    assert (reach, 0) in result
    assert all((col, 0) not in result for col in range(radius + 1, reach))

    # One tile further and the wall is out of sight.
    corridor = [[1] * (reach + 1) + [2]]
    result = compute_los(corridor, (0, 0), radius=radius)
    assert (reach + 1, 0) not in result


# ---------------------------------------------------------------------------
# Wall blocking
# ---------------------------------------------------------------------------


def test_wall_blocks_sight_beyond_it():
    result = compute_los(CORRIDOR_WALL, (0, 0), radius=10)
    assert (2, 0) in result  # wall tile itself is visible
    assert (3, 0) not in result  # blocked beyond the wall
    assert (4, 0) not in result


def test_void_tile_blocks_sight_beyond_it():
    result = compute_los(CORRIDOR_VOID, (0, 0), radius=10)
    assert (2, 0) in result  # void tile itself is visible (you see the edge)
    assert (3, 0) not in result


# ---------------------------------------------------------------------------
# Doors
# ---------------------------------------------------------------------------


def test_wooden_door_closed_by_default_blocks():
    # No door_states passed → defaults to closed.
    result = compute_los(CORRIDOR_DOOR, (0, 0), radius=10)
    assert (3, 0) not in result


def test_wooden_door_closed_explicitly_blocks():
    door_states = {(0, 2): "closed"}
    result = compute_los(CORRIDOR_DOOR, (0, 0), radius=10, door_states=door_states)
    assert (3, 0) not in result


def test_wooden_door_open_transparent():
    door_states = {(0, 2): "open"}
    result = compute_los(CORRIDOR_DOOR, (0, 0), radius=10, door_states=door_states)
    assert (3, 0) in result
    assert (4, 0) in result


def test_iron_door_closed_blocks():
    result = compute_los(CORRIDOR_IRON, (0, 0), radius=10)
    assert (3, 0) not in result


def test_iron_door_open_transparent():
    iron_states = {(0, 2): "open"}
    result = compute_los(CORRIDOR_IRON, (0, 0), radius=10, iron_door_states=iron_states)
    assert (3, 0) in result


def test_secret_door_closed_blocks():
    result = compute_los(CORRIDOR_SECRET, (0, 0), radius=10)
    assert (3, 0) not in result


def test_secret_door_open_transparent():
    secret_states = {(0, 2): "open"}
    result = compute_los(
        CORRIDOR_SECRET, (0, 0), radius=10, secret_door_states=secret_states
    )
    assert (3, 0) in result


# ---------------------------------------------------------------------------
# Corner blocking (LOS travels in straight lines)
# ---------------------------------------------------------------------------


def test_cannot_see_around_a_corner():
    # L-shaped map: observer at (0,0), wall at (1,0), open floor at (1,1).
    # (1,1) is around the corner — should NOT be visible from (0,0).
    grid = [
        [1, 2, 1],  # row 0: floor, wall, floor
        [1, 1, 1],  # row 1: floor
    ]
    result = compute_los(grid, (0, 0), radius=5)
    assert (2, 0) not in result  # blocked by wall at (1,0)


# ---------------------------------------------------------------------------
# Lights extend sight — along clear lines only
# ---------------------------------------------------------------------------

# Two rooms joined by an opening in the middle row; a wall stub on the top
# and bottom rows separates them.
#        col: 0123456789
TWO_ROOMS = [
    [2, 2, 2, 2, 2, 2, 2, 2, 2, 2],
    [2, 1, 1, 1, 2, 1, 1, 1, 1, 2],
    [2, 1, 1, 1, 1, 1, 1, 1, 1, 2],
    [2, 1, 1, 1, 2, 1, 1, 1, 1, 2],
    [2, 2, 2, 2, 2, 2, 2, 2, 2, 2],
]


def seen_with_lights(grid, origin, radius, lights, **kwargs):
    return extend_with_lights(
        compute_los(grid, origin, radius), grid, origin, lights, **kwargs
    )


def test_a_far_light_is_seen_along_a_clear_line():
    corridor = [[1] * 12]
    assert (9, 0) not in compute_los(corridor, (0, 0), 2)
    seen = seen_with_lights(corridor, (0, 0), 2, [{"pos": [8, 0], "radius": 2}])
    assert {(6, 0), (7, 0), (8, 0), (9, 0), (10, 0)} <= seen
    # the unlit stretch in between stays out of sight
    assert not {(3, 0), (4, 0), (5, 0)} & seen


def test_a_light_does_not_show_what_is_behind_a_wall():
    # Viewer bottom-left, next to the wall stub; the light in the other room
    # is in sight through the opening and lights the tile behind the stub.
    viewer, behind_stub = (3, 3), (5, 3)
    light = [{"pos": [6, 1], "radius": 4}]
    assert (6, 1) in compute_los(TWO_ROOMS, viewer, 10)  # the source is in sight
    assert behind_stub in compute_los(TWO_ROOMS, (6, 1), 4)  # and lights the tile
    seen = seen_with_lights(TWO_ROOMS, viewer, 2, light)
    assert behind_stub not in seen
    assert (5, 1) in seen and (6, 1) in seen  # lit, and in line with the opening


def test_lights_do_not_chain_around_corners():
    # Regression: a light counted as "seen" because another light's glow
    # reached it, and then revealed everything it lit.
    viewer = (3, 3)
    lights = [{"pos": [5, 2], "radius": 2}, {"pos": [8, 3], "radius": 6}]
    seen = seen_with_lights(TWO_ROOMS, viewer, 2, lights)
    assert (5, 3) not in seen and (6, 3) not in seen


def test_a_light_out_of_sight_still_shows_the_lit_tiles_in_line():
    # The source sits behind the stub, but part of its glow falls in the
    # opening the viewer looks through.
    viewer = (1, 2)
    seen = seen_with_lights(TWO_ROOMS, viewer, 2, [{"pos": [5, 1], "radius": 3}])
    assert (7, 2) in seen  # straight down the middle row
    assert (5, 1) not in compute_los(TWO_ROOMS, viewer, 2)


def test_a_lit_room_keeps_its_walls():
    light = {"pos": [7, 2], "radius": 3}
    seen = seen_with_lights(TWO_ROOMS, (1, 2), 2, [light])
    assert {(9, 1), (9, 2), (9, 3)} <= seen  # the far wall
    # ... and every lit wall beside a floor tile that is in sight, even where
    # the straight line to the wall itself is clipped by a neighbouring wall.
    lit = compute_los(TWO_ROOMS, light["pos"], light["radius"])
    for col, row in lit:
        if TWO_ROOMS[row][col] != 2:
            continue
        beside = [(col + 1, row), (col - 1, row), (col, row + 1), (col, row - 1)]
        if any(
            n in seen and TWO_ROOMS[n[1]][n[0]] == 1
            for n in beside
            if 0 <= n[1] < len(TWO_ROOMS) and 0 <= n[0] < len(TWO_ROOMS[0])
        ):
            assert (col, row) in seen


def test_viewer_lines_and_light_spread_can_use_different_door_states():
    # col:      0  1  2  3  4  5
    hall = [[1, 1, 3, 1, 1, 1]]
    light = [{"pos": [4, 0], "radius": 2}]
    # The viewer still remembers the door open, but it has been shut since:
    # the light no longer spreads past it, and beyond it nothing is added.
    seen = seen_with_lights(
        hall, (0, 0), 1, light, door_states={(0, 2): "open"}, light_door_states=({}, {}, {})
    )
    assert (3, 0) in seen and (1, 0) in seen
    # The viewer believes the door shut: nothing behind it, lit or not.
    seen = seen_with_lights(hall, (0, 0), 1, light, door_states={})
    assert not {(3, 0), (4, 0), (5, 0)} & seen
