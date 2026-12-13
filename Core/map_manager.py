import pygame
import os
import struct
from Core.log_utils import log_msg
from Core.aoe import AOE_COLOR_NAMES, DARKNESS, MAGICAL_LIGHT, ZONE_LABELS
from Core.aoe import aoe_tiles as _aoe_tiles, is_active_darkness
from Core.aoe import is_active_magical_light, sight_zones, zone_signature
from Core.los import compute_los, in_range
from Core.dice_mat import DiceMat, draw_toolbar_icon as _draw_dice_icon
from Core.ruler import draw_measurement, grid_distance_feet
import math
import time

PLAYER_COLORS = {
    "red": (215, 40, 40),
    "orange": (230, 110, 15),
    "amber": (195, 155, 10),
    "lime": (90, 200, 20),
    "green": (30, 175, 50),
    "teal": (15, 170, 150),
    "sky": (45, 155, 230),
    "blue": (35, 55, 210),
    "purple": (135, 35, 205),
    "pink": (215, 45, 140),
}

# Gold is reserved for the DM (active-turn glow, selection, highlights).
# It is intentionally absent from PLAYER_COLORS so players cannot claim it.
DM_COLOR = (255, 200, 0)
DM_COLOR_NAME = "gold"

# Combined lookup used by rendering code (highlights, remote selections).
_ALL_COLORS = {**PLAYER_COLORS, DM_COLOR_NAME: DM_COLOR}


def _resolve_color(color: str, default: tuple = DM_COLOR) -> tuple:
    """Resolve a color name or hex string to an RGB tuple."""
    if color and color.startswith("#"):
        try:
            return (int(color[1:3], 16), int(color[3:5], 16), int(color[5:7], 16))
        except (ValueError, IndexError):
            return default
    return _ALL_COLORS.get(color, default)

TOOLBAR_WIDTH = 112  # pixel width of the right-side tool panel (two columns)


def _aoe_remove_rect(aoe: dict, ts: int, ox: int, oy: int) -> "pygame.Rect":
    """Return the screen rect of the "×" remove button for *aoe*."""
    ac, ar = aoe["anchor"]
    return pygame.Rect(int(ac * ts + ox) - 8, int(ar * ts + oy) - 8, 16, 16)


def _light_handle_rect(pos, ts: int, ox: int, oy: int) -> "pygame.Rect":
    """Return the screen rect of the handle of the light on tile *pos*: a
    16 px disc in the middle of its tile (drag to move, click to remove)."""
    cx = pos[0] * ts + ox + ts // 2
    cy = pos[1] * ts + oy + ts // 2
    return pygame.Rect(cx - 8, cy - 8, 16, 16)


def _light_switch_rect(pos, ts: int, ox: int, oy: int) -> "pygame.Rect":
    """Return the screen rect of the on/off button of the light on tile
    *pos*: beside its handle, as the eye sits beside an AoE's ×."""
    handle = _light_handle_rect(pos, ts, ox, oy)
    return pygame.Rect(handle.right + 2, handle.top, 16, 16)


def _aoe_hide_rect(aoe: dict, ts: int, ox: int, oy: int) -> "pygame.Rect":
    """Return the screen rect of the eye (hide/show) toggle button for *aoe* — DM only."""
    rm = _aoe_remove_rect(aoe, ts, ox, oy)
    return pygame.Rect(rm.right + 2, rm.top, 16, 16)


def _aoe_rotate_rect(aoe: dict, ts: int, ox: int, oy: int) -> "pygame.Rect":
    """Return the screen rect of the rotation handle at the tip of cone/line AoEs."""
    ac, ar = aoe["anchor"]
    angle = aoe.get("angle", 0)
    size = aoe["size"]
    tx = int(ac * ts + ox + math.cos(math.radians(angle)) * size * ts)
    ty = int(ar * ts + oy + math.sin(math.radians(angle)) * size * ts)
    return pygame.Rect(tx - 8, ty - 8, 16, 16)


class MapManager:
    def __init__(
        self,
        server,
        dir_path,
        submit=None,
        map_path=None,
        map_data=None,
        verbose=False,
        super_verbose=False,
    ):
        self.server = server
        self._submit = submit if submit is not None else server.submit
        self.dir_path = dir_path
        self.verbose = verbose
        self.super_verbose = super_verbose
        if map_data is not None:
            self.map_data = map_data
        elif map_path is not None:
            self.map_data = self.load_map_from_txt(os.path.join(dir_path, map_path))
        else:
            self.map_data = []  # will be populated from the first snapshot

        self.tile_size = 60
        self.min_tile_size = 20
        self.max_tile_size = 120

        self.offset_x = 0
        self.offset_y = 0
        self.panning = False
        self.pan_start = (0, 0)

        self.icons = {}  # file → surface scaled to tile_size (for normal tokens)
        self.icons_original = {}  # file → original full-resolution surface
        self.object_icons = {}  # file → surface scaled to tile_size
        self.object_icons_original = {}  # file → original full-resolution surface
        self._pending_object_icon: tuple | None = (
            None  # (filename, width, height) while add_object active
        )
        self._picking_object: bool = False  # True while the file-picker subprocess runs
        self._pending_light: tuple | None = (
            None  # (radius, color_name) while add_light active
        )
        self._picking_light: bool = False  # True while the light picker subprocess runs
        self._pending_aoe: dict | None = (
            None  # {shape, size, aperture, color} while placing AoE
        )
        self._picking_aoe: bool = False  # True while the AoE picker subprocess runs
        self._aoe_anchor: tuple | None = None  # float (ax, ay) anchor for line/cone AoE
        self._aoe_preview_angle: float = (
            0.0  # live direction angle while in aoe_rotate mode
        )
        self._dragging_aoe: dict | None = None  # AoE being drag-repositioned
        self._dragging_aoe_start: tuple = (0, 0)  # mouse px position at drag start
        self._dragging_aoe_offset: tuple = (
            0.0,
            0.0,
        )  # px offset from anchor to mouse at drag start
        self._dragging_aoe_committed: bool = (
            False  # True once mouse moved past threshold
        )
        self._dragging_aoe_anchor: list = [
            0.0,
            0.0,
        ]  # current preview anchor during drag
        # Placed light whose handle is held down (DM): a drag moves it, a
        # plain click removes it.  Decided on release, like the AoE handle.
        self._dragging_light: dict | None = None
        self._dragging_light_start: tuple = (0, 0)  # mouse px at press
        self._dragging_light_committed: bool = False  # moved past the threshold
        self._rotating_aoe: dict | None = None  # AoE being rotation-dragged
        self._rotating_aoe_start: tuple = (
            0,
            0,
        )  # mouse px position at rotation drag start
        self._rotating_aoe_committed: bool = (
            False  # True once mouse moved past threshold
        )
        self._rotating_aoe_angle: float = (
            0.0  # current preview angle during rotation drag
        )
        self.unplaced = []
        self.selected_token = None
        self._remote_selections: dict = {}  # selector_name → (token_name, color_name)
        self._center_on_player: str | None = None  # set by Game for player mode
        self._window_title = "D&D Map Grid"
        self.running = True

        # Textures are loaded/converted in _load_textures(), called from init_pygame().
        self.floor_texture_original = None
        self.wall_texture_original = None
        self.wooden_door_closed_texture_original = None
        self.wooden_door_open_texture_original = None
        self.iron_door_closed_texture_original = None
        self.iron_door_open_texture_original = None
        self.secret_door_texture_original = None
        self.trap_texture_original = None
        self.grass_texture_original = None
        self.floor_texture = None
        self.wall_texture = None
        self.wooden_door_closed_texture = None
        self.wooden_door_open_texture = None
        self.iron_door_closed_texture = None
        self.iron_door_open_texture = None
        self.secret_door_texture = None
        self.trap_texture = None
        self.grass_texture = None

        self.dragging_token = None
        self.drag_candidate = None
        self.dragging_offset = (0, 0)
        self.initial_token_pos = None
        self.ui_font = None
        self._minimap_surface = None
        # True when map tiles have arrived since the minimap image was made
        # (a player's map grows as it is explored).
        self._minimap_stale = False
        self.active_tool: str = "select"  # "select" | "highlight" | "ruler" | ...
        # Tile (col, row) where a ruler drag started; None when not measuring.
        # Measurements are local: they never go through the server.
        self._ruler_start: tuple | None = None
        self._player_name: str | None = None  # set by Game in player mode; None = DM
        self._chat_toggle_fn = None  # set by Game in player mode; None = DM
        self._chat_visible: bool = True  # tracks chat window state for toolbar icon
        self._toolbar_font = None
        # Fog of war — player mode only
        self._explored_tiles: set = set()  # (col, row) tiles this player has ever seen
        self._current_los: set = set()  # (col, row) tiles visible this frame
        self._fog_surface: pygame.Surface | None = None  # cached per-frame fog overlay
        # Last-seen door states (fog-gated): only updated when tile is in LOS
        # Tile sets to drop from the fog memory after an undo.  Filled by the
        # event thread, emptied by the render thread in _update_los().
        self._pending_forget: list = []
        # The player view (from the DM's server) that the map's sight state
        # was last taken from; None = take the current one again.  See
        # _update_los().
        self._view_applied: dict | None = None
        # From that view: the glows and the AoE tiles to draw, as
        # [(light or AoE, tiles)].
        self._scene_lights: list = []
        self._scene_aoes: list = []
        # The DM's map only — Darkness zones in effect: tile set per zone,
        # their union, and what they were computed from (see _darkness_now()).
        self._darkness_key: tuple | None = None
        self._darkness_zones: list = []
        # Tiles where Magical Light cancelled Darkness, and the Magical Light
        # zones as the vision rule wants them (see aoe.sight_zones).
        self._darkness_cancelled: frozenset = frozenset()
        self._light_zones: list = []
        self._darkness_all: frozenset = frozenset()
        # Tiles to paint as solid darkness on a player's map: the part the
        # player cannot see through of each zone they are looking at.
        self._dark_shown: set = set()
        # Player without True Sight standing in Darkness: sees nothing, and
        # cannot tell how far the darkness reaches — the whole map goes black.
        self._blind: bool = False
        # Light level of each tile in sight (1.0 and above = fully lit), from
        # compute_vision; decides the shadow drawn on it.
        self._light_levels: dict = {}
        # Cached fog overlay of the minimap and what it was built from
        self._minimap_fog_key: tuple | None = None
        self._minimap_fog_surface = None
        # Transient status line: (text, time.monotonic() when it expires)
        self._flash: tuple | None = None
        self._chat_unread: bool = False  # unread message arrived while chat closed
        self._ping_sound = None  # generated once after pygame.init()
        # Dice mat — in-map panel toggled from the toolbar (DM and players)
        self._dice_mat = DiceMat(
            os.path.join(dir_path, "Assets", "Fonts", "NotoSans-Bold.ttf")
            if dir_path
            else None,
            on_roll=self._submit_dice_roll,
        )

    def _make_ping_sound(self):
        """Generate a short 880 Hz ping using the mixer's current format."""
        try:
            rate, size, channels = pygame.mixer.get_init()
            if abs(size) != 16:
                return None
            n = int(rate * 0.12)
            fmt = "<" + "h" * channels
            parts = []
            for i in range(n):
                fade = max(0.0, 1.0 - (i / n) * 4)
                v = int(32767 * fade * math.sin(2 * math.pi * 880 * i / rate))
                v = max(-32768, min(32767, v))
                parts.append(struct.pack(fmt, *([v] * channels)))
            return pygame.mixer.Sound(buffer=b"".join(parts))
        except Exception:
            return None

    def init_pygame(self):
        pygame.init()
        info = pygame.display.Info()
        screen_width = int(info.current_w * 0.5)
        screen_height = int(info.current_h * 0.5)

        if self.map_data:
            map_pixel_width = len(self.map_data[0]) * self.tile_size
            map_pixel_height = len(self.map_data) * self.tile_size
            self.offset_x = (screen_width // 2) - (map_pixel_width // 2)
            self.offset_y = (screen_height // 2) - (map_pixel_height // 2)
        else:
            self.offset_x = 0
            self.offset_y = 0

        screen = pygame.display.set_mode(
            (screen_width, screen_height), pygame.RESIZABLE
        )
        pygame.display.set_caption(self._window_title)

        self._load_textures()

        self._ping_sound = self._make_ping_sound()
        self.ui_font = pygame.font.SysFont("Arial", 18)
        self._toolbar_font = pygame.font.SysFont("Arial", 11)
        # Re-cache icons (needed if map is reopened after close)
        self.icons = {}
        self.object_icons = {}
        for c in self.server.combatants:
            if c.icon and c.icon not in self.icons:
                self.load_icon(c.icon)
        for obj in self.server.map_objects:
            icon = obj.get("icon")
            if icon and icon not in self.object_icons:
                self.load_object_icon(icon)
        self._build_minimap_surface()
        if self._center_on_player:
            self._init_player_view(self._center_on_player)
            self._center_on_player = None  # disarm after first use
        return screen

    def _load_textures(self):
        """Load textures from disk and convert them. Requires an active pygame display."""
        d = self.dir_path
        self.floor_texture_original = pygame.image.load(
            os.path.join(d, "Assets/Textures/stonefloor3.jpg")
        ).convert()
        self.wall_texture_original = pygame.image.load(
            os.path.join(d, "Assets/Textures/stonefloor4.jpg")
        ).convert()
        self.wooden_door_closed_texture_original = pygame.image.load(
            os.path.join(d, "Assets/Textures/Wooden_door_closed.png")
        ).convert_alpha()
        self.wooden_door_open_texture_original = pygame.image.load(
            os.path.join(d, "Assets/Textures/Wooden_door_open.png")
        ).convert_alpha()
        self.iron_door_closed_texture_original = pygame.image.load(
            os.path.join(d, "Assets/Textures/Iron_door_closed.png")
        ).convert_alpha()
        self.iron_door_open_texture_original = pygame.image.load(
            os.path.join(d, "Assets/Textures/Iron_door_open.png")
        ).convert_alpha()
        self.secret_door_texture_original = self.wall_texture_original
        self.trap_texture_original = pygame.image.load(
            os.path.join(d, "Assets/Textures/trap_pit.jpg")
        ).convert_alpha()
        self.grass_texture_original = pygame.image.load(
            os.path.join(d, "Assets/Textures/grass_4.png")
        ).convert()
        (
            self.floor_texture,
            self.wall_texture,
            self.wooden_door_closed_texture,
            self.wooden_door_open_texture,
            self.iron_door_closed_texture,
            self.iron_door_open_texture,
            self.secret_door_texture,
            self.trap_texture,
            self.grass_texture,
        ) = self.scale_textures(self.tile_size)

    def load_map_from_txt(self, filepath):
        def _parse(ch):
            if ch.isdigit():
                return int(ch)
            if ch.isalpha():
                return ord(ch.lower()) - ord("a") + 10
            return 0

        with open(filepath, "r") as f:
            lines = f.readlines()
        return [[_parse(ch) for ch in line.strip()] for line in lines if line.strip()]

    def draw_objects(self, screen):
        """Draw map objects (furniture) — after draw_map(), before fog and tokens."""
        if not self.server.map_objects:
            return
        col0, col1, row0, row1 = self._visible_tiles(screen)
        for obj in self.server.map_objects:
            pos = obj.get("pos")
            icon_file = obj.get("icon")
            _s = obj.get("size", 1)  # backward compat with old square saves
            width = obj.get("width", _s)
            height = obj.get("height", _s)
            if pos is None:
                continue
            col, row = pos
            if (
                col + width <= col0
                or col >= col1
                or row + height <= row0
                or row >= row1
            ):
                continue  # off screen
            px_w = width * self.tile_size
            px_h = height * self.tile_size
            x = col * self.tile_size + self.offset_x
            y = row * self.tile_size + self.offset_y
            # In player mode, only show objects on explored tiles
            if self._player_name:
                if not any(
                    (col + dc, row + dr) in self._explored_tiles
                    for dc in range(width)
                    for dr in range(height)
                ):
                    continue
            if icon_file:
                if icon_file not in self.object_icons:
                    self.load_object_icon(icon_file)
                if icon_file in self.object_icons:
                    if (
                        width != 1 or height != 1
                    ) and icon_file in self.object_icons_original:
                        surf = pygame.transform.smoothscale(
                            self.object_icons_original[icon_file], (px_w, px_h)
                        )
                    else:
                        surf = self.object_icons[icon_file]
                    screen.blit(surf, (x, y))
            else:
                pygame.draw.rect(screen, (120, 80, 40), (x, y, px_w, px_h))

    def render(self, screen):
        screen.fill((0, 0, 0))
        if self._player_name:
            self._update_los()  # first: the layers below depend on what is in sight
        self.draw_map(screen)
        self.draw_objects(screen)
        self.draw_lights(screen)
        self.draw_aoes(screen)
        if self._player_name:
            self._draw_fog(screen)
            self._draw_darkness(screen)
        self.draw_grid(screen)
        self._draw_highlights(screen)
        mx, my = pygame.mouse.get_pos()
        self.draw_tokens(
            screen, self.selected_token, self.server.get_active(), (mx, my)
        )
        self.draw_aoe_widgets(screen)
        self.draw_light_handles(screen, (mx, my))
        self._draw_measure(screen, (mx, my))
        self.draw_minimap(screen)
        if self.ui_font:
            status = None
            if self._flash and time.monotonic() < self._flash[1]:
                status = self._flash[0]
            elif self.active_tool == "ruler":
                status = "Drag to measure"
            elif self._picking_aoe:
                status = "Picking AoE… (dialog open)"
            elif self.active_tool == "aoe_place":
                status = "Click to place AoE"
            elif self.active_tool == "aoe_anchor":
                status = "Click AoE anchor"
            elif self.active_tool == "aoe_rotate":
                status = "Click to set AoE direction"
            elif self.unplaced:
                status = f"Click to place: {self.unplaced[0].name}"
            if status:
                text = self.ui_font.render(status, True, (255, 220, 50))
                map_w = screen.get_width() - TOOLBAR_WIDTH
                x = map_w // 2 - text.get_width() // 2
                y = screen.get_height() - text.get_height() - 10
                screen.blit(text, (x, y))
        self._dice_mat.draw(screen, self._dice_bounds(screen))
        self._draw_toolbar(screen)

    def scale_textures(self, tile_size):
        return (
            pygame.transform.scale(self.floor_texture_original, (tile_size, tile_size)),
            pygame.transform.scale(self.wall_texture_original, (tile_size, tile_size)),
            pygame.transform.scale(
                self.wooden_door_closed_texture_original, (tile_size, tile_size)
            ),
            pygame.transform.scale(
                self.wooden_door_open_texture_original, (tile_size, tile_size)
            ),
            pygame.transform.scale(
                self.iron_door_closed_texture_original, (tile_size, tile_size)
            ),
            pygame.transform.scale(
                self.iron_door_open_texture_original, (tile_size, tile_size)
            ),
            pygame.transform.scale(
                self.secret_door_texture_original, (tile_size, tile_size)
            ),
            pygame.transform.scale(self.trap_texture_original, (tile_size, tile_size)),
            pygame.transform.scale(self.grass_texture_original, (tile_size, tile_size)),
        )

    def rescale_icons(self):
        for file, orig in self.icons_original.items():
            self.icons[file] = pygame.transform.smoothscale(
                orig, (self.tile_size, self.tile_size)
            )

    def rescale_object_icons(self):
        for file, orig in self.object_icons_original.items():
            self.object_icons[file] = pygame.transform.smoothscale(
                orig, (self.tile_size, self.tile_size)
            )

    def load_icon(self, file):
        if pygame.display.get_surface() is None:
            # No map window yet (or it was closed): an image cannot be converted
            # without one.  init_pygame() loads every icon when the map opens.
            return None
        try:
            img = pygame.image.load(
                os.path.join(self.dir_path, "Assets", "Combatants", file)
            ).convert_alpha()
            self.icons_original[file] = img
            self.icons[file] = pygame.transform.smoothscale(
                img, (self.tile_size, self.tile_size)
            )
        except Exception as e:
            print(f"Could not load icon {file}: {e}")
        return self.icons.get(file)

    def load_object_icon(self, file):
        if pygame.display.get_surface() is None:
            return None  # see load_icon()
        try:
            img = pygame.image.load(
                os.path.join(self.dir_path, "Assets", "Objects", file)
            ).convert_alpha()
            self.object_icons_original[file] = img
            self.object_icons[file] = pygame.transform.smoothscale(
                img, (self.tile_size, self.tile_size)
            )
        except Exception as e:
            print(f"Could not load object icon {file}: {e}")
        return self.object_icons.get(file)

    def _run_object_picker_subprocess(self):
        """Blocking: spawns a tkinter file picker in a child process, returns (filename, width, height).
        When frozen by PyInstaller, re-invokes the executable with --_picker instead of -c."""
        import subprocess
        import sys

        objects_dir = os.path.join(self.dir_path, "Assets", "Objects")
        if getattr(sys, "frozen", False):
            try:
                result = subprocess.run(
                    [sys.executable, "--_picker", "object", objects_dir],
                    capture_output=True,
                    text=True,
                    timeout=300,
                )
                all_lines = result.stdout.strip().splitlines()
                # Skip pygame startup banner in frozen builds
                lines = [
                    line
                    for line in all_lines
                    if line.strip()
                    and not line.startswith("pygame")
                    and "pygame community" not in line
                ]
                if not lines or not lines[0]:
                    return None, 1, 1
                icon = lines[0]
                width = int(lines[1]) if len(lines) > 1 and lines[1].isdigit() else 1
                height = int(lines[2]) if len(lines) > 2 and lines[2].isdigit() else 1
                return icon, width, height
            except Exception as e:
                print(f"[Map] Object picker failed: {e}")
                return None, 1, 1
        script = (
            "import tkinter as tk\n"
            "from tkinter import filedialog, simpledialog\n"
            "import os, sys\n"
            "root = tk.Tk()\n"
            "root.withdraw()\n"
            "root.lift()\n"
            f"path = filedialog.askopenfilename(title='Select object icon',"
            f" initialdir={repr(objects_dir)},"
            " filetypes=[('Images','*.png *.jpg *.jpeg *.gif'),('All files','*.*')])\n"
            "if not path:\n"
            "    root.destroy(); sys.exit(0)\n"
            "w = simpledialog.askinteger('Object width', 'Width in tiles?',"
            " initialvalue=1, minvalue=1, maxvalue=20, parent=root)\n"
            "h = simpledialog.askinteger('Object height','Height in tiles?',"
            " initialvalue=1, minvalue=1, maxvalue=20, parent=root)\n"
            "root.destroy()\n"
            "print(os.path.basename(path))\n"
            "print(w or 1)\n"
            "print(h or 1)\n"
        )
        try:
            result = subprocess.run(
                [sys.executable, "-c", script],
                capture_output=True,
                text=True,
                timeout=300,
            )
            lines = result.stdout.strip().splitlines()
            if not lines or not lines[0]:
                return None, 1, 1
            icon = lines[0]
            width = int(lines[1]) if len(lines) > 1 and lines[1].isdigit() else 1
            height = int(lines[2]) if len(lines) > 2 and lines[2].isdigit() else 1
            return icon, width, height
        except Exception as e:
            print(f"[Map] Object picker failed: {e}")
            return None, 1, 1

    def _start_object_picker(self):
        """Non-blocking: run the file picker in a background thread so pygame keeps ticking."""
        import threading

        self._picking_object = True

        def _worker():
            icon, width, height = self._run_object_picker_subprocess()
            self._picking_object = False
            if icon:
                self._pending_object_icon = (icon, width, height)
                self.active_tool = "add_object"
            else:
                self.active_tool = "select"

        threading.Thread(target=_worker, daemon=True).start()

    # ------------------------------------------------------------------
    # Light source picker
    # ------------------------------------------------------------------

    _LIGHT_COLORS = {
        "warm": (255, 180, 60),  # torch / candle
        "cool": (120, 160, 255),  # magic / moonlight
        "white": (255, 255, 200),  # bright daylight
        "red": (255, 60, 60),  # blood / alarm
        "green": (60, 220, 80),  # poison / nature
        "blue": (60, 120, 255),  # arcane / cold
        "black": (0, 0, 0),  # magical darkness — darkens rather than illuminates
    }

    def _run_light_picker_subprocess(self):
        """Blocking: ask radius + color via subprocess tkinter. Returns (radius, color_name, alpha).
        When frozen by PyInstaller, re-invokes the executable with --_picker instead of -c."""
        import subprocess
        import sys

        if getattr(sys, "frozen", False):
            try:
                result = subprocess.run(
                    [sys.executable, "--_picker", "light"],
                    capture_output=True,
                    text=True,
                    timeout=300,
                )
                all_lines = result.stdout.strip().splitlines()
                # Skip pygame startup banner in frozen builds
                lines = [
                    line
                    for line in all_lines
                    if line.strip()
                    and not line.startswith("pygame")
                    and "pygame community" not in line
                ]
                if not lines or not lines[0].isdigit():
                    return None, "warm", 60
                radius = int(lines[0])
                color = (
                    lines[1]
                    if len(lines) > 1 and lines[1] in self._LIGHT_COLORS
                    else "warm"
                )
                alpha = int(lines[2]) if len(lines) > 2 and lines[2].isdigit() else 60
                return radius, color, alpha
            except Exception as e:
                print(f"[Map] Light picker failed: {e}")
                return None, "warm", 60
        script = (
            "import tkinter as tk\n"
            "from tkinter import simpledialog\n"
            "root = tk.Tk(); root.withdraw(); root.lift()\n"
            "r = simpledialog.askinteger('Light radius','Radius in tiles?',"
            " initialvalue=4, minvalue=1, maxvalue=20, parent=root)\n"
            "if not r: root.destroy(); import sys; sys.exit(0)\n"
            "dlg = tk.Toplevel(root); dlg.title('Light settings')\n"
            "dlg.resizable(False,False)\n"
            "tk.Label(dlg, text='Color:').pack(padx=10, pady=(10,2))\n"
            "color_var = tk.StringVar(value='warm')\n"
            "for c in ('warm','cool','white','red','green','blue','black'):\n"
            "    tk.Radiobutton(dlg, text=c, variable=color_var, value=c).pack(anchor='w', padx=20)\n"
            "tk.Label(dlg, text='Intensity:').pack(padx=10, pady=(8,2))\n"
            "alpha_var = tk.IntVar(value=60)\n"
            "tk.Scale(dlg, from_=0, to=255, orient='horizontal',"
            " variable=alpha_var, length=180).pack(padx=10)\n"
            "tk.Button(dlg, text='OK', command=dlg.destroy).pack(pady=8)\n"
            "dlg.grab_set(); root.wait_window(dlg)\n"
            "root.destroy()\n"
            "print(r)\n"
            "print(color_var.get())\n"
            "print(alpha_var.get())\n"
        )
        try:
            result = subprocess.run(
                [sys.executable, "-c", script],
                capture_output=True,
                text=True,
                timeout=300,
            )
            lines = result.stdout.strip().splitlines()
            if not lines or not lines[0].isdigit():
                return None, "warm", 60
            radius = int(lines[0])
            color = (
                lines[1]
                if len(lines) > 1 and lines[1] in self._LIGHT_COLORS
                else "warm"
            )
            alpha = int(lines[2]) if len(lines) > 2 and lines[2].isdigit() else 60
            return radius, color, alpha
        except Exception as e:
            print(f"[Map] Light picker failed: {e}")
            return None, "warm", 60

    def _start_light_picker(self):
        """Non-blocking: run the light picker in a background thread."""
        import threading

        self._picking_light = True

        def _worker():
            radius, color, alpha = self._run_light_picker_subprocess()
            self._picking_light = False
            if radius:
                self._pending_light = (radius, color, alpha)
                self.active_tool = "add_light"
            else:
                self.active_tool = "select"

        threading.Thread(target=_worker, daemon=True).start()

    # ------------------------------------------------------------------
    # AoE picker
    # ------------------------------------------------------------------

    # Plain AoE colours, plus the Darkness zone (which is not just a colour:
    # see Core/aoe.py).  Black and Darkness are drawn denser than the rest;
    # this is how the DM, and a player with True Sight, see a Darkness zone.
    _AOE_COLORS = {
        **PLAYER_COLORS,
        "black": (0, 0, 0),
        DARKNESS: (26, 10, 48),
        MAGICAL_LIGHT: (255, 244, 200),
    }
    _AOE_ALPHA = 55
    _AOE_ALPHAS = {"black": 120, DARKNESS: 170, MAGICAL_LIGHT: 70}
    # Darkness as a player without True Sight sees it: solid, and not quite
    # the pure black of unexplored fog.
    _DARKNESS_SOLID = (10, 4, 18)
    # Fog over tiles a player has seen but does not see now (0 = none, 255 =
    # black): almost black, yet remembered walls still tell apart from floor.
    # Tune by eye; the minimap uses the same value.
    _MEMORY_FOG_ALPHA = 190
    # Shadow on tiles in sight.  A tile is at baseline (drawn as it is, no
    # shadow) while it lies within this share of a light's radius; from there
    # out the shadow builds up, and at the edge of the radius the tile is as
    # dark as a remembered one.  Tune by eye: higher = a shorter shadow at the
    # rim, lower = darker rooms.  (Several lights add up: see _shadow_share.)
    _BASELINE_SHARE = 0.5

    def _aoe_picker_colors(self) -> tuple:
        """What the AoE picker offers: the plain colours for everyone, and
        the Darkness and Magical Light zones for the DM only."""
        if self._player_name is None:
            return AOE_COLOR_NAMES + (DARKNESS, MAGICAL_LIGHT)
        return AOE_COLOR_NAMES

    def _run_aoe_picker_subprocess(self) -> dict | None:
        """Blocking: ask shape/size/aperture/color via subprocess tkinter.
        When frozen by PyInstaller, re-invokes the executable with --_picker instead of -c."""
        import subprocess
        import sys

        _shapes = ("sphere", "cone", "line")
        _colors = self._aoe_picker_colors()
        _color_arg = ",".join(_colors)
        if getattr(sys, "frozen", False):
            try:
                result = subprocess.run(
                    [sys.executable, "--_picker", "aoe", _color_arg],
                    capture_output=True,
                    text=True,
                    timeout=300,
                )
                all_lines = result.stdout.strip().splitlines()
                idx = next(
                    (i for i, line in enumerate(all_lines) if line.strip() in _shapes), None
                )
                if idx is None or idx + 3 >= len(all_lines):
                    return None
                lines = all_lines[idx : idx + 4]
                return {
                    "shape": lines[0],
                    "size": int(lines[1]),
                    "aperture": float(lines[2]),
                    "color": lines[3] if lines[3] in _colors else "red",
                }
            except Exception as e:
                print(f"[Map] AoE picker failed: {e}")
                return None
        script = (
            "import tkinter as tk\n"
            "import sys\n"
            "root = tk.Tk()\n"
            "root.title('Add AoE')\n"
            "root.resizable(False, False)\n"
            "root.lift()\n"
            "shape_var = tk.StringVar(value='sphere')\n"
            "size_var  = tk.IntVar(value=3)\n"
            "ap_var    = tk.DoubleVar(value=53.0)\n"
            "color_var = tk.StringVar(value='red')\n"
            "tk.Label(root,text='Shape:',font=('Arial',10,'bold')).grid(row=0,column=0,columnspan=2,sticky='w',padx=14,pady=(12,2))\n"
            "for i,s in enumerate(('sphere','cone','line')):\n"
            "    tk.Radiobutton(root,text=s.capitalize(),variable=shape_var,value=s,command=lambda:_upd()).grid(row=1+i,column=0,columnspan=2,sticky='w',padx=28)\n"
            "size_lbl=tk.Label(root,text='Radius (tiles):')\n"
            "size_lbl.grid(row=4,column=0,sticky='w',padx=14,pady=(8,2))\n"
            "tk.Spinbox(root,from_=1,to=30,textvariable=size_var,width=5).grid(row=4,column=1,sticky='w',padx=4,pady=(8,2))\n"
            "ap_lbl=tk.Label(root,text='Aperture (deg):')\n"
            "ap_spin=tk.Spinbox(root,from_=5,to=180,textvariable=ap_var,format='%.1f',increment=1.0,width=6)\n"
            "def _upd():\n"
            "    s=shape_var.get()\n"
            "    size_lbl.config(text='Radius (tiles):' if s=='sphere' else 'Length (tiles):')\n"
            "    if s=='cone':\n"
            "        ap_lbl.grid(row=5,column=0,sticky='w',padx=14,pady=(4,2))\n"
            "        ap_spin.grid(row=5,column=1,sticky='w',padx=4,pady=(4,2))\n"
            "    else:\n"
            "        ap_lbl.grid_remove(); ap_spin.grid_remove()\n"
            "tk.Label(root,text='Color:',font=('Arial',10,'bold')).grid(row=6,column=0,columnspan=2,sticky='w',padx=14,pady=(10,2))\n"
            "colors=sys.argv[1].split(',')\n"
            "for i,c in enumerate(colors):\n"
            f"    label={ZONE_LABELS!r}.get(c,c)\n"
            "    tk.Radiobutton(root,text=label,variable=color_var,value=c).grid(row=7+i,column=0,columnspan=2,sticky='w',padx=28)\n"
            "result=[]\n"
            "def _ok():\n"
            "    try: sz=max(1,min(30,int(size_var.get())))\n"
            "    except: sz=3\n"
            "    ap=0.0\n"
            "    if shape_var.get()=='cone':\n"
            "        try: ap=max(5.0,min(180.0,float(ap_var.get())))\n"
            "        except: ap=53.0\n"
            "    result.append(shape_var.get()); result.append(sz); result.append(ap); result.append(color_var.get())\n"
            "    root.destroy()\n"
            "tk.Button(root,text='Place',width=10,command=_ok).grid(row=7+len(colors),column=0,columnspan=2,pady=(10,12))\n"
            "root.bind('<Return>',lambda e:_ok())\n"
            "root.mainloop()\n"
            "if not result: sys.exit(0)\n"
            "print(result[0]); print(result[1]); print(result[2]); print(result[3])\n"
        )
        try:
            result = subprocess.run(
                [sys.executable, "-c", script, _color_arg],
                capture_output=True,
                text=True,
                timeout=300,
            )
            lines = result.stdout.strip().splitlines()
            if len(lines) < 4 or lines[0] not in _shapes:
                return None
            return {
                "shape": lines[0],
                "size": int(lines[1]),
                "aperture": float(lines[2]),
                "color": lines[3] if lines[3] in _colors else "red",
            }
        except Exception as e:
            print(f"[Map] AoE picker failed: {e}")
            return None

    def _start_aoe_picker(self):
        """Non-blocking: run the AoE picker in a background thread."""
        import threading

        self._picking_aoe = True

        def _worker():
            params = self._run_aoe_picker_subprocess()
            self._picking_aoe = False
            if params:
                self._pending_aoe = params
                if params["shape"] == "sphere":
                    self.active_tool = "aoe_place"
                else:
                    self.active_tool = "aoe_anchor"
            else:
                self.active_tool = "select"

        threading.Thread(target=_worker, daemon=True).start()

    def _submit_aoe(self, ax: float, ay: float, angle: float):
        """Build and submit an aoe_add intent from the pending AoE params."""
        p = self._pending_aoe
        self._submit(
            {
                "action": "aoe_add",
                "anchor": [round(ax, 3), round(ay, 3)],
                "shape": p["shape"],
                "size": p["size"],
                "angle": round(angle, 2),
                "aperture": p.get("aperture", 53.0),
                "color": p["color"],
                "owner": self._player_name,  # None for DM
                "hidden": True,  # all AoEs hidden by default; owner/DM makes them visible
            }
        )

    def draw_lights(self, screen):
        """Draw the light glows above the map, below fog: a tint on every
        floor tile a light has a straight line to, fading with the distance.

        The DM's map works the glows out from the lights themselves.  A
        player's map is sent them by the DM's server, cut to the tiles in
        sight right now (``_scene_lights``, see _update_los): a light is not
        part of what is remembered about an explored area, so it does not
        show through the fog, and a light with nothing in sight is not known
        to the player's program at all."""
        if not self.map_data:
            return
        bounds = self._visible_tiles(screen)
        col0, col1, row0, row1 = bounds
        tile_surf = pygame.Surface((self.tile_size, self.tile_size), pygame.SRCALPHA)
        if self._player_name:
            for light, tiles in self._scene_lights:
                self._paint_glow(screen, tile_surf, light, tiles, bounds)
            return
        lights = self.server.all_lights()  # placed and carried
        if not lights:
            return
        darkness = self._darkness_now()  # swallows light: for the DM's view too
        for ls in lights:
            pos = ls.get("pos")
            radius = ls.get("radius", 4)
            if pos is None:
                continue
            lc, lr = pos
            if (lc, lr) in darkness:
                continue  # a light inside Darkness lights nothing
            if (
                lc + radius < col0
                or lc - radius >= col1
                or lr + radius < row0
                or lr - radius >= row1
            ):
                continue  # nothing this light reaches is on screen
            lit_tiles = compute_los(
                self.map_data,
                pos,
                radius,
                self.server.door_states,
                self.server.iron_door_states,
                self.server.secret_door_states,
                blocked=darkness,
            )
            tiles = [
                (tc, tr)
                for tc, tr in lit_tiles
                if (tc, tr) not in darkness and self.map_data[tr][tc] not in (0, 2)
            ]
            self._paint_glow(screen, tile_surf, ls, tiles, bounds)

    def _paint_glow(self, screen, tile_surf, light, tiles, bounds):
        """Tint *tiles* with the glow of *light* (``pos``, ``radius``,
        ``color``, ``alpha``), fading with the distance from it.  *bounds*
        are the tiles on screen (see _visible_tiles)."""
        col0, col1, row0, row1 = bounds
        ts = self.tile_size
        lc, lr = light["pos"]
        radius = light.get("radius", 4)
        color = light.get("color", "warm")
        alpha_max = light.get("alpha", 60)
        rgb = self._LIGHT_COLORS.get(color, (255, 180, 60))
        is_dark = color == "black"
        for tc, tr in tiles:
            if not (row0 <= tr < row1 and col0 <= tc < col1):
                continue  # off screen
            dist = math.sqrt((tc - lc) ** 2 + (tr - lr) ** 2)
            t = max(0.0, 1.0 - dist / radius)
            alpha = int(alpha_max * (t**0.55))
            if alpha <= 0:
                continue
            x = tc * ts + self.offset_x
            y = tr * ts + self.offset_y
            if is_dark:
                # Magical darkness: darken the tile with a semi-transparent black overlay
                tile_surf.fill((0, 0, 0, alpha))
                screen.blit(tile_surf, (x, y))
            else:
                # Pre-multiply RGB by alpha so the ADD blend honours the intensity slider.
                # BLEND_RGBA_ADD ignores the alpha channel — it adds R,G,B directly,
                # so we scale the colour down instead of relying on alpha.
                r = rgb[0] * alpha // 255
                g = rgb[1] * alpha // 255
                b = rgb[2] * alpha // 255
                tile_surf.fill((r, g, b, 255))
                screen.blit(tile_surf, (x, y), special_flags=pygame.BLEND_RGBA_ADD)

    def draw_aoes(self, screen):
        """Draw AoE tile overlays (before fog). Widgets are drawn separately by draw_aoe_widgets.

        The DM's map works out which tiles each AoE covers.  A player's map
        is sent, by the DM's server, the tiles to tint of each AoE it may
        show (``_scene_aoes``, see _update_los): those in sight, and for the
        player's own AoEs those explored.  Only the previews of what the
        player is placing, moving or turning are worked out here, from the
        map as the player knows it."""
        if not self.map_data:
            return
        ts = self.tile_size
        rows = len(self.map_data)
        cols = len(self.map_data[0])
        ox, oy = self.offset_x, self.offset_y
        is_dm = self._player_name is None

        def _tint(aoe_dict, tiles):
            color = aoe_dict.get("color", "red")
            rgb = self._AOE_COLORS.get(color, (220, 40, 40))
            alpha = self._AOE_ALPHAS.get(color, self._AOE_ALPHA)
            if aoe_dict.get("hidden", False):
                alpha //= 2  # not shown to the players yet
            surf = pygame.Surface((ts, ts), pygame.SRCALPHA)
            surf.fill((*rgb, alpha))
            for c, r in tiles:
                screen.blit(surf, (c * ts + ox, r * ts + oy))

        def _paint(aoe_dict):
            # The DM's map: the AoE as it is.  A player's map only draws
            # this way the preview of an AoE being placed, dragged or turned:
            # on the tiles it has, through the doors as last seen.
            tiles = _aoe_tiles(aoe_dict, rows, cols, self.map_data, *self._door_dicts())
            # Where Darkness and Magical Light overlap they cancel: neither
            # is drawn there.
            if is_active_darkness(aoe_dict) or is_active_magical_light(aoe_dict):
                tiles -= self._darkness_cancelled
            _tint(aoe_dict, tiles)

        dragging_id = self._dragging_aoe["id"] if self._dragging_aoe else None
        rotating_id = self._rotating_aoe["id"] if self._rotating_aoe else None
        if is_dm:
            self._darkness_now()  # the cancelled tiles, for the two zones
            for aoe in self.server.aoe_areas:
                if aoe["id"] == dragging_id and self._dragging_aoe_committed:
                    continue
                if aoe["id"] == rotating_id and self._rotating_aoe_committed:
                    continue
                _paint(aoe)
        else:
            for aoe, tiles in self._scene_aoes:
                if aoe["id"] == dragging_id and self._dragging_aoe_committed:
                    continue
                if aoe["id"] == rotating_id and self._rotating_aoe_committed:
                    continue
                _tint(aoe, tiles)

        if self._dragging_aoe is not None and self._dragging_aoe_committed:
            _paint(dict(self._dragging_aoe, anchor=list(self._dragging_aoe_anchor)))
        if self._rotating_aoe is not None and self._rotating_aoe_committed:
            _paint(dict(self._rotating_aoe, angle=self._rotating_aoe_angle))
        if self.active_tool == "aoe_rotate" and self._pending_aoe and self._aoe_anchor:
            _paint(
                dict(
                    self._pending_aoe,
                    anchor=list(self._aoe_anchor),
                    angle=self._aoe_preview_angle,
                )
            )

    def _light_at_handle(self, mx, my):
        """The placed light whose handle is under pixel (mx, my), or None.
        Only the DM has handles, and they react with the SEL tool only;
        carried lights have none (they are tokens)."""
        if self._player_name is not None or not self.map_data:
            return None
        if self.active_tool != "select":
            return None  # another tool owns the click (highlight, place, ...)
        ts, ox, oy = self.tile_size, self.offset_x, self.offset_y
        for light in reversed(self.server.light_sources):  # topmost drawn first
            pos = light.get("pos")
            if pos and _light_handle_rect(pos, ts, ox, oy).collidepoint(mx, my):
                return light
        return None

    def _light_at_switch(self, mx, my):
        """The placed light whose on/off button is under pixel (mx, my), or
        None.  Same conditions as the handle."""
        if self._player_name is not None or not self.map_data:
            return None
        if self.active_tool != "select":
            return None
        ts, ox, oy = self.tile_size, self.offset_x, self.offset_y
        for light in reversed(self.server.light_sources):
            pos = light.get("pos")
            if pos and _light_switch_rect(pos, ts, ox, oy).collidepoint(mx, my):
                return light
        return None

    def _drag_light(self, mx, my):
        """Mouse moved while a light handle is held: past the threshold it
        becomes a move (before that, a release is a click: remove)."""
        if self._dragging_light is not None and not self._dragging_light_committed:
            sx, sy = self._dragging_light_start
            if math.hypot(mx - sx, my - sy) > 4:
                self._dragging_light_committed = True

    def _drop_light(self, mx, my):
        """Mouse released on a held light handle: move the light to the tile
        under the cursor if it was dragged, remove it if it was just clicked."""
        light, moved = self._dragging_light, self._dragging_light_committed
        self._dragging_light = None
        self._dragging_light_committed = False
        if light is None:
            return
        if not moved:
            self._submit({"action": "remove_light_source", "pos": light["pos"]})
            return
        col = (mx - self.offset_x) // self.tile_size
        row = (my - self.offset_y) // self.tile_size
        on_map = 0 <= row < len(self.map_data) and 0 <= col < len(self.map_data[0])
        if on_map and [col, row] != list(light["pos"]):
            self._submit(
                {"action": "move_light_source", "pos": light["pos"], "to": [col, row]}
            )
        # dropped off the map, or back on its own tile: nothing happens

    def draw_light_handles(self, screen, mouse_pos=None):
        """Draw the handle of every placed light (DM only), on top of tokens:
        a disc in the light's colour with an ×.  The one being dragged
        follows the cursor, and the tile it would land on is outlined."""
        if self._player_name is not None or not self.map_data:
            return
        ts, ox, oy = self.tile_size, self.offset_x, self.offset_y
        col0, col1, row0, row1 = self._visible_tiles(screen)
        for light in self.server.light_sources:
            pos = light.get("pos")
            if not pos:
                continue
            dragged = light is self._dragging_light and self._dragging_light_committed
            if dragged and mouse_pos:
                mx, my = mouse_pos
                col, row = (mx - ox) // ts, (my - oy) // ts
                if 0 <= row < len(self.map_data) and 0 <= col < len(self.map_data[0]):
                    pygame.draw.rect(
                        screen, (255, 255, 255), (col * ts + ox, row * ts + oy, ts, ts), 2
                    )
                center = (mx, my)
            elif col0 <= pos[0] < col1 and row0 <= pos[1] < row1:
                center = _light_handle_rect(pos, ts, ox, oy).center
            else:
                continue
            color = light.get("color", "warm")
            rgb = self._LIGHT_COLORS.get(color, (255, 180, 60))
            dark = color == "black"
            is_off = bool(light.get("off"))
            fill = (45, 45, 55) if dark else rgb
            if is_off and not dark:
                fill = tuple(v * 2 // 5 for v in rgb)  # a put-out light: dimmed
            mark = (255, 255, 255) if dark or is_off else (40, 30, 20)
            pygame.draw.circle(screen, fill, center, 8)
            pygame.draw.circle(screen, mark, center, 8, 1)
            if self._toolbar_font:
                lbl = self._toolbar_font.render("\u00d7", True, mark)
                screen.blit(lbl, lbl.get_rect(center=center))
            if dragged:
                continue
            # On/off button beside it: green with a small sun when lit, grey
            # and struck through when put out (as the eye of a hidden AoE).
            sx, sy = _light_switch_rect(pos, ts, ox, oy).center
            white = (255, 255, 255)
            disc = (90, 90, 110) if is_off else (60, 160, 60)
            pygame.draw.circle(screen, disc, (sx, sy), 8)
            pygame.draw.circle(screen, white, (sx, sy), 2)
            rays = ((0, -5), (4, -3), (5, 0), (4, 3), (0, 5), (-4, 3), (-5, 0), (-4, -3))
            for dx, dy in rays:
                inner = (sx + dx * 3 // 5, sy + dy * 3 // 5)
                pygame.draw.line(screen, white, inner, (sx + dx, sy + dy), 1)
            if is_off:
                pygame.draw.line(
                    screen, (255, 80, 80), (sx - 4, sy - 3), (sx + 4, sy + 3), 2
                )

    def draw_aoe_widgets(self, screen):
        """Draw per-AoE control widgets (×, eye, ↺) on top of tokens."""
        if not self.map_data or self.active_tool in (
            "aoe_place",
            "aoe_anchor",
            "aoe_rotate",
        ):
            return
        ts = self.tile_size
        ox, oy = self.offset_x, self.offset_y
        is_dm = self._player_name is None
        dragging_id = self._dragging_aoe["id"] if self._dragging_aoe else None
        rotating_id = self._rotating_aoe["id"] if self._rotating_aoe else None

        for aoe in self.server.aoe_areas:
            owner = aoe.get("owner")
            is_own = is_dm or owner == self._player_name
            if not is_own:
                continue
            rgb = self._AOE_COLORS.get(aoe.get("color", "red"), (220, 40, 40))
            hidden = aoe.get("hidden", False)

            anchor = (
                list(self._dragging_aoe_anchor)
                if (self._dragging_aoe_committed and aoe["id"] == dragging_id)
                else aoe["anchor"]
            )

            # Anchor widget (×) — move/delete
            btn = _aoe_remove_rect({"anchor": anchor}, ts, ox, oy)
            pygame.draw.circle(screen, (200, 60, 60), btn.center, btn.width // 2)
            if self._toolbar_font:
                lbl = self._toolbar_font.render("\u00d7", True, (255, 255, 255))
                screen.blit(lbl, lbl.get_rect(center=btn.center))

            # Eye widget — DM always; player if they own the AoE and have aoe permission
            if is_dm or (is_own and self._can_place_aoe()):
                ebtn = _aoe_hide_rect({"anchor": anchor}, ts, ox, oy)
                eye_col = (90, 90, 110) if hidden else (60, 160, 60)
                pygame.draw.circle(screen, eye_col, ebtn.center, ebtn.width // 2)
                ecx, ecy = ebtn.center
                pygame.draw.ellipse(
                    screen, (255, 255, 255), pygame.Rect(ecx - 4, ecy - 2, 8, 5), 1
                )
                pygame.draw.circle(screen, (255, 255, 255), (ecx, ecy), 2)
                if hidden:
                    pygame.draw.line(
                        screen, (255, 80, 80), (ecx - 4, ecy - 3), (ecx + 4, ecy + 3), 2
                    )

            # Rotation widget (↺) for cone/line
            if aoe["shape"] != "sphere":
                angle = (
                    self._rotating_aoe_angle
                    if (self._rotating_aoe_committed and aoe["id"] == rotating_id)
                    else aoe["angle"]
                )
                rbtn = _aoe_rotate_rect(
                    {"anchor": anchor, "angle": angle, "size": aoe["size"]}, ts, ox, oy
                )
                pygame.draw.circle(screen, rgb, rbtn.center, rbtn.width // 2)
                cx2, cy2 = rbtn.center
                pygame.draw.arc(
                    screen,
                    (255, 255, 255),
                    pygame.Rect(cx2 - 4, cy2 - 4, 8, 8),
                    math.radians(30),
                    math.radians(330),
                    2,
                )
                tip_x = cx2 + round(4 * math.cos(math.radians(30)))
                tip_y = cy2 - round(4 * math.sin(math.radians(30)))
                pygame.draw.polygon(
                    screen,
                    (255, 255, 255),
                    [
                        (tip_x, tip_y),
                        (tip_x - 3, tip_y - 2),
                        (tip_x + 1, tip_y - 3),
                    ],
                )

    def is_tile_occupied(self, col, row, ignore_token=None):
        for c in self.server.combatants:
            if c == ignore_token or not c.pos:
                continue
            cx, cy = c.pos
            s = c.size
            if cx <= col < cx + s and cy <= row < cy + s:
                return True
        return False

    def _footprint_ok(self, col, row, size, ignore_token=None):
        """Return True if every tile in the size×size footprint is placeable and unoccupied."""
        for dc in range(size):
            for dr in range(size):
                if not self._is_placeable(col + dc, row + dr):
                    return False
                if self.is_tile_occupied(col + dc, row + dr, ignore_token=ignore_token):
                    return False
        return True

    # ------------------------------------------------------------------
    # Server event handling (pub/sub)
    # ------------------------------------------------------------------

    def handle_server_event(self, event: dict):
        """Handle a server event — called on whatever thread submitted the triggering intent."""
        if event.get("type") == "snapshot":
            self._sync_from_snapshot(event["state"])
            return

        action = event.get("action")

        if action == "selection_changed":
            name = event["name"]
            selector = event.get("selector")
            if selector:
                self._remote_selections[selector] = (name, event.get("color", "white"))
            else:
                self.selected_token = next(
                    (c for c in self.server.combatants if c.name == name), None
                )

        elif action == "selection_cleared":
            selector = event.get("selector")
            if selector:
                self._remote_selections.pop(selector, None)
            else:
                self.selected_token = None

        elif action == "turn_advanced":
            # Advancing turn naturally deselects the map token
            self.selected_token = None

        elif action == "history_applied":
            kind, label = event.get("kind"), event.get("label")
            if label is None:
                text = f"Nothing to {kind}"
            else:
                text = f"{'Undid' if kind == 'undo' else 'Redid'}: {label}"
            self._flash = (text, time.monotonic() + 2.5)

        elif action == "combatant_added":
            c_dict = event.get("combatant", {})
            name = c_dict.get("name")
            c = next((x for x in self.server.combatants if x.name == name), None)
            if c:
                if c.pos is None:
                    self.unplaced.append(c)
                if c.icon and c.icon not in self.icons:
                    self.load_icon(c.icon)

        elif action == "token_placed":
            name = event["name"]
            self.unplaced = [c for c in self.unplaced if c.name != name]

        elif action == "player_lock_changed":
            # If select lock removed while highlight tool is active, revert to select
            if (
                event.get("lock_type") == "select"
                and not event.get("locked")
                and self.active_tool == "highlight"
            ):
                self.active_tool = "select"

        elif action == "recenter_all":
            pos = event.get("pos")
            if pos and self.map_data:
                col, row = pos
                screen = pygame.display.get_surface()
                if screen:
                    sw, sh = screen.get_size()
                    self.offset_x = sw // 2 - col * self.tile_size - self.tile_size // 2
                    self.offset_y = sh // 2 - row * self.tile_size - self.tile_size // 2

        elif action == "explored_updated":
            # Only relevant in player mode; accumulate into local explored set
            new_tiles = {tuple(t) for t in event.get("new_tiles", [])}
            self._explored_tiles.update(new_tiles)
            if event.get("tiles"):
                self._minimap_stale = True  # the map itself has grown

        elif action == "doors_seen":
            if event.get("tiles"):
                self._minimap_stale = True

        elif action == "view_updated":
            # The tokens in sight and the objects on explored tiles come
            # with the view: have their images ready.
            if pygame.get_init():
                for c in self.server.combatants:
                    if c.icon and c.icon not in self.icons:
                        self.load_icon(c.icon)
                for obj in self.server.map_objects:
                    icon = obj.get("icon")
                    if icon and icon not in self.object_icons:
                        self.load_object_icon(icon)
            self._take_selections()

        elif action == "map_loaded":
            # Map coords are now meaningless for old fog state — full reset
            if self._player_name:
                self._explored_tiles = set()
                self.server.known_doors.pop(self._player_name, None)

        elif action == "visibility_radius_changed":
            pass  # server.visibility_radius already updated by player_client; LOS recomputed next frame

        elif action == "map_object_added":
            obj = event.get("object")
            if obj and pygame.get_init():
                icon = obj.get("icon")
                if icon and icon not in self.object_icons:
                    self.load_object_icon(icon)

        elif action == "map_object_removed":
            pass  # server.map_objects already updated; rendering picks up on next frame

        elif action == "light_source_added":
            pass  # server.light_sources already updated; cache will build on next draw

        elif action == "light_source_removed":
            pass  # server.light_sources already updated; rendering picks up on next frame

        elif action in ("light_source_moved", "light_source_switched"):
            pass  # the same: the light dict already holds the change

        elif action == "aoe_added":
            pass  # server.aoe_areas already updated; draw_aoes picks up on next frame

        elif action == "aoe_removed":
            pass  # server.aoe_areas already updated; draw_aoes picks up on next frame

        elif action == "chat_message":
            if self._chat_toggle_fn is not None:
                self._chat_unread = True
                if self._ping_sound:
                    self._ping_sound.play()

        elif action == "dice_rolled":
            # Our own throw coming back from the server, or (DM) a player's.
            self._dice_mat.add_throw(
                event.get("from", "DM"),
                _resolve_color(event.get("color")),
                event.get("results", []),
            )

    def _init_player_view(self, player_name: str):
        """Set mid-zoom and center the view on the player's token (called once on first snapshot).
        For a no-zoom recenter use _recenter_on_player() instead."""
        mid_zoom = (self.min_tile_size + self.max_tile_size) // 2
        self.tile_size = mid_zoom
        (
            self.floor_texture,
            self.wall_texture,
            self.wooden_door_closed_texture,
            self.wooden_door_open_texture,
            self.iron_door_closed_texture,
            self.iron_door_open_texture,
            self.secret_door_texture,
            self.trap_texture,
            self.grass_texture,
        ) = self.scale_textures(self.tile_size)
        self.rescale_icons()

        token = next(
            (c for c in self.server.combatants if c.name == player_name and c.pos), None
        )
        screen_w, screen_h = pygame.display.get_surface().get_size()
        if token:
            col, row = token.pos
        else:
            # Fall back to map centre if token isn't placed yet
            col = len(self.map_data[0]) // 2
            row = len(self.map_data) // 2
        self.offset_x = screen_w // 2 - col * self.tile_size - self.tile_size // 2
        self.offset_y = screen_h // 2 - row * self.tile_size - self.tile_size // 2

    def _recenter_on_player(self):
        """Re-center the view on the player's token without changing zoom."""
        if not self._player_name or not self.map_data:
            return
        token = next(
            (
                c
                for c in self.server.combatants
                if c.name == self._player_name and c.pos
            ),
            None,
        )
        if not token:
            return
        col, row = token.pos
        screen_w, screen_h = pygame.display.get_surface().get_size()
        self.offset_x = screen_w // 2 - col * self.tile_size - self.tile_size // 2
        self.offset_y = screen_h // 2 - row * self.tile_size - self.tile_size // 2

    def _take_selections(self):
        """A player's map: show the selections the DM's server sent (those on
        tokens the character sees; ``server.player_selections``).  The DM's
        map follows the selection events themselves."""
        sent = self.server.player_selections
        if not self._player_name or sent is None:
            return
        self.selected_token = next(
            (c for c in self.server.combatants if c.name == sent.get("dm")), None
        )
        self._remote_selections = {
            selector: (name, colour)
            for selector, (name, colour) in sent.get("players", {}).items()
        }

    def _sync_from_snapshot(self, state):
        """Rebuild local view state from a server snapshot (e.g. after load or initial connect)."""
        # The DM's snapshot holds the whole map.  A player's holds the tiles
        # the character has seen, which the mirror keeps as a grid, blank
        # elsewhere; later tiles are written into that same grid as they are
        # explored (see handle_server_event), so the map keeps the object.
        grid = state.get("map_grid")
        if not grid and state.get("map_size"):
            grid = self.server.map_grid
        if grid:
            self.map_data = grid
            import pygame as _pg

            if _pg.get_init():
                self._build_minimap_surface()
        self.unplaced = [c for c in self.server.combatants if c.pos is None]
        import pygame as _pg

        if _pg.get_init():
            for c in self.server.combatants:
                if c.icon and c.icon not in self.icons:
                    self.load_icon(c.icon)
            for obj in self.server.map_objects:
                icon = obj.get("icon")
                if icon and icon not in self.object_icons:
                    self.load_object_icon(icon)
        self.selected_token = None
        self._remote_selections.clear()
        self._take_selections()
        # Restore fog state for player mode — union so periodic snapshots never shrink memory
        if self._player_name:
            player_explored = self.server.explored_tiles.get(self._player_name, set())
            self._explored_tiles |= set(player_explored)
            # An undo took back what one step revealed (see _apply_forgotten_tiles)
            forgotten = state.get("forget_tiles", {}).get(self._player_name)
            if forgotten:
                self._pending_forget.append({tuple(t) for t in forgotten})

    # ------------------------------------------------------------------
    # Toolbar helpers
    # ------------------------------------------------------------------

    def _can_highlight(self) -> bool:
        """DM can always highlight; players only when their select lock is on."""
        if self._player_name is None:
            return True
        return bool(self.server.player_selection_locks.get(self._player_name))

    def _can_place_aoe(self) -> bool:
        """DM can always place AoEs; players only when their aoe lock is on."""
        if self._player_name is None:
            return True
        return bool(self.server.player_aoe_locks.get(self._player_name))

    def _toolbar_layout(self, screen_w: int) -> tuple:
        """Place the toolbar buttons in two columns.

        Returns ``(rects, separators)``: the button rects by name, and the y
        of the line drawn between each group of buttons.  A button that is
        not available in this mode (chat for the DM, objects for a player…)
        is simply absent, and the ones after it close the gap.
        """
        if self._player_name is None:
            groups = [
                ["select", "highlight", "ruler", "clear"],
                [
                    "add_object",
                    "remove_object",
                    "add_light",
                    "add_aoe",
                    "recenter_all",
                ],
                ["dice"],
            ]
        else:
            groups = [
                ["select", "highlight", "ruler", "clear"],
                ["add_aoe", "recenter"],
                ["chat", "dice"],
            ]
        if self._chat_toggle_fn is None:
            groups = [[key for key in group if key != "chat"] for group in groups]

        size, gap, margin = 44, 8, 8
        left = screen_w - TOOLBAR_WIDTH + margin
        rects, separators = {}, []
        y = 12
        for group in groups:
            if not group:
                continue
            if rects:
                separators.append(y)  # halfway between the two groups
                y += gap
            for i, key in enumerate(group):
                column, row = i % 2, i // 2
                rects[key] = pygame.Rect(
                    left + column * (size + gap), y + row * (size + gap), size, size
                )
            y += ((len(group) + 1) // 2) * (size + gap)
        return rects, separators

    def _toolbar_button_rects(self, screen_w: int) -> dict:
        """Toolbar button rects by name, for the current screen width."""
        return self._toolbar_layout(screen_w)[0]

    def _handle_toolbar_click(self, mx, my):
        screen_w = pygame.display.get_surface().get_width()
        rects = self._toolbar_button_rects(screen_w)
        if rects["select"].collidepoint(mx, my):
            self.active_tool = "select"
        elif rects["highlight"].collidepoint(mx, my):
            if self._can_highlight():
                self.active_tool = "highlight"
        elif rects["ruler"].collidepoint(mx, my):
            self.active_tool = "select" if self.active_tool == "ruler" else "ruler"
        elif rects["clear"].collidepoint(mx, my):
            if self._player_name:
                self._submit(
                    {"action": "clear_highlights"}
                )  # bridge injects owner/color
            else:
                self._submit(
                    {"action": "clear_highlights", "owner": "DM", "color": "gold"}
                )
        elif rects.get("chat") and rects["chat"].collidepoint(mx, my):
            if self._chat_toggle_fn:
                self._chat_toggle_fn()
                self._chat_visible = not self._chat_visible
                if self._chat_visible:
                    self._chat_unread = False
        elif rects.get("recenter") and rects["recenter"].collidepoint(mx, my):
            self._recenter_on_player()
        elif rects.get("recenter_all") and rects["recenter_all"].collidepoint(mx, my):
            self.active_tool = (
                "highlight" if self.active_tool == "recenter_pick" else "recenter_pick"
            )
        elif rects.get("add_object") and rects["add_object"].collidepoint(mx, my):
            if self.active_tool in ("add_object", "picking_object"):
                self.active_tool = "select"
                self._pending_object_icon = None
                self._picking_object = False
            elif not self._picking_object:
                self._start_object_picker()
        elif rects.get("remove_object") and rects["remove_object"].collidepoint(mx, my):
            self.active_tool = (
                "select" if self.active_tool == "remove_object" else "remove_object"
            )
        elif rects.get("add_light") and rects["add_light"].collidepoint(mx, my):
            if self.active_tool in ("add_light",) or self._picking_light:
                self.active_tool = "select"
                self._pending_light = None
                self._picking_light = False
            elif not self._picking_light:
                self._start_light_picker()
        elif rects.get("add_aoe") and rects["add_aoe"].collidepoint(mx, my):
            if not self._can_place_aoe():
                return
            if (
                self.active_tool in ("aoe_place", "aoe_anchor", "aoe_rotate")
                or self._picking_aoe
            ):
                self.active_tool = "select"
                self._pending_aoe = None
                self._aoe_anchor = None
                self._picking_aoe = False
            elif not self._picking_aoe:
                self._start_aoe_picker()
        elif rects["dice"].collidepoint(mx, my):
            self._dice_mat.toggle()

    def _submit_dice_roll(self, counts: dict):
        """Ask the server to roll; the result comes back as a dice_rolled event."""
        self._submit(
            {"action": "dice_roll", "counts": {str(s): n for s, n in counts.items()}}
        )

    def _dice_bounds(self, screen) -> "pygame.Rect":
        """Area the dice mat may occupy: the map view, left of the toolbar."""
        sw, sh = screen.get_size()
        return pygame.Rect(0, 0, sw - TOOLBAR_WIDTH, sh)

    def _draw_toolbar(self, screen):
        sw, sh = screen.get_size()
        x0 = sw - TOOLBAR_WIDTH

        # Background strip + left divider
        pygame.draw.rect(screen, (25, 25, 35), (x0, 0, TOOLBAR_WIDTH, sh))
        pygame.draw.line(screen, (70, 70, 90), (x0, 0), (x0, sh), 1)

        rects, separators = self._toolbar_layout(sw)
        for sep_y in separators:
            pygame.draw.line(screen, (55, 55, 70), (x0 + 8, sep_y), (sw - 8, sep_y), 1)
        can_hl = self._can_highlight()
        is_sel = self.active_tool == "select"
        is_hl = self.active_tool == "highlight"
        is_ruler = self.active_tool == "ruler"

        _BG_ACTIVE = (55, 85, 55)
        _BG_INACTIVE = (45, 45, 60)
        _BG_DISABLED = (35, 35, 42)
        _BG_CLEAR = (80, 42, 42)
        _BORDER = (90, 90, 110)
        _ICON = (220, 220, 230)
        _ICON_ACTIVE = (200, 240, 200)
        _ICON_DIM = (90, 90, 105)

        # --- Select button ---
        bg = _BG_ACTIVE if is_sel else _BG_INACTIVE
        pygame.draw.rect(screen, bg, rects["select"], border_radius=4)
        pygame.draw.rect(screen, _BORDER, rects["select"], 1, border_radius=4)
        cx, cy = rects["select"].centerx, rects["select"].centery - 6
        ic = _ICON_ACTIVE if is_sel else _ICON
        # Cursor: filled triangle (arrow-like)
        pts = [
            (cx - 7, cy - 8),
            (cx - 7, cy + 7),
            (cx - 1, cy + 3),
            (cx + 1, cy + 8),
            (cx + 4, cy + 6),
            (cx + 2, cy + 1),
            (cx + 7, cy + 1),
        ]
        pygame.draw.polygon(screen, ic, pts)

        # --- Highlight button ---
        bg = _BG_ACTIVE if is_hl else (_BG_INACTIVE if can_hl else _BG_DISABLED)
        pygame.draw.rect(screen, bg, rects["highlight"], border_radius=4)
        pygame.draw.rect(screen, _BORDER, rects["highlight"], 1, border_radius=4)
        cx, cy = rects["highlight"].centerx, rects["highlight"].centery - 6
        ic = _ICON_ACTIVE if is_hl else (_ICON if can_hl else _ICON_DIM)
        # Star: 5-pointed
        r_out, r_in = 10, 4
        star_pts = []
        for i in range(10):
            angle = -math.pi / 2 + i * math.pi / 5
            r = r_out if i % 2 == 0 else r_in
            star_pts.append((cx + r * math.cos(angle), cy + r * math.sin(angle)))
        pygame.draw.polygon(screen, ic, star_pts)

        # --- Ruler button ---
        bg = _BG_ACTIVE if is_ruler else _BG_INACTIVE
        pygame.draw.rect(screen, bg, rects["ruler"], border_radius=4)
        pygame.draw.rect(screen, _BORDER, rects["ruler"], 1, border_radius=4)
        cx, cy = rects["ruler"].centerx, rects["ruler"].centery - 6
        ic = _ICON_ACTIVE if is_ruler else _ICON
        # Ruler: a flat bar with tick marks along its top edge
        pygame.draw.rect(screen, ic, (cx - 11, cy - 5, 22, 10), 1)
        for i, tx in enumerate(range(cx - 7, cx + 8, 4)):
            pygame.draw.line(
                screen, ic, (tx, cy - 5), (tx, cy - 1 if i % 2 else cy + 1), 1
            )

        # --- Clear button ---
        pygame.draw.rect(screen, _BG_CLEAR, rects["clear"], border_radius=4)
        pygame.draw.rect(screen, _BORDER, rects["clear"], 1, border_radius=4)
        cx, cy = rects["clear"].centerx, rects["clear"].centery - 6
        pygame.draw.line(screen, _ICON, (cx - 7, cy - 7), (cx + 7, cy + 7), 2)
        pygame.draw.line(screen, _ICON, (cx + 7, cy - 7), (cx - 7, cy + 7), 2)

        # --- Chat button (player mode only) ---
        if self._chat_toggle_fn is not None:
            is_chat = self._chat_visible
            bg = _BG_ACTIVE if is_chat else _BG_INACTIVE
            pygame.draw.rect(screen, bg, rects["chat"], border_radius=4)
            pygame.draw.rect(screen, _BORDER, rects["chat"], 1, border_radius=4)
            cx, cy = rects["chat"].centerx, rects["chat"].centery - 6
            ic = _ICON_ACTIVE if is_chat else _ICON
            # Chat bubble icon: rounded rect + small tail triangle
            bubble = pygame.Rect(cx - 10, cy - 8, 20, 14)
            pygame.draw.rect(screen, ic, bubble, 2, border_radius=3)
            tail = [(cx - 4, cy + 6), (cx - 9, cy + 11), (cx + 1, cy + 6)]
            pygame.draw.polygon(screen, ic, tail)

        # --- Recenter-all button (DM only) ---
        if rects.get("recenter_all"):
            is_picking = self.active_tool == "recenter_pick"
            bg = (70, 55, 85) if is_picking else _BG_INACTIVE
            pygame.draw.rect(screen, bg, rects["recenter_all"], border_radius=4)
            pygame.draw.rect(screen, _BORDER, rects["recenter_all"], 1, border_radius=4)
            cx, cy = rects["recenter_all"].centerx, rects["recenter_all"].centery - 6
            ic = (200, 170, 240) if is_picking else _ICON
            # Eye icon: outer almond shape + pupil
            pygame.draw.ellipse(screen, ic, (cx - 10, cy - 5, 20, 10), 2)
            pygame.draw.circle(screen, ic, (cx, cy), 3)

        # --- Add Object button (DM only) ---
        if rects.get("add_object"):
            is_add_obj = self.active_tool == "add_object"
            is_picking = self._picking_object
            bg = (
                (40, 70, 40)
                if is_add_obj
                else ((60, 60, 30) if is_picking else _BG_INACTIVE)
            )
            pygame.draw.rect(screen, bg, rects["add_object"], border_radius=4)
            pygame.draw.rect(screen, _BORDER, rects["add_object"], 1, border_radius=4)
            cx, cy = rects["add_object"].centerx, rects["add_object"].centery - 6
            ic = (
                (130, 220, 130)
                if is_add_obj
                else ((220, 220, 100) if is_picking else _ICON)
            )
            # "+" icon
            pygame.draw.line(screen, ic, (cx, cy - 9), (cx, cy + 9), 2)
            pygame.draw.line(screen, ic, (cx - 9, cy), (cx + 9, cy), 2)
            # small square to suggest a tile
            pygame.draw.rect(screen, ic, (cx + 3, cy + 3, 7, 7), 1)

        # --- Remove Object button (DM only) ---
        if rects.get("remove_object"):
            is_rem_obj = self.active_tool == "remove_object"
            bg = (70, 40, 40) if is_rem_obj else _BG_INACTIVE
            pygame.draw.rect(screen, bg, rects["remove_object"], border_radius=4)
            pygame.draw.rect(
                screen, _BORDER, rects["remove_object"], 1, border_radius=4
            )
            cx, cy = rects["remove_object"].centerx, rects["remove_object"].centery - 6
            ic = (220, 130, 130) if is_rem_obj else _ICON
            # Eraser-like "–" with strike-through square
            pygame.draw.rect(screen, ic, (cx - 8, cy - 8, 16, 16), 1)
            pygame.draw.line(screen, ic, (cx - 8, cy - 8), (cx + 8, cy + 8), 2)

        # --- Add Light button (DM only) ---
        if rects.get("add_light"):
            is_add_light = self.active_tool == "add_light"
            is_pick_light = self._picking_light
            bg = (
                (55, 50, 20)
                if is_add_light
                else ((60, 55, 20) if is_pick_light else _BG_INACTIVE)
            )
            pygame.draw.rect(screen, bg, rects["add_light"], border_radius=4)
            pygame.draw.rect(screen, _BORDER, rects["add_light"], 1, border_radius=4)
            cx, cy = rects["add_light"].centerx, rects["add_light"].centery - 6
            ic = (255, 220, 80) if (is_add_light or is_pick_light) else _ICON
            # Sun/flame icon: circle + rays
            pygame.draw.circle(screen, ic, (cx, cy), 5, 2)
            for angle_deg in range(0, 360, 45):
                angle = math.radians(angle_deg)
                x1 = int(cx + 7 * math.cos(angle))
                y1 = int(cy + 7 * math.sin(angle))
                x2 = int(cx + 11 * math.cos(angle))
                y2 = int(cy + 11 * math.sin(angle))
                pygame.draw.line(screen, ic, (x1, y1), (x2, y2), 1)

        # --- Add AoE button (DM always; player always visible, greyed when no permission) ---
        if rects.get("add_aoe"):
            is_aoe = self.active_tool in ("aoe_place", "aoe_anchor", "aoe_rotate")
            is_pick_aoe = self._picking_aoe
            can_aoe = self._can_place_aoe()
            bg = (
                (70, 30, 30)
                if is_aoe
                else ((60, 40, 30) if is_pick_aoe else _BG_INACTIVE)
            )
            pygame.draw.rect(screen, bg, rects["add_aoe"], border_radius=4)
            pygame.draw.rect(screen, _BORDER, rects["add_aoe"], 1, border_radius=4)
            cx, cy = rects["add_aoe"].centerx, rects["add_aoe"].centery - 6
            if not can_aoe:
                ic = (60, 60, 70)  # greyed out — no permission
            elif is_aoe or is_pick_aoe:
                ic = (220, 80, 80)
            else:
                ic = _ICON
            # Circle with blast lines to suggest an explosion
            pygame.draw.circle(screen, ic, (cx, cy), 7, 2)
            for angle_deg in (0, 60, 120, 180, 240, 300):
                angle_r = math.radians(angle_deg)
                x1 = int(cx + 9 * math.cos(angle_r))
                y1 = int(cy + 9 * math.sin(angle_r))
                x2 = int(cx + 13 * math.cos(angle_r))
                y2 = int(cy + 13 * math.sin(angle_r))
                pygame.draw.line(screen, ic, (x1, y1), (x2, y2), 1)

        # --- Recenter button (player mode only) ---
        if rects.get("recenter"):
            pygame.draw.rect(screen, _BG_INACTIVE, rects["recenter"], border_radius=4)
            pygame.draw.rect(screen, _BORDER, rects["recenter"], 1, border_radius=4)
            cx, cy = rects["recenter"].centerx, rects["recenter"].centery - 6
            # Crosshair icon
            pygame.draw.circle(screen, _ICON, (cx, cy), 7, 2)
            pygame.draw.line(screen, _ICON, (cx - 11, cy), (cx - 8, cy), 2)
            pygame.draw.line(screen, _ICON, (cx + 8, cy), (cx + 11, cy), 2)
            pygame.draw.line(screen, _ICON, (cx, cy - 11), (cx, cy - 8), 2)
            pygame.draw.line(screen, _ICON, (cx, cy + 8), (cx, cy + 11), 2)

        # --- Dice mat button (everyone) ---
        is_dice = self._dice_mat.visible
        bg = _BG_ACTIVE if is_dice else _BG_INACTIVE
        pygame.draw.rect(screen, bg, rects["dice"], border_radius=4)
        pygame.draw.rect(screen, _BORDER, rects["dice"], 1, border_radius=4)
        _draw_dice_icon(
            screen,
            rects["dice"].centerx,
            rects["dice"].centery - 6,
            _ICON_ACTIVE if is_dice else _ICON,
        )

        # Labels beneath icons
        if self._toolbar_font:
            for key, label, active in [
                ("select", "SEL", is_sel),
                ("highlight", "HL", is_hl),
                ("ruler", "RULER", is_ruler),
            ]:
                r = rects[key]
                ic = (
                    _ICON_ACTIVE
                    if active
                    else (_ICON if (key != "highlight" or can_hl) else _ICON_DIM)
                )
                surf = self._toolbar_font.render(label, True, ic)
                screen.blit(
                    surf, (r.x + (r.width - surf.get_width()) // 2, r.bottom - 13)
                )
            clr_surf = self._toolbar_font.render("CLR", True, _ICON)
            r = rects["clear"]
            screen.blit(
                clr_surf, (r.x + (r.width - clr_surf.get_width()) // 2, r.bottom - 13)
            )
            # Gold label: a throw arrived while the mat was closed (like CHAT)
            dice_surf = self._toolbar_font.render(
                "DICE",
                True,
                (255, 200, 50)
                if self._dice_mat.unread
                else (_ICON_ACTIVE if is_dice else _ICON),
            )
            r = rects["dice"]
            screen.blit(
                dice_surf, (r.x + (r.width - dice_surf.get_width()) // 2, r.bottom - 13)
            )
            if self._chat_toggle_fn is not None:
                ic = (
                    (255, 200, 50)
                    if self._chat_unread
                    else (_ICON_ACTIVE if self._chat_visible else _ICON)
                )
                chat_surf = self._toolbar_font.render("CHAT", True, ic)
                r = rects["chat"]
                screen.blit(
                    chat_surf,
                    (r.x + (r.width - chat_surf.get_width()) // 2, r.bottom - 13),
                )
            if rects.get("recenter"):
                ctr_surf = self._toolbar_font.render("CTR", True, _ICON)
                r = rects["recenter"]
                screen.blit(
                    ctr_surf,
                    (r.x + (r.width - ctr_surf.get_width()) // 2, r.bottom - 13),
                )
            if rects.get("recenter_all"):
                is_picking = self.active_tool == "recenter_pick"
                ic = (200, 170, 240) if is_picking else _ICON
                eye_surf = self._toolbar_font.render("POINT", True, ic)
                r = rects["recenter_all"]
                screen.blit(
                    eye_surf,
                    (r.x + (r.width - eye_surf.get_width()) // 2, r.bottom - 13),
                )
            if rects.get("add_object"):
                is_add_obj = self.active_tool == "add_object"
                is_picking = self._picking_object
                ic = (
                    (130, 220, 130)
                    if is_add_obj
                    else ((220, 220, 100) if is_picking else _ICON)
                )
                label = "..." if is_picking else "OBJ+"
                surf = self._toolbar_font.render(label, True, ic)
                r = rects["add_object"]
                screen.blit(
                    surf, (r.x + (r.width - surf.get_width()) // 2, r.bottom - 13)
                )
            if rects.get("remove_object"):
                is_rem_obj = self.active_tool == "remove_object"
                ic = (220, 130, 130) if is_rem_obj else _ICON
                surf = self._toolbar_font.render("OBJ-", True, ic)
                r = rects["remove_object"]
                screen.blit(
                    surf, (r.x + (r.width - surf.get_width()) // 2, r.bottom - 13)
                )
            if rects.get("add_light"):
                is_add_light = self.active_tool == "add_light"
                is_pick_light = self._picking_light
                ic = (255, 220, 80) if (is_add_light or is_pick_light) else _ICON
                label = "..." if is_pick_light else "LIT+"
                surf = self._toolbar_font.render(label, True, ic)
                r = rects["add_light"]
                screen.blit(
                    surf, (r.x + (r.width - surf.get_width()) // 2, r.bottom - 13)
                )
            if rects.get("add_aoe"):
                is_aoe = self.active_tool in ("aoe_place", "aoe_anchor", "aoe_rotate")
                is_pick_aoe = self._picking_aoe
                ic = (220, 80, 80) if (is_aoe or is_pick_aoe) else _ICON
                label = "..." if is_pick_aoe else "AOE"
                surf = self._toolbar_font.render(label, True, ic)
                r = rects["add_aoe"]
                screen.blit(
                    surf, (r.x + (r.width - surf.get_width()) // 2, r.bottom - 13)
                )

    # ------------------------------------------------------------------
    # Highlight rendering
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # Fog of war
    # ------------------------------------------------------------------

    def _apply_forgotten_tiles(self):
        """Drop from the fog memory the tiles an undo took back, along with
        what was remembered about doors on them.

        Runs on the render thread, at the start of a frame: the snapshot that
        carried the tiles has been applied by then, so the sight computed next
        comes from the restored state and nothing stale is added back.
        """
        while self._pending_forget:
            tiles = self._pending_forget.pop(0)
            self._view_applied = None  # re-add whatever is still in sight
            self._explored_tiles -= tiles
            # (The DM's server has already dropped what was seen of the doors
            # on those tiles; this is for a map with no server behind it.)
            known = self.server.known_doors.get(self._player_name)
            if known:
                for c, r in tiles:
                    known.pop((r, c), None)

    def _darkness_now(self) -> frozenset:
        """Tiles still under Darkness, after Magical Light has cancelled what
        it overlaps.  Recomputed only when a zone or a door changes; also
        refreshes ``_darkness_zones``, ``_darkness_cancelled`` and
        ``_light_zones``."""
        key = (
            id(self.map_data),
            zone_signature(self.server.aoe_areas),
            tuple(sorted(self.server.door_states.items())),
            tuple(sorted(self.server.iron_door_states.items())),
            tuple(sorted(self.server.secret_door_states.items())),
        )
        if key != self._darkness_key:
            zones = sight_zones(
                self.server.aoe_areas,
                self.map_data,
                self.server.door_states,
                self.server.iron_door_states,
                self.server.secret_door_states,
            )
            self._darkness_zones = zones["darkness_zones"]
            self._darkness_all = zones["darkness"]
            self._darkness_cancelled = zones["cancelled"]
            self._light_zones = zones["light_zones"]
            self._darkness_key = key
        return self._darkness_all

    @staticmethod
    def _in_true_sight(viewer, other) -> bool:
        """True if *other*'s token is within the range of *viewer*'s True
        Sight (measured from the tile the viewer sees from)."""
        reach = viewer.true_sight_range()
        if not reach or not viewer.pos or not other.pos:
            return False
        origin = (viewer.pos[0] + viewer.size // 2, viewer.pos[1] + viewer.size // 2)
        return any(
            in_range(origin, (other.pos[0] + dc, other.pos[1] + dr), reach)
            for dc in range(other.size)
            for dr in range(other.size)
        )

    def _draw_darkness(self, screen):
        """Paint the Darkness a player is looking at and cannot see through
        as solid blackness, over the fog: nothing in it can be seen.  (What
        True Sight sees through, within its range, gets the overlay instead.)

        A player standing in Darkness gets the whole map painted instead:
        from inside there is no telling where the darkness ends, nor any
        sight of what was remembered.  The grid, tile highlights and the
        player's own token are drawn afterwards and stay visible."""
        col0, col1, row0, row1 = self._visible_tiles(screen)
        ts = self.tile_size
        if self._blind:
            pygame.draw.rect(
                screen,
                self._DARKNESS_SOLID,
                (
                    col0 * ts + self.offset_x,
                    row0 * ts + self.offset_y,
                    (col1 - col0) * ts,
                    (row1 - row0) * ts,
                ),
            )
            return
        for col, row in self._dark_shown:
            if col0 <= col < col1 and row0 <= row < row1:
                pygame.draw.rect(
                    screen,
                    self._DARKNESS_SOLID,
                    (col * ts + self.offset_x, row * ts + self.offset_y, ts, ts),
                )

    def _door_dicts(self) -> tuple:
        """The three door-state dicts (wooden, iron, secret) this map goes
        by: for the DM the true ones; for a player what the character last
        saw of each door (one dict, the same for the three kinds: a tile is
        only one kind)."""
        if self._player_name:
            known = self.server.known_doors.get(self._player_name, {})
            return known, known, known
        return (
            self.server.door_states,
            self.server.iron_door_states,
            self.server.secret_door_states,
        )

    def _door_state(self, tile: int, key) -> str | None:
        """The state to draw the door or trap of type *tile* on *key*
        ``(row, col)`` in: for the DM the one it is in; for a player the one
        it had when the character last saw it (None: never seen), which the
        DM's server keeps and sends (``server.known_doors``)."""
        if self._player_name:
            return self.server.known_doors.get(self._player_name, {}).get(key)
        states = {
            3: self.server.door_states,
            4: self.server.iron_door_states,
            5: self.server.secret_door_states,
            6: self.server.trap_states,
        }[tile]
        return states.get(key)

    def _update_los(self):
        """Bring what the player's map draws around the character up to date.

        None of it is worked out here.  The DM's server sends each player a
        *player view* whenever it changes (``server.player_view`` on the
        player's mirror; see protocol.py): the tiles in sight and their
        light, the glows and AoE tiles on them, the Darkness to paint.  This
        takes it, and adds the tiles in sight to the explored ones.  A map
        with no DM server behind it (a test, a map run on its own) gets the
        view from the same function the server uses.
        """
        self._apply_forgotten_tiles()
        token = None
        if self.map_data and self._player_name:
            token = next(
                (
                    c
                    for c in self.server.combatants
                    if c.name == self._player_name and c.pos
                ),
                None,
            )
        if token is None:  # the DM's map, or a player with no token on it
            self._current_los = set()
            self._light_levels = {}
            self._dark_shown = set()
            self._blind = False
            self._scene_lights = []
            self._scene_aoes = []
            self._view_applied = None
            return

        view = self.server.player_view
        if view is None:  # no DM server behind this map
            self.server.learn_doors(token, map_grid=self.map_data)
            view = self.server.player_view_of(
                token, map_grid=self.map_data, explored=self._explored_tiles
            )

        # This runs every frame; the rest is skipped while the view is the
        # one already taken (forgetting tiles makes it be taken again).
        if view is self._view_applied:
            return
        self._view_applied = view
        self._current_los = set(view["visible"])
        self._light_levels = dict(view["levels"])
        self._dark_shown = set(view["dark_shown"])
        self._blind = view["blind"]
        self._scene_lights = view["lights"]
        self._scene_aoes = view["aoes"]
        self._explored_tiles.update(self._current_los)

    def _visible_tiles(self, screen) -> tuple:
        """Tiles that are at least partly inside the map area of the window,
        as half-open ranges ``(col0, col1, row0, row1)``.  Everything drawn per
        tile is limited to these: the rest of the map is off-screen."""
        if not self.map_data:
            return 0, 0, 0, 0
        ts = self.tile_size
        view_w = screen.get_width() - TOOLBAR_WIDTH
        view_h = screen.get_height()
        col0 = max(0, -self.offset_x // ts)
        row0 = max(0, -self.offset_y // ts)
        col1 = min(len(self.map_data[0]), (view_w - self.offset_x + ts - 1) // ts)
        row1 = min(len(self.map_data), (view_h - self.offset_y + ts - 1) // ts)
        return col0, max(col0, col1), row0, max(row0, row1)

    def _shadow_share(self, level: float) -> float:
        """Shadow on a tile in sight with light level *level*, as a share of
        the remembered darkness: 0.0 = baseline, 1.0 = as dark as memory.

        The level is 1 at a light and 0 at the edge of its radius, and the
        levels of several lights add up.  No shadow while the level is at
        least 1 - _BASELINE_SHARE; below that it builds up smoothly."""
        free = 1.0 - self._BASELINE_SHARE
        if level >= free:
            return 0.0
        if free <= 0:
            return 1.0
        t = (free - max(0.0, level)) / free
        return t * t * (3 - 2 * t)

    def _shadow_alpha(self, tile) -> int:
        """Fog alpha for a tile in sight: its shadow (0 = none)."""
        level = self._light_levels.get(tile, 1.0)
        return int(self._MEMORY_FOG_ALPHA * self._shadow_share(level))

    def _draw_fog(self, screen):
        """
        Overlay fog of war on the map.
        Unexplored tiles → solid black.
        Explored but not currently visible → almost black (_MEMORY_FOG_ALPHA).
        Currently visible → clear near a light, shadowed towards the edge of
        its radius, as dark as memory at the edge (_shadow_share).
        """
        if not self.map_data:
            return
        col0, col1, row0, row1 = self._visible_tiles(screen)
        if col0 == col1 or row0 == row1:
            return
        ts = self.tile_size

        # A surface covering only the tiles on screen, not the whole map
        fog = pygame.Surface(
            ((col1 - col0) * ts, (row1 - row0) * ts), pygame.SRCALPHA
        )

        BLACK = (0, 0, 0, 255)
        MEMORY = (0, 0, 0, self._MEMORY_FOG_ALPHA)

        for row in range(row0, row1):
            for col in range(col0, col1):
                x = (col - col0) * ts
                y = (row - row0) * ts
                tile = (col, row)
                if tile in self._current_los:
                    shadow = self._shadow_alpha(tile)  # by how well it is lit
                    if shadow:
                        pygame.draw.rect(fog, (0, 0, 0, shadow), (x, y, ts, ts))
                elif tile in self._explored_tiles:
                    pygame.draw.rect(fog, MEMORY, (x, y, ts, ts))
                else:
                    pygame.draw.rect(fog, BLACK, (x, y, ts, ts))

        screen.blit(fog, (col0 * ts + self.offset_x, row0 * ts + self.offset_y))

    def _draw_highlights(self, screen):
        """Draw flickering square border glows for all active tile highlights."""
        if not self.server.tile_highlights:
            return
        t = pygame.time.get_ticks()
        # ~1 Hz flicker: sin period = 2π / 0.00628 ≈ 1000 ms
        flicker = 0.5 + 0.5 * math.sin(t * 0.00628)
        alpha = int(80 + 160 * flicker)  # 80 … 240
        inset = 2
        border = 3
        for h in self.server.tile_highlights:
            col, row = h["pos"]
            x = col * self.tile_size + self.offset_x
            y = row * self.tile_size + self.offset_y
            if x + self.tile_size < 0 or y + self.tile_size < 0:
                continue
            if x > screen.get_width() or y > screen.get_height():
                continue
            rgb = _resolve_color(h["color"])
            surf = pygame.Surface((self.tile_size, self.tile_size), pygame.SRCALPHA)
            pygame.draw.rect(
                surf,
                (*rgb, alpha),
                (inset, inset, self.tile_size - 2 * inset, self.tile_size - 2 * inset),
                border,
            )
            screen.blit(surf, (x, y))

    # ------------------------------------------------------------------
    # Map rendering
    # ------------------------------------------------------------------

    def draw_map(self, screen):
        # A player's map draws each door and trap as the character last saw
        # it (see _door_state): it only changes when it is seen again.
        col0, col1, row0, row1 = self._visible_tiles(screen)
        for row in range(row0, row1):
            for col in range(col0, col1):
                x = col * self.tile_size + self.offset_x
                y = row * self.tile_size + self.offset_y
                tile = self.map_data[row][col]
                key = (row, col)

                if tile == 0:  # nothing / void
                    pygame.draw.rect(
                        screen, (0, 0, 0), (x, y, self.tile_size, self.tile_size)
                    )
                elif tile == 1:  # floor
                    screen.blit(self.floor_texture, (x, y))
                elif tile == 2:  # wall
                    screen.blit(self.wall_texture, (x, y))
                elif tile == 3:  # wooden door
                    screen.blit(self.floor_texture, (x, y))
                    if self._door_state(tile, key) == "open":
                        screen.blit(self.wooden_door_open_texture, (x, y))
                    else:
                        screen.blit(self.wooden_door_closed_texture, (x, y))
                elif tile == 4:  # iron door
                    screen.blit(self.floor_texture, (x, y))
                    if self._door_state(tile, key) == "open":
                        screen.blit(self.iron_door_open_texture, (x, y))
                    else:
                        screen.blit(self.iron_door_closed_texture, (x, y))
                elif (
                    tile == 5
                ):  # secret door — wall until opened (fog-gated per player)
                    screen.blit(self.wall_texture, (x, y))
                    if self._door_state(tile, key) == "open":
                        screen.blit(self.iron_door_open_texture, (x, y))
                elif tile == 6:  # trap — looks like floor until revealed
                    screen.blit(self.floor_texture, (x, y))
                    if self._door_state(tile, key) == "open":
                        screen.blit(self.trap_texture, (x, y))
                elif tile == 16:  # grass ('g')
                    screen.blit(self.grass_texture, (x, y))

    def draw_grid(self, screen):
        if not self.map_data:
            return
        col0, col1, row0, row1 = self._visible_tiles(screen)
        if col0 == col1 or row0 == row1:
            return
        sw, sh = screen.get_size()
        grid_surf = pygame.Surface((sw, sh), pygame.SRCALPHA)
        grid_color = (200, 200, 200, 50)  # white-ish, very transparent
        # Only the lines on screen, each spanning only the tiles on screen
        left = col0 * self.tile_size + self.offset_x
        right = col1 * self.tile_size + self.offset_x
        top = row0 * self.tile_size + self.offset_y
        bottom = row1 * self.tile_size + self.offset_y

        for col in range(col0, col1 + 1):
            x = col * self.tile_size + self.offset_x
            pygame.draw.line(grid_surf, grid_color, (x, top), (x, bottom))

        for row in range(row0, row1 + 1):
            y = row * self.tile_size + self.offset_y
            pygame.draw.line(grid_surf, grid_color, (left, y), (right, y))

        screen.blit(grid_surf, (0, 0))

    def draw_tokens(
        self, screen, selected_token=None, active_combatant=None, mouse_pos=None
    ):
        for i, c in enumerate(self.server.combatants):
            if not c.pos:
                continue

            size = c.size  # footprint side in tiles
            px_size = size * self.tile_size  # footprint side in pixels

            # In player mode, hide tokens outside LOS (own token always visible).
            # A large token is visible if any tile of its footprint is in LOS.
            if self._player_name and c.name != self._player_name:
                col, row = c.pos
                visible = any(
                    (col + dc, row + dr) in self._current_los
                    for dc in range(size)
                    for dr in range(size)
                )
                if not visible:
                    continue

            # Invisibility / Hidden — own token is always fully visible to its player.
            # show_faded=True means draw at half-alpha + purple outline (DM / see-invis viewer).
            is_invisible = "Invisible" in c.conditions
            is_hidden = "Hidden" in c.conditions
            show_faded = False
            if (is_invisible or is_hidden) and c.name != self._player_name:
                if self._player_name:
                    if is_hidden:
                        continue  # Hidden: no player can see it, even with See-invisible
                    # Invisible only:
                    viewer = next(
                        (
                            v
                            for v in self.server.combatants
                            if v.name == self._player_name
                        ),
                        None,
                    )
                    if viewer and (
                        "See-invisible" in viewer.conditions
                        or self._in_true_sight(viewer, c)
                    ):
                        show_faded = True  # player with see-invis: show faded
                    else:
                        continue  # ordinary player: fully hidden
                else:
                    show_faded = True  # DM: show faded for both Invisible and Hidden

            x, y = self.get_pixel_coords(c.pos)

            # Handle dragging tokens
            if c == self.dragging_token and mouse_pos:
                mx, my = mouse_pos
                x = mx - self.dragging_offset[0]
                y = my - self.dragging_offset[1]

            # Centre of the footprint in pixels (used for circle and glow)
            cx = x + px_size // 2
            cy = y + px_size // 2

            icon_file = c.icon
            is_dead = "Dead" in c.conditions
            if icon_file and icon_file in self.icons:
                if size > 1 and icon_file in self.icons_original:
                    surf = pygame.transform.smoothscale(
                        self.icons_original[icon_file], (px_size, px_size)
                    )
                else:
                    surf = self.icons[icon_file]
                if is_dead:
                    surf = pygame.transform.grayscale(surf)
                if show_faded:
                    faded = surf.copy()
                    faded.set_alpha(110)
                    screen.blit(faded, (x, y))
                else:
                    screen.blit(surf, (x, y))
            else:
                color = (160, 160, 160) if is_dead else (255, 0, 0)
                if show_faded:
                    circ = pygame.Surface((px_size, px_size), pygame.SRCALPHA)
                    pygame.draw.circle(
                        circ, (*color, 110), (px_size // 2, px_size // 2), px_size // 3
                    )
                    screen.blit(circ, (x, y))
                else:
                    pygame.draw.circle(screen, color, (cx, cy), px_size // 3)

            # Highlight selected (DM local selection — white)
            if c == selected_token:
                pygame.draw.rect(
                    screen, (255, 255, 255), pygame.Rect(x, y, px_size, px_size), 3
                )

            # Highlight remote player selections (each with their own color)
            offset = 0
            for selector, (token_name, color_name) in self._remote_selections.items():
                if c.name == token_name:
                    rgb = _resolve_color(color_name, default=(255, 255, 255))
                    pygame.draw.rect(
                        screen,
                        rgb,
                        pygame.Rect(
                            x - offset,
                            y - offset,
                            px_size + offset * 2,
                            px_size + offset * 2,
                        ),
                        3,
                    )
                    offset += 4  # stack multiple selections outward

            # Highlight active — gold pulsing glow centered on footprint
            if active_combatant and c == active_combatant:
                base_r = px_size // 4 + int(
                    (px_size // 8) * (1 + math.sin(pygame.time.get_ticks() * 0.005))
                )
                glow_surface = pygame.Surface((base_r * 2, base_r * 2), pygame.SRCALPHA)
                pygame.draw.circle(
                    glow_surface, (255, 200, 0, 120), (base_r, base_r), base_r
                )
                screen.blit(glow_surface, (cx - base_r, cy - base_r))

    # ------------------------------------------------------------------
    # Distance measuring (local only — never sent to the server)
    # ------------------------------------------------------------------

    def _own_color(self) -> tuple:
        """RGB of whoever sits at this map: DM gold, or the player's claimed colour."""
        if self._player_name is None:
            return DM_COLOR
        me = next(
            (c for c in self.server.combatants if c.name == self._player_name), None
        )
        return _resolve_color(me.color if me else None, default=(255, 255, 255))

    def _tile_rect(self, col, row, size=1) -> pygame.Rect:
        """Screen rect of the size×size footprint whose top-left tile is (col, row)."""
        x, y = self.get_pixel_coords((col, row))
        return pygame.Rect(x, y, size * self.tile_size, size * self.tile_size)

    def _draw_measure(self, screen, mouse_pos):
        """Draw the distance readout for a ruler drag, or for a token being dragged
        (measured from the tile it started on to the tile it would drop on)."""
        if self._ruler_start is not None and not pygame.mouse.get_pressed()[0]:
            # The release never reached the map (dice mat on top, focus lost).
            self._ruler_start = None
        if self._ruler_start is not None and self.map_data:
            start = self._ruler_start
            mx, my = mouse_pos
            end = (
                min(
                    max((mx - self.offset_x) // self.tile_size, 0),
                    len(self.map_data[0]) - 1,
                ),
                min(
                    max((my - self.offset_y) // self.tile_size, 0),
                    len(self.map_data) - 1,
                ),
            )
            size = 1
        elif self.dragging_token is not None and self.initial_token_pos:
            start = tuple(self.initial_token_pos)
            end = self._drop_tile(*mouse_pos)
            size = self.dragging_token.size
        else:
            return
        draw_measurement(
            screen,
            self._tile_rect(*start, size),
            self._tile_rect(*end, size),
            max(6, self.tile_size // 3),
            self._own_color(),
            grid_distance_feet(start, end),
            self.ui_font,
            pygame.Rect(0, 0, screen.get_width() - TOOLBAR_WIDTH, screen.get_height()),
        )

    # ------------------------------------------------------------------
    # Minimap
    # ------------------------------------------------------------------

    def _build_minimap_surface(self):
        if not self.map_data:
            return
        rows = len(self.map_data)
        cols = len(self.map_data[0])
        # Fixed 2.4 px per tile (= 60 * 0.04) — independent of zoom level
        mini_w = max(1, int(cols * 2.4))
        mini_h = max(1, int(rows * 2.4))

        # Draw one pixel per tile, then scale up — avoids float-rounding grid artefacts
        pixel_surf = pygame.Surface((cols, rows))
        for row in range(rows):
            for col in range(cols):
                tile = self.map_data[row][col]
                if tile == 0:
                    color = (0, 0, 0)
                elif tile == 2:
                    color = (100, 60, 40)
                elif tile == 16:
                    color = (80, 160, 60)  # green for grass
                else:
                    color = (210, 210, 200)
                pixel_surf.set_at((col, row), color)
        self._minimap_surface = pygame.transform.scale(pixel_surf, (mini_w, mini_h))

    def _minimap_rect(self):
        """Bounding rect of the minimap on screen. Single source of truth for its position."""
        if self._minimap_surface is None:
            return None
        return pygame.Rect(
            10,
            10,
            self._minimap_surface.get_width(),
            self._minimap_surface.get_height(),
        )

    def _recenter_on_minimap_click(self, mx, my):
        rect = self._minimap_rect()
        rows = len(self.map_data)
        cols = len(self.map_data[0])
        map_px_w = cols * self.tile_size
        map_px_h = rows * self.tile_size
        frac_x = (mx - rect.x) / rect.width
        frac_y = (my - rect.y) / rect.height
        screen_w, screen_h = pygame.display.get_surface().get_size()
        self.offset_x = screen_w // 2 - int(frac_x * map_px_w)
        self.offset_y = screen_h // 2 - int(frac_y * map_px_h)
        if self.verbose:
            log_msg(
                f"[Map] Minimap click at ({mx},{my}) -> recentered to frac ({frac_x:.2f},{frac_y:.2f})"
            )

    def _minimap_fog(self, size) -> "pygame.Surface":
        """The fog overlay for the minimap, one pixel per tile scaled to
        *size*.  Rebuilt only when what the player sees or remembers changes."""
        key = (
            id(self.map_data),
            id(self._view_applied),
            len(self._explored_tiles),
            len(self._current_los),
            size,
        )
        if key != self._minimap_fog_key:
            rows = len(self.map_data)
            cols = len(self.map_data[0])
            fog_px = pygame.Surface((cols, rows), pygame.SRCALPHA)
            fog_px.fill((0, 0, 0, 255))
            for c, r in list(self._explored_tiles):
                if 0 <= r < rows and 0 <= c < cols:
                    fog_px.set_at((c, r), (0, 0, 0, self._MEMORY_FOG_ALPHA))
            for c, r in list(self._current_los):
                if 0 <= r < rows and 0 <= c < cols:
                    fog_px.set_at((c, r), (0, 0, 0, self._shadow_alpha((c, r))))
            self._minimap_fog_surface = pygame.transform.scale(fog_px, size)
            self._minimap_fog_key = key
        return self._minimap_fog_surface

    def draw_minimap(self, screen):
        if self._minimap_stale:
            self._minimap_stale = False
            self._build_minimap_surface()
        rect = self._minimap_rect()
        if rect is None:
            return
        screen.blit(self._minimap_surface, rect.topleft)

        # In player mode the minimap follows the map: clear where the player
        # sees now, almost black where it only remembers, black elsewhere.
        if self._player_name and self.map_data:
            screen.blit(self._minimap_fog(rect.size), rect.topleft)
            if self._blind:
                pygame.draw.rect(screen, self._DARKNESS_SOLID, rect)

        # Viewport rectangle
        rows = len(self.map_data)
        cols = len(self.map_data[0])
        screen_w, screen_h = screen.get_size()
        map_px_w = cols * self.tile_size
        map_px_h = rows * self.tile_size
        center_x = screen_w / 2 - self.offset_x
        center_y = screen_h / 2 - self.offset_y
        ratio_x = screen_w / map_px_w
        ratio_y = screen_h / map_px_h

        view_x = (
            rect.x + (center_x / map_px_w) * rect.width - (ratio_x * rect.width) / 2
        )
        view_y = (
            rect.y + (center_y / map_px_h) * rect.height - (ratio_y * rect.height) / 2
        )
        view_rect = pygame.Rect(
            view_x, view_y, ratio_x * rect.width, ratio_y * rect.height
        )
        pygame.draw.rect(screen, (255, 0, 0), view_rect, 2)

    # ------------------------------------------------------------------
    # Input handling
    # ------------------------------------------------------------------

    def _confirm_quit(self):
        """Pygame-native yes/no dialog — safe to call from any thread on any OS."""
        screen = pygame.display.get_surface()
        sw, sh = screen.get_size()

        # Dim overlay
        overlay = pygame.Surface((sw, sh), pygame.SRCALPHA)
        overlay.fill((0, 0, 0, 160))
        screen.blit(overlay, (0, 0))

        font_big = pygame.font.SysFont("Arial", 20, bold=True)
        font_btn = pygame.font.SysFont("Arial", 16)

        msg = font_big.render("Quit DungeonPy?", True, (230, 230, 230))
        yes_t = font_btn.render("Yes", True, (230, 230, 230))
        no_t = font_btn.render("No", True, (230, 230, 230))

        box_w, box_h = 280, 120
        bx = (sw - box_w) // 2
        by = (sh - box_h) // 2
        pygame.draw.rect(screen, (40, 40, 50), (bx, by, box_w, box_h), border_radius=8)
        pygame.draw.rect(
            screen, (90, 90, 110), (bx, by, box_w, box_h), 2, border_radius=8
        )
        screen.blit(msg, (bx + (box_w - msg.get_width()) // 2, by + 18))

        yes_rect = pygame.Rect(bx + 40, by + 68, 80, 32)
        no_rect = pygame.Rect(bx + 160, by + 68, 80, 32)
        pygame.draw.rect(screen, (160, 50, 50), yes_rect, border_radius=5)
        pygame.draw.rect(screen, (55, 55, 70), no_rect, border_radius=5)
        screen.blit(
            yes_t,
            yes_rect.move(
                (yes_rect.w - yes_t.get_width()) // 2,
                (yes_rect.h - yes_t.get_height()) // 2,
            ).topleft,
        )
        screen.blit(
            no_t,
            no_rect.move(
                (no_rect.w - no_t.get_width()) // 2,
                (no_rect.h - no_t.get_height()) // 2,
            ).topleft,
        )
        pygame.display.flip()

        while True:
            for ev in pygame.event.get():
                if ev.type == pygame.MOUSEBUTTONUP and ev.button == 1:
                    if yes_rect.collidepoint(ev.pos):
                        return True
                    if no_rect.collidepoint(ev.pos):
                        return False
                if ev.type == pygame.KEYDOWN:
                    if ev.key == pygame.K_RETURN:
                        return True
                    if ev.key == pygame.K_ESCAPE:
                        return False
                if ev.type == pygame.QUIT:
                    return True

    def run_loop(self, screen):
        clock = pygame.time.Clock()
        while self.running:
            for event in pygame.event.get():
                # The dice mat sits on top of the map: it gets first refusal.
                if self._dice_mat.handle_event(event, self._dice_bounds(screen)):
                    continue

                if event.type == pygame.QUIT:
                    if self._player_name is None or self._confirm_quit():
                        self.running = False

                elif event.type == pygame.KEYDOWN:
                    if event.key == pygame.K_ESCAPE:
                        if self._ruler_start is not None:
                            self._ruler_start = None  # cancel the measurement
                        elif self._player_name is None or self._confirm_quit():
                            self.running = False
                    elif (
                        self._player_name is None
                        and event.mod & pygame.KMOD_CTRL
                        and event.key in (pygame.K_z, pygame.K_y)
                        and not self._gesture_in_progress()
                    ):
                        # DM only: Ctrl+Z undoes, Ctrl+Y or Ctrl+Shift+Z redoes
                        redo = event.key == pygame.K_y or event.mod & pygame.KMOD_SHIFT
                        self._submit({"action": "redo" if redo else "undo"})

                elif event.type == pygame.MOUSEBUTTONDOWN:
                    if event.button == 1:
                        self.handle_click(event.pos, 1)
                        if (
                            self._dragging_aoe is None
                            and self._rotating_aoe is None
                            and self._dragging_light is None
                        ):
                            self.start_drag(*event.pos)
                    elif event.button == 3:
                        if self._ruler_start is not None:
                            self._ruler_start = None  # cancel the measurement
                        else:
                            self.start_panning(event.pos)

                elif event.type == pygame.MOUSEBUTTONUP:
                    if event.button == 1:
                        self._ruler_start = None
                        if self._rotating_aoe is not None:
                            if self._rotating_aoe_committed:
                                self._submit(
                                    {
                                        "action": "aoe_update",
                                        "id": self._rotating_aoe["id"],
                                        "fields": {
                                            "angle": round(self._rotating_aoe_angle, 2)
                                        },
                                    }
                                )
                            self._rotating_aoe = None
                            self._rotating_aoe_committed = False
                        elif self._dragging_aoe is not None:
                            if self._dragging_aoe_committed:
                                self._submit(
                                    {
                                        "action": "aoe_update",
                                        "id": self._dragging_aoe["id"],
                                        "fields": {
                                            "anchor": [
                                                round(v, 3)
                                                for v in self._dragging_aoe_anchor
                                            ]
                                        },
                                    }
                                )
                            else:
                                self._submit(
                                    {
                                        "action": "aoe_remove",
                                        "id": self._dragging_aoe["id"],
                                    }
                                )
                            self._dragging_aoe = None
                            self._dragging_aoe_committed = False
                        elif self._dragging_light is not None:
                            self._drop_light(*event.pos)
                        else:
                            self.drop_token(*event.pos)
                    elif event.button == 3:
                        self.stop_panning()

                elif event.type == pygame.MOUSEMOTION:
                    self.update_panning(event.pos)
                    self.drag_token(*event.pos)
                    mx, my = event.pos
                    self._drag_light(mx, my)
                    if self.active_tool == "aoe_rotate" and self._aoe_anchor:
                        ac, ar = self._aoe_anchor
                        cx = ac * self.tile_size + self.offset_x
                        cy = ar * self.tile_size + self.offset_y
                        self._aoe_preview_angle = math.degrees(
                            math.atan2(my - cy, mx - cx)
                        )
                    if self._dragging_aoe is not None:
                        if not self._dragging_aoe_committed:
                            sx, sy = self._dragging_aoe_start
                            if math.hypot(mx - sx, my - sy) > 4:
                                self._dragging_aoe_committed = True
                        if self._dragging_aoe_committed:
                            ax_off, ay_off = self._dragging_aoe_offset
                            ts = self.tile_size
                            self._dragging_aoe_anchor = [
                                (mx - ax_off - self.offset_x) / ts,
                                (my - ay_off - self.offset_y) / ts,
                            ]
                    if self._rotating_aoe is not None:
                        if not self._rotating_aoe_committed:
                            sx, sy = self._rotating_aoe_start
                            if math.hypot(mx - sx, my - sy) > 4:
                                self._rotating_aoe_committed = True
                        if self._rotating_aoe_committed:
                            ax, ay = self._rotating_aoe["anchor"]
                            ts = self.tile_size
                            cx = ax * ts + self.offset_x
                            cy = ay * ts + self.offset_y
                            self._rotating_aoe_angle = math.degrees(
                                math.atan2(my - cy, mx - cx)
                            )

                elif event.type == pygame.MOUSEWHEEL:
                    self.handle_zoom(event)

            self.render(screen)
            pygame.display.flip()
            clock.tick(60)

        pygame.quit()

    def handle_zoom(self, event):
        prev_size = self.tile_size
        if event.y > 0:
            self.tile_size = min(self.max_tile_size, self.tile_size + 5)
        elif event.y < 0:
            self.tile_size = max(self.min_tile_size, self.tile_size - 5)

        if self.tile_size != prev_size:
            center_x, center_y = pygame.display.get_surface().get_size()
            center_x //= 2
            center_y //= 2
            self.offset_x = (
                center_x - ((center_x - self.offset_x) * self.tile_size) // prev_size
            )
            self.offset_y = (
                center_y - ((center_y - self.offset_y) * self.tile_size) // prev_size
            )
            (
                self.floor_texture,
                self.wall_texture,
                self.wooden_door_closed_texture,
                self.wooden_door_open_texture,
                self.iron_door_closed_texture,
                self.iron_door_open_texture,
                self.secret_door_texture,
                self.trap_texture,
                self.grass_texture,
            ) = self.scale_textures(self.tile_size)
            self.rescale_icons()
            self.rescale_object_icons()
        if self.verbose:
            log_msg(f"[Map] Zoom level changed to tile_size = {self.tile_size}")

    def start_panning(self, pos):
        self.panning = True
        self.pan_start = pos

    def stop_panning(self):
        self.panning = False

    def update_panning(self, pos):
        if self.panning:
            dx = pos[0] - self.pan_start[0]
            dy = pos[1] - self.pan_start[1]
            self.offset_x += dx
            self.offset_y += dy
            self.pan_start = pos
            if self.verbose:
                log_msg(f"[Map] Panning by ({dx}, {dy})")

    def handle_click(self, pos, button):
        mx, my = pos

        # Toolbar takes priority — all buttons live in the right strip
        if button == 1:
            screen_w = pygame.display.get_surface().get_width()
            if mx >= screen_w - TOOLBAR_WIDTH:
                self._handle_toolbar_click(mx, my)
                return

        if button == 1:
            minimap = self._minimap_rect()
            if minimap and minimap.collidepoint(mx, my):
                self._recenter_on_minimap_click(mx, my)
                return

        col = (mx - self.offset_x) // self.tile_size
        row = (my - self.offset_y) // self.tile_size

        # Ruler tool — a press starts a measurement that follows the cursor
        # until release; nothing else on the map reacts while it is active.
        if button == 1 and self.active_tool == "ruler":
            if (
                self.map_data
                and 0 <= row < len(self.map_data)
                and 0 <= col < len(self.map_data[0])
            ):
                self._ruler_start = (col, row)
            return

        # AoE widgets — eye toggle (DM), anchor drag, rotation drag; commit on release
        if button == 1 and self.active_tool not in (
            "aoe_place",
            "aoe_anchor",
            "aoe_rotate",
        ):
            ts = self.tile_size
            ox, oy = self.offset_x, self.offset_y
            is_dm = self._player_name is None
            for aoe in self.server.aoe_areas:
                owner = aoe.get("owner")
                is_own = is_dm or owner == self._player_name
                if not is_own:
                    continue
                # Eye widget — DM always; player if they own the AoE and have aoe permission
                if (is_dm or (is_own and self._can_place_aoe())) and _aoe_hide_rect(
                    aoe, ts, ox, oy
                ).collidepoint(mx, my):
                    self._submit(
                        {
                            "action": "aoe_update",
                            "id": aoe["id"],
                            "fields": {"hidden": not aoe.get("hidden", False)},
                        }
                    )
                    return
                # Rotation handle (cone/line only)
                if aoe["shape"] != "sphere" and _aoe_rotate_rect(
                    aoe, ts, ox, oy
                ).collidepoint(mx, my):
                    self._rotating_aoe = aoe
                    self._rotating_aoe_start = (mx, my)
                    self._rotating_aoe_committed = False
                    self._rotating_aoe_angle = aoe["angle"]
                    return
                # Anchor drag / delete handle
                if _aoe_remove_rect(aoe, ts, ox, oy).collidepoint(mx, my):
                    ax, ay = aoe["anchor"]
                    self._dragging_aoe = aoe
                    self._dragging_aoe_start = (mx, my)
                    self._dragging_aoe_offset = (
                        mx - (ax * ts + ox),
                        my - (ay * ts + oy),
                    )
                    self._dragging_aoe_committed = False
                    self._dragging_aoe_anchor = list(aoe["anchor"])
                    return

        # Light handle (DM) — a drag moves the light, a click removes it;
        # which of the two is decided on release.
        if button == 1:
            light = self._light_at_switch(mx, my)
            if light is not None:  # on/off: at once, like the AoE's eye
                self._submit(
                    {
                        "action": "set_light_source_on",
                        "pos": light["pos"],
                        "on": bool(light.get("off")),
                    }
                )
                return
            light = self._light_at_handle(mx, my)
            if light is not None:
                self._dragging_light = light
                self._dragging_light_start = (mx, my)
                self._dragging_light_committed = False
                return

        # AoE placement tools
        if button == 1 and self.active_tool == "aoe_place":
            if self._pending_aoe:
                ax = (mx - self.offset_x) / self.tile_size
                ay = (my - self.offset_y) / self.tile_size
                self._submit_aoe(ax, ay, angle=0.0)
            self.active_tool = "select"
            return

        if button == 1 and self.active_tool == "aoe_anchor":
            self._aoe_anchor = (
                (mx - self.offset_x) / self.tile_size,
                (my - self.offset_y) / self.tile_size,
            )
            self.active_tool = "aoe_rotate"
            return

        if button == 1 and self.active_tool == "aoe_rotate":
            if self._aoe_anchor:
                self._submit_aoe(*self._aoe_anchor, angle=self._aoe_preview_angle)
            self._aoe_anchor = None
            self.active_tool = "select"
            return

        # Recenter-pick mode — DM clicks a tile to recenter all players there
        if button == 1 and self.active_tool == "recenter_pick":
            if 0 <= row < len(self.map_data) and 0 <= col < len(self.map_data[0]):
                self._submit({"action": "recenter_all", "pos": [col, row]})
            self.active_tool = "highlight"
            return

        # Add-object tool — place a map object at the clicked tile, then revert to select
        if button == 1 and self.active_tool == "add_object":
            if (
                self._pending_object_icon
                and 0 <= row < len(self.map_data)
                and 0 <= col < len(self.map_data[0])
            ):
                icon, width, height = self._pending_object_icon
                self._submit(
                    {
                        "action": "add_map_object",
                        "pos": [col, row],
                        "icon": icon,
                        "width": width,
                        "height": height,
                    }
                )
                self._pending_object_icon = None
                self.active_tool = "select"
            return

        # Remove-object tool — remove a map object whose footprint covers the clicked tile
        if button == 1 and self.active_tool == "remove_object":
            for obj in self.server.map_objects:
                op = obj.get("pos")
                if op:
                    oc, or_ = op
                    _s = obj.get("size", 1)
                    ow = obj.get("width", _s)
                    oh = obj.get("height", _s)
                    if oc <= col < oc + ow and or_ <= row < or_ + oh:
                        self._submit({"action": "remove_map_object", "pos": op})
                        break
            return

        # Add-light tool — place a light source, then revert to select
        if button == 1 and self.active_tool == "add_light":
            if (
                self._pending_light
                and 0 <= row < len(self.map_data)
                and 0 <= col < len(self.map_data[0])
            ):
                radius, color, alpha = self._pending_light
                self._submit(
                    {
                        "action": "add_light_source",
                        "pos": [col, row],
                        "radius": radius,
                        "color": color,
                        "alpha": alpha,
                    }
                )
                self._pending_light = None
                self.active_tool = "select"
            return

        # Highlight tool — toggle tile and skip all selection/placement logic
        if button == 1 and self.active_tool == "highlight":
            if 0 <= row < len(self.map_data) and 0 <= col < len(self.map_data[0]):
                if self._player_name:
                    self._submit({"action": "highlight_tile", "pos": [col, row]})
                else:
                    self._submit(
                        {
                            "action": "highlight_tile",
                            "pos": [col, row],
                            "owner": "DM",
                            "color": "gold",
                        }
                    )
            return

        if self.verbose:
            log_msg(f"[Map] Mouse click at pixel=({mx},{my}) tile=({col},{row})")

        if button == 1:
            if self.super_verbose:
                for c in self.server.combatants:
                    if c.pos:
                        cx, cy = c.pos
                        x = cx * self.tile_size + self.offset_x
                        y = cy * self.tile_size + self.offset_y
                        rect = pygame.Rect(x, y, self.tile_size, self.tile_size)
                        log_msg(
                            f"[Map] Checking token {c.name} at tile {c.pos} -> pixel ({x},{y})"
                        )
                        log_msg(
                            f"rect: {rect}, tile size: {self.tile_size}, offset: ({self.offset_x}, {self.offset_y})"
                        )

            # Tokens have priority: check for a token before checking the tile type.
            # This ensures a token placed on a door can still be selected.
            token = self.get_token_at_pixel(mx, my)
            hit = token is not None
            if token:
                self._submit({"action": "select", "name": token.name})
                if self.verbose:
                    log_msg(f"[Map] Selected token: {token.name}")

            if (
                not hit
                and 0 <= col < len(self.map_data[0])
                and 0 <= row < len(self.map_data)
            ):
                tile = self.map_data[row][col]
                if tile in (3, 4, 5, 6):
                    self._submit(
                        {"action": "toggle_door", "x": col, "y": row, "tile_type": tile}
                    )
                    if self.verbose:
                        log_msg(f"[Map] Toggled door at ({col}, {row})")
                    return

            if not hit and self.unplaced:
                combatant = self.unplaced[
                    0
                ]  # peek; handle_server_event removes it on token_placed
                if self._footprint_ok(col, row, combatant.size):
                    self._submit(
                        {
                            "action": "place_token",
                            "name": combatant.name,
                            "pos": [col, row],
                        }
                    )
                    self._submit({"action": "select", "name": combatant.name})
                    if self.verbose:
                        log_msg(
                            f"[Map] Placed new token: {combatant.name} at ({col},{row})"
                        )
                    hit = True

            if not hit:
                if self.verbose:
                    log_msg("[Map] No token selected")
                self._submit({"action": "clear_selection"})

    def get_token_at_pixel(self, mx, my):
        for c in self.server.combatants:
            if c.pos:
                cx, cy = c.pos
                x = cx * self.tile_size + self.offset_x
                y = cy * self.tile_size + self.offset_y
                rect = pygame.Rect(
                    x, y, c.size * self.tile_size, c.size * self.tile_size
                )
                if rect.collidepoint(mx, my):
                    return c
        return None

    def start_drag(self, mx, my):
        if self.active_tool != "select":
            return None
        screen_w = pygame.display.get_surface().get_width()
        if mx >= screen_w - TOOLBAR_WIDTH:
            return None
        token = self.get_token_at_pixel(mx, my)
        if token:
            cx, cy = token.pos
            icon_x = cx * self.tile_size + self.offset_x
            icon_y = cy * self.tile_size + self.offset_y
            self.dragging_offset = (mx - icon_x, my - icon_y)
            self.initial_token_pos = token.pos[:]
            self.drag_candidate = token  # Wait for movement before confirming drag
            return token
        return None

    def drag_token(self, mx, my):
        if not self.dragging_token and self.drag_candidate:
            # Confirm drag only if mouse has moved meaningfully
            threshold = 4  # pixels
            cx, cy = self.drag_candidate.pos
            icon_x = cx * self.tile_size + self.offset_x
            icon_y = cy * self.tile_size + self.offset_y
            dx = abs(mx - icon_x)
            dy = abs(my - icon_y)
            if dx > threshold or dy > threshold:
                self.dragging_token = self.drag_candidate
                self.drag_candidate = None
                if self.verbose:
                    log_msg(
                        f"[Map] Dragging token: {self.dragging_token.name} from {self.dragging_token.pos}"
                    )

    def _gesture_in_progress(self) -> bool:
        """True while the mouse is in the middle of a drag that will end in an intent."""
        return (
            self.dragging_token is not None
            or self._dragging_aoe is not None
            or self._rotating_aoe is not None
            or self._dragging_light is not None
        )

    def _drop_tile(self, mx, my) -> tuple:
        """Tile the dragged token's top-left corner would land on if dropped
        at pixel (mx, my): snapped so the grabbed sub-tile stays under the cursor."""
        tile_off_x = self.dragging_offset[0] // self.tile_size
        tile_off_y = self.dragging_offset[1] // self.tile_size
        col = (mx - self.offset_x) // self.tile_size - tile_off_x
        row = (my - self.offset_y) // self.tile_size - tile_off_y
        return col, row

    def drop_token(self, mx, my):
        if not self.dragging_token:
            self.drag_candidate = None  # Clear any pending drag
            return
        token = self.dragging_token
        col, row = self._drop_tile(mx, my)

        if self._footprint_ok(col, row, token.size, ignore_token=token):
            self._submit(
                {"action": "move_token", "name": token.name, "pos": [col, row]}
            )
            if self.verbose:
                log_msg(f"[Map] Dropped token {token.name} at ({col},{row})")
        else:
            self._submit(
                {
                    "action": "move_token",
                    "name": token.name,
                    "pos": self.initial_token_pos,
                }
            )
            if self.verbose:
                log_msg(
                    f"[Map] Invalid drop, reverted {token.name} to {self.initial_token_pos}"
                )

        self.dragging_token = None
        self.drag_candidate = None
        self.initial_token_pos = None

    def _is_placeable(self, col, row):
        """Return True for passable tiles; secret doors only if already revealed.
        In player mode, also requires the tile to have been explored."""
        if not (0 <= col < len(self.map_data[0]) and 0 <= row < len(self.map_data)):
            return False
        tile = self.map_data[row][col]
        if tile in (0, 2):  # nothing, wall
            return False
        if self._player_name:
            if (col, row) not in self._explored_tiles:
                return False
            if tile in (3, 4, 5) and self._door_state(tile, (row, col)) != "open":
                return False
        else:
            if tile == 5:
                return self.server.secret_door_states.get((row, col)) == "open"
        return True

    def get_pixel_coords(self, grid_pos):
        cx, cy = grid_pos
        return cx * self.tile_size + self.offset_x, cy * self.tile_size + self.offset_y
