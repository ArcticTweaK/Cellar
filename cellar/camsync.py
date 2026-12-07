"""Camera sync for squad mode: how far is one account's camera turned from another's, read from their pictures.

Cellar can't read where a camera points (that would mean reading game memory), but two accounts standing near each
other see the same scenery: if one is turned a little to the left, its picture is the other's shifted to the right.
shift() finds that offset; the viewer then turns the squad account by it (MouseLook.turn) until the pictures line up.
Nothing here is game-specific - it works wherever the screen shows a 3D scene.

Measured 2026-12-05 (tools/squad_test.py --phases look, two alts): one mouse-look pair = 1.2 degrees and moved the
scene by ~12.3 px (308 px for 25 pairs); a full turn = 300 pairs.
"""

from statistics import median
from typing import Tuple

from .background import W

SCENE_PX_PER_PAIR = 12.3        # measured (see above): how far the scenery moves for one mouse-look pair
MOST = 480                      # px searched each way (~39 pairs, ~47 degrees); further apart = turn closer by hand
CLEAR = 0.75                    # a match counts only if its difference is under 75% of the typical one


def shift(a: bytes, b: bytes, most: int = MOST) -> Tuple[int, float]:
    """How far the scenery in picture b sits to the right of picture a, in px (b[x + s] looks like a[x]),
    and how clear that match is (best difference / median difference: 0 = perfect, ~1 = no real match).
    Green channel of the upper-middle band (scenery, no HUD bar), the centre third left out (the character),
    every 2nd px and every 10th row: ~0.3 s in pure Python."""
    stride, rows = W * 4, range(170, 320, 10)
    xs = [x for x in range(0, W, 2) if not W // 3 <= x < 2 * W // 3]
    need = len(xs) * len(rows) // 3                     # enough overlap to mean something
    means = []
    for s in range(-most, most + 1, 2):
        total = n = 0
        for y in rows:
            o = y * stride + 1
            for x in xs:
                if 0 <= x + s < W:
                    total += abs(a[o + x * 4] - b[o + (x + s) * 4])
                    n += 1
        if n > need:
            means.append((total / n, s))
    best, s = min(means)
    typical = median(m for m, _ in means)
    return s, (best / typical if typical else 1.0)


def pairs_to_match(s: int) -> int:
    """Mouse-look pairs that turn an account whose scenery sits s px to the right of the leader's onto the leader's
    heading (+ = turn right: its camera points further left, so its scenery sits to the right)."""
    return round(s / SCENE_PX_PER_PAIR)


def degrees(s: int) -> float:
    return s / SCENE_PX_PER_PAIR * 1.2
