"""Run: python test_label.py. Finding and printing labels; nothing goes to paper."""
import random
from dataclasses import replace
from types import SimpleNamespace as NS

import numpy as np
import pymupdf as fitz
from PIL import Image

import engine as E
import label
import printing as P
from test_engine import load

BROTHER = NS(dpi=(300, 300), area=(1200, 1941), sheet=(1224, 1941), margin=(12, 0), for_labels=True)
CANON = NS(dpi=(600, 600), area=(4860, 6360), sheet=(5100, 6600), margin=(120, 120), for_labels=False)
BOX = 90, 57, 522, 345


def page(border=True, below="", sideways=True, box=BOX):
    d = fitz.open()
    pg = d.new_page(width=612, height=792)
    x0, y0, x1, y1 = box
    if border:
        pg.draw_rect(fitz.Rect(box), width=.8)
    r = random.Random(1)
    x = x0 + 60.0
    while x < x0 + 120:                     # bars across a sideways label
        w = r.choice((1, 1, 2, 3))
        pg.draw_rect(fitz.Rect(x, y0 + 12, x + w, y1 - 12), fill=(0, 0, 0), width=0)
        x += w + r.choice((1, 2, 3))
    for i in range(4):
        pg.insert_text((x1 - 40 - 50 * i, y0 + 12), "SHIP TO SOMEONE 123 MAIN ST", fontsize=14, rotate=270 if sideways else 0)
    pg.insert_text((x0 + 20, y0 + 12), "9300 1109 6700", fontsize=10, rotate=270)
    for i, line in enumerate(below.split("\n") if below else ()):
        pg.insert_text((72, 430 + 16 * i), line, fontsize=11)
    return load(d.tobytes())[1][0]


def near(a, b, by=4):
    return all(abs(x - y) <= by for x, y in zip(a, b))


def check_find():
    assert near(label.find(page()), BOX), label.find(page())
    many = "\n".join(["Instructions: fold the page along the line and tape it to the parcel."] * 20)
    assert near(label.find(page(below=many)), BOX), label.find(page(below=many))
    got = label.find(page(border=False, below=many))            # no outline to go by
    assert got[3] < 360 and near(got[1:2], (69,), 6), got
    for r in (90, 180, 270):
        p = replace(page(below=many), rot=r)
        b = label.find(p)
        assert {round((b[2] - b[0]) / 10), round((b[3] - b[1]) / 10)} == {43, 29}, (r, b)
    small = fitz.open()
    small.new_page(width=288, height=432).insert_text((30, 60), "hi")
    assert label.find(load(small.tobytes())[1][0]) == (0, 0, 288, 432)
    blank = fitz.open()
    blank.new_page()
    assert label.find(load(blank.tobytes())[1][0])[2] > 590
    assert near(label.tighten(page(below=many), (60, 30, 560, 380)), BOX)
    assert label.tighten(page(), (100, 500, 300, 700)) is None


def check_upright():
    p = page()
    assert label.reads_down(p) and not label.reads_down(replace(p, rot=180))
    # Whichever way it lies in the file, it comes out the same.
    out = []
    for r in (0, 180):
        q = replace(p, rot=r)
        doc = fitz.open(stream=E.build((q,), None), filetype="pdf")
        out.append(sheet(doc[0], BROTHER, label.find(q), label.reads_down(q)))
    a, b = (np.asarray(i.resize((300, 485))).astype(int) for i in out)
    assert np.abs(a - b).mean() < 12, np.abs(a - b).mean()


def sheet(pg, printer, crop, down):
    im = Image.new("L", printer.area, 255)
    for part, box in P._bands(pg, printer, None, True, crop, down):
        if part:
            im.paste(part, tuple(round(v) for v in box[:2]))
    return im


def check_print():
    p = page(below="Not part of the label")
    doc = fitz.open(stream=E.build((p,), None), filetype="pdf")
    im = sheet(doc[0], BROTHER, label.find(p), True)
    assert sorted(set(np.asarray(im).ravel())) == [0, 255]       # hard edges for the scanner
    box = Image.eval(im, lambda v: 255 - v).getbbox()
    assert box[2] - box[0] > 1180 and abs((box[3] - box[1]) / 300 - 6) < .05, box
    # On ordinary paper a label keeps its real size.
    t, x, y, w, h = P.layout((432, 288), CANON, None, True)
    assert t and (round(w), round(h)) == (2400, 3600)
    # A label with a photo on it keeps its grays.
    grey = Image.fromarray(np.tile(np.linspace(0, 255, 400).astype(np.uint8), (300, 1)))
    assert not P._solid(grey) and P._solid(im)


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("check_"):
            fn()
            print("ok ", name[6:])
