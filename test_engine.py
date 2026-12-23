"""Run: python test_engine.py [names]   (no scanner or window needed)"""
import os
import sys
import tempfile
from dataclasses import replace

import pymupdf as fitz
from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageStat

import engine as E

P = dict(family="Arial", size=20, bold=False, italic=False, color=(0.8, 0, 0), wrap=None)


def sample(rotate=0, crop=False, pages=3, **save):
    d = fitz.open()
    for i in range(pages):
        pg = d.new_page(width=612, height=792)
        pg.insert_text((72, 100), f"Original page {i + 1} heading", fontsize=18)
        pg.draw_rect((72, 600, 200, 700), fill=(0, 0.5, 0))
        if crop:
            pg.set_cropbox((50, 40, 550, 740))
        pg.set_rotation(rotate)
    d.set_toc([[1, f"Chapter {i + 1}", i + 1] for i in range(pages)])
    return d.tobytes(**save)


def load(data, pw=None):
    s = E.Source(data, pw)
    return s, tuple(E.Page(s, i) for i in range(len(s.doc)))


def diff(a, b):
    assert a.size == b.size, (a.size, b.size)
    return max(ImageStat.Stat(ImageChops.difference(a, b)).mean)


def check_wysiwyg():
    """What's on screen must equal what's saved, for every page/user/overlay rotation."""
    pic = Image.new("RGBA", (300, 150), (0, 0, 255, 128))
    ImageDraw.Draw(pic).rectangle((0, 0, 80, 60), fill=(255, 0, 0, 255))
    for crop in (False, True):
        for q in (0, 90, 180, 270):
            for r in (0, 90, 180, 270):
                src, pages = load(sample(q, crop))
                for a in (0, 90, 180, 270):
                    p = replace(pages[0], rot=r, overlays=(
                        E.make_text("Hello added\nsecond line", 250, 250, a, P),
                        E.make_image(pic, 330, 420, 120, 120, a)))
                    out = fitz.open(stream=E.build((p,) + pages[1:], src), filetype="pdf")
                    got = E._to_pil(out[0].get_pixmap(matrix=fitz.Matrix(1.5, 1.5)))
                    want = E.render_page(p, 1.5)
                    d = diff(got, want)
                    assert d < 0.8, (crop, q, r, a, d)
                    blank = diff(got, E.render_base(p, 1.5))
                    assert blank > d * 2, "overlay missing"
                    # words land on the same spot in the app and in the saved file
                    mine = {w[4]: w[:4] for w in E.words(p)}
                    s2, p2 = load(out.tobytes())
                    theirs = {w[4]: w[:4] for w in E.words(p2[0])}
                    for k in ("Original", "Hello", "second"):
                        assert max(abs(x - y) for x, y in zip(mine[k], theirs[k])) < 2, (k, q, r, a)


def check_pages():
    src, pages = load(sample())
    scan = E.page_from_image(Image.new("L", (1275, 1650), 200), 150)
    out = fitz.open(stream=E.build((pages[2], scan, pages[0]), src), filetype="pdf")
    assert len(out) == 3
    assert "page 3" in out[0].get_text() and "page 1" in out[2].get_text()
    assert abs(out[1].rect.width - 612) < 1 and abs(out[1].rect.height - 792) < 1
    assert [t[1] for t in out.get_toc()] and len(src.doc) == 3
    only = fitz.open(stream=E.build((scan, scan2 := replace(scan)), None), filetype="pdf")
    assert len(only) == 2


def check_password():
    data = sample(encryption=fitz.PDF_ENCRYPT_AES_256, user_pw="u", owner_pw="o",
                  permissions=int(fitz.PDF_PERM_PRINT))
    try:
        load(data)
        raise AssertionError("opened without password")
    except PermissionError:
        pass
    assert not load(data, "u")[0].can_edit
    src, pages = load(data, "o")
    assert src.can_edit and src.encrypted
    p = replace(pages[0], overlays=(E.make_text("Secret add", 100, 200, 0, P),))
    out = fitz.open(stream=E.build((p, pages[1]), src), filetype="pdf")
    assert out.needs_pass and out.authenticate("u") and "Secret add" in out[0].get_text()


def check_text():
    long = dict(P, wrap=100)
    ov = E.make_text("the quick brown fox jumps over the lazy dog", 10, 10, 0, long)
    assert abs(ov.w - 104) < 0.1 and ov.h > 80
    assert E.text_origin(ov) == (10, 10)
    uni = E.make_text("Café – “naïve” €5", 100, 100, 0, P)
    src, pages = load(sample())
    data = E.build((replace(pages[0], overlays=(uni,)),), src)
    assert "Café – “naïve” €5" in fitz.open(stream=data)[0].get_text()
    for fam in E.FONTS:
        got = E.make_text("two-part a b", 0, 0, 0, dict(P, family=fam)).doc[0].get_text().strip()
        assert got == "two-part a b", (fam, ascii(got))
    assert len(data) < 60000, len(data)
    assert E.find(pages[0], "PAGE 1 head") and not E.find(pages[0], "zebra")


def check_ocr():
    img = Image.new("L", (2550, 3300), 255)
    f = ImageFont.truetype("arial.ttf", 60)
    ImageDraw.Draw(img).text((300, 400), "Invoice number 48213\nTotal due Friday", font=f, fill=0)
    for r in (0, 90, 180, 270):
        # a page scanned sideways, which the user then turned upright
        p = replace(E.page_from_image(img.rotate(r, expand=True), 300), rot=r)
        assert not E.has_text(p)
        p = E.with_ocr(p, E.ocr_overlay(p, E.run_tesseract(*E.ocr_image(p))))
        assert E.has_text(p)
        hit = E.find(p, "number 48213")
        assert hit, (r, [w[4] for w in E.words(p)])
        w = E.words(p)[hit[0][0]]
        assert 72 < w[0] < 250 and 85 < w[1] < 115, w
        src, pages = load(E.build((p,), None))
        assert E.find(pages[0], "number 48213"), r
        assert diff(E.render_page(pages[0], 1), E.render_page(p, 1)) < 0.5, "OCR text is visible"


def check_save():
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "a.pdf")
        with open(path, "wb") as f:
            f.write(sample())
        src, pages = E.open_pdf(path)
        E.save(pages[:2], src, path)
        assert len(E.open_pdf(path)[1]) == 2 and os.listdir(d) == ["a.pdf"]


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("check_") and (not sys.argv[1:] or name[6:] in sys.argv[1:]):
            fn()
            print("ok ", name[6:])
