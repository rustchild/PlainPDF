"""Run: python test_shift.py [names]. Removing words from scans."""
import os
import sys
from dataclasses import replace

import numpy as np
import pymupdf as fitz
from PIL import Image, ImageDraw, ImageFilter, ImageFont

import engine as E
import retype as R
from test_engine import diff, load
from test_retype import pick, text_of

PAPER = (246, 244, 236)


def scan(draw, dpi=300, tilt=0, gray=False, noise=0):
    img = Image.new("RGB", (2550, 3300), PAPER)
    draw(ImageDraw.Draw(img), ImageFont.truetype("times.ttf", 60))
    if tilt:
        img = img.rotate(tilt, resample=Image.BICUBIC, fillcolor=PAPER)
    if noise:
        grain = np.random.default_rng(1).normal(0, noise * .06, (3300, 2550, 1))
        img = Image.fromarray(np.clip(np.asarray(img) + grain, 0, 255).astype(np.uint8))
    if dpi != 300:
        img = img.resize((2550 * dpi // 300, 3300 * dpi // 300), Image.LANCZOS)
    p = E.page_from_image(img.convert("L") if gray else img, dpi)
    return E.with_ocr(p, E.ocr_overlay(p, E.run_tesseract(*E.ocr_image(p))))


def lines(d, f, middle="Payment is due Friday by noon today", pitch=68):
    ink = (30, 30, 40)
    d.text((300, 400 - pitch), "Every gypsy quay jumps", font=f, fill=ink)       # tails hang into the next line
    d.text((300, 400), middle, font=f, fill=ink)
    d.text((300, 400 + pitch), "Late bills hold back the job", font=f, fill=ink)


def look(p, name):
    if "save" in sys.argv:
        E.render_page(p, 3).crop((200, 220, 1200, 480)).save(name + ".png")


def check_move():
    for kw in ({}, dict(dpi=150, gray=True, noise=40), dict(tilt=.6)):
        p = scan(lines, **kw)
        want = scan(lambda d, f: lines(d, f, "Payment is due by noon today"), **kw)
        t = pick(p, "Friday")
        n = t.remove()
        look(n, "move%d%d" % (kw.get("dpi", 300), bool(kw.get("tilt"))))
        assert not t.stuck
        assert "Payment is due by noon today" in text_of(n), text_of(n)
        a, b = (E.render_page(x, 2).filter(ImageFilter.GaussianBlur(1.5)) for x in (n, want))
        assert diff(a, b) < .12 + .1 * bool(kw), (kw, diff(a, b))
        # the words that moved are where their searchable text says
        w = next(w for w in E.words(n) if w[4] == "noon")
        v = next(w for w in E.words(want) if w[4] == "noon")
        assert abs(w[0] - v[0]) < 1.5, (w, v)
        src, (q,) = load(E.build((n,), None))
        assert diff(E.render_page(n, 2), E.render_page(q, 2)) < .2 and "Friday" not in text_of(q)
        again = pick(q, "noon").remove()        # from a saved copy
        assert "noon" not in text_of(again) and "today" in text_of(again)
        # one more on the same line, then the first word
        n2 = pick(n, "is").remove()
        n3 = pick(n2, "Payment").remove()
        assert "due by noon today" in text_of(n3), text_of(n3)
        assert abs(next(w for w in E.words(n3) if w[4] == "due")[0] - next(w for w in E.words(p) if w[4] == "Payment")[0]) < 2
        last = pick(n, "today").remove()
        assert "due by noon" in text_of(last) and "today" not in text_of(last)
        if not kw:
            for r in (90, 180):
                side = replace(E.page_from_image(E.render_base(p, 300 / 72).rotate(r, expand=True), 300), rot=r)
                side = E.with_ocr(side, E.ocr_overlay(side, E.run_tesseract(*E.ocr_image(side))))
                m = pick(side, "Friday").remove()
                assert diff(E.render_page(m, 2), E.render_page(n, 2)) < .15 and "due by noon" in text_of(m)


def check_neighbours():
    """The lines above and below never change, however tight the spacing."""
    moved = []
    for pitch in (58, 62, 66, 72):
        p = scan(lambda d, f: lines(d, f, pitch=pitch))
        for word in ("Friday", "is", "Payment"):
            t = pick(p, word)
            n = t.remove()
            if t.stuck:
                continue
            moved.append((pitch, word))
            want = scan(lambda d, f: lines(d, f, "Payment is due Friday by noon today".replace(word + " ", ""), pitch))
            look(n, f"tight{pitch}{word}")
            a, b = (E.render_page(x, 2).filter(ImageFilter.GaussianBlur(1.5)) for x in (n, want))
            assert diff(a, b) < .12, (pitch, word, diff(a, b))
    assert len(moved) >= 8, moved
    print("   slid over:", moved)


def check_links():
    p = scan(lines)
    t = pick(p, "noon")
    t.look = True
    p, _ = t.apply("noon", "https://n.com")
    p, _ = pick(p, "by").apply("at")            # typed text on the line moves too
    n = pick(p, "Friday").remove()
    look(n, "links")
    ws = {w[4]: w for w in E.words(n)}
    assert ws["due"][2] < ws["at"][0] < ws["noon"][0] < ws["today"][0] and ws["at"][0] - ws["due"][2] < 6
    x, y = (ws["noon"][0] + ws["noon"][2]) / 2, (ws["noon"][1] + ws["noon"][3]) / 2
    assert E.link_at(n, x, y) == "https://n.com"
    d = fitz.open(stream=E.build((n,), None))
    k, = d[0].get_links()
    assert k["from"].contains(fitz.Point(x, y)) and k["uri"] == "https://n.com"
    assert diff(E.render_page(n, 2), E._to_pil(d[0].get_pixmap(matrix=fitz.Matrix(2, 2)))) < .2
    t = pick(n, "noon")
    assert t.link == "https://n.com" and "https" not in str(t.remove().pdf().get_links())


def check_stuck():
    """Table borders, ruled lines and far-off columns stay where they are."""
    def table(d, f):
        for x, s in ((300, "Item"), (700, "Price"), (1100, "Total")):
            d.text((x, 400), s, font=f, fill=(20, 20, 20))
        d.text((300, 700), "Signed here by both", font=f, fill=(20, 20, 20))
        d.line((280, 757, 1500, 757), fill=(20, 20, 20), width=4)
        d.text((300, 1000), "Left part", font=f, fill=(20, 20, 20))
        d.line((560, 990, 560, 1080), fill=(20, 20, 20), width=5)
        d.text((590, 1000), "right part", font=f, fill=(20, 20, 20))
    p = scan(table)
    t = pick(p, "Item")
    n = t.remove()
    assert not t.stuck and not t.after
    at = lambda p, s: next(w for w in E.words(p) if w[4] == s)[0]
    assert abs(at(n, "Price") - at(p, "Price")) < .1
    t = pick(p, "here")
    n = t.remove()
    assert t.stuck and abs(at(n, "both") - at(p, "both")) < .1
    look(n, "stuck")


if __name__ == "__main__":
    names = [a for a in sys.argv[1:] if a != "save"]
    for name, fn in list(globals().items()):
        if name.startswith("check_") and (not names or name[6:] in names):
            fn()
            print("ok ", name[6:])
