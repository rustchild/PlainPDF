"""Replace words already on a page, matching their font, size, color and spacing.

target() looks at the selected words; Target.apply() returns the changed Page. The old
characters are removed from the page itself and the new ones become a normal text overlay.
On a scan the letters are only pixels, so the old word is painted over, and wiped from the
picture when the file is saved.
"""
import copy
import io
import os
import re
import statistics
import struct
import weakref
import winreg
from dataclasses import replace

import pymupdf as fitz
from PIL import Image, ImageDraw, ImageFont

import engine as E
import links
import shift

LOOKALIKES = """arial arialbd ariali arialbi ariblk arialn arialnb arialni calibri calibrib calibrii
calibril times timesbd timesi timesbi georgia georgiab georgiai cour courbd consola consolab impact
framd bahnschrift segoeui segoeuib segoeuii segoeuil seguisb seguibl verdana verdanab tahoma tahomabd
trebuc trebucbd trebucit pala palab palai corbel corbelb candara candarab constan constanb gothic
gothicb comic comicbd""".split()


# ---------------------------------------------------------------- finding fonts

def _norm(name):
    name = re.sub(r"^[A-Z]{6}\+", "", name)
    name = re.sub(r"[^a-z0-9]", "", name.lower())
    return re.sub(r"(psmt|ps(?=bold|ital)|mt|regular|roman(?=$))", "", name)


_installed = None


def installed():
    """{normalized name: path} of the TrueType/OpenType fonts on this PC."""
    global _installed
    if _installed is None:
        _installed = {}
        for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            try:
                key = winreg.OpenKey(root, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Fonts")
            except OSError:
                continue
            with key:
                for i in range(winreg.QueryInfoKey(key)[1]):
                    name, path, _ = winreg.EnumValue(key, i)
                    if str(path).lower().endswith((".ttf", ".otf")):
                        path = os.path.join(E.FONT_DIR, path)
                        if os.path.exists(path):
                            _installed[_norm(re.sub(r"\s*\(.*?\)", "", name))] = path
    return _installed


def with_cmap(ttf, chars):
    """The font with its character map replaced by {code point: glyph}. Fonts inside PDFs
    usually have theirs stripped."""
    n = struct.unpack(">H", ttf[4:6])[0]
    tables = {}
    for i in range(n):
        tag, _, off, length = struct.unpack(">4sIII", ttf[12 + 16 * i:28 + 16 * i])
        tables[tag] = ttf[off:off + length]
    groups = b"".join(struct.pack(">III", c, c, g) for c, g in sorted(chars.items()))
    sub = struct.pack(">HHIII", 12, 0, 16 + len(groups), 0, len(chars)) + groups
    tables[b"cmap"] = struct.pack(">HHHHI", 0, 1, 3, 10, 12) + sub
    n = len(tables)
    p = 1
    while p * 2 <= n:
        p *= 2
    head = ttf[:4] + struct.pack(">HHHH", n, p * 16, p.bit_length() - 1, (n - p) * 16)
    off, body = 12 + 16 * n, b""
    for tag, data in sorted(tables.items()):
        pad = data + b"\0" * (-len(data) % 4)
        total = sum(struct.unpack(f">{len(pad) // 4}I", pad)) & 0xFFFFFFFF
        head += struct.pack(">4sIII", tag, total, off + len(body), len(data))
        body += pad
    return head + body


def _drawable(font, ch):
    return ch.isspace() or bool(font.has_glyph(ord(ch)) and not font.glyph_bbox(ord(ch)).is_empty)


def _embedded(src, index, name):
    """(fitz.Font, font bytes, characters it was seen drawing) for a font inside the PDF."""
    doc = src.doc
    refs = {f[0]: f[1] for f in doc[index].get_fonts(full=True)
            if re.sub(r"^[A-Z]{6}\+", "", f[3]) == name}
    if len(refs) != 1:
        return None
    xref, ext = next(iter(refs.items()))
    if ext in ("n/a", ""):
        return None
    glyphs, looked = {}, 0
    for i in [index] + [i for i in range(len(doc)) if i != index]:
        if looked >= 40:
            break
        if i == index or any(f[0] == xref for f in doc.get_page_fonts(i)):
            looked += 1
            for span in doc[i].get_texttrace():
                if re.sub(r"^[A-Z]{6}\+", "", span["font"]) == name:
                    for c in span["chars"]:
                        if c[0] > 32 and c[1] > 0:
                            glyphs[c[0]] = c[1]
    data = doc.extract_font(xref)[3]
    if not data or not glyphs:
        return None
    try:
        font = fitz.Font(fontbuffer=data)
        if any(font.has_glyph(c) != g for c, g in glyphs.items()):
            if data[:4] not in (b"\0\1\0\0", b"true"):
                return None
            data = with_cmap(data, glyphs)
            font = fitz.Font(fontbuffer=data)
            if any(font.has_glyph(c) != g for c, g in glyphs.items()):
                return None
    except Exception:       # damaged or unusual font program; a lookalike will do
        return None
    return font, data, [chr(c) for c in glyphs]


def _shape(font, ch):
    """(normalized glyph picture, ink height, advance) at 64 px."""
    x0, y0, x1, y1 = font.getbbox(ch)
    if x1 <= x0 or y1 <= y0:
        return None
    im = Image.new("L", (x1 - x0, y1 - y0))
    ImageDraw.Draw(im).text((-x0, -y0), ch, font=font, fill=255)
    return im.resize((24, 32)).tobytes(), y1 - y0, font.getlength(ch)


def _lookalike(data, chars):
    """The installed font whose letters look most like this one's: (path, hscale, fscale)."""
    mine = ImageFont.truetype(io.BytesIO(data), 64)
    pick = sorted(c for c in chars if c.isalnum())
    pick = pick[::max(1, len(pick) // 12)][:14] or sorted(chars)[:8]
    want = {c: s for c in pick if (s := _shape(mine, c))}
    paths = [os.path.join(E.FONT_DIR, n + ".ttf") for n in LOOKALIKES]
    paths += [p for p in installed().values() if not p.lower().startswith(E.FONT_DIR.lower())]
    best = (1e9, paths[0], 1, 1)
    for path in paths:
        try:
            font = ImageFont.truetype(path, 64)
            got = {c: _shape(font, c) for c in want}
        except (OSError, ValueError):
            continue
        if not got or not all(got.values()):
            continue
        tall = statistics.median(want[c][1] / got[c][1] for c in want)
        wide = statistics.median(want[c][2] / max(got[c][2], 1) for c in want) / tall
        diff = statistics.mean(sum(abs(a - b) for a, b in zip(want[c][0], got[c][0])) / 768 / 255 for c in want)
        score = diff + .15 * abs(1 - wide) + .05 * abs(1 - tall)
        if score < best[0]:
            best = score, path, wide, tall
    return best[1], max(.6, min(best[2], 1.5)), max(.6, min(best[3], 1.6))


def _generic(name, flags):
    """A stand-in chosen from the font's name and style when the PDF doesn't include it."""
    low = name.lower()
    bold = bool(flags & 16) or any(w in low for w in ("bold", "black", "heavy"))
    italic = bool(flags & 2) or "italic" in low or "oblique" in low
    family = "Courier New" if flags & 8 or "cour" in low else \
        "Times New Roman" if flags & 4 and "helv" not in low and "arial" not in low else "Arial"
    return E.get_font(family, bold, italic)


def plain_family(name, flags):
    """{family, bold, italic} when a PDF font is one of the app's own, or a standard stand-in
    for one, so new text gets the complete font instead of the PDF's partial copy."""
    n = _norm(name.replace("Oblique", "Italic"))
    for alias, real in (("helvetica", "arial"), ("couriernew", "couriernew"), ("courier", "couriernew")):
        if n.startswith(alias):
            n = real + n[len(alias):]
            break
    if re.fullmatch(r"times(bold)?(italic)?", n):
        n = n.replace("times", "timesnewroman" if n != "times" else "timesnew")
    for family in E.FONTS:
        for i, style in enumerate(("", " Bold", " Italic", " Bold Italic")):
            if n == _norm(family + style):
                return dict(family=family, bold=bool(i & 1), italic=bool(i & 2))
    return None


_faces = {}


def face_name(src, index, name, flags):
    """Register a face for a font on this page and return the family name to use in props."""
    key = (id(src), index, name)
    if key in _faces:
        return _faces[key]
    label = re.sub(r"^[A-Z]{6}\+", "", name).replace("-", " ") + " (from PDF)"
    got = _embedded(src, index, re.sub(r"^[A-Z]{6}\+", "", name))
    exact = installed().get(_norm(name))
    if got:
        font, data, seen = got
        if exact:
            back, hs, fs = exact, 1, 1
        else:
            back, hs, fs = _lookalike(data, seen)
        face = E.Face(font, fitz.Font(fontfile=back), hs, fs)
        face.tk = ImageFont.truetype(back).getname()[0]
    elif exact:
        face = E.Face(fitz.Font(fontfile=exact))
        face.tk = ImageFont.truetype(exact).getname()[0]
    else:
        face = _generic(name, flags)
    n, base = 2, label
    while label in E.FACES:     # another PDF's subset of the same font has other letters
        label = f"{base} {n}"
        n += 1
    E.FACES[label] = _faces[key] = None
    E.FACES[label], _faces[key] = face, label
    return label


# ---------------------------------------------------------------- the selected words

class Target:
    """Base-space description of one run of words on one line."""
    text = ""
    scan = False
    link = None         # address of the link on these words, or "" if there isn't one
    stuck = False       # after remove(): the rest of a scanned line couldn't be moved over
    look = False        # whether the link should be made blue and underlined
    implied = False     # there's no real link; `link` is the address the words spell out, if any

    def imply(self):
        """Without a real link, offer to make one from an address in the words."""
        if not self.link:
            self.link, self.implied = (links.find(self.text) or ("",))[-1], True

    def make_link(self, p, new, uri):
        """Add the link to the new text's props."""
        uri = self.preview(new) if uri is None else uri
        if uri:
            a, b = (links.find(new) or (0, len(new)))[:2]
            p["marks"] = (p.get("marks") or ()) + ((a, b, "link", uri),)
            if self.look:
                links.dress(p, new, a, b)

    def preview(self, new):
        """The address the link would get if the words became `new`."""
        if not new:
            return self.link
        if self.implied:
            return (links.find(new) or ("",))[-1]
        return links.follow(self.link, self.text, new)

    def note(self, new):
        face = E.get_face(self.props)
        name = self.props["family"].split(" (from")[0]
        if self.scan:
            return f"Closest match on this scan: {name}"
        missing = "".join(dict.fromkeys(c for c in new if not face.covers(c)))
        if not missing:
            return f"Matching font: {name}"
        return f"This PDF's {name} has no “{missing}”, so a lookalike font is used for that word"


def target(page, idx):
    ws = E.words(page)
    sel = [ws[i] for i in idx]
    mine = {o.uid for o in page.overlays if o.kind == "text"}
    if any(w[5][0] in mine for w in sel):
        raise E.PdfError("Some of this is text you added or already replaced. Click it and double-click to change it.")
    if len({w[5] for w in sel}) != 1:
        raise E.PdfError("Select words on a single line, then choose Replace text.")
    tag, row = sel[0][5][0], sel[0][6]
    def base_box(w):
        x0, y0 = E.to_base(page, w[0], w[1])
        x1, y1 = E.to_base(page, w[2], w[3])
        return fitz.Rect(min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))
    boxes = [base_box(w) for w in sel]
    text = " ".join(w[4] for w in sel)
    if tag:
        return ScanTarget(page, boxes, text, shift.following(ws, idx))
    # After an earlier edit the line may be in pieces, with replaced words in between.
    pieces = [base_box(w) for w in ws if w[6] == row and not w[5][0] and w[5] != sel[0][5]]
    riders = [o for o in page.overlays if o in inline and any(w[6] == row and w[5][0] == o.uid for w in ws)]
    return TextTarget.find(page, boxes, pieces, riders) or ScanTarget(page, boxes, text, shift.following(ws, idx))


inline = weakref.WeakSet()             # replacements still sitting in their line
_again = weakref.WeakKeyDictionary()    # replacement -> (its target, page.erased, page.overlays)


class TextTarget(Target):
    @classmethod
    def find(cls, page, boxes, pieces=(), riders=()):
        pdf = page.pdf()
        m = pdf.rotation_matrix
        hidden = "".join(chr(c[0]) for s in pdf.get_texttrace() if s["type"] == 3 for c in s["chars"])
        best = None
        lines = []
        for b in pdf.get_text("rawdict", flags=fitz.TEXTFLAGS_WORDS)["blocks"]:
            for ln in b.get("lines", []):
                chars = []
                for s in ln["spans"]:
                    for c in s["chars"]:
                        mid = fitz.Rect(c["bbox"]) * m
                        chars.append((c["c"], fitz.Point(c["origin"]) * m, s,
                                      fitz.Point((mid.x0 + mid.x1) / 2, (mid.y0 + mid.y1) / 2), c["bbox"]))
                if not chars:
                    continue
                d = fitz.Point(ln["dir"]) * fitz.Matrix(m.a, m.b, m.c, m.d, 0, 0)
                lines.append((d, chars))
                hit = [i for i, c in enumerate(chars) if any(c[3] in r for r in boxes)]
                if hit and (not best or len(hit) > len(best[2])):
                    best = d, chars, hit
        if not best:
            return None
        d, chars, hit = best
        i0, i1 = hit[0], hit[-1]
        rest = [cs for v, cs in lines if cs is not chars and any(c[3] in r for c in cs for r in pieces)]
        if rest:
            first, last = chars[i0], chars[i1]
            lines = [(v, cs) for v, cs in lines if cs is not chars and all(cs is not r for r in rest)]
            chars = sorted(sum(rest, chars), key=lambda c: c[1].x * d.x + c[1].y * d.y)
            lines.append((d, chars))
            i0, i1 = next(i for i, c in enumerate(chars) if c is first), next(i for i, c in enumerate(chars) if c is last)
        squeeze = lambda t: "".join(t.split())
        if hidden and squeeze("".join(c[0] for c in chars[i0:i1 + 1])) in squeeze(hidden) \
                and pdf.get_images():
            return None         # invisible text over a scan
        dirs = {0: (1, 0), 90: (0, 1), 180: (-1, 0), 270: (0, -1)}
        rot = next((r for r, v in dirs.items() if abs(d.x - v[0]) + abs(d.y - v[1]) < .02), None)
        if rot is None:
            raise E.PdfError("This text is at an angle, which Replace text can't match.")
        t = cls()
        t.riders = riders
        t.page, t.chars, t.i0, t.i1, t.rot, t.dir = page, chars, i0, i1, rot, d
        t.text = "".join(c[0] for c in chars[i0:i1 + 1]).strip()
        t.a = [t.along(c[1]) for c in chars]
        t.others = [(t.along(cs[0][1]), t.along(cs[-1][1])) for v, cs in lines
                    if cs is not chars and abs(v.x - d.x) + abs(v.y - d.y) < .02]
        t.ends = {}
        t.other_chars = [cs for v, cs in lines if cs is not chars and abs(v.x - d.x) + abs(v.y - d.y) < .02]
        t.props = t.style(chars[i0][2])
        t.find_marks(pdf)
        return t

    def find_marks(self, pdf):
        """Links and drawn underlines on this line: (first char, last char, kind, data, area)."""
        self.marks, self.wide = [], []
        size, m = self.props["size"], pdf.rotation_matrix
        found = [(r * m, k["uri"]) for r, k in E.link_areas(pdf) if k.get("uri")]
        across = lambda r: abs((r.br - r.tl).x * self.dir.y) + abs((r.br - r.tl).y * self.dir.x)
        long = lambda r: abs((r.br - r.tl).x * self.dir.x) + abs((r.br - r.tl).y * self.dir.y)
        for r, uri in found:
            on = [i for i, c in enumerate(self.chars) if c[3] in r]
            if not on:
                continue
            if across(r) > 2.4 * size or long(r) > self.end(on[-1]) - self.a[on[0]] + 3 * size:
                if on[0] <= self.i1 and on[-1] >= self.i0:
                    self.wide.append((tuple(r), uri, on))       # a button; only its address changes
            else:
                self.marks.append((on[0], on[-1], "link", uri, tuple(r)))
        up = E.turn_vec(0, -1, self.rot)
        height = lambda p: p.x * up[0] + p.y * up[1]
        base = height(self.chars[self.i0][1])
        for d in pdf.get_cdrawings():
            r = fitz.Rect(d["rect"]) * m
            thick = across(r) if d["type"] == "f" else max(across(r), d.get("width") or 1)
            drop = base - max(height(r.tl), height(r.br)) - (0 if d["type"] == "f" else thick / 2)
            if not (thick < .15 * size and across(r) < .15 * size and -.02 * size < drop < .35 * size):
                continue
            u0, u1 = sorted((self.along(r.tl), self.along(r.br)))
            on = [i for i, c in enumerate(self.chars) if u0 - .5 <= self.along(c[3]) <= u1 + .5]
            slack = .4 * size
            if on and u0 > self.a[on[0]] - slack and u1 < self.end(on[-1]) + slack:
                color = d.get("fill") if d["type"] == "f" else d.get("color")
                color = tuple(color or (0, 0, 0))
                area = tuple(fitz.Rect(r.x0 - 1.5, r.y0 - 1.5, r.x1 + 1.5, r.y1 + 1.5))
                self.marks.append((on[0], on[-1], "under", (drop / size, max(thick, .3) / size, color), area))
        on_words = [k[3] for k in self.marks if k[2] == "link" and k[0] <= self.i1 and k[1] >= self.i0]
        self.link = next(iter(on_words + [w[1] for w in self.wide]), None)
        self.imply()
        if self.implied:
            # Leave out punctuation that was only picked along with a word.
            a, b = (links.find(self.text) or (0, len(self.text.rstrip(".,;:!?")) or len(self.text)))[:2]
            at = self.i0 + "".join(c[0] for c in self.chars[self.i0:self.i1 + 1]).index(self.text)
            self.marks.append((at + a, at + b - 1, "link", self.link, None))

    def along(self, p):
        return p.x * self.dir.x + p.y * self.dir.y

    def style(self, span):
        """Overlay props that reproduce a span of this line."""
        if id(span) in self.ends:
            return self.ends[id(span)]
        name = next((o.props["family"] for c in self.page.erased for o in c.put if o.kind == "text"
                     if span["font"] in {f[3].split("+")[-1] for f in o.doc[0].get_fonts()}
                     or span["font"] in {s["font"] for b in o.doc[0].get_text("dict")["blocks"]
                                         for ln in b.get("lines", []) for s in ln["spans"]}), None) \
            or face_name(self.page.src, self.page.index, span["font"], span["flags"])
        face, size = E.FACES[name], span["size"]
        gaps = [(self.a[i + 1] - self.a[i]) / size - face.advance(self.chars[i][0])
                for i in range(len(self.chars) - 1)
                if self.chars[i][2] is span and self.chars[i + 1][2] is span
                and not self.chars[i][0].isspace() and face.covers(self.chars[i][0])]
        track = statistics.median(gaps) if gaps else 0
        rgb = span["color"]
        p = dict(family=name, size=size, bold=False, italic=False, wrap=None,
                 track=track if abs(track) > .002 else 0,
                 color=((rgb >> 16 & 255) / 255, (rgb >> 8 & 255) / 255, (rgb & 255) / 255))
        self.ends[id(span)] = p
        return p

    def end(self, i):
        """Where character i stops, including its letter spacing."""
        c, _, span, *_ = self.chars[i]
        p = self.style(span)
        return self.a[i] + (E.FACES[p["family"]].advance(c) + p["track"]) * p["size"]

    def alignment(self):
        """How this line sits among its neighbours: 'left', 'center', 'right' or 'justify'."""
        vis = [i for i, c in enumerate(self.chars) if not c[0].isspace()]
        a, b = self.a[vis[0]], self.end(vis[-1])
        for o in self.riders:
            u = self.along(fitz.Point(o.cx, o.cy))
            a, b = min(a, u - o.w / 2 + E.PAD), max(b, u + o.w / 2 - E.PAD)
        tol = .7 + .02 * self.props["size"]
        score = dict(left=0, center=0, right=0)
        for cs in self.other_chars:
            cs = [c for c in cs if not c[0].isspace()]
            if not cs:
                continue
            u = self.along(cs[0][1])
            box = fitz.Rect(cs[-1][4]) * self.page.pdf().rotation_matrix
            v = max(self.along(box.tl), self.along(box.br))
            score["left"] += abs(u - a) < tol
            score["center"] += abs(u + v - a - b) / 2 < tol
            score["right"] += abs(v - b) < tol
        if score["left"] >= 2 and score["right"] >= 2:
            return "justify"
        w, h = self.page.base_size
        mid = self.along(fitz.Point(w / 2, h / 2))
        if not any(score.values()):
            return "center" if abs((a + b) / 2 - mid) < .01 * max(w, h) else "left"
        return max(score, key=score.get)

    def remove(self):
        """The page without these words, and without the space they leave behind."""
        t = copy.copy(self)
        gap = lambda i: 0 <= i < len(self.chars) and self.chars[i][0].isspace()
        if gap(t.i1 + 1) and (t.i0 == 0 or gap(t.i0 - 1)):
            t.i1 += 1
        elif t.i1 == len(self.chars) - 1 and gap(t.i0 - 1):
            t.i0 -= 1
        return t.apply("")[0]

    def apply(self, new, uri=None):
        """uri: an address chosen by hand for the link on these words; '' removes the link."""
        self.new, self.uri = new, uri
        i0, i1, a = self.i0, self.i1, self.a
        p, size = self.props, self.props["size"]
        face = E.get_face(p)
        span = self.chars[i0][2]
        old_w = self.end(i1) - a[i0]
        if not new and i1 + 1 < len(a):
            old_w = a[i1 + 1] - a[i0]
        new_w = old_w if new == self.text else face.text_length(new, size) if new else 0
        delta = new_w - old_w
        how = self.alignment() if abs(delta) > .01 else "left"
        self.led = self.moved_on = 0        # how far text before and after the words shifts
        if how == "justify":
            # Share the difference between the line's other word gaps, unless they'd get too tight.
            gaps = [i for i in range(1, len(a) - 1) if self.chars[i][0] == " " and not i0 <= i <= i1]
            each = -delta / len(gaps) if gaps else 0
            narrow = min((a[i + 1] - a[i] for i in gaps), default=0) + each
            if gaps and .15 * size < narrow < 1.5 * size:
                word = new if new != self.text else self.text
                step, moved = 0, []
                for i in range(len(a)):
                    if i == i0:
                        if word:
                            moved += [(c, a[i0] + step + x, span, None) for c, x in zip(word, face.offsets(word, size))]
                        step += delta
                    if not i0 <= i <= i1:
                        moved.append((self.chars[i][0], a[i] + step, self.chars[i][2], i))
                        step += each if i in gaps else 0
                return self.finish(moved, 0, len(a) - 1)
            how = "left"
        shift = {"left": 0, "center": -delta / 2, "right": -delta}[how]
        self.led, self.moved_on = shift, shift + delta
        out = []        # (char, position along the line, span)
        # A link or underline only partly on the changed words is redone whole.
        first, last = i0, i1
        for _ in self.marks:
            for m0, m1, *_ in self.marks:
                if m0 <= last and m1 >= first:
                    first, last = min(first, m0), max(last, m1)
        if abs(shift) > .01:
            first = 0
        out += [(self.chars[i][0], a[i] + shift, self.chars[i][2], i) for i in range(first, i0)]
        at = a[i0] + shift
        if new == self.text:
            out += [(self.chars[i][0], a[i], span, i) for i in range(i0, i1 + 1)]
        elif new:
            out += [(c, at + x, span, None) for c, x in zip(new, face.offsets(new, size))]
        if abs(shift + delta) > .01:
            last = len(self.chars) - 1
        out += [(self.chars[i][0], a[i] + shift + delta, self.chars[i][2], i) for i in range(i1 + 1, last + 1)]
        return self.finish(out, first, last)

    def nudge(self, u, k):
        """The page with everything on this line past position u moved along by k."""
        n = next((i for i in range(len(self.a)) if self.a[i] > u), None)
        page = self.page
        if n is not None:
            t = copy.copy(self)
            t.i0, t.i1, t.new, t.uri, t.riders, t.led, t.moved_on = n, n - 1, "", None, (), 0, 0
            page = t.finish([(c[0], self.a[i] + k, c[2], i) for i, c in enumerate(self.chars) if i >= n],
                            n, len(self.a) - 1)[0]
        old = []
        for o in page.overlays:
            if o in self.riders and self.along(fitz.Point(o.cx, o.cy)) > u:
                o = E.moved(o, o.cx + self.dir.x * k, o.cy + self.dir.y * k)
                inline.add(o)
            old.append(o)
        return replace(page, overlays=tuple(old))

    def preview(self, new):
        self.new, self.uri = new, None
        for m0, m1, kind, data, _ in self.marks:
            if kind == "link" and m0 <= self.i1 and m1 >= self.i0:
                return self.address(data, range(m0, m1 + 1)) if new else data
        return self.address(self.wide[0][1], self.wide[0][2]) if new else self.link

    def address(self, uri, on):
        """A link's new address, given the characters it covers."""
        if on[-1] < self.i0 or on[0] > self.i1:
            return uri
        if self.uri is not None:
            return self.uri
        old = "".join(self.chars[i][0] for i in range(on[0], on[-1] + 1))
        lead = "".join(self.chars[i][0] for i in range(on[0], self.i0))
        tail = "".join(self.chars[i][0] for i in range(self.i1 + 1, on[-1] + 1))
        if self.implied:
            return (links.find(self.new) or ("",))[-1]
        # Punctuation picked along with the words but outside the link stays outside.
        before = "".join(self.chars[i][0] for i in range(self.i0, max(on[0], self.i0)))
        after = "".join(self.chars[i][0] for i in range(min(on[-1], self.i1) + 1, self.i1 + 1))
        return links.follow(uri, old, lead + self.trim(before, after)[2] + tail)

    def trim(self, before, after):
        a = len(before) if before and self.new.startswith(before) else 0
        b = len(self.new) - (len(after) if after and self.new.endswith(after) else 0)
        return a, b, self.new[a:b]

    def add_marks(self, p, run):
        """Put the marks that belong on one run of placed characters into its props."""
        out, made = [], None
        fresh = [n for n, c in enumerate(run) if c[3] is None]
        for m0, m1, kind, data, area in self.marks:
            on = [n for n, c in enumerate(run) if c[3] is not None and m0 <= c[3] <= m1]
            if fresh and m0 <= self.i1 and m1 >= self.i0:
                a, b, _t = self.trim("".join(c[0] for c in self.chars[self.i0:max(m0, self.i0)]),
                                     "".join(c[0] for c in self.chars[min(m1, self.i1) + 1:self.i1 + 1]))
                if kind == "link" and self.implied and links.find(self.new):
                    a, b = links.find(self.new)[:2]
                on += fresh[a:b]
            if kind == "link":
                data = self.address(data, range(m0, m1 + 1))
            if on and data:
                out.append((min(on), max(on) + 1, kind, data))
                if kind == "link" and m0 <= self.i1 and m1 >= self.i0:
                    made = out[-1][:2]
        p["marks"] = tuple(out)
        if made and self.look:
            links.dress(p, "".join(c[0] for c in run), *made)
        return p

    def finish(self, out, first, last):
        """Turn the replaced words into an overlay, put the rest of the line back on the page,
        and remove original characters first..last."""
        i0, a, size = self.i0, self.a, self.props["size"]
        span = self.chars[i0][2]
        # A link or underline only partly on the changed words stays in one piece with them.
        lo, hi = i0, self.i1
        for _ in self.marks:
            for m0, m1, *_ in self.marks:
                if m0 <= hi and m1 >= lo:
                    lo, hi = min(lo, m0), max(hi, m1)
        main_part = lambda c: bool(self.new) and (c[3] is None or lo <= c[3] <= hi)
        runs = []
        for c in out:
            if runs and runs[-1][-1][2] is c[2] and main_part(runs[-1][-1]) == main_part(c):
                runs[-1].append(c)
            else:
                runs.append([c])
        overlays, put, main = [], [], None
        base = self.chars[i0][1]
        for run in runs:
            while run and run[0][0].isspace():
                run.pop(0)
            while run and run[-1][0].isspace():
                run.pop()
            if not run:
                continue
            q = self.style(run[0][2])
            k = run[0][1] - a[i0]
            # Baseline start of this run, then up to the overlay's top-left corner.
            x, y = base.x + self.dir.x * k, base.y + self.dir.y * k
            f = E.get_face(q)
            dx, dy = E.turn_vec(-E.PAD, -E.PAD - f.ascender * q["size"], self.rot)
            xs = tuple((c[1] - run[0][1]) / q["size"] for c in run)
            ov = E.make_text("".join(c[0] for c in run), x + dx, y + dy, self.rot, self.add_marks(dict(q, xs=xs), run))
            (overlays if main_part(run[0]) else put).append(ov)
            if main_part(run[0]) and run[0][2] is span:
                main = ov
        # A thin strip through the middle of the old letters: enough to remove exactly
        # those characters without touching lines above or below.
        s0, s1 = a[first], self.end(last)
        c0 = (self.end(first) - s0) * .3
        c1 = (s1 - a[last]) * .3
        o, up = self.chars[first][1], E.turn_vec(0, -1, self.rot)
        pts = [(o.x + self.dir.x * k + up[0] * h * size, o.y + self.dir.y * k + up[1] * h * size)
               for k in (c0, s1 - s0 - c1) for h in (.15, .3)]
        xs, ys = [q[0] for q in pts], [q[1] for q in pts]
        gone = [k for k in self.marks if first <= k[0] and k[1] <= last]
        cut = E.Erase((min(xs), min(ys), max(xs), max(ys)), put=tuple(put),
                      art=tuple(k[4] for k in gone if k[2] == "under"),
                      links=tuple((k[4], k[3], None) for k in gone if k[2] == "link" and k[4])
                      + tuple((r, uri, None if not self.new and self.i0 <= on[0] and on[-1] <= self.i1
                               else self.address(uri, on)) for r, uri, on in self.wide))
        # Words replaced earlier on this line move along with the text before them.
        went = {c[3]: c[1] - a[c[3]] for c in out if c[3] is not None}
        old = []
        for o in self.page.overlays:
            if o in self.riders:
                u = self.along(fitz.Point(o.cx, o.cy)) - o.w / 2 + E.PAD + .1
                n = max((i for i in range(len(a)) if a[i] <= u), default=-1)
                k = went.get(self.i1 + 1, self.moved_on) if i0 <= n <= self.i1 else \
                    self.led if n < 0 else went.get(n, 0)
                if abs(k) > .01:
                    o = E.moved(o, o.cx + self.dir.x * k, o.cy + self.dir.y * k)
                    inline.add(o)
            old.append(o)
        page = replace(self.page, erased=self.page.erased + (cut,), overlays=tuple(old) + tuple(overlays))
        self.placed = put + overlays
        if main:
            inline.add(main)
        if main and main.props["text"] == self.new:
            _again[main] = (copy.copy(self), page.erased, page.overlays)
        return page, main

    def fits(self, ov):
        w, h = self.page.size
        boxes = [E.view_box(self.page, o) for o in getattr(self, "placed", None) or [ov]]
        return all(x0 > -3 and y0 > -3 and x1 < w + 3 and y1 < h + 3 for x0, y0, x1, y1 in boxes)


class OverlayTarget(Target):
    """Text the app placed that is or spells out a link, usually from an earlier replacement."""

    def __init__(self, page, ov):
        self.page, self.ov, self.props, self.text = page, ov, ov.props, ov.props["text"]
        self.link = next((k[3] for k in ov.props.get("marks") or () if k[2] == "link"), None)
        self.imply()
        self.look = links.dressed(ov.props)
        # While nothing else has changed, redo the replacement so the rest of the line follows.
        t, erased, overlays = _again.get(ov, (None, None, None))
        self.first = t if t and page.erased == erased and page.overlays == overlays else None

    def redo(self, page):
        return replace(page, rot=self.page.rot)

    def remove(self):
        if self.first:
            return self.redo(self.first.remove())
        return replace(self.page, overlays=tuple(o for o in self.page.overlays if o is not self.ov))

    def preview(self, new):
        if not new or self.implied:
            return super().preview(new)
        return next((k[3] for k in links.remap(self.props["marks"], self.text, new) if k[2] == "link"), self.link)

    def apply(self, new, uri=None):
        if self.first and new != self.text:
            self.first.look = self.look
            page, ov = self.first.apply(new, self.preview(new) if uri is None else uri)
            self.placed = self.first.placed
            return self.redo(page), ov
        p = dict(self.props, marks=links.remap(self.props.get("marks"), self.text, new))
        p.pop("text")
        if self.implied:
            self.make_link(p, new, uri)
            uri = None
        if new != self.text:
            p.pop("xs", None)
        if uri is not None:
            p["marks"] = tuple((a, b, k, uri if k == "link" else d) for a, b, k, d in p["marks"] if uri or k != "link")
        if not self.implied:
            links.undress(p)
            at = next((k for k in p["marks"] if k[2] == "link"), None)
            if at and self.look:
                links.dress(p, new, *at[:2])
        ov = E.make_text(new, *E.text_origin(self.ov), self.ov.rot, p)
        page = self.make_room(ov.w - self.ov.w)
        if self.ov in inline:
            inline.add(ov)
        return replace(page, overlays=tuple(ov if o is self.ov else o for o in page.overlays)), ov

    def make_room(self, k):
        """The page with the rest of a replaced word's line moved along by k."""
        if self.ov not in inline or abs(k) < .01:
            return self.page
        ws = E.words(self.page)
        row = next((w[6] for w in ws if w[5][0] == self.ov.uid), None)
        n = next((i for i, w in enumerate(ws) if w[6] == row and not w[5][0]), None)
        try:
            t = target(self.page, [n]) if n is not None else None
        except E.PdfError:
            t = None
        if not isinstance(t, TextTarget) or t.rot != self.ov.rot:
            return self.page
        return t.nudge(t.along(fitz.Point(self.ov.cx, self.ov.cy)), k)

    fits = TextTarget.fits


class ScanTarget(Target):
    """The word is part of a picture: measure its ink, then paint over it."""
    scan = True

    def __init__(self, page, boxes, text, after=()):
        self.page, self.text, self.after = page, text, after
        r = fitz.Rect(boxes[0])
        for b in boxes[1:]:
            r |= b
        # A link given to this word earlier, perhaps recoloring it. Every change starts over
        # from the scan without it.
        mid = fitz.Point((r.x0 + r.x1) / 2, (r.y0 + r.y1) / 2)
        given = next((c for c in reversed(page.erased) if c.rect is None and c.area and mid in fitz.Rect(c.area)), None)
        page = self.clean = replace(page, erased=tuple(c for c in page.erased if c is not given))
        self.look = bool(given and given.put)
        v0, v1 = E.to_view(page, r.x0, r.y0), E.to_view(page, r.x1, r.y1)
        box = [min(v0[0], v1[0]), min(v0[1], v1[1]), max(v0[0], v1[0]), max(v0[1], v1[1])]
        pad = (box[3] - box[1]) * .12
        w, h = page.size
        inner = box
        box = [max(0, box[0] - pad / 2), max(0, box[1] - 3 * pad), min(w, box[2] + pad / 2), min(h, box[3] + 3 * pad)]
        s = 300 / 72
        im = E.render_base(page, s, box).convert("RGB")
        g = im.convert("L")
        # Paper is the common light tone, ink the dark one.
        px = sorted(zip(g.tobytes(), im.getdata()))
        paper = px[int(len(px) * .75)][0]
        dark = px[int(len(px) * .02)][0]
        cutoff = (paper + dark) / 2
        light = [p for v, p in px if v > paper - 12] or [px[-1][1]]
        inky = [p for v, p in px if v <= dark + (paper - dark) * .2] or [px[0][1]]
        mid = lambda ps: tuple(statistics.median(p[i] for p in ps) / 255 for i in range(3))
        self.fill = mid(light)
        ink = g.point(lambda v: 255 if v < cutoff else 0)
        # Follow tails and accents past the recognized box, but stop before the next line.
        rows = [any(ink.crop((0, y, ink.width, y + 1)).tobytes()) for y in range(ink.height)]
        top = max(0, min(int((inner[1] - box[1]) * s), len(rows) - 1))
        low = max(top, min(int((inner[3] - box[1]) * s), len(rows) - 1))
        while top > 0 and rows[top]:
            top -= 1
        while low < len(rows) - 1 and rows[low]:
            low += 1
        ink = ink.crop((0, top, ink.width, low + 1))
        box = [box[0], box[1] + top / s, box[2], box[1] + (low + 1) / s]
        bb = ink.getbbox() or (0, 0, *ink.size)
        ink = ink.crop(bb)
        self.box, self.ink = box, (box[0] + bb[0] / s, box[1] + bb[1] / s, box[0] + bb[2] / s, box[1] + bb[3] / s)
        best = None
        small = ink.resize((160, 40)).tobytes()
        for family in ("Arial", "Times New Roman", "Calibri", "Courier New", "Georgia"):
            if family not in E.FONTS:
                continue
            for style in range(4):
                f = ImageFont.truetype(os.path.join(E.FONT_DIR, E.FONTS[family][style] + ".ttf"), 100)
                x0, y0, x1, y1 = f.getbbox(text, anchor="ls")
                if x1 <= x0 or y1 <= y0:
                    continue
                t = Image.new("L", (x1 - x0, y1 - y0))
                ImageDraw.Draw(t).text((-x0, -y0), text, font=f, fill=255, anchor="ls")
                diff = sum(abs(a - b) for a, b in zip(small, t.resize((160, 40)).tobytes())) / 6400 / 255
                wide = ((bb[2] - bb[0]) / (bb[3] - bb[1])) / ((x1 - x0) / (y1 - y0))
                score = diff + .3 * abs(1 - wide)
                if best is None or score < best[0]:
                    best = score, family, style, (x0 / 100, y0 / 100, x1 / 100, y1 / 100)
        if best is None:
            raise E.PdfError("Couldn't make out this word on the scan.")
        _, family, style, (x0, y0, x1, y1) = best
        size = (self.ink[3] - self.ink[1]) / (y1 - y0)
        self.origin = self.ink[0] - x0 * size, self.ink[1] - y0 * size      # baseline start
        self.props = dict(family=family, size=round(size, 1), bold=bool(style & 1), italic=bool(style & 2),
                          wrap=None, color=mid(inky))
        # A link laid over the picture. A big one, like a button's, stays when the words change.
        self.area, self.wide = None, False
        x, y = E.to_base(page, (inner[0] + inner[2]) / 2, (inner[1] + inner[3]) / 2)
        for a, k in E.link_areas(page.pdf()):
            a = a * page.pdf().rotation_matrix
            if k.get("uri") and fitz.Point(x, y) in a:
                self.link, self.area = k["uri"], tuple(a)
                size = sorted((abs(a.width), abs(a.height))), sorted((inner[2] - inner[0], inner[3] - inner[1]))
                self.wide = size[0][0] > 2.5 * size[1][0] or size[0][1] > 1.5 * size[1][1] + 20
        self.had = self.link or None        # the link in the scan itself
        if given and given.links:
            self.link = given.links[0][2] or ""
        self.imply()
        self.levels = cutoff, paper, dark

    def apply(self, new, uri=None):
        page, p = self.clean, dict(self.props)
        uri = self.preview(new) if uri is None else uri
        if new == self.text:        # only the link changes, so leave the picture alone
            change = ((self.area or self.paper(), self.had, uri or None),) if self.had != (uri or None) else ()
            put = (self.tint(),) if self.look and uri else ()
            if change or put:
                page = replace(page, erased=page.erased + (E.Erase(None, links=change, put=put, area=self.paper()),))
            return page, None
        if not self.wide:
            self.make_link(p, new, uri)
        face = E.get_face(p)
        room = (self.box[2] - self.origin[0]) + p["size"] * .1
        need = face.text_length(new, p["size"])
        if need > room:         # the rest of the line can't move, so make it fit
            p["size"] = round(p["size"] * max(room / need, .6), 1)
        x, y = self.origin[0] - E.PAD, self.origin[1] - E.PAD - face.ascender * p["size"]
        ov = E.make_text(new, *E.to_base(page, x, y), -page.rot % 360, p)
        page = self.clear(uri if self.wide else None)
        return replace(page, overlays=page.overlays + (ov,)), ov

    def tint(self):
        """The word's own ink made blue, with an underline."""
        size, base = self.props["size"], self.origin[1]
        return E.tinted_ink(self.clean, self.box, *self.levels, links.BLUE,
                            (self.ink[0], base + .1 * size, self.ink[2], base + .16 * size))

    def paper(self):
        """The word's area in base space."""
        x0, y0 = E.to_base(self.page, self.box[0], self.box[1])
        x1, y1 = E.to_base(self.page, self.box[2], self.box[3])
        return min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)

    def remove(self):
        """The page without the word, with the rest of its line slid over if that works."""
        page = self.clear()
        closed = shift.close_gap(self.clean, page, self.ink, self.after, self.levels) if self.after else None
        self.stuck = bool(self.after) and closed is None
        return closed or page

    def clear(self, uri=None):
        page = self.clean
        cut = E.Erase(self.paper(), self.fill, links=((self.area, self.had, uri or None),) if self.area else ())
        overlays = tuple(E.cut_layer(o, cut) if o.kind == "ocr" else o for o in page.overlays)
        return replace(page, erased=page.erased + (cut,), overlays=overlays)

    fits = TextTarget.fits
