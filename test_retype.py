"""Run: python test_retype.py [names]"""
import sys
from dataclasses import replace

import pymupdf as fitz
from PIL import Image, ImageDraw, ImageFont

import engine as E
import retype as R
from test_engine import diff, load, sample


def sign():
    """A made-up yard sign: big centered lines in a font this PC doesn't have, with only the
    letters it uses embedded."""
    d = fitz.open()
    pg = d.new_page(width=1728, height=1296)
    font = fitz.Font("hebo")
    for text, size, y, color in (("SPRING BOOK FAIR", 170, 400, (200, 16, 46)), ("ALL WELCOME", 130, 620, (17, 17, 17)),
                                 ("SATURDAY 10-4", 110, 820, (17, 17, 17)), ("CALL 555-010-0142", 140, 1040, (200, 16, 46))):
        tw = fitz.TextWriter(pg.rect, color=[c / 255 for c in color])
        tw.append((864 - font.text_length(text, size) / 2, y), text, font=font, fontsize=size)
        tw.write_text(pg)
    d.subset_fonts()
    return d.tobytes()


def pick(page, *texts):
    ws = E.words(page)
    n = next(i for i in range(len(ws)) if [w[4] for w in ws[i:i + len(texts)]] == list(texts))
    return R.target(page, range(n, n + len(texts)))


def text_of(page):
    return " ".join(w[4] for w in E.words(page))


def check_sign():
    src, (page,) = load(sign())
    before = E.render_page(page, .5)
    t = pick(page, "SPRING")
    # Replacing a word with itself must look the same as the original.
    same, _ = t.apply("SPRING")
    d = diff(before, E.render_page(same, .5))
    assert d < .05, d
    new, ov = t.apply("WINTER")
    assert ov.props["color"] == (200 / 255, 16 / 255, 46 / 255)
    out = fitz.open(stream=E.build((new,), src))
    txt = out[0].get_text()
    assert "WINTER BOOK FAIR" in txt and "SPRING" not in txt and "ALL WELCOME" in txt, txt
    line = [w for w in E.words(new) if w[4] in ("WINTER", "BOOK", "FAIR")]
    x0, x1 = min(w[0] for w in line), max(w[2] for w in line)
    assert ov.props["text"] == "WINTER"
    assert abs((x0 + x1) / 2 - 864) < 4, "stays centered"
    assert diff(E.render_page(new, .5), E._to_pil(out[0].get_pixmap(matrix=fitz.Matrix(.5, .5)))) < .3
    # a letter the PDF's font doesn't contain
    assert "lookalike" in t.note("VIVID")
    odd, _ = t.apply("VIVID")
    assert "VIVID BOOK FAIR" in fitz.open(stream=E.build((odd,), src))[0].get_text()
    face = E.get_face(t.props)          # it has a slot for V, but the slot is empty
    assert face.font.has_glyph(ord("V")) and not face.covers("V") and face.covers("SPRING")
    # punctuation-only and number changes, then a second edit of the same page
    two, _ = pick(new, "555-010-0142").apply("555-010-0100")
    assert "CALL 555-010-0100" in text_of(two) and "0142" not in text_of(two) and "WINTER" in text_of(two)


def check_line():
    """Only the chosen words become a movable object; the rest stays page text and keeps its place."""
    d = fitz.open()
    d.new_page().insert_text((72, 100), "alpha bravo charlie delta echo", fontsize=12)
    d[0].insert_text((72, 130), "next line", fontsize=12)
    src, (p0,) = load(d.tobytes())
    space = fitz.get_text_length(" ", fontsize=12)

    def tidy(p, want):
        """The line reads as wanted, evenly spaced, on screen and in the saved file."""
        p = replace(p, rot=0)
        ws = [w for w in E.words(p) if abs(w[3] - 103) < 6]
        assert [w[4] for w in ws] == want.split(), [w[4] for w in ws]
        for a, b in zip(ws, ws[1:]):
            assert abs(b[0] - a[2] - space) < .6, (want, a, b)
        text = " ".join(fitz.open(stream=E.build((p,), src))[0].get_text(sort=True).split())
        assert text.count(want) == 1 and "next line" in text, text
    for r in (0, 90, 180, 270):         # turned on screen while editing; checked upright
        p = replace(p0, rot=r)
        p1, o1 = pick(p, "bravo").apply("wonderful")
        assert [o.props["text"] for o in p1.overlays] == ["wonderful"] and p1.rot == r
        tidy(p1, "alpha wonderful charlie delta echo")
        # another word of the same line, after and before the first
        p2, o2 = pick(p1, "delta").apply("d")
        assert len(p2.overlays) == 2
        tidy(p2, "alpha wonderful charlie d echo")
        p3, _ = pick(p2, "alpha").apply("the very first")
        tidy(p3, "the very first wonderful charlie d echo")
        p4, _ = pick(p3, "charlie").apply("c")
        tidy(p4, "the very first wonderful c d echo")
        # changing replaced words again
        ov = next(o for o in p4.overlays if o.props["text"] == "wonderful")
        p5, _ = R.OverlayTarget(p4, ov).apply("w")
        tidy(p5, "the very first w c d echo")
        p6, _ = R.OverlayTarget(p1, p1.overlays[0]).apply("somewhat longer")
        tidy(p6, "alpha somewhat longer charlie delta echo")
        p7 = R.OverlayTarget(p1, p1.overlays[0]).remove()
        tidy(p7, "alpha charlie delta echo")
        tidy(pick(p4, "echo").remove(), "the very first wonderful c d")


def check_rotations():
    for q in (0, 90, 180, 270):
        for r in (0, 90):
            src, pages = load(sample(q))
            p = replace(pages[0], rot=r)
            before = E.render_page(p, 1)
            t = pick(p, *(("page",)))
            same, _ = t.apply("page")
            assert diff(before, E.render_page(same, 1)) < .05, (q, r)
            new, _ = t.apply("wonderful sheet")
            got = fitz.open(stream=E.build((new,) + pages[1:], src))
            assert "Original wonderful sheet 1 heading" in " ".join(got[0].get_text().split()), (q, r, got[0].get_text())
            assert "page 2" in got[1].get_text() and len(got.get_toc()) == 3
            assert diff(E._to_pil(got[0].get_pixmap()), E.render_page(new, 1)) < .3


def check_justified():
    d = fitz.open()
    pg = d.new_page()
    for i, s in enumerate(("The quick brown fox jumps", "over one lazy dog and then", "sleeps soundly for the night")):
        x = 72
        ws = s.split()
        gap = (230 - sum(fitz.get_text_length(w, fontsize=14) for w in ws)) / (len(ws) - 1)
        for w in ws:    # words joined by real spaces, stretched to the margin
            tw = fitz.get_text_length(w, fontsize=14)
            pg.insert_text((x, 100 + i * 20), w, fontsize=14)
            if w is not ws[-1]:
                pg.insert_text((x + tw, 100 + i * 20), " ", fontsize=14)
            x += tw + gap
    src, (p,) = load(d.tobytes())
    new, _ = pick(p, "one").apply("another")
    last = [w for w in E.words(new) if w[4] == "then"][0]
    assert abs(last[2] - 302) < 1, last
    assert "over another lazy dog and then" in text_of(new), text_of(new)


def check_links():
    src, pages = load(sample())
    d = src.reopen()
    d[0].insert_link({"kind": fitz.LINK_URI, "from": fitz.Rect(70, 80, 300, 110), "uri": "https://example.com"})
    src, pages = load(d.tobytes())
    new, _ = pick(pages[0], "heading").apply("title")
    out = fitz.open(stream=E.build((new,) + pages[1:], src))
    assert [k["uri"] for k in out[0].get_links()] == ["https://example.com"]


def check_scan():
    img = Image.new("RGB", (2550, 3300), (246, 244, 236))
    f = ImageFont.truetype("times.ttf", 60)
    d = ImageDraw.Draw(img)
    d.text((300, 400), "Payment is due Friday by noon", font=f, fill=(30, 30, 90))
    d.text((300, 480), "Late payments incur a fee", font=f, fill=(30, 30, 90))
    for r in (0, 90):
        p = replace(E.page_from_image(img.rotate(r, expand=True), 300), rot=r)
        p = E.with_ocr(p, E.ocr_overlay(p, E.run_tesseract(*E.ocr_image(p))))
        t = pick(p, "Friday")
        assert t.scan and t.props["family"] == "Times New Roman" and abs(t.props["size"] - 14.4) < 1, t.props
        assert not t.props["bold"] and t.props["color"][2] > t.props["color"][0]
        linked, ov = t.apply("Friday", "https://pay.com")     # a link only: the picture is untouched
        assert ov is None and E.render_page(linked, 1).tobytes() == E.render_page(p, 1).tobytes()
        uris = lambda x: [k["uri"] for k in fitz.open(stream=E.build((x,), None))[0].get_links()]
        t3 = pick(linked, "Friday")
        assert uris(linked) == ["https://pay.com"] and t3.link == "https://pay.com" and not t3.wide
        assert E.link_at(linked, *[(t.ink[k] + t.ink[k + 2]) / 2 for k in (0, 1)]) == "https://pay.com"
        assert uris(t3.apply("Friday", "https://b.com")[0]) == ["https://b.com"]
        assert uris(t3.apply("Friday", "")[0]) == [] == uris(t3.remove())
        assert uris(t3.apply("Monday")[0]) == ["https://pay.com"]
        t.look = True           # and made blue and underlined, still the scan's own letters
        blue, ov = t.apply("Friday", "https://pay.com")
        assert ov is None and uris(blue) == ["https://pay.com"]
        box = tuple(int(v * 4) for v in (t.ink[0] - 1, t.ink[1] - 1, t.ink[2] + 1, t.ink[3] + 3))
        px = list(E.render_page(blue, 4).crop(box).getdata())
        assert sum(b > 150 and r < 90 for r, g, b in px) > .12 * len(px), "blue ink"
        assert not any(max(q) < 110 for q in px), "no dark ink left"
        out = E._to_pil(fitz.open(stream=E.build((blue,), None))[0].get_pixmap(matrix=fitz.Matrix(4, 4)))
        assert diff(E.render_page(blue, 4), out) < .3
        t4 = pick(blue, "Friday")
        assert t4.look and t4.link == "https://pay.com" and t4.props == t.props
        t4.look = False
        assert E.render_page(t4.apply("Friday", "https://pay.com")[0], 1).tobytes() == E.render_page(p, 1).tobytes()
        assert t4.apply("Friday", "")[0].erased == ()
        both, _ = pick(blue, "noon").apply("noon", "https://b.com")
        assert sorted(uris(both)) == ["https://b.com", "https://pay.com"]
        assert "Friday" not in text_of(t4.remove()) and uris(t4.remove()) == []
        t.look = False
        gone = t.clear()        # before the rest of the line slides over; see test_shift.py
        s = text_of(gone)
        assert "Friday" not in s and "due" in s and "by" in s, s
        x0, y0, x1, y1 = (int(v * 2) for v in t.ink)
        left = E.render_page(gone, 2).convert("L").crop((x0, y0, x1, y1)).getextrema()
        assert left[0] > 200, ("ink left behind", left)
        new, _ = t.apply("Monday")
        s = text_of(new)
        assert "Monday" in s and "Friday" not in s and "Late payments incur a fee" in s and "due" in s and "noon" in s, s
        for x in (p, new):      # saved copies: OCR text over a picture made by another program
            src, pages = load(E.build((x,), None))
            if x is p:
                t2 = pick(pages[0], "Friday")
                assert t2.scan
                again, _ = t2.apply("Monday")
                s = text_of(again)
            else:
                s = text_of(pages[0])
            assert "Monday" in s and "Friday" not in s, s


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("check_") and (not sys.argv[1:] or name[6:] in sys.argv[1:]):
            fn()
            print("ok ", name[6:])
