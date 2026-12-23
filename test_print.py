"""Run: python test_print.py. Printing, to files only: nothing goes to paper."""
import os
import tempfile
import time
from dataclasses import replace
from types import SimpleNamespace as NS

import numpy as np
import pymupdf as fitz
from PIL import Image

import engine as E
import printing as P
from test_engine import diff, sample, load

PDF = "Microsoft Print to PDF"
CANON = NS(dpi=(600, 600), area=(4860, 6360), sheet=(5100, 6600), margin=(120, 120))


def check_layout():
    t, x, y, w, h = P.layout((612, 792), CANON)
    assert not t and abs(w / h - 612 / 792) < 1e-6 and (round(w), round(h)) == (4860, 6289) and x == 0 and y > 0
    t, x, y, w, h = P.layout((612, 792), CANON, 1)
    assert (x, y, w, h) == (-120, -120, 5100, 6600)
    t, x, y, w, h = P.layout((792, 612), CANON)
    assert t and w < h
    t, x, y, w, h = P.layout((612, 792), CANON, .5)
    assert (x, y, w, h) == (1155, 1530, 2550, 3300)
    t, x, y, w, h = P.layout((200, 100), CANON, 1)       # small pages keep their size, centered
    assert t and (round(w), round(h)) == (833, 1667) and abs(x + 120 + w / 2 - 2550) < 1


def printed(pages, p, **kw):
    path = os.path.join(tempfile.mkdtemp(), "out.pdf")
    doc = fitz.open(stream=E.build(pages, None), filetype="pdf")
    steps = list(P.job(doc, p, name="test", output=path, **kw))
    for _ in range(100):        # the spooler finishes the file a moment later
        try:
            out = fitz.open(path)
            if len(out):
                return out, steps
        except Exception:
            pass
        time.sleep(.1)
    raise AssertionError("no file came out")


def check_job():
    p = P.Printer(PDF, dict(P.printers())[PDF])
    _, pages = load(sample(pages=3))
    ov = E.make_text("Typed on top", 150, 300, 0, dict(family="Arial", size=30, bold=True, italic=False, color=(.8, 0, 0)))
    pages = (replace(pages[0], overlays=(ov,)), replace(pages[1], rot=90), pages[2])
    p.choose(gray=False)
    out, steps = printed(pages, p, copies=2)
    assert len(out) == 6 and steps[-1] == (6, 6), (len(out), steps[-1])
    for i in (0, 1, 5):
        want = E.render_page(pages[i % 3], 2)
        got = E._to_pil(out[i].get_pixmap(matrix=fitz.Matrix(2, 2)))
        if got.width != want.width:                 # printed along the sheet
            got = got.rotate(90, expand=True)
        assert diff(got.resize(want.size), want) < 1.5, (i, diff(got.resize(want.size), want))
    out, _ = printed(pages[:1], p, scale=.5)
    want = Image.new("RGB", (1224, 1584), "white")
    want.paste(E.render_page(pages[0], 1), (306, 396))
    got = E._to_pil(out[0].get_pixmap(matrix=fitz.Matrix(2, 2))).resize(want.size)
    assert diff(got, want) < 1, diff(got, want)
    out, _ = printed(pages[:1], p, gray=True)
    img = np.asarray(E._to_pil(out[0].get_pixmap())).astype(int)
    assert np.ptp(img, axis=2).max() < 3 and img.min() < 100


def check_cancel():
    p = P.Printer(PDF, dict(P.printers())[PDF])
    _, pages = load(sample(pages=3))
    path = os.path.join(tempfile.mkdtemp(), "out.pdf")
    j = P.job(fitz.open(stream=E.build(pages, None), filetype="pdf"), p, output=path)
    while next(j)[0] < 2:
        pass
    j.close()
    time.sleep(1)
    assert not os.path.exists(path) or not os.path.getsize(path)


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("check_"):
            fn()
            print("ok ", name[6:])
