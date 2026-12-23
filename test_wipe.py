"""Run: python test_wipe.py [names]. Words replaced on a scan must be gone from the saved file."""
import io
import sys
from dataclasses import replace

import numpy as np
import pymupdf as fitz
from PIL import Image, ImageDraw, ImageFont

import engine as E
from test_engine import diff, load
from test_retype import pick, text_of

W, H = 1275, 1650       # Letter at 150 dpi
TEXT = "Payment is due Friday by noon"


def picture(paper=(246, 244, 236), ink=(30, 30, 40)):
    img = Image.new("RGB", (W, H), paper)
    f = ImageFont.truetype("times.ttf", 34)
    ImageDraw.Draw(img).text((150, 200), TEXT, font=f, fill=ink)
    ImageDraw.Draw(img).text((150, 300), "Late payments incur a fee", font=f, fill=ink)
    return img


def enc(img, kind="JPEG", **k):
    b = io.BytesIO()
    img.save(b, kind, **k)
    return b.getvalue()


def pictures(doc):
    """Every picture and mask stored in a file, whether or not a page shows it."""
    out = []
    for x in range(1, doc.xref_length()):
        if doc.xref_get_key(x, "Subtype")[1] == "/Image":
            p = fitz.Pixmap(doc, x)
            if p.n - p.alpha > 3:
                p = fitz.Pixmap(fitz.csRGB, p)
            a = np.frombuffer(p.samples, np.uint8).reshape(p.h, p.w, -1)
            out.append(a.astype(int))
    return out


def ink_left(doc, box):
    """The most contrast any stored full-page picture has in a box of view points."""
    worst = 0
    for a in pictures(doc):
        h, w = a.shape[:2]
        if abs(w / h - 612 / 792) < .02:
            x0, y0, x1, y1 = (int(v * w / 612) for v in box)
            worst = max(worst, np.ptp(a[y0 + 1:y1 - 1, x0 + 1:x1 - 1], axis=(0, 1)).max())      # compression blurs the edge
    return worst


def ready(doc):
    src, pages = load(doc.tobytes())
    return src, [E.with_ocr(p, E.ocr_overlay(p, E.run_tesseract(*E.ocr_image(p)))) for p in pages[:1]] + list(pages[1:])


def gone(doc, name, others=0, dark=False):
    src, pages = ready(doc)
    t = pick(pages[0], "Friday")
    assert ink_left(src.doc, t.ink) > 100, name
    for new in (t.apply("Monday")[0], t.clear(), t.remove()):
        out = fitz.open(stream=E.build([new] + pages[1:], src))
        left = ink_left(out, t.ink) if not others else 0
        assert left < 25, (name, left)
        assert diff(E.render_page(new, 2), E._to_pil(out[0].get_pixmap(matrix=fitz.Matrix(2, 2)))) < (1.2 if name == "jpeg 2000" else .35), name
        s = " ".join(out[0].get_text().split())
        assert "Friday" not in s and "Late payments incur a fee" in s, (name, s)
        for n in range(1, len(out)):        # a page sharing the picture keeps its words
            assert min(out[n].get_pixmap(clip=t.ink).samples) < 100, name
    return src, pages, out


def one(**k):
    d = fitz.open()
    d.new_page(width=612, height=792).insert_image((0, 0, 612, 792), **k)
    return d


def check_kinds():
    for name, data in (("color jpeg", enc(picture(), quality=80)), ("gray jpeg", enc(picture().convert("L"), quality=80)),
                       ("png", enc(picture(), "PNG")), ("jpeg 2000", enc(picture(), "JPEG2000", quality_mode="dB", quality_layers=[42]))):
        gone(one(stream=data), name)
    # black and white, as fax-style scans are
    bw = one(stream=enc(picture((255, 255, 255), (0, 0, 0)).convert("1", dither=0), "PNG"))
    gone(bw, "black and white")


def check_size():
    grain = np.random.default_rng(1).normal(0, 4, (H, W, 1))
    noisy = Image.fromarray(np.clip(np.asarray(picture()) + grain, 0, 255).astype(np.uint8))
    d = one(stream=enc(noisy, quality=75))
    before = len(d.tobytes())
    src, (p,) = ready(d)
    data = E.build([pick(p, "Friday").apply("Monday")[0]], src)
    assert len(data) < 1.25 * before + 60000, (before, len(data))
    a, b = pictures(src.doc)[0], pictures(fitz.open(stream=data))[0]
    assert np.abs(a[700:] - b[700:]).mean() < .6, "the rest of the scan is unharmed"


def check_shared():
    d = fitz.open()
    x = d.new_page(width=612, height=792).insert_image((0, 0, 612, 792), stream=enc(picture(), quality=80))
    d.new_page(width=612, height=792).insert_image((0, 0, 612, 792), xref=x)
    gone(d, "same picture on two pages", others=1)
    s, d = one(stream=enc(picture(), quality=80)), fitz.open()
    for _ in range(2):
        d.new_page(width=612, height=792).show_pdf_page(fitz.Rect(0, 0, 612, 792), s, 0)
    gone(d, "same form on two pages", others=1)
    d.delete_page(1)
    gone(d, "picture inside a form")


def check_layers():
    """Copiers often store the paper, and the letters as a mask over a flat color."""
    letters = Image.eval(picture((255, 255, 255), (0, 0, 0)).convert("L"), lambda v: 255 - v)
    for stencil in (False, True):
        d = one(stream=enc(Image.new("RGB", (W // 4, H // 4), (246, 244, 236))))
        x = d[0].insert_image((0, 0, 612, 792), stream=enc(Image.new("RGB", (W, H), (20, 20, 30))), mask=enc(letters, "PNG"))
        if stencil:
            m = int(d.xref_get_key(x, "SMask")[1].split()[0])
            d.update_object(m, f"<</Type/XObject/Subtype/Image/Width {W}/Height {H}/ImageMask true/BitsPerComponent 1>>")
            d.update_stream(m, Image.eval(letters, lambda v: 255 - v).convert("1", dither=0).tobytes())
            d.xref_set_key(x, "SMask", "null")
            d.xref_set_key(x, "Mask", f"{m} 0 R")
        gone(d, f"layers, stencil {stencil}")


def check_twice():
    """A second edit reaches into the strip the first one moved over."""
    src, (p,) = ready(one(stream=enc(picture(), quality=80)))
    t = pick(p, "due")
    a = t.remove()
    assert not t.stuck
    u = pick(a, "Friday")
    b = u.remove()
    out = fitz.open(stream=E.build([b], src))
    assert text_of(b).startswith("Payment is by noon") and not {"due", "Friday"} & set(out[0].get_text().split())
    assert diff(E.render_page(b, 2), E._to_pil(out[0].get_pixmap(matrix=fitz.Matrix(2, 2)))) < .35
    # No stored picture, the moved strips included, can still be read as either word.
    for x in range(1, out.xref_length()):
        if out.xref_get_key(x, "Subtype")[1] == "/Image":
            pix = fitz.Pixmap(out, x)
            im = Image.frombytes("L" if pix.n == 1 else "RGB", (pix.w, pix.h), pix.samples).convert("L")
            q = E.page_from_image(im, 150 if pix.w == W else 150 * max(1, round(pix.w / W)))
            q = E.with_ocr(q, E.ocr_overlay(q, E.run_tesseract(*E.ocr_image(q))))
            assert "Friday" not in text_of(q) and "due" not in text_of(q), (x, text_of(q))


def check_turned():
    for r in (90, 180, 270):
        d = one(stream=enc(picture().rotate(r, expand=True), quality=80)) if r == 180 else fitz.open()
        if r != 180:
            d.new_page(width=792, height=612).insert_image((0, 0, 792, 612), stream=enc(picture().rotate(r, expand=True), quality=80))
        d[0].set_rotation(r)
        src, (p,) = ready(d)
        t = pick(p, "Friday")
        out = fitz.open(stream=E.build([t.apply("Monday")[0]], src))
        for a in pictures(out):
            a = np.rot90(a, -r // 90 % 4 if a.shape[0] != H or r == 180 else 0)
            k = a.shape[1] / 612
            x0, y0, x1, y1 = (int(v * k) for v in t.ink)
            assert np.ptp(a[y0:y1, x0:x1], axis=(0, 1)).max() < 25, r


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("check_") and (not sys.argv[1:] or name[6:] in sys.argv[1:]):
            fn()
            print("ok ", name[6:])
