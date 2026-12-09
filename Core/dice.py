"""
dice.py — dice rolling rules.  Pure logic: no GUI, no networking.

Used by GameServer (which does the actual rolling) and by the dice mat
(which only needs the list of die types and the per-type limit).
"""

import random

DICE_TYPES = (4, 6, 8, 10, 12, 20, 100)
MAX_PER_TYPE = 10


def normalize_counts(counts) -> dict:
    """Turn an untrusted `counts` payload into a clean {sides: n} dict.

    Keys may be ints or strings (JSON object keys always arrive as strings).
    Unknown die types and junk values are dropped; counts are clamped to
    0..MAX_PER_TYPE.
    """
    clean = {}
    if not isinstance(counts, dict):
        return clean
    for key, value in counts.items():
        try:
            sides, n = int(key), int(value)
        except (TypeError, ValueError):
            continue
        if sides in DICE_TYPES and n > 0:
            clean[sides] = min(n, MAX_PER_TYPE)
    return clean


def roll_dice(counts: dict, rng=random) -> list:
    """Roll `counts[sides]` dice of each type.

    Returns [(sides, [values...]), ...] in DICE_TYPES order, skipping types
    with a zero count.
    """
    results = []
    for sides in DICE_TYPES:
        n = int(counts.get(sides, 0))
        if n > 0:
            results.append((sides, [rng.randint(1, sides) for _ in range(n)]))
    return results
