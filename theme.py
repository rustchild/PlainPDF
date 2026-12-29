"""The look: colors, icons, toolbar buttons, and flat versions of the standard controls."""
import ctypes
import os
import tkinter as tk
from functools import lru_cache
from tkinter import ttk

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, ImageTk

BAR, SIDE, DESK, LINE = "#ffffff", "#f2f6f6", "#dbe2e3", "#d9e1e2"
INK, DIM, FAINT = "#1b2b2e", "#5b6d71", "#afbbbd"
HOVER, PRESS, SOFT = "#e9f0f0", "#dbe6e6", "#d3ebe8"
ACCENT, DEEP, HEADER = "#0b7a75", "#075e5a", "#12393f"
UI, SMALL, HEAD, BIG = ("Segoe UI", 10), ("Segoe UI", 9), ("Segoe UI Semibold", 10), ("Segoe UI Semibold", 15)

FONTS = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
ICONS = dict(open="\ue838", save="\ue74e", print="\ue749", image="\ueb9f", replace="\ue8ac", page="\ue7c3",
             scan="\ue8fe", right="\ue7ad", delete="\ue74d", undo="\ue7a7", redo="\ue7a6", minus="\ue738",
             plus="\ue710", up="\ue70e", down="\ue70d", back="\ue76b", next="\ue76c", find="\ue721")
# Toolbar icons in color: (lines, fill). Similar jobs share a hue.
AMBER, BLUE, TEAL, GREEN, VIOLET, RED = (("#b26a00", "#ffd57a"), ("#1f66b5", "#bcdcff"), ("#0b7a75", "#a5e3dc"),
                                         ("#2b8a3e", "#b5ebbf"), ("#7048b8", "#dccbff"), ("#c53a3a", "#ffc4c0"))
COLORS = {"open": AMBER, "save": BLUE, "print": VIOLET, "add-text": BLUE, "add-image": GREEN, "replace": VIOLET,
          "add-page": BLUE, "scan": TEAL, "ocr": AMBER, "left": TEAL, "right": TEAL, "delete": RED,
          "undo": AMBER, "redo": AMBER}
K = 1.0         # screen scaling, set by apply()
_keep = []      # pictures the ttk styles use


def px(n):
    return max(1, round(n * K))


# ---------------------------------------------------------------- pictures

@lru_cache(None)
def _font(name, size):
    for f in (name, "segmdl2.ttf"):
        try:
            return ImageFont.truetype(os.path.join(FONTS, f), size)
        except OSError:
            pass
    return ImageFont.load_default(size)


def _mask(text, size, font="SegoeIcons.ttf", side=None):
    side = side or size
    m = Image.new("L", (side, side))
    f = _font(font, size)
    big = Image.new("L", (size * 3, size * 3))      # measured from the ink itself, which getbbox only estimates
    ImageDraw.Draw(big).text((size, size), text, font=f, fill=255)
    ink = big.crop(big.getbbox())
    m.paste(ink, (round((side - ink.width) / 2), round((side - ink.height) / 2)))
    return m


def _drawn(size, draw):
    """A mask drawn at 8x and scaled down."""
    m = Image.new("L", (size * 8, size * 8))
    draw(ImageDraw.Draw(m), size * 8)
    return m.resize((size, size), Image.LANCZOS)


def _inside(mask):
    """The areas a line drawing encloses, as a mask."""
    n = mask.width + 2
    wall = Image.new("L", (n, n))
    wall.paste(mask.point(lambda v: 255 if v > 110 else 0), (1, 1))
    ImageDraw.floodfill(wall, (0, 0), 128)
    return wall.point(lambda v: 255 if v == 0 else 0).filter(ImageFilter.MaxFilter(3)).crop((1, 1, n - 1, n - 1))


@lru_cache(None)
def icon(name, color=INK, accent=ACCENT, size=20, fill=None):
    """An icon as a PIL picture. "add-…" ones carry a small plus badge. fill: a color for
    the areas inside the lines."""
    n = px(size)
    badge = name.startswith("add-")
    what = name[4:] if badge else name
    if what == "left":
        m = _mask(ICONS["right"], n).transpose(Image.FLIP_LEFT_RIGHT)
    elif what == "text":
        def letter(d, s):
            w = s * .075
            for box in ((.14, .16, .14, .30), (.86, .16, .86, .30), (.14, .16, .86, .16), (.5, .16, .5, .86), (.36, .86, .64, .86)):
                d.line([v * s for v in box], fill=255, width=round(w))
            for x, y in ((.14, .16), (.86, .16)):
                d.ellipse((x * s - w / 2, y * s - w / 2, x * s + w / 2, y * s + w / 2), fill=255)
        m = _drawn(n, letter)
    elif what == "ocr":
        def frame(d, s):
            a, b, r, w = .06 * s, .94 * s, .2 * s, round(.07 * s)
            d.rounded_rectangle((a, a, b, b), r, outline=255, width=w)
            d.rectangle((.36 * s, 0, .64 * s, s), fill=0)
            d.rectangle((0, .36 * s, s, .64 * s), fill=0)
        m = ImageChops.lighter(_drawn(n, frame), _mask("A", round(n * .62), "seguisb.ttf", n))
    else:
        m = _mask(ICONS[what], n)
    out = _flat(color, m)
    if fill and what in ICONS:
        big = _mask(ICONS["right" if what == "left" else what], n * 4)
        under = _flat(fill, _inside(big).resize((n, n), Image.LANCZOS))
        under.alpha_composite(out)
        out = under
    if badge:
        def disc(grow):
            return _drawn(n, lambda d, s: d.ellipse((s * (.5 - grow), s * (.5 - grow), s * (.98 + grow), s * (.98 + grow)), fill=255))

        def plus(d, s):
            c, r, w = .74 * s, .13 * s, .065 * s
            d.rectangle((c - r, c - w / 2, c + r, c + w / 2), fill=255)
            d.rectangle((c - w / 2, c - r, c + w / 2, c + r), fill=255)
        out.putalpha(ImageChops.multiply(out.getchannel("A"), ImageChops.invert(disc(.08))))
        out.alpha_composite(_flat(accent, disc(0)))
        out.alpha_composite(_flat("#ffffff", _drawn(n, plus)))
    return out


def _flat(color, mask):
    im = Image.new("RGBA", mask.size, color)
    im.putalpha(mask)
    return im


@lru_cache(None)
def rounded(w, h, r, fill, line=None, width=1):
    """A rounded box as a PIL picture, clear outside its corners."""
    im = Image.new("RGBA", (w * 4, h * 4))
    ImageDraw.Draw(im).rounded_rectangle((0, 0, w * 4 - 1, h * 4 - 1), r * 4, fill=fill, outline=line,
                                         width=width * 4 if line else 0)
    # Colors scale with their coverage, so clear corners don't darken the edge.
    return im.convert("RGBa").resize((w, h), Image.LANCZOS).convert("RGBA")


# ---------------------------------------------------------------- widgets

class Tip:
    def __init__(self, widget, text):
        self.w, self.text, self.top, self.job = widget, text, None, None
        widget.bind("<Enter>", self.enter, "+")
        widget.bind("<Leave>", self.leave, "+")
        widget.bind("<ButtonPress>", self.leave, "+")

    def enter(self, _):
        self.job = self.w.after(500, self.show)

    def show(self):
        self.job = None
        self.top = t = tk.Toplevel(self.w)
        t.wm_overrideredirect(True)
        t.attributes("-topmost", True)
        tk.Label(t, text=self.text, bg=HEADER, fg="white", padx=px(9), pady=px(5), font=SMALL).pack()
        t.update_idletasks()
        x = min(self.w.winfo_rootx(), self.w.winfo_vrootx() + self.w.winfo_vrootwidth() - t.winfo_reqwidth())
        t.wm_geometry(f"+{x}+{self.w.winfo_rooty() + self.w.winfo_height() + px(5)}")

    def leave(self, _):
        if self.job:
            self.w.after_cancel(self.job)
            self.job = None
        if self.top:
            self.top.destroy()
            self.top = None


class Btn(tk.Canvas):
    """A toolbar button. Every one of a kind is the same size, with its icon and caption at
    the same height. It can also show a plain letter, and can stay pressed (`on`)."""

    def __init__(self, parent, icon, caption, command, tip="", font=None, size=(28, 28), icon_size=20,
                 colorful=False):
        super().__init__(parent, bg=BAR, highlightthickness=0, bd=0)
        self.icon, self.caption, self.command, self.font, self.icon_size = icon, caption, command, font, icon_size
        self.colorful = colorful
        self.on, self.enabled, self.hot, self.down = False, True, False, False
        self.shape(*size, bool(caption))
        self.bind("<ButtonPress-1>", self.press)
        self.bind("<ButtonRelease-1>", self.release)
        self.bind("<Enter>", lambda e: self.paint(True))
        self.bind("<Leave>", lambda e: self.paint(False))
        if tip:
            Tip(self, tip)

    def shape(self, w, h, captioned):
        self.w, self.h, self.captioned = px(w), px(h), captioned
        self.configure(width=self.w, height=self.h)
        self.paint()

    def press(self, _):
        if self.enabled:
            self.down = True
            self.paint(True)

    def release(self, e):
        was, self.down = self.down, False
        self.paint(self.hot)
        if was and self.enabled and 0 <= e.x < self.w and 0 <= e.y < self.h:
            self.command()

    def paint(self, hot=None):
        self.hot = self.hot if hot is None else hot
        self.delete("all")
        fill = SOFT if self.on else PRESS if self.down else HOVER if self.hot and self.enabled else None
        self.shown = []

        def put(im, x, y):
            self.shown.append(ImageTk.PhotoImage(im))
            self.create_image(x, y, image=self.shown[-1])
        cx, cy = self.w // 2, self.h // 2
        if fill:
            put(rounded(self.w, self.h, px(5), fill), cx, cy)
        ink = DEEP if self.on else INK if self.enabled else FAINT
        at = px(21) if self.captioned else cy
        if self.font:
            self.create_text(cx, cy, text=self.icon, font=self.font, fill=ink)
        else:
            line, fill = COLORS[self.icon] if self.colorful and self.enabled else (ink, None)
            badge = GREEN[0] if self.colorful else ACCENT
            put(icon(self.icon, line, badge if self.enabled else FAINT, self.icon_size, fill), cx, at)
        if self.captioned:
            self.create_text(cx, px(44), text=self.caption, font=SMALL, fill=ink)

    def set(self, on=None, enabled=None):
        on = self.on if on is None else bool(on)
        enabled = self.enabled if enabled is None else bool(enabled)
        if (on, enabled) != (self.on, self.enabled):
            self.on, self.enabled = on, enabled
            self.paint()


def button(parent, text, command, primary=False, **kw):
    return ttk.Button(parent, text=text, command=command, style="Accent.TButton" if primary else "TButton", **kw)


def label(parent, text="", dim=False, font=UI, **kw):
    return tk.Label(parent, text=text, bg=parent["bg"], fg=DIM if dim else INK, font=font, **kw)


class Dialog(tk.Toplevel):
    """A window on top of the main one: `body` for its contents, `foot` for its buttons."""

    def __init__(self, app, title):
        super().__init__(app, bg=BAR)
        self.withdraw()
        self.app = app
        self.title(title)
        self.transient(app)
        self.resizable(False, False)
        self.body = tk.Frame(self, bg=BAR, padx=px(22), pady=px(18))
        self.body.pack(fill="both", expand=True)
        tk.Frame(self, bg=LINE, height=1).pack(fill="x")
        self.foot = tk.Frame(self, bg=BAR, padx=px(22), pady=px(12))
        self.foot.pack(fill="x")
        self.bind("<Escape>", lambda e: self.destroy())

    def buttons(self, *items):
        """(text, command) from right to left; the first is the main one."""
        made = []
        for n, (text, command) in enumerate(items):
            b = button(self.foot, text, command, primary=n == 0)
            made.append(b)
        for b in reversed(made):
            b.pack(side="right", padx=(px(8), 0))
        return made

    def show(self, top=140, right=False, modal=True):
        self.update_idletasks()
        app, w = self.app, self.winfo_reqwidth()
        x = app.winfo_rootx() + (app.winfo_width() - w - px(60) if right else (app.winfo_width() - w) // 2)
        y = min(app.winfo_rooty() + px(top), self.winfo_screenheight() - self.winfo_reqheight() - px(90))
        self.geometry(f"+{x}+{max(0, y)}")
        self.deiconify()
        color_title(self)
        if modal:
            self.grab_set()
        self.focus_set()


def calm_resizing(window):
    """Stop Windows repainting every control each time a window changes size, which makes
    resizing choppy. Tk's controls already redraw when their own size changes."""
    GCL_STYLE, REDRAW = -26, 0x3        # CS_HREDRAW | CS_VREDRAW
    user = ctypes.WinDLL("user32")
    get = getattr(user, "GetClassLongPtrW", user.GetClassLongW)     # the plain names are for 32-bit Windows
    put = getattr(user, "SetClassLongPtrW", user.SetClassLongW)
    get.argtypes, get.restype = [ctypes.c_void_p, ctypes.c_int], ctypes.c_size_t
    put.argtypes, put.restype = [ctypes.c_void_p, ctypes.c_int, ctypes.c_size_t], ctypes.c_size_t
    for h in (int(window.wm_frame(), 16), window.winfo_id()):       # Tk's two kinds of window
        put(h, GCL_STYLE, get(h, GCL_STYLE) & ~REDRAW)


def color_title(win):
    """Windows 11: the title bar in the app's own color."""
    try:
        win.update_idletasks()
        hwnd = int(win.wm_frame(), 16)
        for what, c in ((35, HEADER), (36, "#ffffff"), (34, HEADER)):
            v = ctypes.c_int(int(c[5:7] + c[3:5] + c[1:3], 16))
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, what, ctypes.byref(v), 4)
    except (OSError, ValueError, AttributeError):
        pass


# ---------------------------------------------------------------- standard controls

def apply(root, scale):
    global K
    K = scale
    st = ttk.Style(root)
    if "plain" not in st.theme_names():
        st.theme_create("plain", parent="clam")
    st.theme_use("plain")
    _keep.clear()

    def pic(im):
        _keep.append(ImageTk.PhotoImage(im, master=root))
        return _keep[-1]

    def solid(im, back):
        """The picture on its background. Windows blends see-through tiles slowly."""
        out = Image.new("RGBA", im.size, back)
        out.alpha_composite(im)
        return pic(out.convert("RGB"))

    # Ttk fills a control by repeating the middle of its picture, so big pictures draw faster:
    # small ones made resizing the window choppy. least: the size they may shrink to.
    least = dict(width=px(24), height=px(24))

    def box(fill, line=None, r=5, width=1):
        return solid(rounded(px(320), px(60), px(r), fill, line, width), BAR)

    st.configure(".", background=BAR, foreground=INK, font=UI, bordercolor=LINE, focuscolor=BAR)
    edge = "#c3cfd1"

    # Buttons
    for name, normal, hot, down, off, line in (
            ("Plain", BAR, HOVER, PRESS, "#f4f7f7", edge), ("Accent", ACCENT, DEEP, DEEP, "#a9cfcc", None),
            ("Pick", BAR, HOVER, PRESS, BAR, edge), ("Picked", SOFT, SOFT, SOFT, SOFT, ACCENT)):
        st.element_create(f"{name}.box", "image", box(normal, line), ("disabled", box(off, line and LINE)),
                          ("pressed", box(down, line)), ("focus", "active", box(hot, DEEP if name != "Accent" else "#04403d")),
                          ("active", box(hot, line)), ("focus", box(normal, ACCENT if name != "Accent" else "#04403d")),
                          border=px(8), padding=0, sticky="nsew", **least)
        style = "TButton" if name == "Plain" else name + ".TButton"
        st.layout(style, [(f"{name}.box", {"sticky": "nsew", "children": [
            ("Button.padding", {"sticky": "nsew", "children": [("Button.label", {"sticky": "nsew"})]})]})])
        st.configure(style, padding=(px(16), px(6)), anchor="center", justify="center", background=BAR,
                     foreground="white" if name == "Accent" else INK, font=HEAD if name == "Accent" else UI)
        st.map(style, foreground=[("disabled", "white" if name == "Accent" else FAINT)], background=[])

    # Text fields and drop-downs
    st.element_create("Plain.field", "image", box(BAR, edge), ("disabled", box("#f4f7f7", LINE)),
                      ("focus", box(BAR, ACCENT)), ("active", box(BAR, "#8fa3a6")), border=px(6), padding=0, sticky="nsew", **least)
    arrow = pic(icon("down", DIM, size=10))
    st.element_create("Plain.arrow", "image", arrow, ("disabled", pic(icon("down", FAINT, size=10))), sticky="", width=px(20))
    st.layout("TEntry", [("Plain.field", {"sticky": "nsew", "children": [
        ("Entry.padding", {"sticky": "nsew", "children": [("Entry.textarea", {"sticky": "nsew"})]})]})])
    st.layout("TCombobox", [("Plain.field", {"sticky": "nsew", "children": [
        ("Plain.arrow", {"side": "right", "sticky": ""}),
        ("Combobox.padding", {"sticky": "nsew", "children": [("Combobox.textarea", {"sticky": "nsew"})]})]})])
    for style in ("TEntry", "TCombobox"):
        st.configure(style, padding=(px(7), px(5)), foreground=INK, background=BAR, insertcolor=INK,
                     selectbackground=ACCENT, selectforeground="white")
        st.map(style, foreground=[("disabled", FAINT)])
    # A pick-only list shouldn't look like selected text.
    st.map("TCombobox", foreground=[("disabled", FAINT), ("readonly", INK)],
           selectbackground=[("readonly", BAR)], selectforeground=[("readonly", INK)])
    for opt, v in (("background", BAR), ("foreground", INK), ("selectBackground", SOFT), ("selectForeground", INK),
                   ("font", "{Segoe UI} 10"), ("borderWidth", 0), ("highlightThickness", 0), ("activeStyle", "none")):
        root.option_add(f"*TCombobox*Listbox.{opt}", v)
    st.configure("ComboboxPopdownFrame", relief="solid", borderwidth=1, bordercolor=edge)

    # Check boxes and round choices
    n = 18
    st.element_create("Plain.gap", "image", pic(Image.new("RGBA", (px(6), 1))), sticky="")

    def mark(kind, on, line, fill):
        s = px(n)
        im = rounded(s, s, s // 2 if kind == "radio" else px(4), fill, line).copy()
        if on and kind == "radio":
            dot = _drawn(s, lambda d, z: d.ellipse((z * .3, z * .3, z * .7, z * .7), fill=255))
            im.alpha_composite(_flat("#ffffff", dot))
        elif on:
            tick = _drawn(s, lambda d, z: d.line((z * .25, z * .52, z * .43, z * .7, z * .77, z * .32), fill=255,
                                                 width=round(z * .11), joint="curve"))
            im.alpha_composite(_flat("#ffffff", tick))
        return pic(im)
    for kind, style in (("radio", "TRadiobutton"), ("check", "TCheckbutton")):
        st.element_create(f"Plain.{kind}", "image", mark(kind, False, "#8fa3a6", BAR),
                          ("disabled", "selected", mark(kind, True, FAINT, FAINT)), ("disabled", mark(kind, False, LINE, BAR)),
                          ("focus", "selected", mark(kind, True, INK, ACCENT)), ("selected", mark(kind, True, ACCENT, ACCENT)),
                          ("focus", mark(kind, False, ACCENT, SOFT)),
                          ("active", mark(kind, False, ACCENT, BAR)), sticky="")
        st.layout(style, [("Radiobutton.padding", {"sticky": "nsew", "children": [
            (f"Plain.{kind}", {"side": "left", "sticky": ""}),
            ("Plain.gap", {"side": "left", "sticky": ""}), ("Radiobutton.label", {"side": "left", "sticky": ""})]})])
        st.configure(style, background=BAR, foreground=INK, font=UI, padding=(0, px(3)), focuscolor=BAR)
        st.map(style, background=[], foreground=[("disabled", FAINT)])

    # Slim scroll bars
    w = px(14)
    for way, size in (("Vertical", (w, px(600))), ("Horizontal", (px(600), w))):
        def thumb(color):
            im, gap = Image.new("RGBA", size), px(4)
            inner = rounded(size[0] - (2 * gap if way == "Vertical" else 2), size[1] - (2 * gap if way != "Vertical" else 2),
                            (w - 2 * gap) // 2, color)
            im.alpha_composite(inner, ((size[0] - inner.width) // 2, (size[1] - inner.height) // 2))
            return solid(im, SIDE)
        end, short = px(7), px(40)
        st.element_create(f"{way}.Plain.thumb", "image", thumb("#a5b4b7"), ("disabled", solid(Image.new("RGBA", size), SIDE)),
                          ("pressed", thumb("#5f7478")), ("active", thumb("#80949a")),
                          border=(0, end, 0, end) if way == "Vertical" else (end, 0, end, 0), sticky="nsew",
                          **(dict(width=w, height=short) if way == "Vertical" else dict(width=short, height=w)))
        st.layout(f"{way}.TScrollbar", [(f"{way}.Scrollbar.trough", {"sticky": "nsew", "children": [
            (f"{way}.Plain.thumb", {"expand": "1", "sticky": "nsew"})]})])
        st.configure(f"{way}.TScrollbar", troughcolor=SIDE, background=SIDE, bordercolor=SIDE, relief="flat",
                     troughrelief="flat", borderwidth=0, lightcolor=SIDE, darkcolor=SIDE)
        st.map(f"{way}.TScrollbar", background=[])
