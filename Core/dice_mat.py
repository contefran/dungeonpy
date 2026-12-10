"""
dice_mat.py — the dice mat: an in-map panel for throwing dice.

Drawn by MapManager on top of the map (toggled from the toolbar).  The user
picks how many dice of each type to throw and presses Roll.  The mat does
not roll anything itself: it hands the selection to `on_roll` (MapManager
submits a `dice_roll` intent) and the server answers with a `dice_rolled`
event, which comes back in through add_throw().

The mat shows a feed of throws, newest first.  Each one carries the name and
colour of whoever threw it, every die's value, and the sum per die type.
A player sees their own throws; the DM sees everybody's.
"""

import math
import os
from collections import deque

import pygame

from Core.dice import DICE_TYPES, MAX_PER_TYPE, roll_dice

MAX_THROWS = 30  # how many throws the feed remembers

# ----------------------------------------------------------------------
# Panel metrics and colours
# ----------------------------------------------------------------------

_W = 380
_PAD = 10
_HEADER = 28
_SEL_H = 58
_BTN_H = 30
_GAP = 8
_MAT_MIN = 96
_MAT_MAX = 330  # the feed scrolls beyond this
_MAT_PAD = 6
_LABEL_W = 54
_SUM_W = 62
_CHIP_W, _CHIP_H = 29, 22
_CHIP_PITCH = 33
_LINE_H = 26
_ROW_GAP = 4
_NAME_H = 22
_THROW_GAP = 11  # space between two throws, with a rule in the middle
_PER_LINE = (_W - 2 * _PAD - 2 * _MAT_PAD - _LABEL_W - _SUM_W) // _CHIP_PITCH
_FLASH_MS = 250  # a fresh throw glows briefly, so a re-roll is visible
_SCROLL_STEP = 40

_BG = (25, 25, 35)
_BORDER = (70, 70, 90)
_BTN = (45, 45, 60)
_BTN_ACTIVE = (55, 85, 55)
_BTN_DISABLED = (35, 35, 42)
_BTN_CLEAR = (80, 42, 42)
_BTN_BORDER = (90, 90, 110)
_TEXT = (220, 220, 230)
_TEXT_DIM = (120, 120, 135)
_TEXT_BRIGHT = (200, 240, 200)
_FELT = (22, 60, 46)
_FELT_EDGE = (14, 40, 30)
_FELT_RULE = (44, 92, 74)
_FELT_TEXT = (190, 215, 200)
_FELT_HINT = (110, 150, 130)
_GOLD = (255, 220, 50)
_WHITE = (255, 255, 255)


def _mix(a, b, t):
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in (0, 1, 2))


def _luminance(color):
    return 0.299 * color[0] + 0.587 * color[1] + 0.114 * color[2]


def _ink_for(color):
    """Text colour that stays readable on a die of the given colour."""
    return (25, 22, 20) if _luminance(color) > 140 else (248, 248, 248)


def _name_color(color):
    """A player colour made bright enough to read as text on the felt."""
    return color if _luminance(color) > 95 else _mix(color, _WHITE, 0.45)


class Throw:
    """One throw in the feed."""

    def __init__(self, name, color, results, at):
        self.name = name
        self.color = tuple(color)
        self.results = [(int(sides), list(values)) for sides, values in results]
        self.at = at
        self.total = sum(sum(values) for _sides, values in self.results)
        lines = sum(math.ceil(len(v) / _PER_LINE) for _s, v in self.results)
        self.height = _NAME_H + lines * _LINE_H + _ROW_GAP * (len(self.results) - 1)


class DiceMat:
    def __init__(self, font_path: str | None = None, now_fn=None, on_roll=None):
        self.visible = False
        self.unread = False  # a throw arrived while the mat was closed
        self.counts = {sides: 0 for sides in DICE_TYPES}
        # Appended to from the network thread, read by the render thread:
        # deque.appendleft is atomic, and drawing works on a list() copy.
        self.throws: deque = deque(maxlen=MAX_THROWS)
        self._on_roll = on_roll or self._roll_locally
        self._font_path = font_path
        self._now = now_fn or pygame.time.get_ticks  # milliseconds
        self._pos: tuple | None = None  # top-left once dragged; None = docked
        self._drag_offset: tuple | None = None
        self._captured: set = set()  # mouse buttons pressed inside the panel
        self._scroll = 0  # pixels the feed is scrolled down by
        self._fonts: dict = {}
        self._texts: dict = {}

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def toggle(self):
        self.visible = not self.visible
        if self.visible:
            self.unread = False
        self._drag_offset = None
        self._captured.clear()

    def roll(self):
        """Ask for the currently selected dice to be rolled."""
        counts = {sides: n for sides, n in self.counts.items() if n > 0}
        if counts:
            self._on_roll(counts)

    def _roll_locally(self, counts):
        """Fallback when no on_roll is wired in: roll here, show at once."""
        self.add_throw("", _GOLD, roll_dice(counts))

    def add_throw(self, name: str, color, results):
        """Put an already-decided throw at the top of the feed.

        `results` is the roll_dice() format (lists are fine too, as decoded
        from JSON).  Safe to call from the network thread.
        """
        if not results:
            return
        self.throws.appendleft(Throw(name, color, results, self._now()))
        self._scroll = 0
        if not self.visible:
            self.unread = True

    def clear(self):
        """Reset the selection and empty the feed."""
        self.counts = {sides: 0 for sides in DICE_TYPES}
        self.throws.clear()
        self._scroll = 0

    # ------------------------------------------------------------------
    # Layout
    # ------------------------------------------------------------------

    @staticmethod
    def _feed_height(throws) -> int:
        """Height of the whole feed, including the mat's own padding."""
        if not throws:
            return 0
        body = sum(t.height for t in throws) + _THROW_GAP * (len(throws) - 1)
        return body + 2 * _MAT_PAD

    def _geometry(self, bounds: pygame.Rect) -> dict:
        """All rects of the panel for the area `bounds` it may occupy."""
        base_h = _HEADER + _SEL_H + _GAP + _BTN_H + _GAP + _PAD
        if self._pos is None:
            x, y = bounds.right - _W - 10, bounds.top + 10
        else:
            x, y = self._pos
        x = max(bounds.left + 2, min(x, bounds.right - _W - 2))
        y = max(bounds.top + 2, min(y, bounds.bottom - base_h - _MAT_MIN - 2))

        feed_h = self._feed_height(list(self.throws))
        avail = max(_MAT_MIN, min(_MAT_MAX, bounds.bottom - 6 - y - base_h))
        mat_h = max(_MAT_MIN, min(feed_h, avail))

        g = {"max_scroll": max(0, feed_h - mat_h)}
        g["panel"] = pygame.Rect(x, y, _W, base_h + mat_h)
        g["header"] = pygame.Rect(x, y, _W, _HEADER)
        g["close"] = pygame.Rect(x + _W - 26, y + 5, 18, 18)

        sel_y = y + _HEADER
        cw = (_W - 2 * _PAD) / len(DICE_TYPES)
        g["cells"] = {}
        for i, sides in enumerate(DICE_TYPES):
            rect = pygame.Rect(int(x + _PAD + i * cw) + 1, sel_y, int(cw) - 2, _SEL_H)
            g["cells"][sides] = {
                "rect": rect,
                "minus": pygame.Rect(rect.x + 2, rect.bottom - 24, 15, 19),
                "plus": pygame.Rect(rect.right - 17, rect.bottom - 24, 15, 19),
            }

        btn_y = sel_y + _SEL_H + _GAP
        inner_w = _W - 2 * _PAD
        g["roll"] = pygame.Rect(x + _PAD, btn_y, inner_w - 88, _BTN_H)
        g["clear"] = pygame.Rect(x + _W - _PAD - 80, btn_y, 80, _BTN_H)
        g["mat"] = pygame.Rect(x + _PAD, btn_y + _BTN_H + _GAP, inner_w, mat_h)
        return g

    # ------------------------------------------------------------------
    # Input
    # ------------------------------------------------------------------

    def _bump(self, sides, delta):
        self.counts[sides] = max(0, min(MAX_PER_TYPE, self.counts[sides] + delta))

    def handle_event(self, event, bounds: pygame.Rect) -> bool:
        """Process a pygame event.  Returns True if the panel consumed it."""
        if not self.visible:
            return False

        if event.type == pygame.MOUSEBUTTONDOWN:
            g = self._geometry(bounds)
            if not g["panel"].collidepoint(event.pos):
                return False
            self._captured.add(event.button)
            if event.button == 1:
                self._left_click(event.pos, g)
            elif event.button == 3:
                for sides, cell in g["cells"].items():
                    if cell["rect"].collidepoint(event.pos):
                        self._bump(sides, -1)
            return True

        if event.type == pygame.MOUSEBUTTONUP:
            if event.button in self._captured:
                self._captured.discard(event.button)
                if event.button == 1:
                    self._drag_offset = None
                return True
            return False

        if event.type == pygame.MOUSEMOTION:
            if self._drag_offset is not None:
                self._pos = (
                    event.pos[0] - self._drag_offset[0],
                    event.pos[1] - self._drag_offset[1],
                )
                return True
            return False

        if event.type == pygame.MOUSEWHEEL:
            return self._wheel(pygame.mouse.get_pos(), event.y, bounds)

        return False

    def _wheel(self, pos, dy, bounds) -> bool:
        """Wheel over a die type changes its count; over the feed it scrolls."""
        g = self._geometry(bounds)
        if not g["panel"].collidepoint(pos):
            return False
        if g["mat"].collidepoint(pos):
            self._scroll = max(0, min(g["max_scroll"], self._scroll - dy * _SCROLL_STEP))
        elif dy:
            for sides, cell in g["cells"].items():
                if cell["rect"].collidepoint(pos):
                    self._bump(sides, 1 if dy > 0 else -1)
        return True

    def _left_click(self, pos, g):
        if g["close"].collidepoint(pos):
            self.toggle()
            return
        if g["header"].collidepoint(pos):
            self._drag_offset = (pos[0] - g["panel"].x, pos[1] - g["panel"].y)
            return
        for sides, cell in g["cells"].items():
            if cell["minus"].collidepoint(pos):
                self._bump(sides, -1)
                return
            if cell["rect"].collidepoint(pos):  # the label or the "+"
                self._bump(sides, 1)
                return
        if g["roll"].collidepoint(pos):
            self.roll()
        elif g["clear"].collidepoint(pos):
            self.clear()

    # ------------------------------------------------------------------
    # Text helpers
    # ------------------------------------------------------------------

    def _font(self, size: int) -> pygame.font.Font:
        font = self._fonts.get(size)
        if font is None:
            if self._font_path and os.path.isfile(self._font_path):
                font = pygame.font.Font(self._font_path, size)
            else:
                font = pygame.font.SysFont("Arial", size, bold=True)
            self._fonts[size] = font
        return font

    def _text(self, text, size, color) -> pygame.Surface:
        key = (text, size, color)
        surf = self._texts.get(key)
        if surf is None:
            surf = self._font(size).render(text, True, color)
            if len(self._texts) > 2000:  # player names and colours are open-ended
                self._texts.clear()
            self._texts[key] = surf
        return surf

    def _blit_center(self, screen, surf, cx, cy):
        screen.blit(surf, (int(cx - surf.get_width() / 2), int(cy - surf.get_height() / 2)))

    # ------------------------------------------------------------------
    # Drawing
    # ------------------------------------------------------------------

    def _draw_button(self, screen, rect, label, bg, fg):
        pygame.draw.rect(screen, bg, rect, border_radius=4)
        pygame.draw.rect(screen, _BTN_BORDER, rect, 1, border_radius=4)
        self._blit_center(screen, self._text(label, 14, fg), rect.centerx, rect.centery)

    def draw(self, screen, bounds: pygame.Rect):
        if not self.visible:
            return
        g = self._geometry(bounds)
        panel = g["panel"]
        mouse = pygame.mouse.get_pos()

        pygame.draw.rect(screen, _BG, panel, border_radius=6)
        pygame.draw.rect(screen, _BORDER, panel, 1, border_radius=6)

        # Header
        title = self._text("Dice mat", 14, _TEXT)
        screen.blit(title, (panel.x + _PAD, panel.y + (_HEADER - title.get_height()) // 2))
        cr = g["close"]
        xc = _TEXT if cr.collidepoint(mouse) else _TEXT_DIM
        pygame.draw.line(screen, xc, (cr.x + 4, cr.y + 4), (cr.right - 5, cr.bottom - 5), 2)
        pygame.draw.line(screen, xc, (cr.right - 5, cr.y + 4), (cr.x + 4, cr.bottom - 5), 2)

        # Selector: one cell per die type with its count
        for sides, cell in g["cells"].items():
            rect = cell["rect"]
            count = self.counts[sides]
            pygame.draw.rect(screen, _BTN_ACTIVE if count else _BTN, rect, border_radius=4)
            pygame.draw.rect(screen, _BTN_BORDER, rect, 1, border_radius=4)
            label = self._text(f"d{sides}", 15, _TEXT_BRIGHT if count else _TEXT)
            self._blit_center(screen, label, rect.centerx, rect.y + 17)
            for key in ("minus", "plus"):
                r = cell[key]
                enabled = count > 0 if key == "minus" else count < MAX_PER_TYPE
                gc = _TEXT if enabled else _TEXT_DIM
                pygame.draw.rect(screen, _BG, r, border_radius=3)
                mx, my = r.centerx, r.centery
                pygame.draw.line(screen, gc, (mx - 4, my), (mx + 3, my), 2)
                if key == "plus":
                    pygame.draw.line(screen, gc, (mx, my - 4), (mx, my + 3), 2)
            number = self._text(str(count), 14, _GOLD if count else _TEXT_DIM)
            self._blit_center(screen, number, rect.centerx, cell["minus"].centery - 1)

        # Buttons
        any_dice = any(self.counts.values())
        self._draw_button(
            screen,
            g["roll"],
            "Roll",
            _BTN_ACTIVE if any_dice else _BTN_DISABLED,
            _TEXT_BRIGHT if any_dice else _TEXT_DIM,
        )
        self._draw_button(screen, g["clear"], "Clear", _BTN_CLEAR, _TEXT)

        # Mat
        mat = g["mat"]
        pygame.draw.rect(screen, _FELT, mat, border_radius=5)
        pygame.draw.rect(screen, _FELT_EDGE, mat, 2, border_radius=5)
        throws = list(self.throws)
        if not throws:
            hint = self._text("Pick your dice, then roll", 13, _FELT_HINT)
            self._blit_center(screen, hint, mat.centerx, mat.centery)
            return
        self._scroll = max(0, min(g["max_scroll"], self._scroll))
        self._draw_feed(screen, mat, throws, g["max_scroll"])

    def _draw_feed(self, screen, mat, throws, max_scroll):
        old_clip = screen.get_clip()
        view = mat.inflate(-4, -4)
        screen.set_clip(view.clip(old_clip))
        now = self._now()

        y = mat.y + _MAT_PAD - self._scroll
        for i, throw in enumerate(throws):
            if i:
                rule_y = y - _THROW_GAP // 2 - 1
                pygame.draw.line(
                    screen, _FELT_RULE, (mat.x + 10, rule_y), (mat.right - 10, rule_y), 1
                )
            if y < view.bottom and y + throw.height > view.top:  # skip what is scrolled away
                self._draw_throw(screen, mat, throw, y, now)
            y += throw.height + _THROW_GAP

        # A thin bar on the right edge shows where we are in a long feed.
        if max_scroll > 0:
            total = self._feed_height(throws)
            bar_h = max(18, int(view.height * view.height / total))
            bar_y = view.y + int((view.height - bar_h) * self._scroll / max_scroll)
            pygame.draw.rect(screen, _FELT_RULE, (view.right - 4, bar_y, 3, bar_h), border_radius=2)

        screen.set_clip(old_clip)

    def _draw_throw(self, screen, mat, throw, y, now):
        """Who threw, then one row per die type: label, each die, the sum."""
        fresh = max(0.0, 1.0 - (now - throw.at) / _FLASH_MS)
        chip_bg = _mix(throw.color, _WHITE, 0.75 * fresh)
        chip_edge = _mix(throw.color, (0, 0, 0), 0.45)
        ink = _ink_for(chip_bg)
        left = mat.x + _MAT_PAD + 2
        right = mat.right - _MAT_PAD - 6

        # Name line, with the grand total when several die types were thrown
        cy = y + _NAME_H / 2 - 1
        pygame.draw.circle(screen, throw.color, (left + 5, int(cy)), 5)
        pygame.draw.circle(screen, chip_edge, (left + 5, int(cy)), 5, 1)
        if throw.name:
            name = self._text(throw.name, 13, _name_color(throw.color))
            screen.blit(name, (left + 16, int(cy - name.get_height() / 2)))
        if len(throw.results) > 1:
            total = self._text(f"Total  {throw.total}", 13, _TEXT)
            screen.blit(total, (right - total.get_width(), int(cy - total.get_height() / 2)))
        y += _NAME_H

        x0 = mat.x + _MAT_PAD + _LABEL_W
        for sides, values in throw.results:
            height = math.ceil(len(values) / _PER_LINE) * _LINE_H
            cy = y + height / 2
            label = self._text(f"{len(values)}d{sides}", 13, _FELT_TEXT)
            screen.blit(label, (left, int(cy - label.get_height() / 2)))
            for i, value in enumerate(values):
                chip = pygame.Rect(0, 0, _CHIP_W, _CHIP_H)
                chip.center = (
                    int(x0 + (i % _PER_LINE) * _CHIP_PITCH + _CHIP_PITCH / 2),
                    int(y + (i // _PER_LINE) * _LINE_H + _LINE_H / 2),
                )
                pygame.draw.rect(screen, chip_bg, chip, border_radius=4)
                pygame.draw.rect(screen, chip_edge, chip, 1, border_radius=4)
                number = self._text(str(value), 13, ink)
                self._blit_center(screen, number, chip.centerx, chip.centery)
            subtotal = self._text(f"= {sum(values)}", 16, _GOLD)
            screen.blit(
                subtotal, (right - subtotal.get_width(), int(cy - subtotal.get_height() / 2))
            )
            y += height + _ROW_GAP


def draw_toolbar_icon(screen, cx, cy, color):
    """Small d20 outline for the toolbar button."""
    hexagon = [
        (cx + 11 * math.cos(math.radians(a)), cy + 11 * math.sin(math.radians(a)))
        for a in range(-90, 270, 60)
    ]
    triangle = [
        (cx + 6 * math.cos(math.radians(a)), cy + 1 + 6 * math.sin(math.radians(a)))
        for a in (-90, 30, 150)
    ]
    pygame.draw.aalines(screen, color, True, hexagon)
    pygame.draw.aalines(screen, color, True, triangle)
    for corner, target in zip(triangle, (hexagon[0], hexagon[2], hexagon[4])):
        pygame.draw.aaline(screen, color, corner, target)
