"""Plain PDF engine: the page model, drawing, saving and OCR. No UI in here.

A document is an immutable tuple of Page objects. Every edit makes a new tuple, so
undo is just keeping the old one, and original PDF bytes are never modified until
build() assembles a fresh file.

Coordinates: overlays live in "base" space = the source page as its own /Rotate shows
it, in points, y down. Page.rot is the extra clockwise turn the user added on top.
"""
import io
import math
import itertools
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field, replace

import numpy as np
import pymupdf as fitz
import links
from PIL import Image, ImageOps, ImageFilter, JpegImagePlugin

fitz.TOOLS.mupdf_display_errors(False)
fitz.TOOLS.mupdf_display_warnings(False)

_ids = itertools.count(1)
FONT_DIR = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
FONTS = {  # family: (regular, bold, italic, bold italic)
    "Arial": ("arial", "arialbd", "ariali", "arialbi"),
    "Calibri": ("calibri", "calibrib", "calibrii", "calibriz"),
    "Courier New": ("cour", "courbd", "couri", "courbi"),
    "Georgia": ("georgia", "georgiab", "georgiai", "georgiaz"),
    "Segoe Script": ("segoesc", "segoescb", "segoesc", "segoescb"),
    "Times New Roman": ("times", "timesbd", "timesi", "timesbi"),
}
FONTS = {k: v for k, v in FONTS.items()
         if os.path.exists(os.path.join(FONT_DIR, v[0] + ".ttf"))}


class PdfError(Exception):
    pass


# ---------------------------------------------------------------- sources

class Source:
    """An open PDF that pages are drawn from."""

    def __init__(self, data=None, password=None, doc=None):
        self.data = data
        self.password = password
        self.doc = doc or fitz.open(stream=data, filetype="pdf")
        if self.doc.needs_pass and not self.doc.authenticate(password or ""):
            raise PermissionError("password")
        self.encrypted = bool(self.doc.metadata and self.doc.metadata.get("encryption"))
        self.can_edit = bool(self.doc.permissions & fitz.PDF_PERM_MODIFY)
        self.can_print = bool(self.doc.permissions & fitz.PDF_PERM_PRINT)
        self.signed = self.doc.get_sigflags() > 0
        self.sizes, self.cut, self.rules = {}, {}, {}

    def reopen(self):
        doc = fitz.open(stream=self.data, filetype="pdf")
        if doc.needs_pass or self.password:
            doc.authenticate(self.password or "")
        return doc


@dataclass(frozen=True, eq=False)
class Overlay:
    kind: str               # "text", "image" or "ocr"
    cx: float
    cy: float
    w: float
    h: float
    rot: int                # clockwise, relative to base space
    doc: object             # one-page PDF holding the drawing, w x h points
    props: dict = field(default_factory=dict)
    uid: int = field(default_factory=lambda: next(_ids))


@dataclass(frozen=True)
class Erase:
    """Original text touching `rect` (base space) is removed. With a fill color the area is
    also painted over, for scans, and its pixels are wiped from the picture when saving.
    rect is None when only links change."""
    rect: tuple
    fill: tuple = None
    art: tuple = ()         # areas whose line drawing (underlines) goes too
    put: tuple = ()         # overlays drawn as part of the page: the rest of a line of text, or
                            # a scanned word recolored to look like a link
    area: tuple = None      # which scanned word a change with no rect is about
    under: tuple = ()       # (area, color) of picture hidden by `put`, wiped when saving
    links: tuple = ()       # (area, address or None for a new link, new address or None to remove it)


@dataclass(frozen=True, eq=False)
class Page:
    src: Source
    index: int
    rot: int = 0
    overlays: tuple = ()
    erased: tuple = ()
    uid: int = field(default_factory=lambda: next(_ids))

    @property
    def base_size(self):
        sizes = self.src.sizes
        if self.index not in sizes:
            r = self.src.doc[self.index].rect
            sizes[self.index] = (r.width, r.height)
        return sizes[self.index]

    def pdf(self):
        """The PDF page to draw and read: the source, minus anything erased."""
        if not self.erased:
            return self.src.doc[self.index]
        key = (self.index, self.erased)
        if key not in self.src.cut:
            doc = fitz.open()
            doc.insert_pdf(self.src.doc, from_page=self.index, to_page=self.index)
            erase(doc[0], self.erased)
            self.src.cut[key] = doc
        return self.src.cut[key][0]

    @property
    def size(self):
        w, h = self.base_size
        return (h, w) if self.rot % 180 else (w, h)


def link_areas(pg):
    """[(area on the unrotated page, link)]. Areas are read from the file itself: MuPDF's own
    list goes stale when a page is turned."""
    out, box, media = [], pg.cropbox_position, pg.mediabox
    for k in pg.get_links():
        kind, v = pg.parent.xref_get_key(k["xref"], "Rect") if k.get("xref") else ("", "")
        if kind == "array" and "R" not in v:
            x0, y0, x1, y1 = map(float, v.strip("[]").split())
            r = fitz.Rect(x0 - media.x0, media.y1 - y1, x1 - media.x0, media.y1 - y0).normalize()
            out.append((r - (box.x, box.y, box.x, box.y), k))
    return out


def link_at(page, x, y):
    """The link under a point in view points: an address, a source page index for a link
    within the document, "" for a kind that can't be followed, or None."""
    p = fitz.Point(to_base(page, x, y))
    for ov in reversed(page.overlays):
        dx, dy = turn_vec(p.x - ov.cx, p.y - ov.cy, -ov.rot)
        if abs(dx) <= ov.w / 2 and abs(dy) <= ov.h / 2:
            for x0, x1, uri in ov.props.get("hot", ()):
                if x0 <= dx + ov.w / 2 <= x1:
                    return uri
    here = page.pdf()
    for r, k in reversed(link_areas(here)):
        if k.get("uri") and p in r * here.rotation_matrix:
            return k["uri"]
    # Links between pages are looked up in the whole document; an edited page is a lone copy.
    here = page.src.doc[page.index]
    for r, k in reversed(link_areas(here)):
        if not k.get("uri") and p in r * here.rotation_matrix:
            to = k.get("page")
            return to if isinstance(to, int) and to >= 0 and k["kind"] in (fitz.LINK_GOTO, fitz.LINK_NAMED) else ""
    for w in words(page):
        if w[0] <= x <= w[2] and w[1] <= y <= w[3] and (got := links.find(w[4])):
            return got[2]
    return None


def erase(pg, cuts, later=None):
    """Apply cuts to a page. With a list for `later`, text to put back that no later cut
    touches is added to it instead of being drawn, and pictures lose what was painted over."""
    m, turned = pg.derotation_matrix, pg.rotation
    pg.set_rotation(0)
    batch = []
    for n, c in enumerate(cuts):          # text put back by one edit can be cut by a later one, so go in order
        batch.append(c)
        if c.put or c is cuts[-1]:
            pg = pg.parent.reload_page(pg)      # otherwise link positions are out of date
            _erase(pg, batch, m, wipe=later is not None)
            for ov in c.put:
                box = fitz.Rect(_box(ov))
                areas = [r for d in cuts[n + 1:] for r in (d.rect, *d.art, *(k[0] for k in d.links),
                                                           *map(_box, d.put)) if r]
                if later is not None and not any(box.intersects(fitz.Rect(r)) for r in areas):
                    later.append(ov)
                else:
                    _place(pg, ov, m, turned)
            batch = []
    pg.set_rotation(turned)


def _box(ov):
    """An overlay's bounds in base space."""
    w, h = (ov.h, ov.w) if ov.rot % 180 else (ov.w, ov.h)
    return ov.cx - w / 2, ov.cy - h / 2, ov.cx + w / 2, ov.cy + h / 2


def _erase(pg, cuts, m, wipe=False):
    links = pg.get_links()
    same = lambda k, uri, r: k.get("uri") == uri and max(abs(x - y) for x, y in zip(k["from"], r)) < .6
    for c in cuts:
        for rect, uri, new in c.links:
            if uri is None:
                links.append({"kind": fitz.LINK_URI, "from": fitz.Rect(rect) * m, "uri": new})
                continue
            n = next((n for n, k in enumerate(links) if same(k, uri, fitz.Rect(rect) * m)), None)
            if n is not None and new != uri:
                old = links.pop(n)
                if old.get("xref"):
                    pg.delete_link(old)
                if new:
                    links.append({"kind": fitz.LINK_URI, "from": old["from"], "uri": new})
    if any(c.rect for c in cuts):
        for c in cuts:
            if c.rect:
                pg.add_redact_annot(fitz.Rect(c.rect) * m, fill=False, cross_out=False)
        pg.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE, graphics=fitz.PDF_REDACT_LINE_ART_NONE)
    art = [r for c in cuts for r in c.art]
    if art:
        for r in art:
            pg.add_redact_annot(fitz.Rect(r) * m, fill=False, cross_out=False)
        pg.apply_redactions(images=fitz.PDF_REDACT_IMAGE_NONE, text=fitz.PDF_REDACT_TEXT_NONE,
                            graphics=fitz.PDF_REDACT_LINE_ART_REMOVE_IF_COVERED)
    if wipe:
        spots = [(c.rect, c.fill) for c in cuts if c.fill] + [u for c in cuts for u in c.under]
        if spots:
            _wipe(pg, [(fitz.Rect(r) * m, color) for r, color in spots])
    have = pg.get_links()
    for k in links:         # removing text also drops links around it; put those back
        if not any(same(h, k.get("uri"), k["from"]) for h in have):
            pg.insert_link(k)
    for c in cuts:
        if c.fill:
            pg.draw_rect(fitz.Rect(c.rect) * m, color=None, fill=c.fill)


def _wipe(pg, spots):
    """Remove the picture inside spots [(rect, color)] from the file, not just from view."""
    doc = pg.parent
    before = {i[0]: i for i in pg.get_images(full=True)}
    if not before:
        return
    for r, _ in spots:
        pg.add_redact_annot(r, fill=False, cross_out=False)
    # MuPDF gives this page its own copy of each picture, with the pixels blanked.
    pg.apply_redactions(images=fitz.PDF_REDACT_IMAGE_PIXELS, text=fitz.PDF_REDACT_TEXT_NONE,
                        graphics=fitz.PDF_REDACT_LINE_ART_NONE)
    doc.xref_set_key(pg.xref, "Thumb", "null")
    placed = {}
    for i in pg.get_image_info(xrefs=True):
        placed.setdefault(i["xref"], []).append(fitz.Matrix(i["transform"]))
    for i in {i[0]: i for i in pg.get_images(full=True) if i[0] not in before}.values():
        xref, w, h, bits = i[0], i[2], i[3], i[4]
        areas = [(r * ~m, color) for m in placed.get(xref, ()) if abs(m.a * m.d - m.b * m.c) > 1e-9
                 for r, color in spots]
        # Layered scans keep the shapes of the letters in a mask.
        for key in ("SMask", "Mask"):
            kind, v = doc.xref_get_key(xref, key)
            if kind == "xref":
                _wipe_mask(doc, xref, key, int(v.split()[0]), [a for a, _ in areas])
        if bits == 8:
            _repack(doc, xref, w, h, areas, [b for b in before.values() if b[2:4] == (w, h)])


def _pixels(area, w, h, grow=1):
    """An area of a picture's unit square as (x0, y0, x1, y1) in its pixels."""
    return (max(0, math.floor(area.x0 * w) - grow), max(0, math.floor(area.y0 * h) - grow),
            min(w, math.ceil(area.x1 * w) + grow), min(h, math.ceil(area.y1 * h) + grow))


def _wipe_mask(doc, image, key, mask, areas):
    get = lambda k: doc.xref_get_key(mask, k)[1]
    w, h = int(get("Width")), int(get("Height"))
    bits = 1 if get("ImageMask") == "true" else int(get("BitsPerComponent"))
    data, row = doc.xref_stream(mask), (w * bits + 7) // 8
    if bits not in (1, 8) or len(data) < row * h:       # an unusual kind; showing it whole gives nothing away
        doc.xref_set_key(image, key, "null")
        return
    img = np.frombuffer(data, np.uint8)[:row * h].reshape(h, row)
    img = np.unpackbits(img, axis=1) if bits == 1 else img.copy()
    flip = get("Decode").strip("[ ").startswith("1")
    off = (1 if key == "Mask" else 0) ^ flip            # the value that leaves the picture out
    for a in areas:
        x0, y0, x1, y1 = _pixels(a, w, h)
        img[y0:y1, x0:x1] = off * (255 if bits == 8 else 1)
    new = doc.get_new_xref()                            # other pages may use the old one
    doc.update_object(new, doc.xref_object(mask))
    for k in ("Filter", "DecodeParms"):
        doc.xref_set_key(new, k, "null")
    doc.update_stream(new, (np.packbits(img, axis=1) if bits == 1 else img).tobytes())
    doc.xref_set_key(image, key, f"{new} 0 R")


def _repack(doc, xref, w, h, areas, olds):
    """Color the blanked pixels like the paper, and compress the picture as it was before."""
    data = doc.xref_stream(xref)
    n = len(data) // (w * h)
    if n not in (1, 3) or len(data) != w * h * n:
        return
    img = np.frombuffer(data, np.uint8).reshape(h, w, n).copy()
    for a, color in areas:
        x0, y0, x1, y1 = _pixels(a, w, h)
        part = img[y0:y1, x0:x1]
        tone = [round(255 * c) for c in color]
        part[(part == 255).all(axis=2)] = tone if n == 3 else round(sum(tone) / 3)
    old = next((b for b in olds if b[8] in ("DCTDecode", "JPXDecode")), None)
    if not old:
        doc.update_stream(xref, img.tobytes())
        return
    how = dict(quality=90)
    if old[8] == "DCTDecode":       # with the scan's own settings the rest hardly changes
        try:
            jpg = Image.open(io.BytesIO(doc.xref_stream_raw(old[0])))
            if len(jpg.getbands()) == n:
                how = dict(qtables=jpg.quantization, subsampling=JpegImagePlugin.get_sampling(jpg) if n == 3 else -1)
        except Exception:           # wrapped in another filter, or damaged
            pass
    raw = io.BytesIO()
    Image.fromarray(img if n == 3 else img[:, :, 0]).save(raw, "JPEG", **how)
    doc.update_stream(xref, raw.getvalue(), compress=False)
    doc.xref_set_key(xref, "Filter", "/DCTDecode")
    doc.xref_set_key(xref, "DecodeParms", "null")


def _place(pg, ov, derot, base):
    """Draw an overlay, with its links, on a page whose rotation (base) is switched off."""
    if not pg.is_wrapped:
        pg.wrap_contents()
    c = fitz.Point(ov.cx, ov.cy) * derot
    deg = (ov.rot - base) % 360
    w, h = (ov.h, ov.w) if deg % 180 else (ov.w, ov.h)
    rect = fitz.Rect(c.x - w / 2, c.y - h / 2, c.x + w / 2, c.y + h / 2)
    pg.show_pdf_page(rect, ov.doc, 0, rotate=-deg, keep_proportion=False)
    for x0, x1, uri in ov.props.get("hot", ()):
        a = turn_vec(x0 - ov.w / 2, -ov.h / 2, deg)
        b = turn_vec(x1 - ov.w / 2, ov.h / 2, deg)
        area = fitz.Rect(c.x + a[0], c.y + a[1], c.x + b[0], c.y + b[1]).normalize()
        pg.insert_link({"kind": fitz.LINK_URI, "from": area, "uri": uri})


def turn(x, y, w, h, deg):
    """Point (x, y) on a w x h sheet after turning the sheet clockwise by deg."""
    deg %= 360
    if deg == 90:
        return h - y, x
    if deg == 180:
        return w - x, h - y
    if deg == 270:
        return y, w - x
    return x, y


def to_view(page, x, y):
    return turn(x, y, *page.base_size, page.rot)


def to_base(page, x, y):
    return turn(x, y, *page.size, -page.rot)


def view_box(page, ov):
    """Overlay bounds as shown: x0, y0, x1, y1 in view points."""
    cx, cy = to_view(page, ov.cx, ov.cy)
    w, h = (ov.h, ov.w) if (ov.rot + page.rot) % 180 else (ov.w, ov.h)
    return cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2


# ---------------------------------------------------------------- opening

def open_image(path):
    """A picture as a page: sized to fit Letter, turned to suit its shape."""
    with Image.open(path) as im:
        im = ImageOps.exif_transpose(im)
        im = im.convert("L" if im.mode in ("1", "L") else "RGB")
    w, h = (792, 612) if im.width > im.height else (612, 792)
    return page_from_image(im, 72 * max(im.width / w, im.height / h))


def parse_pages(text, count):
    """'1-3, 5' -> [0, 1, 2, 4]. Blank or 'all' means every page."""
    text = text.strip().lower()
    if text in ("", "all"):
        return list(range(count))
    out = []
    for part in text.replace(" ", "").split(","):
        m = re.fullmatch(r"(\d+)(?:-(\d+))?", part)
        a, b = (int(m[1]), int(m[2] or m[1])) if m else (0, 0)
        if not (1 <= a <= count and 1 <= b <= count):
            raise PdfError(f"Enter pages between 1 and {count}, like 1-3, 5.")
        out += range(a - 1, b) if a <= b else range(a - 1, b - 2, -1)
    return out


def open_pdf(path, password=None):
    with open(path, "rb") as f:
        data = f.read()
    try:
        src = Source(data, password)
    except PermissionError:
        raise
    except Exception as e:
        raise PdfError(f"This doesn't look like a readable PDF.\n\n{e}")
    if not len(src.doc):
        raise PdfError("This PDF has no pages.")
    return src, tuple(Page(src, i) for i in range(len(src.doc)))


def page_from_image(img, dpi):
    """A new full-bleed page from a scanned PIL image."""
    w, h = img.width * 72 / dpi, img.height * 72 / dpi
    doc = fitz.open()
    doc.new_page(width=w, height=h).insert_image((0, 0, w, h), stream=encode(img))
    return Page(Source(doc=doc), 0)


def encode(img, quality=85):
    buf = io.BytesIO()
    if img.mode in ("1", "RGBA", "LA", "P", "PA"):
        img.save(buf, "PNG", optimize=True)
    else:
        img.convert("L" if img.mode == "L" else "RGB").save(buf, "JPEG", quality=quality)
    return buf.getvalue()


# ---------------------------------------------------------------- overlays

_font_cache = {}


class Face:
    """A font plus what to do about characters it lacks: a word containing any is drawn
    in `back`, stretched by hscale and sized by fscale to resemble the main font."""

    def __init__(self, font, back=None, hscale=1, fscale=1, track=0):
        self.font, self.back, self.hscale, self.fscale, self.track = font, back, hscale, fscale, track
        self.ascender, self.descender = font.ascender, font.descender
        self.all_back = False   # use the backup font for everything, not just some words
        self.tk = None          # an installed family to show while typing
        self._ok = {}

    def covers(self, text):
        for c in text:
            if c not in self._ok:
                self._ok[c] = c.isspace() or bool(
                    self.font.has_glyph(ord(c)) and not self.font.glyph_bbox(ord(c)).is_empty
                    and (not self.back or self._inked(c)))
        return all(self._ok[c] for c in text)

    def _inked(self, c):
        """A PDF's trimmed font can keep an empty slot for a letter it dropped, so draw it and look."""
        with fitz.open() as d:
            pg = d.new_page(width=120, height=120)
            tw = fitz.TextWriter(pg.rect)
            tw.append((40, 80), c, font=self.font, fontsize=40)
            tw.write_text(pg)
            return min(pg.get_pixmap(colorspace=fitz.csGRAY).samples) < 250

    def advance(self, c, back=False):
        """Width of a character for size 1."""
        if back:
            return self.back.glyph_advance(ord(c)) * self.fscale * self.hscale
        if c == " " and not self.font.has_glyph(32):
            return .25
        return self.font.glyph_advance(ord(c))

    def tokens(self, text):
        """[(piece, start index, needs the backup font)]"""
        return [(m.group(), m.start(), bool(self.back) and (self.all_back or not self.covers(m.group())))
                for m in re.finditer(r"\s+|\S+", text)]

    def offsets(self, text, size):
        """Start of each character, plus the end of the last."""
        out, x = [0], 0
        for piece, _, back in self.tokens(text):
            for c in piece:
                x += (self.advance(c, back) + self.track) * size
                out.append(x)
        return out

    def text_length(self, text, size):
        if not self.track and not self.back:
            return self.font.text_length(text, size)
        return self.offsets(text, size)[-1]

    def draw(self, pg, x, y, text, size, color, xs=None):
        """Write one line with its baseline at (x, y). Returns [(font, text)] as drawn."""
        used = []
        if not (self.track or self.back or xs):
            tw = fitz.TextWriter(pg.rect, color=color)
            tw.append((x, y), text, font=self.font, fontsize=size)
            tw.write_text(pg)
            return [(self.font, text)]
        at = xs or self.offsets(text, size)
        for piece, i, back in self.tokens(text):
            if piece.isspace():
                continue
            font, h, k = (self.back, self.hscale, self.fscale) if back else (self.font, 1, 1)
            x0, dx = x + at[i], 0
            tw = fitz.TextWriter(pg.rect, color=color)
            for n, c in enumerate(piece):
                tw.append((x0 + (dx if back else at[i + n] - at[i]), y), c, font=font, fontsize=size * k)
                dx += font.glyph_advance(ord(c)) * size * k + self.track * size / h
            tw.write_text(pg, morph=(fitz.Point(x0, y), fitz.Matrix(h, 0, 0, 1, 0, 0)) if h != 1 else None)
            used.append((font, piece))
        return used


FACES = {}      # fonts taken from open PDFs, by the name shown in the font list


def get_font(family, bold, italic):
    if family in FACES:
        return FACES[family]
    key = (family, bool(bold), bool(italic))
    if key not in _font_cache:
        names = FONTS.get(family) or next(iter(FONTS.values()))
        path = os.path.join(FONT_DIR, names[bool(bold) + 2 * bool(italic)] + ".ttf")
        _font_cache[key] = Face(fitz.Font(fontfile=path))
    return _font_cache[key]


def get_face(p, text=""):
    """The face for these props. With p["whole"], text the font can't fully draw is all set
    in the backup, so newly typed words match each other."""
    f = get_font(p["family"], p["bold"], p["italic"])
    t = p.get("track") or 0
    swap = bool(p.get("whole") and f.back and not f.covers(text))
    if t or swap:
        f, base = Face(f.font, f.back, f.hscale, f.fscale, t), f
        f.all_back, f.tk = swap, base.tk
    return f


def wrap_lines(text, font, size, width):
    lines = []
    for para in text.replace("\t", "    ").split("\n"):
        if not width:
            lines.append(para)
            continue
        cur = ""
        for word in para.split(" "):
            trial = f"{cur} {word}" if cur else word
            if font.text_length(trial, size) <= width:
                cur = trial
                continue
            if cur:
                lines.append(cur)
            cur = word
            while len(cur) > 1 and font.text_length(cur, size) > width:
                n = len(cur) - 1
                while n > 1 and font.text_length(cur[:n], size) > width:
                    n -= 1
                lines.append(cur[:n])
                cur = cur[n:]
        lines.append(cur)
    return lines


PAD = 2.0


def make_text(text, x, y, rot, props):
    """Text overlay whose upright top-left is at base point (x, y).

    props: family, size, bold, italic, color (r, g, b as 0..1), wrap (points or None),
    and for replaced text: track (letter spacing) and xs (character offsets), in ems,
    and marks (see links.py)
    """
    p = dict(props, text=text)
    face, size = get_face(p, text), p["size"]
    lines = wrap_lines(text, face, size, p.get("wrap"))
    xs = p.get("xs")
    if xs and (len(xs) != len(text) or lines != [text]):
        xs = None
        p.pop("xs")
    lh = (face.ascender - face.descender) * size
    if xs:
        xs = [v * size for v in xs]
        tail = face.tokens(text)[-1]
        w = xs[tail[1]] + face.text_length(tail[0], size)
    else:
        w = p.get("wrap") or max(face.text_length(s, size) for s in lines)
    w = max(w + 2 * PAD, size / 2)
    h = lh * len(lines) + 2 * PAD
    doc = fitz.open()
    pg = doc.new_page(width=w, height=h)
    used = {}
    one = lines == [text] and bool(text.strip())
    at = list(xs or face.offsets(text, size))[:len(text)] + [w - 2 * PAD] if one else []
    tints = [k for k in p.get("marks") or () if k[2] == "tint"] if one else []
    tint = lambda n: next((c for a, b, _, c in tints if a <= n < b), p["color"])
    for i, line in enumerate(lines):
        if line.strip():
            cuts = sorted({0, len(line), *(n for k in tints for n in k[:2])})
            for a, b in zip(cuts, cuts[1:]):
                part, px, pxs = line[a:b], PAD, xs
                if tints:
                    px, pxs = PAD + at[a], [v - at[a] for v in at[a:b]]
                if part.strip():
                    for font, t in face.draw(pg, px, PAD + i * lh + face.ascender * size, part, size, tint(a), pxs):
                        used.setdefault(id(font), [font, ""])[1] += t
    p.pop("hot", None)
    if p.get("marks") and text.strip():
        hot = []
        for a, b, kind, data in p["marks"]:
            if kind == "link":      # clickable areas, added to the page when saving
                hot.append((at[a] + PAD, at[b] + PAD, data) if one else (0, w, data))
            elif one and kind == "under":
                drop, thick, color = data
                color = color or tint(a)
                top = PAD + (face.ascender + drop) * size
                pg.draw_rect((PAD + at[a], top, PAD + at[b], top + thick * size), color=None, fill=color)
        p["hot"] = tuple(hot)
    if used:
        doc.subset_fonts()
        _fix_unicode_maps(doc, list(used.values()))
    dx, dy = turn_vec(w / 2, h / 2, rot)
    return Overlay("text", x + dx, y + dy, w, h, rot, doc, p)


def _fix_unicode_maps(doc, used):
    """used: [[font, text drawn with it]] in the order they were first drawn."""
    refs = [x for x in range(1, doc.xref_length()) if doc.xref_get_key(x, "ToUnicode")[0] == "xref"]
    for x, (font, text) in zip(refs, used):
        _fix_unicode_map(doc, x, font, text)


def _fix_unicode_map(doc, xref, font, text):
    """Map each glyph back to the character typed. MuPDF's own map turns spaces into
    non-breaking spaces and hyphens into soft hyphens, which breaks copy and search."""
    glyphs = {}
    for ch in text.replace("\t", " "):
        if ch != "\n":
            glyphs.setdefault(font.has_glyph(ord(ch)), ch)
    rows = [f"<{g:04x}> <{ch.encode('utf-16-be').hex()}>" for g, ch in glyphs.items() if g]
    blocks = [rows[i:i + 100] for i in range(0, len(rows), 100)]
    cmap = ("/CIDInit /ProcSet findresource begin\n12 dict begin\nbegincmap\n"
            "/CIDSystemInfo <</Registry(Adobe)/Ordering(UCS)/Supplement 0>> def\n"
            "/CMapName /Adobe-Identity-UCS def\n/CMapType 2 def\n"
            "1 begincodespacerange\n<0000> <FFFF>\nendcodespacerange\n"
            + "".join(f"{len(b)} beginbfchar\n" + "\n".join(b) + "\nendbfchar\n" for b in blocks)
            + "endcmap\nCMapName currentdict /CMap defineresource pop\nend\nend\n")
    doc.update_stream(int(doc.xref_get_key(xref, "ToUnicode")[1].split()[0]), cmap.encode())


def turn_vec(x, y, deg):
    return {0: (x, y), 90: (-y, x), 180: (-x, -y), 270: (y, -x)}[deg % 360]


def text_origin(ov):
    dx, dy = turn_vec(ov.w / 2, ov.h / 2, ov.rot)
    return ov.cx - dx, ov.cy - dy


def make_image(source, cx, cy, max_w, max_h, rot):
    """Image overlay from a file path or PIL image, shrunk to fit max_w x max_h."""
    raw = None
    if isinstance(source, str):
        with open(source, "rb") as f:
            raw = f.read()
        img = Image.open(io.BytesIO(raw))
        turned = img.getexif().get(0x0112, 1) != 1
        if turned or img.format != "JPEG" or img.mode not in ("RGB", "L"):
            raw = None
        img = ImageOps.exif_transpose(img)
    else:
        img = source
    if raw is None:
        if img.mode not in ("RGB", "RGBA", "L", "1"):
            has_alpha = "transparency" in img.info or img.mode in ("LA", "PA")
            img = img.convert("RGBA" if has_alpha else "RGB")
        buf = io.BytesIO()
        img.save(buf, "PNG")
        raw = buf.getvalue()
    w, h = img.width * 72 / 150, img.height * 72 / 150
    k = min(1, max_w / w, max_h / h)
    w, h = max(w * k, 4), max(h * k, 4)
    return _image(raw, cx, cy, w, h, rot)


def _image(raw, cx, cy, w, h, rot):
    doc = fitz.open()
    doc.new_page(width=w, height=h).insert_image((0, 0, w, h), stream=raw, keep_proportion=False)
    return Overlay("image", cx, cy, w, h, rot, doc, {"raw": raw})


def tinted_ink(page, box, ink, paper, darkest, color, line):
    """An overlay that recolors the dark ink in a scan and underlines it.

    box: the area to recolor, ink: how dark (0-255) counts as ink, paper: its lightest level,
    line: (x0, y0, x1, y1) of the underline. Areas are in view points."""
    s = 300 / 72
    # Whole pixels, so the patch sits exactly over what it copies.
    w, h = page.size
    box = (math.floor(box[0] * s) / s, math.floor(box[1] * s) / s,
           min(math.ceil(box[2] * s), int(w * s)) / s, min(math.ceil(box[3] * s), int(h * s)) / s)
    x0, y0 = min(box[0], line[0]), box[1]
    x1, y1 = max(box[2], line[2]), max(box[3], line[3] + 1)
    patch = render_base(page, s, box).convert("RGB")
    img = patch.convert("L")
    # Solid where the ink is, fading out over its soft edges.
    span = max(1, paper - darkest)
    level = [1.35 * (paper - v) / span for v in range(256)]
    mask = img.point([0 if k < .06 else min(255, int(255 * k)) for k in level])
    rgb = tuple(round(255 * c) for c in color)
    # Lay it over paper reaching just past the ink, or the dark edges would show through.
    under = img.point([255 if v < ink else 0 for v in range(256)]).filter(ImageFilter.MaxFilter(5))
    px = [p for p, v in zip(patch.getdata(), img.getdata()) if v >= ink]
    tone = tuple(sorted(p[i] for p in px)[len(px) // 2] for i in range(3)) if px else (255, 255, 255)
    word = Image.new("RGB", img.size, tone)
    word.paste(rgb, (0, 0), mask)
    # The rest of the patch stays as scanned. No transparency: it leaves halos when zoomed out.
    patch.paste(word, (0, 0), under)
    raw = io.BytesIO()
    patch.save(raw, "PNG")
    doc = fitz.open()
    pg = doc.new_page(width=x1 - x0, height=y1 - y0)
    pg.insert_image((box[0] - x0, 0, box[2] - x0, box[3] - y0), stream=raw.getvalue(), keep_proportion=False)
    pg.draw_rect((line[0] - x0, line[1] - y0, line[2] - x0, line[3] - y0), color=None, fill=color)
    cx, cy = to_base(page, (x0 + x1) / 2, (y0 + y1) / 2)
    return Overlay("image", cx, cy, x1 - x0, y1 - y0, -page.rot % 360, doc, {})


def moved(ov, cx, cy, k=1):
    """The overlay re-centered at base point (cx, cy) and, for images, scaled by k."""
    if ov.kind == "image" and k != 1:
        return _image(ov.props["raw"], cx, cy, ov.w * k, ov.h * k, ov.rot)
    return replace(ov, cx=cx, cy=cy, uid=next(_ids))


# ---------------------------------------------------------------- rendering

def _to_pil(pix):
    size = (pix.width, pix.height)
    if pix.alpha:  # MuPDF premultiplies; "RGBa" is Pillow's name for that
        return Image.frombuffer("RGBa", size, pix.samples, "raw", "RGBa", 0, 1).convert("RGBA")
    return Image.frombuffer("RGB", size, pix.samples, "raw", "RGB", 0, 1)


def render_base(page, scale, clip=None):
    """The source page (without overlays) in view orientation. clip is in view points."""
    pg = page.pdf()
    m = fitz.Matrix(scale, scale).prerotate(page.rot)
    if clip:
        x0, y0 = to_base(page, clip[0], clip[1])
        x1, y1 = to_base(page, clip[2], clip[3])
        clip = fitz.Rect(min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))
    return _to_pil(pg.get_pixmap(matrix=m, clip=clip, alpha=False))


def render_overlay(ov, page_rot, scale, at=(0, 0)):
    """(image, x, y): the overlay drawn with its corner at pixel position `at`, which may
    be fractional, so it lands exactly where it will in the saved file."""
    pg = ov.doc[0]
    m = fitz.Matrix(scale, scale).prerotate((ov.rot + page_rot) % 360)
    r = pg.rect * m
    pix = pg.get_pixmap(matrix=m * fitz.Matrix(1, 0, 0, 1, at[0] - r.x0, at[1] - r.y0), alpha=True)
    return _to_pil(pix), pix.x, pix.y


def render_page(page, scale):
    """Everything, flattened."""
    img = render_base(page, scale).convert("RGB")
    for ov in page.overlays:
        if ov.kind != "ocr":
            x, y, *_ = view_box(page, ov)
            o, x, y = render_overlay(ov, page.rot, scale, (x * scale, y * scale))
            img.paste(o, (x, y), o)
    return img


# ---------------------------------------------------------------- text

_word_cache = {}


def words(page):
    """[(x0, y0, x1, y1, text, line_id, row)] in view points, reading order. Text added
    beside existing words shares their row, so selecting and searching run across both."""
    key = (page.uid, page.rot, page.erased, tuple(o.uid for o in page.overlays))
    if key in _word_cache:
        return _word_cache[key]
    out = []

    def add(pdf_page, tag, place):
        m = pdf_page.rotation_matrix
        for x0, y0, x1, y1, t, b, ln, _ in pdf_page.get_text("words"):
            r = fitz.Rect(x0, y0, x1, y1) * m
            ax, ay = place(r.x0, r.y0)
            bx, by = place(r.x1, r.y1)
            out.append((min(ax, bx), min(ay, by), max(ax, bx), max(ay, by), t, (tag, b, ln), (tag, b, ln)))

    add(page.pdf(), 0, lambda x, y: to_view(page, x, y))
    for ov in page.overlays:
        if ov.kind == "image":
            continue

        def place(x, y, ov=ov):
            dx, dy = turn_vec(x - ov.w / 2, y - ov.h / 2, ov.rot)
            return to_view(page, ov.cx + dx, ov.cy + dy)
        had = len(out)
        add(ov.doc[0], ov.uid, place)
        if ov.kind == "text" and had < len(out):
            _slot_in(out, had)
        elif ov.props.get("moved") and had < len(out):
            _slot_line(out, had)
    if any(o.kind == "text" for c in page.erased for o in c.put):
        _join_pieces(out, page)
    if len(_word_cache) > 5000:
        _word_cache.clear()
    _word_cache[key] = out
    return out


def _join_pieces(ws, page):
    """Give the pieces of an edited line one row, in order. Text put back after an edit
    comes last on the page, and replaced words are overlays, so neither is where it reads."""
    pieces = {}         # line id: which way the text runs on screen
    for ov in (o for c in page.erased for o in c.put if o.kind == "text"):
        x0, y0, x1, y1 = view_box(page, ov)
        pieces.update((w[5], (ov.rot + page.rot) % 360) for w in ws if not w[5][0]
                      and x0 < (w[0] + w[2]) / 2 < x1 and y0 < (w[1] + w[3]) / 2 < y1)
    turned = {o.uid: (o.rot + page.rot) % 360 for o in page.overlays if o.kind == "text"}
    pieces.update((w[5], turned[w[5][0]]) for w in ws if w[5][0] in turned)
    for deg in set(pieces.values()):
        def flat(w):
            """The word's box as if its text ran left to right."""
            x0, y0, x1, y1 = w[:4]
            return {0: (x0, y0, x1, y1), 90: (y0, -x1, y1, -x0), 180: (-x1, -y1, -x0, -y0), 270: (-y1, x0, -y0, x1)}[deg]
        box = {}
        for w in ws:
            b = flat(w)
            c = box.get(w[5], b)
            box[w[5]] = (min(b[0], c[0]), min(b[1], c[1]), max(b[2], c[2]), max(b[3], c[3]))
        left = [n for n in box if n not in pieces or pieces[n] == deg]
        while left:
            group = [left.pop(0)]
            for n in group:
                for o in left[:]:
                    p, q = box[n], box[o]
                    h, k = p[3] - p[1], q[3] - q[1]
                    if (n in pieces or o in pieces) and h > 0 and .6 < k / h < 1.6 \
                            and abs(p[1] + p[3] - q[1] - q[3]) < .4 * h and max(p[0] - q[2], q[0] - p[2]) < h:
                        group.append(o)
                        left.remove(o)
            if len(group) == 1:
                continue
            host = next((n for n in group if n not in pieces), group[0])
            at = next(i for i, w in enumerate(ws) if w[5] == host)
            before = [w for w in ws[:at] if w[5] not in group]
            row = sorted((w for w in ws if w[5] in group), key=lambda w: flat(w)[0])
            ws[:] = before + [w[:6] + (host,) for w in row] + [w for w in ws[at:] if w[5] not in group]


def _slot_line(ws, had):
    """Move recognized words that were shifted along a line, now last, back into that line."""
    new, line = ws[had:], ws[had][5]
    ws[had:] = [w[:5] + (line, line) for w in new]
    _slot_in(ws, had)
    if ws[-1][6] == line:       # nothing left on that line to join: go before the next one
        new = ws[had:]
        mid, h = (new[0][1] + new[0][3]) / 2, new[0][3] - new[0][1]
        at = next((i for i, w in enumerate(ws[:had]) if (w[1] + w[3]) / 2 > mid + .5 * h
                   and w[0] < new[-1][2] and w[2] > new[0][0]), had)
        ws[:] = ws[:at] + new + ws[at:had]


def _slot_in(ws, had):
    """Move the words from index `had` on into the row they sit in, if there is one."""
    new = ws[had:]
    if len({w[5] for w in new}) != 1:
        return
    x0, x1 = min(w[0] for w in new), max(w[2] for w in new)
    h, mid = new[0][3] - new[0][1], (new[0][1] + new[0][3]) / 2
    if h <= 0 or x1 - x0 < h * .1:
        return
    near = [w for w in ws[:had] if abs((w[1] + w[3]) / 2 - mid) < .2 * h and .6 < (w[3] - w[1]) / h < 1.6
            and max(x0 - w[2], w[0] - x1) < h]
    if near:
        row = near[0][6]
        same = [w for w in ws[:had] if w[6] == row]
        at = ws.index(same[0])
        rest = [w for w in ws[:had] if w[6] != row]
        both = sorted(same + [w[:6] + (row,) for w in new], key=lambda w: w[0])
        ws[:] = rest[:at] + both + rest[at:]


def find(page, needle):
    """Lists of word indexes, one per match. Matches can span words."""
    ws = words(page)
    text, spans = "", []
    for w in ws:
        s = w[4].casefold()
        spans.append((len(text), len(text) + len(s)))
        text += s + " "
    needle = " ".join(needle.casefold().split())
    hits, at = [], 0
    while needle and (at := text.find(needle, at)) >= 0:
        end = at + len(needle)
        hits.append([i for i, (a, b) in enumerate(spans) if a < end and b > at])
        at = end
    return hits


def has_text(page):
    """Real text on the source page, or an OCR layer we already made."""
    if any(o.kind == "ocr" for o in page.overlays):
        return True
    return len("".join(page.pdf().get_text().split())) > 15


# ---------------------------------------------------------------- saving

def _reading_order(page, put):
    """Overlays and put-back text in the order to draw them. Other programs copy and search
    text in that order, so pieces of a line go left to right."""
    first = [o for o in page.overlays if o.kind == "ocr"] + [o for o in put if o.kind == "image"]
    put = [o for o in put if o.kind != "image"]
    order = [o for o in page.overlays if o.kind != "ocr"]
    if any(o.kind == "image" for o in order):
        return first + list(put) + order        # page text stays under pictures

    def place(o):
        x, y = turn_vec(o.cx, o.cy, -o.rot)
        return x - o.w / 2, y
    for p in sorted(put, key=lambda o: place(o)[0]):
        x, y = place(p)
        row = [(i, place(o)[0]) for i, o in enumerate(order) if o.rot == p.rot and abs(place(o)[1] - y) < .3 * p.h]
        left, right = [i for i, u in row if u < x], [i for i, u in row if u >= x]
        order.insert(max(left) + 1 if left else min(right) if right else 0, p)
    return first + order


def _stamp(pg, page, put=()):
    """Draw a Page's overlays and rotation onto its page in the output document."""
    if page.overlays or put:
        base = pg.rotation
        derot = pg.derotation_matrix
        pg.set_rotation(0)
        for ov in _reading_order(page, put):
            _place(pg, ov, derot, base)
        pg.set_rotation(base)
    if page.rot:
        pg.set_rotation((pg.rotation + page.rot) % 360)


def build(pages, original=None):
    """PDF bytes for these pages. Starting from the original keeps bookmarks, links,
    form fields, metadata and password."""
    out = original.reopen() if original else fitz.open()
    order = []
    for p in pages:
        if p.src is original:
            order.append(p.index)
        else:
            out.insert_pdf(p.src.doc, from_page=p.index, to_page=p.index)
            order.append(len(out) - 1)
    if order != list(range(len(out))):
        out.select(order)
    for i, p in enumerate(pages):
        put = []
        if p.erased:
            erase(out[i], p.erased, put)
        if p.overlays or p.rot or put:
            _stamp(out[i], p, put)
    keep = fitz.PDF_ENCRYPT_KEEP if original and original.encrypted else fitz.PDF_ENCRYPT_NONE
    return out.tobytes(garbage=3, deflate=True, encryption=keep)


def save(pages, original, path):
    data = build(pages, original)
    # Write beside the target and swap in, so a failure can't damage the existing file.
    fd, tmp = tempfile.mkstemp(suffix=".tmp", dir=os.path.dirname(os.path.abspath(path)))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


# ---------------------------------------------------------------- OCR

OCR_DPI = 300


def find_tesseract():
    here = os.path.dirname(os.path.abspath(__file__))
    for p in (os.path.join(here, "..", "tesseract", "tesseract.exe"),       # the portable version brings its own
              shutil.which("tesseract"),
              os.path.expandvars(r"%ProgramFiles%\Tesseract-OCR\tesseract.exe"),
              os.path.expandvars(r"%LOCALAPPDATA%\Programs\Tesseract-OCR\tesseract.exe")):
        if p and os.path.exists(p):
            return p
    return None


def ocr_image(page):
    """What tesseract should look at. Call on the UI thread; pymupdf isn't thread-safe."""
    w, h = page.size
    dpi = min(OCR_DPI, 72 * 10000 / max(w, h))
    return render_base(page, dpi / 72).convert("L"), dpi


def run_tesseract(img, dpi):
    """Slow part, safe on a worker thread. Returns the bytes of an invisible-text PDF."""
    exe = find_tesseract()
    if not exe:
        raise PdfError("Tesseract OCR isn't installed, so text can't be recognized.")
    with tempfile.TemporaryDirectory(prefix="plainpdf") as d:
        src, out = os.path.join(d, "page.png"), os.path.join(d, "out")
        img.save(src, compress_level=1)
        data = os.path.join(os.path.dirname(exe), "tessdata")
        data = ["--tessdata-dir", data] if os.path.exists(os.path.join(data, "eng.traineddata")) else []
        r = subprocess.run([exe, src, out, "--dpi", str(round(dpi)), "-l", "eng", *data,
                            "-c", "textonly_pdf=1", "pdf"],
                           capture_output=True, text=True, errors="replace",
                           creationflags=subprocess.CREATE_NO_WINDOW)
        if r.returncode:
            raise PdfError("OCR failed: " + r.stderr.strip()[-300:])
        with open(out + ".pdf", "rb") as f:
            return f.read()


def ocr_overlay(page, pdf_bytes):
    """Wrap tesseract's result, made while the page looked like `page`, as a layer."""
    w, h = page.base_size
    vw, vh = page.size
    return Overlay("ocr", w / 2, h / 2, vw, vh, -page.rot % 360,
                   fitz.open(stream=pdf_bytes, filetype="pdf"))


def with_ocr(page, layer):
    return replace(page, overlays=(layer,) + tuple(o for o in page.overlays if o.kind != "ocr"))


def hidden_text(page, found):
    """An invisible, searchable layer for [(x0, y0, x1, y1, text)] in view points."""
    w, h = page.size
    doc = fitz.open()
    pg = doc.new_page(width=w, height=h)
    font = get_font("Arial", False, False).font
    for x0, y0, x1, y1, text in found:
        size = (y1 - y0) / (font.ascender - font.descender)
        wide = font.text_length(text, size)
        base = fitz.Point(x0, y1 + font.descender * size)
        tw = fitz.TextWriter(pg.rect)
        tw.append(base, text, font=font, fontsize=size)
        tw.write_text(pg, render_mode=3, morph=(base, fitz.Matrix((x1 - x0) / wide if wide else 1, 0, 0, 1, 0, 0)))
    doc.subset_fonts()
    _fix_unicode_maps(doc, [[font, "".join(f[4] for f in found)]])
    bw, bh = page.base_size
    return Overlay("ocr", bw / 2, bh / 2, w, h, -page.rot % 360, doc, {"moved": True})


def cut_layer(ov, cut):
    """An OCR layer without the words touching a base-space area."""
    pts = [turn_vec(x - ov.cx, y - ov.cy, -ov.rot) for x in cut.rect[::2] for y in cut.rect[1::2]]
    xs, ys = [p[0] + ov.w / 2 for p in pts], [p[1] + ov.h / 2 for p in pts]
    mid, thin = (min(ys) + max(ys)) / 2, (max(ys) - min(ys)) * .1
    doc = fitz.open(stream=ov.doc.tobytes(), filetype="pdf")
    # Narrow, so words on the neighbouring lines survive.
    side = min(1, .15 * (max(xs) - min(xs)))
    erase(doc[0], [Erase((min(xs) + side, mid - thin, max(xs) - side, mid + thin))])
    return replace(ov, doc=doc, uid=next(_ids))
