"""Run: python test_snap.py [names]"""
import sys
from dataclasses import replace

import pymupdf as fitz
from PIL import Image, ImageDraw, ImageFont

import engine as E
import snap
from test_engine import load


def form(rotate=0):
    d = fitz.open()
    pg = d.new_page(width=612, height=792)
    pg.insert_text((72, 60), "APPLICATION", fontsize=24, fontname="hebo", color=(0, 0, .6))
    pg.draw_line((60, 70), (552, 70))                                   # separator
    pg.insert_text((72, 120), "Name:", fontsize=11, fontname="tiro")
    pg.draw_line((110, 122), (300, 122), width=.7)
    pg.insert_text((320, 120), "Date:", fontsize=11, fontname="tibo")
    pg.draw_rect((350, 121.5, 450, 122.2), fill=(0, 0, 0), width=0)     # a rule drawn as a thin box
    pg.insert_text((72, 150), "Phone: ____________________ Ext: ________", fontsize=10, fontname="helv")
    pg.draw_line((72, 200), (300, 200))
    pg.insert_text((72, 210), "Signature", fontsize=7, fontname="heit")
    pg.insert_text((72, 260), "Total amount due", fontsize=13, fontname="cobo", color=(.7, 0, 0))
    for i, s in enumerate(("First line of a paragraph here", "Second line of the paragraph", "Third line ends")):
        pg.insert_text((72, 400 + 16 * i), s, fontsize=12, fontname="helv")
    pg.draw_rect((0, 600, 612, 640), fill=(.1, .1, .3))
    pg.insert_text((72, 625), "White on dark", fontsize=14, fontname="helv", color=(1, 1, 1))
    for y in (680, 700, 720):       # a notes area
        pg.draw_line((60, y), (552, y))
    pg.set_rotation(rotate)
    return d.tobytes()


def near(a, b, tol=1.0):
    return a is not None and abs(a - b) <= tol


def check_form():
    for q, r in ((0, 0), (90, 270), (270, 90), (180, 180)):     # turned pages the user set upright
        src, (p,) = load(form(q))
        p = replace(p, rot=r)
        f = lambda x, y: snap.find(p, x, y)
        s = f(200, 115)
        assert s.why == "line" and near(s.x, 112, 1) and near(s.base, 120.4), s
        assert s.props["family"] == "Times New Roman" and near(s.props["size"], 11, .1) and not s.props["bold"]
        s = f(85, 117)          # clicking the label itself
        assert s.why == "line" and near(s.x, 112, 1), s
        s = f(400, 118)
        assert s.why == "line" and near(s.x, 352, 1.5) and s.props["bold"], s
        s = f(180, 146)         # underscores
        assert s.why == "line" and near(s.base, 150, .2) and 104 < s.x < 110 and s.props["family"] == "Arial", s
        ext = next(w for w in E.words(p) if w[4].startswith("Ext"))
        s = f(ext[2] + 25, 147)
        assert s.why == "line" and near(s.x, ext[2] + 4, 4), (s, ext)
        s = f(150, 190)         # signature line with a caption under it
        assert s.why == "line" and near(s.x, 73, 2) and s.props["italic"] and 9 <= s.props["size"] <= 13, s
        s = f(210, 257)         # after a label with no blank
        assert s.why == "after" and near(s.base, 260, .2) and s.props["family"] == "Courier New", s
        assert s.props["bold"] and s.props["color"][0] > .6
        s = f(74, 447)          # carry on the paragraph
        assert s.why == "below" and near(s.x, 72) and near(s.base, 448), s
        s = f(300, 66)          # a separator isn't a blank
        assert s.why != "line", s
        s = f(300, 660)         # white text nearby, but clicking on white paper
        assert s.props["color"] == (0, 0, 0), s
        s = f(200, 696)
        assert s.why == "line" and near(s.x, 61, 2) and near(s.base, 698, 1), s
        s = f(190, 622)
        assert s.props["color"] == (1, 1, 1) and near(s.base, 625, .2), s


def check_filled():
    """A second entry on the same line goes after the first, in the same style."""
    src, (p,) = load(form())
    s = snap.find(p, 200, 115)
    f = E.get_face(s.props)
    ov = E.make_text("Jane", s.x - E.PAD, s.base - E.PAD - f.ascender * 11, 0, dict(s.props, wrap=None))
    p = replace(p, overlays=(ov,))
    t = snap.find(p, 250, 115)
    end = next(w for w in E.words(p) if w[4] == "Jane")[2]
    assert t.why == "line" and end < t.x < end + 6 and near(t.base, s.base, .2), t
    assert t.props["family"] == "Times New Roman"
    assert "Jane" in fitz.open(stream=E.build((p,), src))[0].get_text()
    empty = fitz.open()
    empty.new_page()
    s = snap.find(load(empty.tobytes())[1][0], 100, 100)
    assert (s.x, s.base, s.props) == (100, None, None)


def check_scan():
    img = Image.new("RGB", (2550, 3300), (250, 249, 245))
    d = ImageDraw.Draw(img)
    f = ImageFont.truetype("times.ttf", 50)
    d.text((300, 500), "Customer name:", font=f, fill=(20, 20, 20), anchor="ls")
    d.line((640, 508, 1700, 508), fill=(40, 40, 40), width=4)
    d.text((300, 640), "Address:", font=f, fill=(20, 20, 20), anchor="ls")
    d.line((500, 648, 1700, 648), fill=(40, 40, 40), width=3)
    d.text((300, 900), "This agreement is between the parties", font=f, fill=(20, 20, 20), anchor="ls")
    for tilt in (0, .4):
        p = E.page_from_image(img.rotate(tilt, fillcolor=(250, 249, 245), resample=Image.BICUBIC), 300)
        p = E.with_ocr(p, E.ocr_overlay(p, E.run_tesseract(*E.ocr_image(p))))
        k = 72 / 300
        for y, x0 in ((508, 640), (648, 500)):
            s = snap.find(p, 1000 * k, (y - 25) * k)
            assert s.why == "line" and near(s.x, x0 * k + 2, 3) and near(s.base, y * k - 2, 3), (tilt, s)
            assert s.props["family"] == "Times New Roman" and near(s.props["size"], 12, 1.2), s
        s = snap.find(p, 700 * k, 885 * k)
        assert s.why != "line", s


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("check_") and (not sys.argv[1:] or name[6:] in sys.argv[1:]):
            fn()
            print("ok ", name[6:])
