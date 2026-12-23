"""Closing the gap after a word is removed from a scan, by sliding the ink that follows it.

Positions are in view points unless a name ends in px.
"""
import io
import math
from dataclasses import replace

import numpy as np
import pymupdf as fitz
from PIL import Image

import engine as E


def following(ws, idx):
    """The words after ws[idx] on its line, up to the first gap too wide to be a space."""
    sel = [ws[i] for i in idx]
    last = max(sel, key=lambda w: w[2])
    rest = sorted((w for i, w in enumerate(ws) if i not in set(idx) and w[0] > last[0]), key=lambda w: w[0])
    out = []
    for w in rest:
        h = last[3] - last[1]
        level = abs((w[1] + w[3] - last[1] - last[3]) / 2) < .35 * h and .5 < (w[3] - w[1]) / h < 2
        if level and -.5 * h < w[0] - last[2] < 1.1 * h:
            out.append(w)
            last = w
    return out


def _shapes(ink):
    """Connected pieces of ink, letters mostly: [(rows, columns)] of each one's pixels."""
    parent, runs, above = [], [], []

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for y, row in enumerate(ink):
        at = np.flatnonzero(np.diff(np.concatenate(([0], row.astype(np.int8), [0]))))
        here = []
        for a, b in zip(at[::2], at[1::2]):
            n = len(parent)
            parent.append(n)
            runs.append((y, a, b))
            for m, c, d in above:
                if c <= b and a <= d:       # touching, corners included
                    parent[root(m)] = root(n)
            here.append((n, a, b))
        above = here
    found = {}
    for n, run in enumerate(runs):
        found.setdefault(root(n), []).append(run)
    return [(np.concatenate([np.full(b - a, y) for y, a, b in rs]), np.concatenate([np.arange(a, b) for y, a, b in rs]))
            for rs in found.values()]


def _own_ink(soft, hard, columns, top, low, h):
    """The ink belonging to the line whose words span rows top..low, or None if it touches
    the line above or below. Nearby lines hang tails and dots into this one's space."""
    rows = np.zeros(len(hard))
    for a, b in columns:
        rows += hard[:, max(0, a):b].sum(axis=1)
    mid = (top + low) // 2
    drop = lambda y: rows[y] - rows[min(y + 2, len(rows) - 1)]
    rise = lambda y: rows[y] - rows[max(y - 2, 0)]
    base = max(range(mid, min(len(rows), int(low + .12 * h) + 1)), key=drop)
    head = max(range(max(0, int(top - .1 * h)), max(mid, 1)), key=rise)
    em = min((base - head) / .48, 1.15 * h)
    first, last = base - .8 * em, base + .27 * em
    own = np.zeros_like(soft)
    for ys, xs in _shapes(soft):
        inside = ((ys >= first) & (ys <= last)).mean()
        crosses = ((ys > base - .4 * em) & (ys < base)).any()
        if crosses and inside < .85:
            return None
        if inside >= .85 and (crosses or ys.min() >= base - .78 * em and ys.max() <= last):
            own[ys, xs] = True
    return own


def _spread(on, n):
    for _ in range(n):
        p = np.pad(on, 1)
        on = p[1:-1, 1:-1] | p[:-2, 1:-1] | p[2:, 1:-1] | p[1:-1, :-2] | p[1:-1, 2:]
    return on


def _scale(page):
    """Pixels per point of the scan itself, so moved ink is copied exactly."""
    w = page.base_size[0]
    sizes = [(k[2], k[3]) for k in page.src.doc[page.index].get_images()]
    if len(sizes) == 1:
        for px in sizes[0]:
            dpi = px / w * 72
            if 90 <= dpi <= 620 and abs(min(sizes[0]) / max(sizes[0]) - min(page.base_size) / max(page.base_size)) < .01:
                return px / w
    return 300 / 72


def close_gap(page, cleared, ink, after, levels):
    """`cleared` with the words `after` moved back over the removed one, or None if that
    can't be done cleanly. page: before the removal, ink: the removed word's ink box,
    levels: (darker than this is ink, paper, darkest)."""
    cutoff, paper, dark = levels
    s, (pw, ph) = _scale(page), page.size
    h = float(np.median([w[3] - w[1] for w in after]))
    top = min(ink[1], *(w[1] for w in after)) - .8 * h
    low = max(ink[3], *(w[3] for w in after)) + .8 * h
    x0, y0 = max(0, math.floor((ink[0] - .15 * h) * s)), max(0, math.floor(top * s))
    x1, y1 = min(int(pw * s), math.ceil((after[-1][2] + .3 * h) * s)), min(int(ph * s), math.ceil(low * s))
    area = x0 / s, y0 / s, x1 / s, y1 / s
    img = np.asarray(E.render_base(page, s, area).convert("RGB")).astype(np.uint8)
    g = img.mean(axis=2)
    if paper - dark < 50 or ((g > cutoff) & (g < paper - 45)).mean() > .3:
        return None                 # a photo or a dark patch, not plain paper
    soft = g < paper - max(14, .1 * (paper - dark))
    words_px = [(round(w[0] * s) - x0, round(w[2] * s) - x0) for w in after]
    hard = soft & (g < cutoff)
    # A ruled line or table border would be broken by the move.
    lo_px, hi_px = (int(np.median([w[n] for w in after]) * s) - y0 for n in (1, 3))
    near = hard[max(0, int(lo_px - .1 * h * s)):int(hi_px + .35 * h * s)]
    for row in near:
        at = np.flatnonzero(row)
        for run in np.split(at, np.flatnonzero(np.diff(at) > 1) + 1) if len(at) else ():
            if len(run) > 1.6 * h * s and not any(a - .3 * h * s <= run[0] and run[-1] <= b + .3 * h * s
                                                  for a, b in words_px):
                return None
    starts = [round(ink[2] * s) - x0] + [b for _, b in words_px]
    for a, (b, _) in zip(starts, words_px):
        if b - a > 2 and (near[:, a + 1:b - 1].mean(axis=0) > .75).any():
            return None
    ours = _own_ink(soft, hard, words_px, lo_px, hi_px, h * s)
    if ours is None:
        return None
    others = _spread(soft & ~ours, 1)
    # Split between the removed word and the next at the emptiest column.
    a, b = sorted((round(ink[2] * s) - x0, words_px[0][0]))
    a, b = max(1, a - 2), min(ours.shape[1] - 1, b + 3)
    cols = ours[:, a:b].sum(axis=0)
    split = a + int(np.median(np.flatnonzero(cols == cols.min())))
    if cols.min() > .1 * h * s:
        return None
    inked = np.flatnonzero(ours.any(axis=0))
    first, second = inked[inked < split], inked[inked >= split]
    # Words typed over the scan earlier aren't in the picture, but they move too.
    typed = {w[5][0] for w in after} & {o.uid for o in page.overlays if o.kind == "text"}
    ahead = [int(n) for n in second[:1]] + [a for w, (a, _) in zip(after, words_px) if w[5][0] in typed]
    if not len(first) or not ahead:
        return None
    k = min(ahead) - int(first[0])
    # A page scanned at a slight tilt: follow the line up or down.
    dy, line = 0, np.array([((w[0] + w[2]) / 2, w[3]) for w in after])
    if len(line) >= 3:
        slope, at = np.polyfit(line[:, 0], line[:, 1], 1)
        if abs(slope) < .03 and np.abs(line[:, 1] - slope * line[:, 0] - at).max() < .12 * h:
            dy = round(-slope * k)
    light = img[~_spread(soft, 2)]
    if len(light) < 50:
        return None
    out = img.copy()
    out[_spread(ours, 5) & ~others] = np.median(light, axis=0)
    move = _spread(ours, 1) & ~others
    move[:, :split] = False
    ys, xs = np.nonzero(move)
    keep = (ys + dy >= 0) & (ys + dy < out.shape[0]) & (xs - k >= 0)
    ys, xs = ys[keep], xs[keep]
    out[ys + dy, xs - k] = np.minimum(out[ys + dy, xs - k], img[ys, xs])
    pic = Image.fromarray(out)
    if np.ptp(img.astype(int), axis=2).max() < 4:
        pic = pic.convert("L")
    raw = io.BytesIO()
    pic.save(raw, "PNG")
    w, t = area[2] - area[0], area[3] - area[1]
    c = E.to_base(page, (area[0] + area[2]) / 2, (area[1] + area[3]) / 2)
    patch = replace(E._image(raw.getvalue(), *c, w, t, -page.rot % 360), props={})

    kx, ky = k / s, dy / s
    box = lambda w: _base(page, w[0], w[1], w[2], w[3])
    # Links on the moved words go along.
    split_x = area[0] + split / s
    band = fitz.Rect(split_x, area[1], area[2], area[3])
    links, here = [], cleared.pdf()
    for r, link in E.link_areas(here):
        if link.get("uri"):
            r = r * here.rotation_matrix
            p, q = E.to_view(page, r.x0, r.y0), E.to_view(page, r.x1, r.y1)
            v = fitz.Rect(p, q).normalize()
            if (v.tl + v.br) / 2 in band and v.height < 2.5 * h and v.x0 > split_x - .5 * h:
                links += [(tuple(r), link["uri"], None),
                          (_base(page, v.x0 - kx, v.y0 + ky, v.x1 - kx, v.y1 + ky), None, link["uri"])]
    read = [w for w in after if w[5][0] not in typed]
    # The patch covers the scan's own pixels completely, except right at its edge.
    inset = max(.5, 2 / s)
    hidden = _base(page, area[0] + inset, area[1] + inset, area[2] - inset, area[3] - inset)
    cut = E.Erase(None, put=(patch,), under=((hidden, tuple(np.median(light, axis=0) / 255)),), links=tuple(links))
    erased, overlays = cleared.erased, cleared.overlays
    if read:
        # The recognized text: take the moved words out, then put them back further left.
        m = [(w[1] + w[3]) / 2 for w in read]
        strips = [E.Erase(box((w[0], y - .05 * h, w[2], y + .05 * h)))
                  for w, y in zip(read, m)]
        erased += tuple(strips)
        for strip in strips:
            overlays = tuple(E.cut_layer(o, strip) if o.kind == "ocr" else o for o in overlays)
        overlays += (E.hidden_text(page, [(w[0] - kx, w[1] + ky, w[2] - kx, w[3] + ky, w[4]) for w in read]),)
    # A recolored word that moved is plain picture now; its old place isn't its own any more.
    moved = [fitz.Point((b[0] + b[2]) / 2, (b[1] + b[3]) / 2) for b in map(box, after)]
    erased = tuple(replace(c, area=None) if c.area and any(p in fitz.Rect(c.area) for p in moved) else c for c in erased)
    new = []
    for o in overlays:
        if o.uid in typed:
            vx, vy = E.to_view(page, o.cx, o.cy)
            o = E.moved(o, *E.to_base(page, vx - kx, vy + ky))
        new.append(o)
    return replace(cleared, erased=erased + (cut,), overlays=tuple(new))


def _base(page, x0, y0, x1, y1):
    a, b = E.to_base(page, x0, y0), E.to_base(page, x1, y1)
    return min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1])
