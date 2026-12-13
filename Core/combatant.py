"""
combatant.py — Data class for a single combat participant.

Each Combatant holds the initiative-tracker state (name, initiative, HP,
conditions) and the map state (grid position, icon, size).  Instances are
shared by reference between the Tracker and MapManager in local play so that
a single mutation is visible to both components immediately.
"""


# Condition that lets a combatant see in the dark, through magical Darkness,
# and see Invisible (not Hidden) creatures, all within its True Sight range.
TRUE_SIGHT = "True Sight"
DEFAULT_TRUE_SIGHT_RADIUS = 24  # 120 ft, the True Seeing spell

# A character's "sight radius" is its Darkvision range: how far it sees on a
# dark map without the help of light, if it has Darkvision at all.  The names
# (sight_radius, visibility_radius) are older than that meaning and are kept,
# because save files use them.
SIGHT_RADIUS_MIN = 1
SIGHT_RADIUS_MAX = 30
DEFAULT_SIGHT_RADIUS = 12  # the usual Darkvision: 60 ft

# How far everybody sees on a lit map (daylight).  There is no rule limiting
# normal sight, so this is simply larger than any map.
DAYLIGHT_SIGHT_RADIUS = 100


def normalize_sight_radius(value) -> int | None:
    """Clamp a sight radius to the allowed range; None (or junk) means "use the default"."""
    if value is None or isinstance(value, bool):
        return None
    try:
        return max(SIGHT_RADIUS_MIN, min(int(value), SIGHT_RADIUS_MAX))
    except (TypeError, ValueError):
        return None


# A light a character carries (a torch, a lantern): the radius in tiles of a
# light source that moves with its token.  0 = none.  It looks like a default
# placed light: warm, at the standard intensity.
CARRIED_LIGHT_MAX = 30
CARRIED_LIGHT_COLOR = "warm"
CARRIED_LIGHT_ALPHA = 60


def normalize_carried_light(value) -> int:
    """Clamp a carried light's radius to 0..CARRIED_LIGHT_MAX; junk means none."""
    if value is None or isinstance(value, bool):
        return 0
    try:
        return max(0, min(int(value), CARRIED_LIGHT_MAX))
    except (TypeError, ValueError):
        return 0


def normalize_true_sight_radius(value) -> int:
    """Clamp a True Sight range to the allowed one; junk means the standard range."""
    if value is None or isinstance(value, bool):
        return DEFAULT_TRUE_SIGHT_RADIUS
    try:
        return max(SIGHT_RADIUS_MIN, min(int(value), SIGHT_RADIUS_MAX))
    except (TypeError, ValueError):
        return DEFAULT_TRUE_SIGHT_RADIUS


def _migrate_timers(raw: dict) -> dict:
    """Upgrade old {cond: round_int} format to {cond: [round, initiative]}."""
    return {k: v if isinstance(v, list) else [v, 999] for k, v in raw.items()}


def normalize_temp_hp(value) -> int:
    """Temporary hit points as a whole number ≥ 0; None (or junk) means none."""
    if value is None or isinstance(value, bool):
        return 0
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


class Combatant:
    """A single participant in the combat encounter.

    Attributes:
        name: Unique display name used as the primary key throughout the system.
        initiative: Roll result; combatants are sorted highest-first.
        hp: Current hit points, or None if HP is not being tracked.
        max_hp: Maximum hit points, or None if not set.
        temp_hp: Temporary hit points (0 = none).  Damage takes these first;
            healing never restores them.
        conditions: List of active condition names (e.g. ``["Poisoned", "Prone"]``).
        condition_timers: Maps condition name to ``[expiry_round, expiry_initiative]``.
        pos: ``[col, row]`` top-left tile on the map, or None if not yet placed.
        icon: Filename (no path) of the token image resolved against ``Assets/Combatants/``.
        notes: Freeform DM notes shown in the tracker detail pane.
        is_pc: True for player characters — PCs persist across map loads.
        size: Token footprint in tiles on one side (1 = normal, 2 = large, 3 = huge).
        sight_radius: Own Darkvision range in tiles, or None to follow the
            server's default (``GameServer.visibility_radius``).  It counts
            only on a dark map, and only if ``darkvision`` is set.
        darkvision: True if the character sees in the dark, up to that range.
        true_sight_radius: Range in tiles of its True Sight.  It counts only
            while it has the True Sight condition (see ``true_sight_range()``).
        carried_light: Radius in tiles of the light it carries (0 = none); a
            light source that moves with the token (see ``carried_light_source()``).
    """

    def __init__(
        self,
        name,
        initiative,
        hp=None,
        max_hp=None,
        conditions=None,
        condition_timers=None,
        pos=None,
        icon=None,
        notes="",
        is_pc=False,
        size=1,
        color=None,
        portrait_source=None,
        sight_radius=None,
        temp_hp=0,
        darkvision=False,
        true_sight_radius=None,
        carried_light=0,
    ):
        self.name = name
        self.initiative = initiative
        self.hp = hp  # int or None
        self.max_hp = max_hp  # int or None
        self.temp_hp = normalize_temp_hp(temp_hp)  # int ≥ 0
        self.conditions = conditions or []
        self.condition_timers = condition_timers or {}  # {condition_name: expiry_turn}
        self.pos = pos  # [x, y] or None — top-left corner of the size×size footprint
        self.icon = icon
        self.notes = notes
        self.is_pc = is_pc  # True → kept across map loads; False → removed on new map
        self.size = max(
            1, int(size)
        )  # footprint side length in tiles (1=normal, 2=large, 3=huge…)
        self.color = color                    # hex string e.g. "#4488FF", None until claimed
        self.portrait_source = portrait_source  # source portrait filename used to build icon
        self.sight_radius = normalize_sight_radius(sight_radius)  # None → server default
        self.darkvision = bool(darkvision)
        self.true_sight_radius = normalize_true_sight_radius(true_sight_radius)
        self.carried_light = normalize_carried_light(carried_light)

    def to_dict(self) -> dict:
        """Serialise to a JSON-compatible dict (used for save files and wire protocol)."""
        return {
            "name": self.name,
            "initiative": self.initiative,
            "hp": self.hp,
            "max_hp": self.max_hp,
            "temp_hp": self.temp_hp,
            "conditions": self.conditions,
            "condition_timers": self.condition_timers,
            "pos": self.pos,
            "icon": self.icon,
            "notes": self.notes,
            "is_pc": self.is_pc,
            "size": self.size,
            "color": self.color,
            "portrait_source": self.portrait_source,
            "sight_radius": self.sight_radius,
            "darkvision": self.darkvision,
            "true_sight_radius": self.true_sight_radius,
            "carried_light": self.carried_light,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Combatant":
        """Deserialise from a dict produced by ``to_dict()`` or a save file."""
        return cls(
            name=data.get("name"),
            initiative=data.get("initiative", 0),
            hp=data.get("hp"),
            max_hp=data.get("max_hp"),
            conditions=data.get("conditions", []),
            condition_timers=_migrate_timers(data.get("condition_timers", {})),
            pos=data.get("pos"),
            icon=data.get("icon"),
            notes=data.get("notes", ""),
            is_pc=data.get("is_pc", False),
            size=data.get("size", 1),
            color=data.get("color"),
            portrait_source=data.get("portrait_source"),
            sight_radius=data.get("sight_radius"),
            temp_hp=data.get("temp_hp", 0),
            darkvision=data.get("darkvision", False),
            true_sight_radius=data.get("true_sight_radius"),
            carried_light=data.get("carried_light", 0),
        )

    def carried_light_source(self) -> dict | None:
        """The light this combatant carries, as a light source at its token
        (the centre tile of a large one), or None: no light, or not on the map."""
        if not self.carried_light or not self.pos:
            return None
        half = self.size // 2
        return {
            "pos": [self.pos[0] + half, self.pos[1] + half],
            "radius": self.carried_light,
            "color": CARRIED_LIGHT_COLOR,
            "alpha": CARRIED_LIGHT_ALPHA,
            "carried_by": self.name,
        }

    def true_sight_range(self) -> int:
        """How far this combatant's True Sight reaches right now: its range
        while it has the condition, 0 otherwise."""
        return self.true_sight_radius if TRUE_SIGHT in self.conditions else 0

    def is_down(self) -> bool:
        """Return True if the combatant is at 0 HP or has the Unconscious condition."""
        return self.hp == 0 or "Unconscious" in self.conditions

    def __repr__(self):
        return f"<Combatant {self.name} (init: {self.initiative})>"
