"""Printing through Windows: which printers there are, how a page sits on the paper, and the job."""
import ctypes
import ctypes.wintypes as W
import math
import threading

import numpy as np
import pymupdf as fitz
import win32print
from PIL import Image, ImageWin

spool, gdi = ctypes.WinDLL("winspool.drv", use_last_error=True), ctypes.WinDLL("gdi32", use_last_error=True)

ORIENTATION, PAPERSIZE, PAPERLENGTH, PAPERWIDTH, COPIES, COLOR, DUPLEX = 1, 2, 4, 8, 0x100, 0x800, 0x1000
OUT, PROMPT, IN = 2, 4, 8


class DevMode(ctypes.Structure):
    """A printer's settings. The driver keeps private data after these fields."""
    _fields_ = [("device", W.WCHAR * 32), ("spec", W.WORD), ("driver", W.WORD), ("size", W.WORD),
                ("extra", W.WORD), ("fields", W.DWORD), ("orientation", W.SHORT), ("paper", W.SHORT),
                ("length", W.SHORT), ("width", W.SHORT), ("scale", W.SHORT), ("copies", W.SHORT),
                ("source", W.SHORT), ("quality", W.SHORT), ("color", W.SHORT), ("duplex", W.SHORT)]


class DocInfo(ctypes.Structure):
    _fields_ = [("size", ctypes.c_int), ("name", W.LPCWSTR), ("output", W.LPCWSTR), ("datatype", W.LPCWSTR),
                ("type", W.DWORD)]


spool.OpenPrinterW.argtypes = [W.LPCWSTR, ctypes.POINTER(W.HANDLE), ctypes.c_void_p]
spool.ClosePrinter.argtypes = [W.HANDLE]
spool.DocumentPropertiesW.argtypes = [W.HWND, W.HANDLE, W.LPCWSTR, ctypes.c_void_p, ctypes.c_void_p, W.DWORD]
spool.DocumentPropertiesW.restype = W.LONG
spool.DeviceCapabilitiesW.argtypes = [W.LPCWSTR, W.LPCWSTR, W.WORD, ctypes.c_void_p, ctypes.c_void_p]
gdi.CreateDCW.argtypes = gdi.CreateICW.argtypes = [W.LPCWSTR, W.LPCWSTR, W.LPCWSTR, ctypes.c_void_p]
gdi.CreateDCW.restype = gdi.CreateICW.restype = W.HDC
gdi.GetDeviceCaps.argtypes = [W.HDC, ctypes.c_int]
gdi.StartDocW.argtypes = [W.HDC, ctypes.POINTER(DocInfo)]
for name in ("StartPage", "EndPage", "EndDoc", "AbortDoc", "DeleteDC"):
    getattr(gdi, name).argtypes = [W.HDC]


class PrintError(Exception):
    pass


class Printer:
    def __init__(self, name, port=""):
        self.name, self.port = name, port
        self.to_file = port.upper().startswith("PORTPROMPT")     # "prints" to a file it asks for
        size = self._properties(0)
        if size <= 0:
            raise PrintError(f"Windows can't reach the printer “{name}”.")
        self.dm = ctypes.create_string_buffer(size + 1024)
        if self._properties(OUT, out=self.dm) < 0:
            raise PrintError(f"Windows can't read the settings of “{name}”.")
        self.color = self._can(32) == 1
        self.duplex = self._can(7) == 1
        self.papers = self._papers()
        self.settle()

    @property
    def mode(self):
        return DevMode.from_buffer(self.dm)

    def _properties(self, flags, given=None, out=None, owner=None):
        h = W.HANDLE()
        if not spool.OpenPrinterW(self.name, ctypes.byref(h), None):
            return -1
        try:
            return spool.DocumentPropertiesW(owner, h, self.name, out, given, flags)
        finally:
            spool.ClosePrinter(h)

    def _can(self, what, out=None):
        return spool.DeviceCapabilitiesW(self.name, self.port, what, out, None)

    def _papers(self):
        """[(id, name)]"""
        n = self._can(2)
        if n <= 0:
            return []
        ids, names = (W.WORD * n)(), ctypes.create_unicode_buffer(64 * n)
        self._can(2, ids)
        self._can(16, names)
        return [(ids[i], names[64 * i:64 * i + 64].split("\0")[0]) for i in range(n)]

    def settle(self):
        """Let the driver reconcile the settings, then measure the paper they give."""
        self.mode.copies = 1            # copies are printed by repeating the pages
        self._properties(IN | OUT, self.dm, self.dm)
        dc = gdi.CreateICW("WINSPOOL", self.name, None, self.dm)
        if not dc:
            raise PrintError(f"Windows can't reach the printer “{self.name}”.")
        cap = lambda n: gdi.GetDeviceCaps(dc, n)
        self.dpi = cap(88), cap(90)
        self.area = cap(8), cap(10)                         # what it can print on
        self.sheet = cap(110) or cap(8), cap(111) or cap(10)
        self.margin = cap(112), cap(113)
        gdi.DeleteDC(dc)

    @property
    def inches(self):
        return self.sheet[0] / self.dpi[0], self.sheet[1] / self.dpi[1]

    @property
    def paper(self):
        return next((n for i, n in self.papers if i == self.mode.paper), "Custom size")

    @property
    def for_labels(self):
        return min(self.inches) < 5

    def set_paper(self, name):
        for i, n in self.papers:
            if n == name:
                m = self.mode
                m.paper = i
                m.fields = (m.fields | PAPERSIZE) & ~(PAPERLENGTH | PAPERWIDTH)
                self.settle()
                return

    def choose(self, gray=False, both=False):
        m = self.mode
        if self.color:
            m.color, m.fields = 1 if gray else 2, m.fields | COLOR
        if self.duplex:
            m.duplex, m.fields = (2 if both else 1), m.fields | DUPLEX
        self.settle()

    def ask_properties(self, owner):
        """The driver's own settings window. It blocks, so call this off the window's thread.
        Returns the number of copies chosen there, or None if it was cancelled."""
        new = ctypes.create_string_buffer(self.dm.raw, len(self.dm))
        if self._properties(IN | OUT | PROMPT, self.dm, new, owner) != 1:
            return None
        self.dm = new
        return max(1, self.mode.copies)


def printers():
    """[(name, port)]"""
    found = win32print.EnumPrinters(win32print.PRINTER_ENUM_LOCAL | win32print.PRINTER_ENUM_CONNECTIONS, None, 2)
    return sorted(((p["pPrinterName"], p["pPortName"] or "") for p in found), key=lambda p: p[0].lower())


def first_choice(found, last=None):
    """The one used last; else Windows' default, unless that's a label printer and there's
    another that takes ordinary paper."""
    names = [n for n, _ in found]
    if last in names:
        return last
    try:
        usual = win32print.GetDefaultPrinter()
    except Exception:
        usual = None
    best = None
    for name, port in found:
        try:
            p = Printer(name, port)
        except PrintError:
            continue
        w, h = sorted(p.inches)
        real = not p.to_file and not port.lower().startswith(("nul", "xps")) and "onenote" not in name.lower()
        score = (w > 5 and h > 7, real, name == usual)
        if best is None or score > best[0]:
            best = score, name
    return best[1] if best else None


def label_printer(found, last=None):
    """A printer that's loaded with labels, or None."""
    for name, port in sorted(found, key=lambda f: f[0] != last):
        try:
            if Printer(name, port).for_labels:
                return name
        except PrintError:
            pass
    return None


def layout(size, printer, scale=None, label=False):
    """How a page of `size` points sits on the paper: (turned, x, y, w, h) in printer dots
    from the corner of the printable area. scale: 1 is actual size, None fits the paper.
    label: don't blow it up when the paper is a full sheet."""
    (dx, dy), (aw, ah), (sw, sh) = printer.dpi, printer.area, printer.sheet
    w, h = size
    turned = (w > h * 1.02 and sh / dy > sw / dx * 1.02) or (h > w * 1.02 and sw / dx > sh / dy * 1.02)
    if turned:
        w, h = h, w
    w, h = w / 72 * dx, h / 72 * dy
    if scale is None:
        k = min(aw / w, ah / h)
        if label and not printer.for_labels:
            k = min(k, 1)
        w, h = w * k, h * k
        return turned, (aw - w) / 2, (ah - h) / 2, w, h
    w, h = w * scale, h * scale
    return turned, (sw - w) / 2 - printer.margin[0], (sh - h) / 2 - printer.margin[1], w, h


BAND = 1000     # rows of dots drawn at a time


def _solid(img):
    """Whether a label has no real shades of gray. Then it prints in pure black and white, so
    barcodes and small type get hard edges instead of dots."""
    g = np.asarray(img)
    mid = (g > 70) & (g < 200)
    inner = mid[1:-1, 1:-1] & mid[:-2, 1:-1] & mid[2:, 1:-1] & mid[1:-1, :-2] & mid[1:-1, 2:]
    return inner.mean() < .01


def _bands(page, printer, scale, gray, crop=None, down=False):
    """crop: print only this part, a label. down: its text runs down the page. Yields (picture, box in printer dots) covering a page. Blank stretches are skipped."""
    part = fitz.Rect(crop or page.rect)
    turned, x, y, w, h = layout((part.width, part.height), printer, scale, bool(crop))
    less = max(1, math.ceil(max(printer.dpi) / 600))        # finer than 600 dpi gains nothing
    m = fitz.Matrix((270 if down else 90) if turned else 0)
    r = part * m
    m *= fitz.Matrix(1, 0, 0, 1, -r.x0, -r.y0)
    m *= fitz.Matrix(w / r.width / less, h / r.height / less) * fitz.Matrix(1, 0, 0, 1, x / less, y / less)
    x0, x1 = max(0, x), min(printer.area[0], x + w)
    y0, y1 = max(0, y), min(printer.area[1], y + h)
    back, shapes = ~m, page.get_displaylist()
    solid = False
    if crop and gray:
        pix = shapes.get_pixmap(matrix=m, colorspace=fitz.csGRAY, alpha=False, clip=part)
        solid = _solid(Image.frombytes("L", (pix.width, pix.height), pix.samples))
    top = y0
    while top < y1 - .5:
        low = min(y1, top + BAND * less)
        pix = shapes.get_pixmap(matrix=m, colorspace=fitz.csGRAY if gray else fitz.csRGB, alpha=False,
                                clip=fitz.Rect(x0 / less, top / less, x1 / less, low / less) * back)
        data = pix.samples
        if data.count(255) < len(data):
            img = Image.frombytes("L" if gray else "RGB", (pix.width, pix.height), data)
            if solid:
                img = img.point(lambda v: 255 if v > 140 else 0)
            yield img, tuple(v * less for v in (pix.x, pix.y, pix.x + pix.width, pix.y + pix.height))
        else:
            yield None, None
        top = low


def _start(dc, name, output):
    """Begin the job. Some printers put up a window here, so it runs on its own thread,
    and this yields while it waits."""
    got = []

    def work():
        info = DocInfo(ctypes.sizeof(DocInfo), name, output, None, 0)
        n = gdi.StartDocW(dc, ctypes.byref(info))
        got.append((n, ctypes.get_last_error()))
    t = threading.Thread(target=work, daemon=True)
    t.start()
    while t.is_alive():
        t.join(.02)
        yield
    n, error = got[0]
    if n <= 0:
        raise PrintError("" if error == 1223 else ctypes.FormatError(error).strip())


def job(doc, printer, copies=1, scale=None, gray=False, name="Document", output=None, crops=None):
    """Print every page of an open document. A generator, so the window stays alive: yields
    (sheet now printing, total). Closing it early cancels the job.
    crops: for labels, (box, text runs down) for each page."""
    order = list(range(len(doc)))
    if printer.duplex and printer.mode.duplex > 1 and copies > 1 and len(order) % 2:
        order.append(None)          # so the next copy starts on a fresh sheet
    order *= copies
    total = sum(n is not None for n in order)
    dc = gdi.CreateDCW("WINSPOOL", printer.name, None, printer.dm)
    if not dc:
        raise PrintError(f"Windows can't reach the printer “{printer.name}”.")
    started = done = False
    try:
        for _ in _start(dc, name, output):
            yield 0, total
        started, at = True, 0

        def check(n):
            if n <= 0:
                raise PrintError(ctypes.FormatError(ctypes.get_last_error()).strip())
        for n in order:
            check(gdi.StartPage(dc))
            if n is not None:
                at += 1
                yield at, total
                for img, box in _bands(doc[n], printer, scale, gray, *(crops[n] if crops else ())):
                    if img:
                        ImageWin.Dib(img.convert("RGB")).draw(dc, box)
                    yield at, total
            check(gdi.EndPage(dc))
        check(gdi.EndDoc(dc))
        done = True
    finally:
        if started and not done:
            gdi.AbortDoc(dc)
        gdi.DeleteDC(dc)
