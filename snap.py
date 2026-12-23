"""Work out where new text should start, and how it should look, from what's around a click.

find() is given a click in view points. In order of preference the text goes on a blank
line, after the label or words clicked on, or under the paragraph above. All positions
here are in view points: the page as it appears on screen.
"""
from dataclasses import dataclass

import numpy as np
import pymupdf as fitz

import engine as E
import retype

STYLE = ("family", "size", "bold", "italic", "color", "track")


@dataclass
class Spot:
    x: float            # where the first letter starts
    base: float         # the line letters sit on; None to keep the clicked height
    props: dict         # style to copy, or None when there is no text to copy from
    why: str            # "line", "after", "below" or ""


def _blank(word):
    return "___" in word[4] or not word[4].strip("_-–—.|[]")


def _gap(w, x, y):
    """Distance from a word, counting height far more: text on the same row is related."""
    return max(w[0] - x, 0, x - w[2]) + 2.5 * max(w[1] - y, 0, y - w[3])


def _group(ws, w):
    """x range of the unbroken run of words on w's row."""
    h = w[3] - w[1]
    mid = (w[1] + w[3]) / 2
    x0, x1 = w[0], w[2]
    row = sorted((v for v in ws if not _blank(v) and v[1] < mid < v[3]), key=lambda v: v[0])
    for v in row:
        if v[2] > x1 and v[0] - x1 < .7 * h:
            x1 = v[2]
    for v in reversed(row):
        if v[0] < x0 and x0 - v[2] < .7 * h:
            x0 = v[0]
    return x0, x1


# ---------------------------------------------------------------- blank lines

def _drawn_lines(page):
    """Horizontal rules and underscore blanks: [(x0, x1, y, baseline or None)]."""
    key = (page.index, page.rot, page.erased)
    if key in page.src.rules:
        return page.src.rules[key]
    pdf = page.pdf()
    m = pdf.rotation_matrix
    found = []

    def view(p):
        p = fitz.Point(p) * m
        return E.to_view(page, p.x, p.y)

    def add(p, q, thick=0):
        (ax, ay), (bx, by) = view(p), view(q)
        if abs(ay - by) <= max(.6, thick) and abs(ax - bx) > 1:
            found.append((min(ax, bx), max(ax, bx), min(ay, by)))

    for d in pdf.get_cdrawings():
        for item in d["items"]:
            if item[0] == "l":
                add(item[1], item[2])
            elif item[0] == "re":
                r = fitz.Rect(item[1])
                if min(r.width, r.height) <= 2.5:
                    add(r.tl, r.br, 2.5)
    # Join dashes and pieces of the same rule.
    lines = []
    for x0, x1, y in sorted(found, key=lambda f: (round(f[2]), f[0])):
        if lines and abs(lines[-1][2] - y) < 1 and x0 - lines[-1][1] < 4:
            lines[-1] = (lines[-1][0], max(lines[-1][1], x1), lines[-1][2], None)
        else:
            lines.append((x0, x1, y, None))
    for b in pdf.get_text("rawdict", flags=fitz.TEXTFLAGS_WORDS)["blocks"]:
        for ln in b.get("lines", []):
            run = []
            for c in [c for s in ln["spans"] for c in s["chars"]] + [None]:
                if c and c["c"] == "_":
                    run.append(c)
                    continue
                if len(run) >= 3:
                    r = fitz.Rect(run[0]["bbox"]) | fitz.Rect(run[-1]["bbox"])
                    (ax, ay), (bx, by) = view(run[0]["origin"]), view(run[-1]["origin"])
                    (cx, _), (dx, _) = view(r.tl), view(r.br)
                    if abs(ay - by) < 1:
                        lines.append((min(cx, dx), max(cx, dx), ay, ay))
                run = []
    page.src.rules[key] = lines
    return lines


def _scanned_line(page, x, y, size):
    """The same, for a line that is part of a picture. Looks only near the click."""
    if not page.pdf().get_images():
        return []
    s = 200 / 72
    w, h = page.size
    top, bottom = max(0, y - 1.2 * size), min(h, y + 2.2 * size)
    if bottom - top < 2:
        return []
    g = np.asarray(E.render_base(page, s, (0, top, w, bottom)).convert("L")).astype(int)
    paper, ink = np.percentile(g, 80), g.min()
    if paper - ink < 50:
        return []
    dark = g < paper - max(35, (paper - ink) * .35)
    # Keep only ink that is thin from top to bottom: rules, not letters.
    up = np.zeros_like(g)
    down = np.zeros_like(g)
    for r in range(len(g)):
        up[r] = np.where(dark[r], (up[r - 1] if r else 0) + 1, 0)
    for r in range(len(g) - 1, -1, -1):
        down[r] = np.where(dark[r], (down[r + 1] if r < len(g) - 1 else 0) + 1, 0)
    thin = dark & (up + down - 1 <= 7)
    out = []
    for r in range(len(g)):
        band = thin[max(0, r - 3):r + 4].any(axis=0)       # scans are rarely perfectly level
        at = np.flatnonzero(band)
        if len(at) < 60:
            continue
        for run in np.split(at, np.flatnonzero(np.diff(at) > 5) + 1):
            if run[-1] - run[0] >= max(80, 2 * size * s) and len(run) > .85 * (run[-1] - run[0]):
                part = thin[max(0, r - 3):r + 4, run[0]:run[-1] + 1]
                rows = np.nonzero(part)[0] + max(0, r - 3)
                out.append((run[-1] - run[0], part.sum(), run[0] / s, (run[-1] + 1) / s, top + np.median(rows) / s))
    lines = []
    for _, _, x0, x1, ly in sorted(out, reverse=True):
        if all(abs(ly - v[2]) > 3 or x1 < v[0] or x0 > v[1] for v in lines):
            lines.append((x0, x1, ly - .5, None))
    return lines


def _pick_line(page, ws, lines, x, y, size):
    """(start x, line) of the best free stretch of blank for a click, or None."""
    best = None
    mine = {o.uid for o in page.overlays}
    for x0, x1, ly, base in lines:
        if x1 - x0 < max(18, 1.5 * size) or not (ly - 1.8 * size <= y <= ly + .8 * size):
            continue
        if not x0 - 1.5 * size <= x <= x1 + .5 * size:
            continue
        # What's already written on it?
        over = [w for w in ws if not _blank(w) and w[2] > x0 + 1 and w[0] < x1 - 1
                and -.35 < (ly - (w[3] - .2 * (w[3] - w[1]))) / (w[3] - w[1]) < .5]
        free, at = [], x0
        for a, b in sorted((w[0], w[2]) for w in over):
            if a - at > 1.2 * size:
                free.append((at, a))
            at = max(at, b)
        if x1 - at > 1.2 * size:
            free.append((at, x1))
        if not free:
            continue            # an underlined heading, not a blank
        a, b = min(free, key=lambda f: max(f[0] - x, 0, x - f[1]))
        # A wide rule usually divides sections. It's a blank if it has a label, something
        # already typed on it, or twins above or below like the lines of a notes area.
        label = any(abs((w[1] + w[3]) / 2 - (ly - .3 * size)) < size and w[2] <= x0 + 2 and x0 - w[2] < 3 * size
                    for w in ws if not _blank(w))
        typed = any(w[4].endswith(":") or w[5][0] in mine for w in over)
        twins = any(abs(v[0] - x0) < 2 and abs(v[1] - x1) < 2 and 8 < abs(v[2] - ly) < 45 for v in lines)
        if x1 - x0 > .6 * page.size[0] and not (label or typed or twins):
            continue
        score = abs(y - (ly - .4 * size))
        if best is None or score < best[0]:
            best = score, a + (.3 if a > x0 + .1 else .15) * size, (x0, x1, ly, base)
    return best and best[1:]


# ---------------------------------------------------------------- style

def _style(page, ws, n):
    """(props, baseline or None) of the text word n belongs to."""
    w = ws[n]
    ov = next((o for o in page.overlays if o.uid == w[5][0] and o.kind == "text"), None)
    if ov:
        p = ov.props
        base = None
        if (ov.rot + page.rot) % 360 == 0:
            f = E.get_face(p)
            lh = (f.ascender - f.descender) * p["size"]
            y0 = E.view_box(page, ov)[1] + E.PAD
            base = y0 + int(max(0, (w[1] + w[3]) / 2 - y0) // lh) * lh + f.ascender * p["size"]
        return {k: p.get(k) for k in STYLE}, base
    try:
        t = retype.target(page, [n])
    except E.PdfError:
        return None, None
    p = {k: t.props.get(k) for k in STYLE}
    if t.scan:
        # One word is a rough guide to size; its neighbours steady it.
        near = [i for i, v in enumerate(ws) if i != n and v[6] == w[6] and len(v[4]) > 2 and not _blank(v)]
        sizes = [p["size"]]
        for i in sorted(near, key=lambda i: abs(ws[i][0] - w[0]))[:2]:
            try:
                sizes.append(retype.target(page, [i]).props["size"])
            except E.PdfError:
                pass
        p["size"] = round(2 * float(np.median(sizes))) / 2
        return p, t.origin[1]
    span = t.chars[t.i0][2]
    p.update(retype.plain_family(span["font"], span["flags"]) or {})
    p["size"] = round(p["size"], 2)
    o = t.chars[t.i0][1]
    return p, E.to_view(page, o.x, o.y)[1] if (t.rot + page.rot) % 360 == 0 else None


def _readable(page, x, base, props):
    """Swap the color for black or white if it wouldn't show up here."""
    s = props["size"]
    w, h = page.size
    box = (max(0, min(x, w - 5)), max(0, min(base - s, h - 5)), min(w, x + 4 * s), min(h, base + .2 * s))
    if box[2] - box[0] < 2 or box[3] - box[1] < 2:
        return
    behind = float(np.median(np.asarray(E.render_base(page, 1, box).convert("L"))))
    r, g, b = props["color"]
    if abs(behind - 255 * (.3 * r + .59 * g + .11 * b)) < 60:
        props["color"] = (0, 0, 0) if behind > 128 else (1, 1, 1)


# ---------------------------------------------------------------- putting it together

def find(page, x, y):
    ws = E.words(page)
    real = [i for i, w in enumerate(ws) if not _blank(w)]
    near = min(real, key=lambda i: _gap(ws[i], x, y), default=None)
    size = max(7, min(.75 * (ws[near][3] - ws[near][1]), 40)) if near is not None else 11
    on = near is not None and _gap(ws[near], x, y) == 0
    end = _group(ws, ws[near])[1] if on else None

    lines = _drawn_lines(page)
    tries = [(x, y)] + ([(end + .5 * size, y)] if on else [])
    line = next((r for q in tries if (r := _pick_line(page, ws, lines, *q, size))), None)
    if not line:
        seen = _scanned_line(page, x, y, size)
        line = next((r for q in tries if (r := _pick_line(page, ws, seen, *q, size))), None)
    if line:
        start, (x0, x1, ly, base) = line
        # Copy the label in front of the blank if there is one, else whatever is closest.
        row = [i for i in real if ws[i][0] < start and ws[i][1] < ly - .2 * size and ws[i][3] > ly - .6 * size]
        n = max(row, key=lambda i: ws[i][2], default=None)
        if n is None or start - ws[n][2] > 12 * size:
            n = min(real, key=lambda i: _gap(ws[i], start, ly - .4 * size), default=None)
        props, _ = _style(page, ws, n) if n is not None else (None, None)
        if props and ws[n][1] > ly - .3 * size:
            # A small caption under a signature line: its font, but the page's usual size.
            tall = lambda w: w[3] - w[1]
            usual = props["size"] * float(np.median([tall(ws[i]) for i in real])) / tall(ws[n])
            props["size"] = max(props["size"], round(min(usual, 14) * 2) / 2)
        s = props["size"] if props else size
        spot = Spot(start, base if base is not None else ly - max(1.2, .14 * s), props, "line")
    elif near is None:
        return Spot(x, None, None, "")
    else:
        w = ws[near]
        props, base = _style(page, ws, near)
        s = props["size"] if props else size
        g0, g1 = _group(ws, w)
        spot = Spot(x, None, props, "")
        h = w[3] - w[1]
        if base is not None and w[1] - .15 * h <= y <= w[3] + .1 * h:
            spot.base, spot.why = base, "after"
            nxt = min((v[0] for v in ws if v[1] < (w[1] + w[3]) / 2 < v[3] and v[0] > g1 + .1), default=page.size[0])
            if (g0 <= x <= g1 and nxt - g1 > 2 * s) or 0 < x - g1 < 2.5 * s:
                spot.x = g1 + .28 * s
        elif base is not None and y > w[3]:
            # Just under a line of text: carry on at the paragraph's spacing and margin.
            above = [v for v in ws if v[3] < w[3] - .5 * h and v[3] > w[3] - 2.2 * h and abs(v[3] - v[1] - h) < .2 * h
                     and v[2] > g0 and v[0] < g1]
            pitch = w[3] - max(v[3] for v in above) if above else 1.2 * s
            if abs(y + .3 * s - base - pitch) < .6 * pitch and abs(x - g0) < 2 * s:
                spot.x, spot.base, spot.why = g0, base + pitch, "below"
        if not spot.why and abs(x - g0) < .8 * s:
            spot.x = g0
    if spot.props:
        _readable(page, spot.x, spot.base if spot.base is not None else y + .35 * spot.props["size"], spot.props)
    return spot
