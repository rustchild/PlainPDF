"""Run: python test_links.py [names]"""
import sys
from dataclasses import replace

import pymupdf as fitz

import engine as E
import links as L
import retype as R
from test_engine import diff, load
from test_retype import pick


def check_rules():
    f = L.follow
    for uri, old, new, want in (
            ("mailto:a@x.com", "a@x.com", "b@y.org", "mailto:b@y.org"),
            ("mailto:a@x.com?subject=Hi", "a@x.com", "b@y.org", "mailto:b@y.org?subject=Hi"),
            ("mailto:a@x.com", "Email me", "Write me", "mailto:a@x.com"),
            ("https://www.old.com/", "old.com", "new.com", "https://www.new.com"),
            ("http://old.com/a", "http://old.com/a", "https://new.com/b", "https://new.com/b"),
            ("https://old.com", "www.old.com", "www.new.com", "https://www.new.com"),
            ("https://track.er/123", "Click here", "Read more", "https://track.er/123"),
            ("https://track.er/123", "www.old.com", "www.new.com", "https://www.new.com"),
            ("https://x.com/order/48213", "48213", "50000", "https://x.com/order/50000"),
            ("tel:+15035551234", "503-555-1234", "(503) 555-9999", "tel:+15035559999"),
            ("tel:5035551234", "503-555-1234", "503-555-9999", "tel:5035559999"),
            ("https://x.com", "Our site", "Visit www.y.com", "https://x.com")):
        assert f(uri, old, new) == want, (uri, old, new, f(uri, old, new))
    assert L.clean("new.com") == "https://new.com" and L.clean("a@b.co") == "mailto:a@b.co" and L.clean(" ") == ""
    assert L.clean("503-555-1234") == "tel:5035551234" and L.clean("https://q.com") == "https://q.com"


def page_with_links(rotate=0, crop=False):
    d = fitz.open()
    pg = d.new_page()
    def put(x, y, s, link=None, uri=None, line=False):
        pg.insert_text((x, y), s, fontsize=12, color=(0, 0, .8) if link else (0, 0, 0))
        if link:
            a = x + fitz.get_text_length(s[:s.index(link)], fontsize=12)
            b = a + fitz.get_text_length(link, fontsize=12)
            pg.insert_link({"kind": fitz.LINK_URI, "from": fitz.Rect(a, y - 10, b, y + 3), "uri": uri})
            if line:
                pg.draw_rect((a, y + 1.3, b, y + 2), fill=(0, 0, .8), color=None)
    put(72, 100, "Write to sales@old.com, or visit us soon", "sales@old.com", "mailto:sales@old.com", True)
    put(72, 130, "Click here for details", "Click here", "https://old.com/page", True)
    put(72, 160, "See www.other.com today", "www.other.com", "http://www.other.com")
    pg.draw_rect((300, 200, 460, 250), fill=(.8, .9, 1))
    pg.insert_text((340, 230), "Shop now", fontsize=12)
    pg.insert_link({"kind": fitz.LINK_URI, "from": fitz.Rect(300, 200, 460, 250), "uri": "https://old.com/shop"})
    if crop:
        pg.set_cropbox(fitz.Rect(20, 30, 560, 700))
    pg.set_rotation(rotate)
    return d.tobytes()


def saved(p, src):
    """Reopen the built file: {address: text actually under the link}."""
    d = fitz.open(stream=E.build((p,), src))
    d[0].set_rotation(0)
    return {k["uri"]: d[0].get_textbox(k["from"] + (1, 3, -1, -3)).strip() for k in d[0].get_links()}, d


def styled(t, look=True):
    t.look = look
    return t


def check_replace():
    for q, r, crop in ((0, 0, 0), (90, 270, 0), (180, 0, 0), (270, 90, 0), (0, 0, 1), (90, 0, 1)):
        src, (p,) = load(page_with_links(q, crop))
        p = replace(p, rot=r)
        before = E.render_page(p, 2)
        t = pick(p, "sales@old.com,")
        assert t.link == "mailto:sales@old.com" and t.preview("info@brandnew.com,") == "mailto:info@brandnew.com"
        same, _ = t.apply("sales@old.com,")
        assert diff(before, E.render_page(same, 2)) < .1, (q, diff(before, E.render_page(same, 2)))
        new, ov = t.apply("info@brandnew.com,")
        got, d = saved(new, src)
        assert got.get("mailto:info@brandnew.com") == "info@brandnew.com", (q, r, got)
        assert "mailto:sales@old.com" not in got and len(got) == 4 and got["https://old.com/page"] == "Click here", got
        thin = [x["rect"] for x in d[0].get_drawings() if x["type"] == "f" and min(x["rect"].width, x["rect"].height) < 1.5]
        want = fitz.get_text_length("info@brandnew.com", fontsize=12)
        assert len(thin) == 2 and any(abs(max(z.width, z.height) - want) < 1 for z in thin), thin
        # editing it again, in the app and after reopening
        o = R.OverlayTarget(new, ov)
        again, _ = o.apply(ov.props["text"].replace("brandnew", "third"))
        assert "mailto:info@third.com" in saved(again, src)[0], saved(again, src)[0]
        s2, (p2,) = load(d.tobytes())
        n2, _ = pick(p2, "info@brandnew.com,").apply("x@y.com,")
        assert saved(n2, s2)[0].get("mailto:x@y.com") == "x@y.com", saved(n2, s2)[0]


def check_label_and_button():
    src, (p,) = load(page_with_links())
    t = pick(p, "here")         # half of a linked phrase
    new, _ = t.apply("this")
    got = saved(new, src)[0]
    assert got.get("https://old.com/page") == "Click this", got
    new, _ = t.apply("here", "https://new.com/x")
    assert saved(new, src)[0].get("https://new.com/x") == "Click here"
    new, _ = t.apply("here", "")
    assert len(saved(new, src)[0]) == 3
    b = pick(p, "Shop")
    assert b.link == "https://old.com/shop"
    new, _ = b.apply("Buy", "https://new.com/buy")
    d = saved(new, src)[1]
    k = next(k for k in d[0].get_links() if k["uri"] == "https://new.com/buy")
    assert abs(k["from"].width - 160) < 1, "a button keeps its full clickable area"
    new, _ = pick(p, "details").apply("info")       # not a link: nothing about links changes
    assert set(saved(new, src)[0]) == set(saved(p, src)[0])
    new, _ = pick(p, "See").apply("Please look at")     # text before a link pushes it along
    assert saved(new, src)[0].get("http://www.other.com") == "www.other.com", saved(new, src)[0]


def check_remove():
    for q, r in ((0, 0), (90, 270), (180, 90)):
        src, (p,) = load(page_with_links(q))
        p = replace(p, rot=r)
        lines = lambda n: saved(n, src)[1][0].get_text(sort=True)
        flat = lambda n: " ".join(lines(n).split())
        n = pick(p, "sales@old.com,").remove()
        assert "Write to or visit us soon" in flat(n) and "sales" not in flat(n), flat(n)
        d = saved(n, src)[1]
        words = {w[4]: w for w in d[0].get_text("words")}
        assert abs(words["or"][0] - words["to"][2] - fitz.get_text_length(" ", fontsize=12)) < .5, "gap closed"
        assert "mailto:sales@old.com" not in saved(n, src)[0] and len(saved(n, src)[0]) == 3
        assert len([x for x in d[0].get_drawings() if min(x["rect"].width, x["rect"].height) < 1.5]) == 1
        n = pick(p, "here").remove()        # half a link keeps the other half linked
        assert saved(n, src)[0].get("https://old.com/page") == "Click", saved(n, src)[0]
        n = pick(p, "soon").remove()        # end of a line
        assert "visit us" in flat(n) and "soon" not in flat(n)
        n = pick(p, "Write").remove()       # start of a line
        d = saved(n, src)[1]
        assert abs(next(w for w in d[0].get_text("words") if w[4] == "to")[0] - 72) < .6
        n = pick(p, "Shop", "now").remove()     # everything on a button
        assert "Shop" not in flat(n) and "https://old.com/shop" not in saved(n, src)[0] and not n.overlays
        n, ov = pick(p, "www.other.com").apply("www.x.com")
        n = R.OverlayTarget(n, ov).remove()
        assert "www" not in flat(n) and "http://www.x.com" not in saved(n, src)[0]


def check_make():
    """Any words can be made into a link, with or without changing them."""
    for q, r in ((0, 0), (90, 270), (180, 0)):
        src, (p,) = load(page_with_links(q))
        p = replace(p, rot=r)
        t = pick(p, "for", "details")
        assert t.implied and t.link == "" and t.preview("more") == "" and t.preview("www.a.com") == "https://www.a.com"
        n, o = t.apply("for details", "https://a.com/d")       # a link needn't look like one
        assert saved(n, src)[0].get("https://a.com/d") == "for details"
        assert diff(E.render_page(p, 2), E.render_page(n, 2)) < .1
        n2, o2 = styled(R.OverlayTarget(n, o)).apply("for details", "https://a.com/d")      # styled afterwards
        assert L.dressed(o2.props) and o2.props["color"] == o.props["color"], "blue already"
        t2 = R.OverlayTarget(n2, o2)
        n3, o3 = styled(t2, False).apply("for more", "https://a.com/d")     # and plain again, still linked
        assert not L.dressed(o3.props) and o3.props["color"] == o.props["color"]
        assert saved(n3, src)[0].get("https://a.com/d") == "for more"
        t.look = True
        n, _ = t.apply("for details", "https://a.com/d")
        got = saved(n, src)[0]
        assert got.get("https://a.com/d") == "for details" and len(got) == 5 and got["https://old.com/page"] == "Click here", got
        looks = lambda n: {s["text"].strip(): s["color"] for b in saved(n, src)[1][0].get_text("dict")["blocks"]
                           for ln in b.get("lines", []) for s in ln["spans"]}
        thin = lambda n: sum(min(x["rect"].width, x["rect"].height) < 1.5 for x in saved(n, src)[1][0].get_drawings())
        assert looks(n)["for details"] & 255 > 180 and thin(n) == 3, looks(n)
        n, _ = t.apply("see www.a.com now")
        assert thin(n) == 3 and "see www.a.com now" in " ".join(saved(n, src)[1][0].get_text(sort=True).split())
        assert saved(n, src)[0].get("https://www.a.com") == "www.a.com", saved(n, src)[0]
        n, _ = t.apply("for info", "")
        assert len(saved(n, src)[0]) == 4
    ov = E.make_text("My site", 72, 300, 0, dict(family="Arial", size=12, bold=False, italic=False, color=(0, 0, 0), wrap=None))
    src, (p,) = load(page_with_links())
    p = replace(p, overlays=(ov,))
    n, o2 = styled(R.OverlayTarget(p, ov)).apply("My site", "https://me.com")
    assert saved(n, src)[0].get("https://me.com") == "My site"
    assert o2.props["color"] == L.BLUE and any(k[2] == "under" for k in o2.props["marks"])
    part = styled(R.OverlayTarget(p, ov)).apply("Visit www.me.com today", None)[1]     # only the address is colored
    got = {s["text"].strip(): s["color"] for ln in part.doc[0].get_text("dict")["blocks"][0]["lines"] for s in ln["spans"]}
    assert got["www.me.com"] & 255 > 180 and got["Visit"] == 0 == got["today"], got
    n, o3 = R.OverlayTarget(n, o2).apply("My site", "")
    assert o3.props["color"] == (0, 0, 0) and not o3.props["marks"]
    assert "https://me.com" not in saved(n, src)[0]
    for u, ok in (("foo", 0), ("my site.com", 0), ("a.com", 1), ("a@b.com", 1), ("503-555-1234", 1), ("", 1), ("http://localhost:80/x", 1)):
        assert L.usable(L.clean(u)) == bool(ok), u


def check_look():
    """Links are made blue and underlined on request; text that already looks like a link isn't doubled up."""
    d = fitz.open()
    pg = d.new_page()
    pg.insert_text((72, 100), "Read our terms, then sign", fontsize=12)
    pg.insert_text((72, 130), "www.a.com", fontsize=12, color=(0, 0, 1))
    pg.draw_line((72, 131.5), (72 + fitz.get_text_length("www.a.com", fontsize=12), 131.5), color=(0, 0, 1), width=.7)
    src, (p,) = load(d.tobytes())
    n, _ = styled(pick(p, "terms,")).apply("terms,", "https://t.com")
    spans = {s["text"].strip(): s["color"] for b in saved(n, src)[1][0].get_text("dict")["blocks"]
             for ln in b.get("lines", []) for s in ln["spans"]}
    assert spans["terms"] == round(.93 * 255) and spans["Read our"] == 0 == spans["then sign"], spans
    assert len(saved(n, src)[1][0].get_drawings()) == 2
    n, _ = styled(pick(p, "www.a.com")).apply("www.b.com")
    assert len(saved(n, src)[1][0].get_drawings()) == 1 and saved(n, src)[0] == {"https://www.b.com": "www.b.com"}
    n2, _ = pick(p, "terms,").apply("rules,", "")
    assert len(saved(n2, src)[1][0].get_drawings()) == 1


def check_plain():
    """Addresses that are only text: found, and made into real links when replaced."""
    for t, want in (("it@shop.com,", "it@shop.com"), ("(www.a.org/b_(c))", "www.a.org/b_(c)"), ("email:x@y.net", "x@y.net"),
                    ("http://t.co/a?b=1.", "http://t.co/a?b=1"), ("see.com/x;", "see.com/x"), ("3.50", None),
                    ("e.g.", None), ("etc.And", None), ("$1,250.00", None), ("report.pdf", None)):
        got = L.find(t)
        assert (got and t[got[0]:got[1]]) == want, (t, got)
    for q, r in ((0, 0), (90, 270), (270, 0)):
        d = fitz.open()
        for _ in range(2):
            d.new_page()
        d[0].insert_text((72, 100), "Pay at http://www.old.com/pay, thanks", fontsize=12)
        d[0].insert_text((72, 140), "Next page", fontsize=12)
        d[0].insert_link({"kind": fitz.LINK_GOTO, "from": fitz.Rect(72, 128, 130, 143), "page": 1, "to": fitz.Point(0, 0)})
        d[0].set_rotation(q)
        src, (p, p2) = load(d.tobytes())
        p = replace(p, rot=r)
        at = lambda p, s: next(((w[0] + w[2]) / 2, (w[1] + w[3]) / 2) for w in E.words(p) if s in w[4])
        assert E.link_at(p, *at(p, "old.com")) == "http://www.old.com/pay"
        assert E.link_at(p, *at(p, "Next")) == 1 and E.link_at(p, *at(p, "thanks")) is None
        t = pick(p, "http://www.old.com/pay,")
        assert t.implied and t.link == "http://www.old.com/pay" and t.preview("cash,") == ""
        for new, uri, want in (("https://new.org/x,", None, ("https://new.org/x", "https://new.org/x")),
                               ("our site,", "https://z.com", ("https://z.com", "our site")),
                               ("http://www.old.com/pay,", None, ("http://www.old.com/pay", "http://www.old.com/pay"))):
            n, ov = t.apply(new, uri)
            assert E.link_at(n, *at(n, want[1].split()[0])) == want[0]
            assert E.link_at(n, *at(n, "Next")) == 1, "page links still work on an edited page"
            d2 = fitz.open(stream=E.build((n, p2), src))
            d2[0].set_rotation(0)
            got = {k["uri"]: d2[0].get_textbox(k["from"] + (1, 3, -1, -3)).strip() for k in d2[0].get_links() if k.get("uri")}
            assert got == {want[0]: want[1]}, (q, got)
        n, _ = t.apply("cash,")
        assert not [k for k in fitz.open(stream=E.build((n, p2), src))[0].get_links() if k.get("uri")]
        n, _ = pick(p, "thanks").apply("cheers")
        assert not [k for k in fitz.open(stream=E.build((n, p2), src))[0].get_links() if k.get("uri")]
    src, (p,) = load(page_with_links(90))
    for word, uri in (("sales@", "mailto:sales@old.com"), ("Click", "https://old.com/page"), ("Shop", "https://old.com/shop")):
        assert E.link_at(p, *at(p, word)) == uri


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("check_") and (not sys.argv[1:] or name[6:] in sys.argv[1:]):
            fn()
            print("ok ", name[6:])
