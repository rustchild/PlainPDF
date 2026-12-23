"""Finding a shipping label on a page, so it can be printed on its own. Boxes are in view points."""
import math

import numpy as np

import engine as E
from shift import _shapes, _spread

BLOCK = 6           # points; ink closer than about seven of these belongs together
SMALL, LONG = 4.7 * 72, 7 * 72      # the biggest thing that's still a label by itself


def _ink(page):
    return np.asarray(E.render_page(page, 1).convert("L")) < 200


def _around(ink, x=0, y=0):
    ys, xs = np.flatnonzero(ink.any(axis=1)), np.flatnonzero(ink.any(axis=0))
    if not len(ys):
        return None
    return x + int(xs[0]), y + int(ys[0]), x + int(xs[-1]) + 1, y + int(ys[-1]) + 1


def _bars(ink, long=36):
    """How much of the ink is in straight runs down the page, half an inch or more: barcodes."""
    n = np.cumsum(np.pad(ink, ((1, 0), (0, 0))).astype(np.int32), axis=0)
    return int((n[long:] - n[:-long] == long).sum()) if len(ink) > long else 0


def _label_sized(w, h):
    return min(w, h) <= SMALL and max(w, h) <= LONG


def find(page):
    """The box around the label, or around everything on the page if nothing stands out."""
    w, h = page.size
    whole = 0, 0, w, h
    if _label_sized(w, h):
        return whole
    ink = _ink(page)
    box = _around(ink)
    if not box or _label_sized(box[2] - box[0], box[3] - box[1]):
        return box or whole
    rows, cols = math.ceil(ink.shape[0] / BLOCK), math.ceil(ink.shape[1] / BLOCK)
    padded = np.zeros((rows * BLOCK, cols * BLOCK), bool)
    padded[:ink.shape[0], :ink.shape[1]] = ink
    coarse = padded.reshape(rows, BLOCK, cols, BLOCK).any(axis=(1, 3))
    best = None
    for ys, xs in _shapes(_spread(coarse, 3)):
        near = np.zeros_like(coarse)
        near[ys, xs] = True
        mine = ink & np.kron(near, np.ones((BLOCK, BLOCK), bool))[:ink.shape[0], :ink.shape[1]]
        b = _around(mine)
        if not b:
            continue
        bw, bh = b[2] - b[0], b[3] - b[1]
        score = int(mine.sum()) + 20 * (_bars(mine) + _bars(mine.T))
        if abs(min(bw, bh) - 288) < 30 and abs(max(bw, bh) - 432) < 45:     # 4 x 6 inches
            score *= 4
        if best is None or score > best[0]:
            best = score, b
    return best[1]


def tighten(page, box):
    """A box dragged loosely around something, pulled in to its ink. None if it's empty."""
    x0, y0 = max(0, int(box[0])), max(0, int(box[1]))
    return _around(_ink(page)[y0:math.ceil(box[3]), x0:math.ceil(box[2])], x0, y0)


def reads_down(page):
    """Whether text on the page runs from top to bottom, as on most sideways labels."""
    down = up = 0
    m = page.pdf().rotation_matrix
    for block in page.pdf().get_text("dict")["blocks"]:
        for line in block.get("lines", ()):
            dx, dy = E.turn_vec(line["dir"][0] * m.a + line["dir"][1] * m.c,
                                line["dir"][0] * m.b + line["dir"][1] * m.d, page.rot)
            n = sum(len(s["text"]) for s in line["spans"])
            down += n * (dy > .7)
            up += n * (dy < -.7)
    return down >= up
