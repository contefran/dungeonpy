"""
ruler.py — distance measuring on the map grid.

The distance rule and one drawing helper. ``MapManager`` owns the interaction
(the RULER tool and the readout shown while a token is dragged); a measurement
is local to the map it is made on and never goes through the server.
"""

import math

import pygame

FEET_PER_TILE = 5

_BAND_ALPHA = 90
_TILE_ALPHA = 70
_OUTLINE_ALPHA = 220
_LABEL_BG = (20, 20, 28)
_LABEL_TEXT = (255, 255, 255)


def grid_distance_feet(start, end) -> int:
    """Distance in feet between two tiles, counting diagonals 5-10-5.

    The first diagonal step costs 5 ft, the second 10 ft, and so on
    alternately; straight steps always cost 5 ft. *start* and *end* are
    ``(col, row)`` pairs.
    """
    dx = abs(end[0] - start[0])
    dy = abs(end[1] - start[1])
    diagonal = min(dx, dy)
    straight = max(dx, dy) - diagonal
    return FEET_PER_TILE * (straight + diagonal + diagonal // 2)


def draw_measurement(
    screen, start_rect, end_rect, band_width, color, feet, font, bounds
):
    """Draw a measurement: a translucent band joining two tile footprints.

    *start_rect* and *end_rect* are the footprints in screen pixels; the band
    runs between their centres and both are tinted in *color*. The distance is
    written beside the end footprint, kept inside *bounds*. Nothing is written
    for a zero distance or when *font* is None.
    """
    area = start_rect.union(end_rect).inflate(band_width, band_width)
    area = area.clip(screen.get_rect())
    if area.width > 0 and area.height > 0:
        # Drawn on its own surface so overlapping parts do not add up.
        overlay = pygame.Surface(area.size, pygame.SRCALPHA)
        ox, oy = area.topleft
        ax, ay = start_rect.center
        bx, by = end_rect.center
        length = math.hypot(bx - ax, by - ay)
        if length > 0:
            nx = -(by - ay) / length * band_width / 2
            ny = (bx - ax) / length * band_width / 2
            pygame.draw.polygon(
                overlay,
                (*color, _BAND_ALPHA),
                [
                    (ax + nx - ox, ay + ny - oy),
                    (bx + nx - ox, by + ny - oy),
                    (bx - nx - ox, by - ny - oy),
                    (ax - nx - ox, ay - ny - oy),
                ],
            )
        for rect in (start_rect, end_rect):
            local = rect.move(-ox, -oy)
            pygame.draw.rect(overlay, (*color, _TILE_ALPHA), local)
            pygame.draw.rect(overlay, (*color, _OUTLINE_ALPHA), local, 2)
        screen.blit(overlay, area.topleft)

    if font is None or feet <= 0:
        return
    text = font.render(f"{feet} ft", True, _LABEL_TEXT)
    box = text.get_rect().inflate(12, 6)
    box.midbottom = (end_rect.centerx, end_rect.top - 6)
    if box.top < bounds.top:
        box.midtop = (end_rect.centerx, end_rect.bottom + 6)
    box.clamp_ip(bounds)
    pygame.draw.rect(screen, _LABEL_BG, box, border_radius=4)
    pygame.draw.rect(screen, color, box, 1, border_radius=4)
    screen.blit(text, text.get_rect(center=box.center))
