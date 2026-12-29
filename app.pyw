"""Plain PDF: read, add text and images, scan page by page, OCR."""
import bisect
import ctypes
import ctypes.wintypes
import json
import math
import os
import queue
import re
import subprocess
import sys
import threading
import tkinter as tk
import traceback
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from tkinter import colorchooser, filedialog, messagebox, ttk

try:
    ctypes.windll.shcore.SetProcessDpiAwareness(1)
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("PlainPDF")
except OSError:
    pass

from PIL import Image, ImageChops, ImageGrab, ImageTk

import dropfiles
import engine as E
import links
import printing
import printwin
import retype
import scanner
import snap
import theme as T
from theme import ACCENT, BAR, DESK, DIM, INK, LINE, SIDE, Btn, Tip

APP = "Plain PDF"
HERE = os.path.dirname(os.path.abspath(__file__))


def own_folder():
    """Where settings and the error log go: beside the app, or in the user's profile when
    that folder can't be written to."""
    try:
        with open(os.path.join(HERE, "settings.json"), "a"):
            return HERE
    except OSError:
        d = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), APP)
        os.makedirs(d, exist_ok=True)
        return d


DATA = own_folder()
SETTINGS = os.path.join(DATA, "settings.json")
MAX_WHOLE = 7_000_000       # pixels; bigger pages are drawn only where visible
ZOOMS = [.1, .25, .33, .5, .67, .75, .9, 1, 1.1, 1.25, 1.5, 1.75, 2, 2.5, 3, 4, 5, 6.4, 8]
IMAGE_TYPES = [("Images", "*.png *.jpg *.jpeg *.gif *.bmp *.tif *.tiff *.webp")]
PDF_TYPES = [("PDF files", "*.pdf")]
LOOK = ("family", "size", "bold", "italic", "color")


_helpers = ThreadPoolExecutor(4)


def stretch(img, size, box):
    """Resize part of a picture, in strips on several processor cores at once."""
    (w, h), (x0, y0, x1, y1) = size, box
    n = 4 if w * h > 400_000 else 1
    cuts = [h * i // n for i in range(n + 1)]
    k = (y1 - y0) / h
    strips = _helpers.map(lambda c: img.resize((w, c[1] - c[0]), Image.BILINEAR, (x0, y0 + c[0] * k, x1, min(y1, y0 + c[1] * k))),
                          zip(cuts, cuts[1:]))
    if n == 1:
        return next(strips)
    out = Image.new(img.mode, size)
    for y, strip in zip(cuts, strips):
        out.paste(strip, (0, y))
    return out


class App(tk.Tk):
    def __init__(self, path=None, near=None):
        super().__init__()
        self.withdraw()
        self.k = self.winfo_fpixels("1i") / 96      # screen scaling, 1.0 = 100%
        self.settings = self.load_settings()
        self.mine = {k: self.settings[k] for k in LOOK}     # the style last picked by hand
        self.picked = False
        self.pages, self.saved, self.original, self.path = (), (), None, None
        self.undo_stack, self.redo_stack = [], []
        self.zoom, self.fit = 1.0, "width"
        self.tops, self.shown, self.cur = [0], {}, 0
        self.tool, self.sel, self.editor, self.drag = None, None, None, None
        self.hits, self.hit, self.tsel = [], -1, None
        self.cache, self.thumbs = OrderedDict(), OrderedDict()
        self.inbox, self.jobs = queue.Queue(), queue.Queue()
        self.ocr_total = self.ocr_done = 0
        self.ocr_pending = {}
        self.scan_win = self.pin = self.tdrag = self.replacer = None
        self.refresh_job = self.flash_job = self.thumb_job = self.settle_job = None
        self.thumbs_shown, self.quick = None, {}        # quick: {page index: (what it shows, picture)}

        self.title(APP)
        if near:        # opened from another window: sit just off its corner
            self.settings.update(window=near, maximized=False)
        self.geometry(self.saved_window() or f"{int(1180 * self.k)}x{int(860 * self.k)}")
        self.minsize(int(880 * self.k), int(480 * self.k))
        ico = os.path.join(HERE, "plainpdf.ico")
        if os.path.exists(ico):
            self.iconbitmap(default=ico)
        self.build_ui()
        self.bind_keys()
        self.protocol("WM_DELETE_WINDOW", self.quit_app)
        threading.Thread(target=self.ocr_worker, daemon=True).start()
        self.after(60, self.poll)
        self.changed(layout=True)
        self.deiconify()
        T.color_title(self)
        T.calm_resizing(self)
        if self.settings["maximized"]:
            self.state("zoomed")
        self.update()
        self.bind("<Configure>", self.note_window, "+")
        self.note_window()
        dropfiles.accept(self, lambda files: self.inbox.put(("dropped", files)))
        if path:
            self.open(path)

    def report_callback_exception(self, *exc):
        self.log("".join(traceback.format_exception(*exc)))
        messagebox.showerror(APP, f"Something went wrong:\n\n{exc[1]}\n\nYour document is still open.",
                             parent=self)

    def log(self, text):
        try:
            with open(os.path.join(DATA, "error.log"), "a", encoding="utf8") as f:
                f.write(text + "\n")
        except OSError:
            pass

    # ------------------------------------------------------------ settings

    def load_settings(self):
        s = dict(family="Arial", size=12, bold=False, italic=False, color="#000000",
                 mode="Grayscale", dpi=150, paper=next(iter(scanner.SIZES)), auto_ocr=True,
                 window=None, maximized=False, printer=None, label_printer=None, print_size="", print_percent=90)
        try:
            with open(SETTINGS, encoding="utf8") as f:
                s.update({k: v for k, v in json.load(f).items() if k in s})
        except (OSError, ValueError, AttributeError):
            pass
        if s["family"] not in E.FONTS:
            s["family"] = next(iter(E.FONTS))
        if not isinstance(s["print_percent"], (int, float)):
            s["print_percent"] = 90
        if s["mode"] not in scanner.MODES:
            s["mode"] = "Grayscale"
        if s["paper"] not in scanner.SIZES:
            s["paper"] = next(iter(scanner.SIZES))
        return s

    def saved_window(self):
        """Last time's position and size, if its title bar would still be on a screen."""
        m = re.fullmatch(r"(\d+)x(\d+)\+(-?\d+)\+(-?\d+)", str(self.settings["window"]))
        if not m:
            return None
        w, _, x, y = map(int, m.groups())
        bar = ctypes.wintypes.RECT(x + 60, y + 5, x + max(w - 60, 61), y + 30)
        return m[0] if ctypes.windll.user32.MonitorFromRect(ctypes.byref(bar), 0) else None

    def note_window(self, e=None):
        # Only the normal position; a maximized window comes back maximized over it.
        if (e is None or e.widget is self) and self.state() == "normal":
            self.settings["window"] = self.geometry()

    def save_settings(self):
        try:
            with open(SETTINGS, "w", encoding="utf8") as f:
                json.dump({**self.settings, **self.mine}, f, indent=1)
        except OSError:
            pass

    # ------------------------------------------------------------ layout of the window

    def build_ui(self):
        T.apply(self, self.k)
        self.configure(bg=BAR)
        menu = tk.Menu(self)

        def sub(name, *items):
            m = tk.Menu(menu, tearoff=0)
            for it in items:
                if it:
                    m.add_command(label=it[0], accelerator=it[1], command=it[2])
                else:
                    m.add_separator()
            menu.add_cascade(label=name, menu=m)

        sub("File", ("Open…", "Ctrl+O", self.ask_open), ("New", "Ctrl+N", self.new), None,
            ("Save", "Ctrl+S", self.save), ("Save As…", "Ctrl+Shift+S", self.save_as), None,
            ("Print…", "Ctrl+P", self.ask_print), None,
            ("Exit", "Alt+F4", self.quit_app))
        sub("Edit", ("Undo", "Ctrl+Z", self.undo), ("Redo", "Ctrl+Y", self.redo), None,
            ("Copy", "Ctrl+C", self.copy), ("Paste", "Ctrl+V", self.paste),
            ("Select all on page", "Ctrl+A", self.select_all), None,
            ("Find", "Ctrl+F", self.focus_find))
        sub("View", ("Zoom in", "Ctrl++", lambda: self.step_zoom(1)),
            ("Zoom out", "Ctrl+-", lambda: self.step_zoom(-1)),
            ("Actual size", "Ctrl+1", lambda: self.set_zoom(1)),
            ("Fit width", "Ctrl+2", lambda: self.set_fit("width")),
            ("Fit page", "Ctrl+0", lambda: self.set_fit("page")))
        sub("Page", ("Add page…", "Ctrl+Shift+A", self.ask_add_page), None, ("Rotate right", "Ctrl+R", lambda: self.rotate(90)),
            ("Rotate left", "Ctrl+Shift+R", lambda: self.rotate(-90)), None,
            ("Move up", "Ctrl+Shift+Up", lambda: self.move_page(-1)),
            ("Move down", "Ctrl+Shift+Down", lambda: self.move_page(1)),
            ("Delete page", "", self.delete_page))
        sub("Tools", ("Add text", "Ctrl+T", self.toggle_text), ("Add image…", "Ctrl+I", self.ask_image),
            ("Replace selected text", "Ctrl+H", self.start_replace),
            None, ("Scan…", "Ctrl+Shift+N", self.open_scan), None,
            ("Recognize text on this page", "", lambda: self.start_ocr(False)),
            ("Recognize text on all pages", "", lambda: self.start_ocr(True)))
        self.configure(menu=menu)

        def sep(parent, height):
            tk.Frame(parent, bg=LINE, width=1, height=T.px(height)).pack(side="left", padx=T.px(7))

        bar = self.bar = tk.Frame(self, bg=BAR, padx=T.px(8), pady=T.px(5))
        bar.pack(fill="x")
        self.b = {}

        def add(name, icon, caption, cmd, tip):
            self.b[name] = b = Btn(bar, icon, caption, cmd, tip, size=(72, 56), icon_size=22, colorful=True)
            b.pack(side="left")

        add("open", "open", "Open", self.ask_open, "Open a PDF (Ctrl+O)")
        add("save", "save", "Save", self.save, "Save (Ctrl+S)")
        add("print", "print", "Print", self.ask_print, "Print (Ctrl+P)")
        sep(bar, 40)
        add("text", "add-text", "Add text", self.toggle_text, "Click each spot you want to type in. Click here again to stop (Ctrl+T)")
        add("image", "add-image", "Add image", self.ask_image, "Place a picture on this page (Ctrl+I)")
        add("replace", "replace", "Replace text", self.start_replace,
            "Select a word on the page (double-click it), then click here (Ctrl+H)")
        sep(bar, 40)
        add("add", "add-page", "Add page", self.ask_add_page, "Add pages from the scanner or another file")
        add("scan", "scan", "Scan", self.open_scan, "Scan pages into this document")
        add("ocr", "ocr", "OCR", self.ocr_button, "Make scanned pages searchable")
        sep(bar, 40)
        add("left", "left", "Rotate left", lambda: self.rotate(-90), "Rotate page left (Ctrl+Shift+R)")
        add("right", "right", "Rotate right", lambda: self.rotate(90), "Rotate page right (Ctrl+R)")
        add("delete", "delete", "Delete page", self.delete_page, "Delete the current page")
        sep(bar, 40)
        add("undo", "undo", "Undo", self.undo, "Undo (Ctrl+Z)")
        add("redo", "redo", "Redo", self.redo, "Redo (Ctrl+Y)")
        self.update_idletasks()
        self.bar_width, self.compact = bar.winfo_reqwidth(), False
        bar.bind("<Configure>", self.fit_bar)

        tk.Frame(self, bg=LINE, height=1).pack(fill="x")
        bar2 = tk.Frame(self, bg=BAR, padx=T.px(12), pady=T.px(5))
        bar2.pack(fill="x")
        tk.Frame(self, bg=LINE, height=1).pack(fill="x")
        ui = T.SMALL

        def label(parent, text="", **kw):
            w = tk.Label(parent, text=text, bg=BAR, fg=DIM, font=ui, **kw)
            w.pack(side="left")
            return w

        def small(icon, cmd, tip):
            Btn(bar2, icon, "", cmd, tip, icon_size=12).pack(side="left")

        small("back", lambda: self.goto(self.cur - 1), "Previous page")
        self.page_var = tk.StringVar()
        self.page_box = ttk.Entry(bar2, textvariable=self.page_var, width=5, justify="center", font=ui)
        self.page_box.pack(side="left")
        self.page_box.bind("<Return>", self.page_typed)
        self.page_count = label(bar2, " of 0")
        small("next", lambda: self.goto(self.cur + 1), "Next page")
        sep(bar2, 20)
        small("minus", lambda: self.step_zoom(-1), "Zoom out (Ctrl+-)")
        self.zoom_var = tk.StringVar(value="100%")
        zb = self.zoom_box = ttk.Combobox(bar2, textvariable=self.zoom_var, width=8, font=ui, values=[
            "Fit width", "Fit page", "50%", "75%", "100%", "125%", "150%", "200%", "300%", "400%"])
        zb.pack(side="left")
        zb.bind("<<ComboboxSelected>>", self.zoom_typed)
        zb.bind("<Return>", self.zoom_typed)
        small("plus", lambda: self.step_zoom(1), "Zoom in (Ctrl++)")
        sep(bar2, 20)
        label(bar2, "Find ")
        self.find_var = tk.StringVar()
        self.find_box = ttk.Entry(bar2, textvariable=self.find_var, width=17, font=ui)
        self.find_box.pack(side="left")
        self.find_box.bind("<Return>", lambda e: self.find_next(1))
        self.find_box.bind("<Shift-Return>", lambda e: self.find_next(-1))
        self.find_var.trace_add("write", lambda *_: self.clear_find())
        small("up", lambda: self.find_next(-1), "Previous match")
        small("down", lambda: self.find_next(1), "Next match (Enter)")
        self.find_info = label(bar2, "")

        fmt = tk.Frame(bar2, bg=BAR)
        fmt.pack(side="right")
        s = self.settings
        self.family = tk.StringVar(value=s["family"])
        self.size = tk.StringVar(value=f"{s['size']:g}")
        label(fmt, "Text ")
        c = ttk.Combobox(fmt, textvariable=self.family, values=list(E.FONTS), width=15,
                         state="readonly", font=ui)
        c.pack(side="left", padx=(0, 4))
        c.bind("<<ComboboxSelected>>", self.format_changed)
        c = ttk.Combobox(fmt, textvariable=self.size, width=4, font=ui,
                         values=[8, 9, 10, 11, 12, 14, 16, 18, 24, 36, 48, 72])
        c.pack(side="left", padx=(0, 4))
        c.bind("<<ComboboxSelected>>", self.format_changed)
        c.bind("<Return>", self.format_changed)
        c.bind("<FocusOut>", self.size_left)
        self.bold = Btn(fmt, "B", "", lambda: self.toggle_style("bold"), "Bold", font=("Segoe UI", 11, "bold"))
        self.italic = Btn(fmt, "I", "", lambda: self.toggle_style("italic"), "Italic", font=("Georgia", 11, "italic"))
        self.bold.set(on=s["bold"])
        self.italic.set(on=s["italic"])
        for b in (self.bold, self.italic):
            b.pack(side="left")
        self.swatch = tk.Frame(fmt, bg=s["color"], width=T.px(22), height=T.px(22),
                               highlightthickness=1, highlightbackground="#8fa3a6", cursor="hand2")
        self.swatch.pack(side="left", padx=6)
        self.swatch.bind("<Button-1>", self.pick_color)
        Tip(self.swatch, "Text color")

        self.status = tk.Label(self, bg=BAR, fg=DIM, font=ui, anchor="w", padx=T.px(12), pady=T.px(4))
        self.status.pack(side="bottom", fill="x")
        tk.Frame(self, bg=LINE, height=1).pack(side="bottom", fill="x")

        body = tk.Frame(self, bg=DESK)
        body.pack(fill="both", expand=True)
        self.tw = int(170 * self.k)
        self.th = int(188 * self.k)
        side = tk.Frame(body, bg=SIDE)
        side.pack(side="left", fill="y")
        self.side = tk.Canvas(side, width=self.tw, bg=SIDE, highlightthickness=0)
        ssb = ttk.Scrollbar(side, command=self.side.yview)
        ssb.pack(side="right", fill="y")
        self.side.pack(side="left", fill="y", expand=True)

        def side_scrolled(a, b):
            ssb.set(a, b)
            self.refresh_thumbs()
        self.side.configure(yscrollcommand=side_scrolled)
        self.side.bind("<ButtonPress-1>", self.thumb_down)
        self.side.bind("<B1-Motion>", self.thumb_drag)
        self.side.bind("<ButtonRelease-1>", self.thumb_up)
        self.side.bind("<Button-3>", self.thumb_menu)
        self.side.bind("<MouseWheel>", self.side_wheel)
        self.side.bind("<Configure>", lambda e: self.refresh_thumbs())

        tk.Frame(body, bg=LINE, width=1).pack(side="left", fill="y")
        main = tk.Frame(body, bg=SIDE)
        main.pack(side="left", fill="both", expand=True)
        cv = self.cv = tk.Canvas(main, bg=DESK, highlightthickness=0, takefocus=1,
                                 xscrollincrement=1, yscrollincrement=1)
        self.vs = ttk.Scrollbar(main, command=cv.yview)
        hs = ttk.Scrollbar(main, orient="horizontal", command=cv.xview)
        main.rowconfigure(0, weight=1)
        main.columnconfigure(0, weight=1)
        cv.grid(row=0, column=0, sticky="nsew")
        self.vs.grid(row=0, column=1, sticky="ns")
        hs.grid(row=1, column=0, sticky="ew")
        cv.configure(yscrollcommand=lambda a, b: (self.vs.set(a, b), self.refresh()),
                     xscrollcommand=lambda a, b: (hs.set(a, b), self.refresh()))
        cv.bind("<Configure>", self.resized)
        cv.bind("<MouseWheel>", self.wheel)
        cv.bind("<Shift-MouseWheel>", lambda e: cv.xview_scroll(int(-e.delta * self.k), "units"))
        cv.bind("<Control-MouseWheel>", self.zoom_wheel)
        cv.bind("<ButtonPress-1>", self.mouse_down)
        cv.bind("<B1-Motion>", self.mouse_drag)
        cv.bind("<ButtonRelease-1>", self.mouse_up)
        cv.bind("<Double-Button-1>", self.double_click)
        cv.bind("<Motion>", self.hover)
        cv.bind("<Button-3>", self.page_menu)
        cv.bind("<ButtonPress-2>", lambda e: cv.scan_mark(e.x, e.y))
        cv.bind("<B2-Motion>", lambda e: cv.scan_dragto(e.x, e.y, gain=1))

        w = self.welcome = tk.Frame(cv, bg=BAR, padx=T.px(48), pady=T.px(36), highlightthickness=1,
                                    highlightbackground=LINE)
        self.logo = ImageTk.PhotoImage(self.app_picture(64))
        tk.Label(w, image=self.logo, bg=BAR).pack(pady=(0, T.px(14)))
        T.label(w, "Open a PDF or start a new one", font=T.BIG).pack()
        T.label(w, "You can also drag a PDF onto this window.", dim=True).pack(pady=(T.px(4), T.px(22)))
        row = tk.Frame(w, bg=BAR)
        row.pack()
        T.button(row, "Open a PDF…", self.ask_open, primary=True).pack(side="left", padx=T.px(4))
        T.button(row, "Scan pages…", self.open_scan).pack(side="left", padx=T.px(4))

    def app_picture(self, size):
        try:
            with Image.open(os.path.join(HERE, "plainpdf.ico")) as im:
                return im.convert("RGBA").resize((T.px(size),) * 2, Image.LANCZOS)
        except OSError:
            return T.icon("page", size=size)

    def fit_bar(self, e):
        """Icons only when the window is too narrow for the captions."""
        compact = e.width < self.bar_width
        if compact != self.compact:
            self.compact = compact
            for b in self.b.values():
                b.shape(*((46, 40) if compact else (72, 56)), not compact)

    def bind_keys(self):
        def key(seq, fn, in_text=False):
            def run(_):
                # Ordinary typing shortcuts belong to whichever text field has the focus.
                if not in_text and isinstance(self.focused(), (tk.Entry, tk.Text)):
                    return None
                fn()
                return "break"
            self.bind(seq, run)

        for seq, fn in (("o", self.ask_open), ("n", self.new), ("s", self.save), ("p", self.ask_print), ("f", self.focus_find),
                        ("t", self.toggle_text), ("i", self.ask_image), ("h", self.start_replace), ("r", lambda: self.rotate(90)),
                        ("plus", lambda: self.step_zoom(1)), ("equal", lambda: self.step_zoom(1)),
                        ("minus", lambda: self.step_zoom(-1)), ("0", lambda: self.set_fit("page")),
                        ("Key-1", lambda: self.set_zoom(1)), ("Key-2", lambda: self.set_fit("width"))):
            seq = {"0": "Key-0"}.get(seq, seq)
            key(f"<Control-{seq}>", fn, True)
        key("<Control-Shift-S>", self.save_as, True)
        key("<Control-Shift-R>", lambda: self.rotate(-90), True)
        key("<Control-Shift-A>", self.ask_add_page, True)
        key("<Control-Shift-N>", self.open_scan, True)
        key("<Control-Shift-Up>", lambda: self.move_page(-1), True)
        key("<Control-Shift-Down>", lambda: self.move_page(1), True)
        key("<Control-z>", self.undo)
        key("<Control-y>", self.redo)
        key("<Control-Shift-Z>", self.redo)
        key("<Control-c>", self.copy)
        key("<Control-v>", self.paste)
        key("<Control-a>", self.select_all)
        key("<Delete>", self.delete_selected)
        key("<BackSpace>", self.delete_selected)
        key("<Escape>", self.escape)
        page = lambda d: self.cv.yview_scroll(int(d * self.cv.winfo_height() * .9), "units")
        key("<Next>", lambda: page(1))
        key("<Prior>", lambda: page(-1))
        key("<space>", lambda: page(1))
        key("<Home>", lambda: self.goto(0))
        key("<End>", lambda: self.goto(len(self.pages) - 1))
        for name, dx, dy in (("Up", 0, -1), ("Down", 0, 1), ("Left", -1, 0), ("Right", 1, 0)):
            key(f"<{name}>", lambda dx=dx, dy=dy: self.arrow(dx, dy))

    def focused(self):
        try:
            return self.focus_get()
        except KeyError:        # tkinter can't name a combobox's open dropdown
            return None

    # ------------------------------------------------------------ messages

    def say(self, text="", ms=5000):
        self.status.configure(text=text)
        if self.flash_job:
            self.after_cancel(self.flash_job)
        self.flash_job = self.after(ms, self.idle_status) if ms else None

    def idle_status(self):
        self.flash_job = None
        if self.ocr_total:
            text = f"Recognizing text… {self.ocr_done} of {self.ocr_total} pages"
        elif self.tool == "text":
            text = "Click each spot to fill in. Drag added text to move it, click it to edit. Esc stops. Alt+click skips lining up."
        elif self.tsel:
            text = "Ctrl+C copies. Replace text (Ctrl+H) changes it."
        elif self.sel:
            ov = self.sel_overlay()
            text = ("Drag to move, double-click to edit, drag the right edge to wrap. Del removes it."
                    if ov and ov.kind == "text" else "Drag to move, drag a corner to resize. Del removes it.")
        else:
            text = ""
        self.status.configure(text=text)

    # ------------------------------------------------------------ document state

    @property
    def dirty(self):
        return self.pages is not self.saved

    def commit(self, pages, layout=False):
        """Every edit goes through here."""
        self.undo_stack.append(self.pages)
        self.redo_stack.clear()
        self.pages = tuple(pages)
        self.changed(layout)

    def changed(self, layout=False):
        if layout:
            self.cur = max(0, min(self.cur, len(self.pages) - 1))
            self.tsel = None
            self.clear_find()
        if self.sel and not self.sel_overlay():
            self.sel = None
        name = os.path.basename(self.path) if self.path else "Untitled" if self.pages else ""
        self.title(f"{'● ' if self.dirty else ''}{name} – {APP}" if name else APP)
        has = bool(self.pages)
        for n in ("print", "text", "image", "replace", "ocr", "left", "right", "delete"):
            self.b[n].set(enabled=has)
        self.b["save"].set(enabled=has and (self.dirty or not self.path))
        self.b["undo"].set(enabled=self.undo_stack)
        self.b["redo"].set(enabled=self.redo_stack)
        self.page_count.configure(text=f" of {len(self.pages)}")
        if has:
            self.cv.delete("welcome")
        elif not self.cv.find_withtag("welcome"):
            self.cv.create_window(self.cv.winfo_width() // 2, self.cv.winfo_height() // 2,
                                  window=self.welcome, tags="welcome")
        self.relayout() if layout else self.redraw()
        self.idle_status()

    def step_history(self, src, dst):
        self.end_edit()
        if src:
            dst.append(self.pages)
            self.pages = src.pop()
            self.changed(layout=True)

    def undo(self):
        self.step_history(self.undo_stack, self.redo_stack)

    def redo(self):
        self.step_history(self.redo_stack, self.undo_stack)

    def set_page(self, i, page, layout=False):
        self.commit(self.pages[:i] + (page,) + self.pages[i + 1:], layout)

    def editable(self):
        if not self.pages:
            return False
        if self.original and not self.original.can_edit:
            messagebox.showinfo(APP, "The author of this PDF has locked it against changes.", parent=self)
            return False
        return True

    # ------------------------------------------------------------ files

    def confirm_close(self):
        """True when it's fine to drop the current document."""
        self.end_edit()
        if not self.dirty:
            return True
        a = messagebox.askyesnocancel(APP, "Save changes first?", parent=self)
        return self.save() if a else a is False

    def load(self, pages, original, path):
        self.end_edit()
        self.pages = self.saved = pages
        self.original, self.path = original, path
        self.undo_stack.clear()
        self.redo_stack.clear()
        self.cache.clear()
        self.thumbs_shown = None
        self.thumbs.clear()
        self.ocr_pending.clear()
        self.sel, self.cur, self.fit = None, 0, "width"
        self.set_tool(None)
        self.changed(layout=True)
        self.cv.yview_moveto(0)
        self.side.yview_moveto(0)

    def new(self):
        if self.confirm_close():
            self.load((), None, None)

    def ask_open(self):
        p = filedialog.askopenfilename(parent=self, filetypes=PDF_TYPES + [("All files", "*.*")])
        if p:
            self.open(p)

    def read_pdf(self, path, parent=None):
        """(source, pages), asking for a password if needed. None if it can't be opened."""
        pw, parent = None, parent or self
        while True:
            try:
                return E.open_pdf(path, pw)
            except PermissionError as e:
                if e.args != ("password",):
                    messagebox.showerror(APP, f"Windows won't let this file be read.\n\n{path}", parent=parent)
                    return None
                pw = PasswordDialog(self, os.path.basename(path), bool(pw)).ask()
                if not pw:
                    return None
            except (E.PdfError, OSError) as e:
                messagebox.showerror(APP, f"Couldn't open {os.path.basename(path)}.\n\n{e}", parent=parent)
                return None

    def open(self, path):
        if self.confirm_close():
            path = os.path.abspath(path)
            got = self.read_pdf(path)
            if got:
                self.load(got[1], got[0], path)

    def on_dropped(self, files):
        self.after(1, lambda: self.drop_files(files))      # let poll() carry on meanwhile

    def drop_files(self, files):
        if self.grab_current():
            return              # a dialog is already waiting for an answer
        pdfs = [f for f in files if f.lower().endswith(".pdf")]
        if not pdfs:
            self.say("Only PDF files can be dropped here. For a picture, use Add image or Add page.")
            return
        self.end_edit()
        self.lift()
        self.focus_force()
        if not self.pages:
            self.open(pdfs[0])
            self.open_windows(pdfs[1:])
            return
        choice = DropDialog(self, pdfs).ask()
        if choice == "window":
            self.open_windows(pdfs)
        elif choice == "append" and self.editable():
            new = []
            for f in pdfs:
                got = self.read_pdf(f)
                if got:
                    new += got[1]
            if new:
                self.insert_pages(new, "end")

    def open_windows(self, paths):
        m = re.fullmatch(r"(\d+x\d+)\+(-?\d+)\+(-?\d+)", str(self.settings["window"]))
        for n, path in enumerate(paths, 1):
            step = int(32 * self.k) * n
            near = [f"--near={m[1]}+{int(m[2]) + step}+{int(m[3]) + step}"] if m else []
            subprocess.Popen([sys.executable, os.path.abspath(__file__), *near, path])

    def save(self):
        self.end_edit()
        if not self.pages:
            return False
        if not self.path:
            return self.save_as()
        return self.write(self.path) if self.dirty else True

    def save_as(self):
        self.end_edit()
        if not self.pages:
            return False
        first = os.path.basename(self.path) if self.path else "Scan.pdf"
        p = filedialog.asksaveasfilename(parent=self, filetypes=PDF_TYPES, defaultextension=".pdf",
                                         initialfile=first)
        return self.write(p) if p else False

    def write(self, path):
        if self.original and self.original.signed and self.dirty and not messagebox.askokcancel(
                APP, "This PDF has a digital signature. Saving your changes will invalidate it.", parent=self):
            return False
        if self.ocr_total and not messagebox.askokcancel(
                APP, "Text recognition is still running. Pages it hasn't reached yet won't be "
                     "searchable in this save.\n\nSave anyway?", parent=self):
            return False
        self.config(cursor="watch")
        self.update_idletasks()
        try:
            E.save(self.pages, self.original, path)
        except PermissionError:
            messagebox.showerror(APP, "Couldn't write that file. It may be read-only or open in another "
                                      "program. Try Save As with a new name.", parent=self)
            return False
        except Exception as e:
            messagebox.showerror(APP, f"Couldn't save.\n\n{e}", parent=self)
            return False
        finally:
            self.config(cursor="")
        self.path, self.saved = path, self.pages
        self.changed()
        self.say(f"Saved {path}")
        return True

    def ask_print(self):
        self.end_edit()
        self.close_replacer()
        if not self.pages:
            return
        if not all(p.src.can_print for p in self.pages):
            messagebox.showinfo(APP, "The author of this PDF has locked it against printing.", parent=self)
            return
        printwin.PrintDialog(self)

    def quit_app(self):
        if self.confirm_close():
            if self.state() != "iconic":
                self.settings["maximized"] = self.state() == "zoomed"
            self.save_settings()
            self.destroy()

    # ------------------------------------------------------------ page layout and drawing

    @property
    def scale(self):
        """Screen pixels per PDF point."""
        return self.zoom * self.k * 96 / 72

    def relayout(self, anchor=None):
        """Recompute page positions. Keeps `anchor` = (page, x pt, y pt, screen x, screen y) still."""
        gap = int(14 * self.k)
        vw, vh = max(self.cv.winfo_width(), 50), max(self.cv.winfo_height(), 50)
        sizes = [p.size for p in self.pages]
        if self.fit and sizes:
            self.zoom = self.fit_zoom()
        s = self.scale
        self.zoom_var.set({"width": "Fit width", "page": "Fit page"}.get(self.fit) or f"{self.zoom:.0%}")
        self.dim = [(round(w * s), round(h * s)) for w, h in sizes]
        self.full_w = max([vw] + [w + 2 * gap for w, _ in self.dim])
        self.tops, y = [], gap
        for _, h in self.dim:
            self.tops.append(y)
            y += h + gap
        self.full_h = max(y, vh)
        self.cv.configure(scrollregion=(0, 0, self.full_w, self.full_h))
        if anchor and anchor[0] < len(self.pages):
            i, px, py, sx, sy = anchor
            x0, y0 = self.origin(i)
            self.cv.xview_moveto(max(0, x0 + px * s - sx) / self.full_w)
            self.cv.yview_moveto(max(0, y0 + py * s - sy) / self.full_h)
        elif self.fit:      # pages are centered on the sheet, so show its middle
            self.cv.xview_moveto((self.full_w - vw) / 2 / self.full_w)
        self.side.configure(scrollregion=(0, 0, self.tw, max(len(self.pages) * self.th, self.side.winfo_height())))
        self.redraw()

    def fit_zoom(self):
        """Zoom that fits the current page to the window."""
        gap, unit = int(14 * self.k), self.k * 96 / 72
        w, h = self.pages[self.cur].size
        z = (max(self.cv.winfo_width(), 50) - 2 * gap) / (w * unit)
        if self.fit == "page":
            z = min(z, (max(self.cv.winfo_height(), 50) - 2 * gap) / (h * unit))
        return max(.05, min(z, 8))

    def origin(self, i):
        return (self.full_w - self.dim[i][0]) // 2, self.tops[i]

    def redraw(self):
        self.refresh()
        self.refresh_thumbs()

    def refresh_thumbs(self):
        if not self.thumb_job:
            self.thumb_job = self.after_idle(self.draw_thumbs)

    def refresh(self):
        if not self.refresh_job:
            self.refresh_job = self.after_idle(self.draw)

    def drop(self, i):
        self.cv.delete(f"p{i}")
        self.shown.pop(i, None)

    def view_rect(self):
        x, y = self.cv.canvasx(0), self.cv.canvasy(0)
        return x, y, x + self.cv.winfo_width(), y + self.cv.winfo_height()

    def visible(self):
        _, y0, _, y1 = self.view_rect()
        a = max(0, bisect.bisect_right(self.tops, y0) - 1)
        b = bisect.bisect_left(self.tops, y1)
        return range(a, min(b, len(self.pages)))

    def base_image(self, i):
        """(PIL image, x offset, y offset) of the part of page i worth drawing."""
        p, s = self.pages[i], self.scale
        w, h = self.dim[i]
        clip, off = None, (0, 0)
        if w * h > MAX_WHOLE:
            ox, oy = self.origin(i)
            vx0, vy0, vx1, vy1 = self.view_rect()
            step = 400      # snap, so small scrolls reuse the last render
            x0 = max(0, int((vx0 - ox) // step) * step)
            y0 = max(0, int((vy0 - oy) // step) * step)
            x1 = min(w, int((vx1 - ox) // step + 1) * step)
            y1 = min(h, int((vy1 - oy) // step + 1) * step)
            if x1 <= x0 or y1 <= y0:
                return None
            clip, off = (x0 / s, y0 / s, x1 / s, y1 / s), (x0, y0)
        key = (p.src, p.index, p.rot, p.erased, s, clip)
        if key in self.cache:
            self.cache.move_to_end(key)
        elif self.settle_job and (old := next((k for k in reversed(self.cache) if k[:4] == key[:4]), None)):
            return self.stretched(i, old)
        else:
            self.cache[key] = E.render_base(p, s, clip)
            while len(self.cache) > 10:
                self.cache.popitem(last=False)
        return self.cache[key], *off

    def stretched(self, i, old):
        """Like base_image, but made from an earlier drawing at another zoom: a little soft, but
        quick enough to keep up while the window is being resized."""
        img, s, (w, h), (ox, oy) = self.cache[old], self.scale, self.dim[i], self.origin(i)
        vx0, vy0, vx1, vy1 = self.view_rect()
        px, py = (old[5][0], old[5][1]) if old[5] else (0, 0)
        k = old[4] / s          # old pixels per new one
        # Only what's on screen, and only where the old drawing has something to show.
        x0, y0 = (max(0, int(v - o), math.ceil(p * s)) for v, o, p in ((vx0, ox, px), (vy0, oy, py)))
        x1 = min(w, math.ceil(vx1 - ox), int(px * s + img.width / k + .5))
        y1 = min(h, math.ceil(vy1 - oy), int(py * s + img.height / k + .5))
        if x1 <= x0 or y1 <= y0:
            return None
        box = [(x0 - px * s) * k, (y0 - py * s) * k, (x1 - px * s) * k, (y1 - py * s) * k]
        box = max(0, box[0]), max(0, box[1]), min(img.width, box[2]), min(img.height, box[3])
        key = old, x0, y0, x1, y1, s
        if self.quick.get(i, (None,))[0] != key:
            self.quick[i] = key, stretch(img, (x1 - x0, y1 - y0), box)
        return self.quick[i][1], x0, y0

    def marks(self, i):
        """[(box in points, color)] to highlight on page i."""
        out = []
        for n, (pi, idx) in enumerate(self.hits):
            if pi == i:
                out += [(b, (255, 170, 60) if n == self.hit else (255, 240, 120))
                        for b in self.line_boxes(i, idx)]
        if self.tsel:
            a, b = sorted(self.tsel)
            if a[0] <= i <= b[0]:
                n = len(E.words(self.pages[i]))
                lo, hi = a[1] if i == a[0] else 0, b[1] if i == b[0] else n - 1
                out += [(b, (170, 205, 255)) for b in self.line_boxes(i, range(lo, hi + 1))]
        return out

    def line_boxes(self, i, idx):
        ws, boxes, last = E.words(self.pages[i]), [], None
        for n in idx:
            if n >= len(ws):
                break
            x0, y0, x1, y1, _, line, _ = ws[n]
            if line == last:
                b = boxes[-1]
                boxes[-1] = (min(b[0], x0), min(b[1], y0), max(b[2], x1), max(b[3], y1))
            else:
                boxes.append((x0, y0, x1, y1))
            last = line
        return boxes

    def draw(self):
        self.refresh_job = None
        if not self.pages:
            for i in list(self.shown):
                self.drop(i)
            self.cv.delete("handle")
            self.page_var.set("")
            return
        vis, s = self.visible(), self.scale
        for i in [i for i in self.shown if i not in vis]:
            self.drop(i)
        for i in vis:
            got = self.base_image(i)
            if not got:
                self.drop(i)
                continue
            img, dx, dy = got
            p, marks = self.pages[i], self.marks(i)
            hide = self.editor["uid"] if self.editor else None
            x, y = self.origin(i)
            sig = (id(img), dx, dy, s, marks, p.erased, tuple(o.uid for o in p.overlays), p.rot, hide)
            if i in self.shown and self.shown[i][0] == sig:
                _, keep, (wx, wy) = self.shown[i]
                if (wx, wy) != (x, y):
                    self.cv.move(f"p{i}", x - wx, y - wy)
                    self.shown[i] = (sig, keep, (x, y))
                continue
            self.drop(i)
            w, h = self.dim[i]
            tag = f"p{i}"
            for n, shade in ((4, "#d2dadb"), (3, "#c9d2d4"), (2, "#bec9cb")):       # a soft shadow
                self.cv.create_rectangle(x - n + 2, y - n + 4, x + w + n - 2, y + h + n, fill=shade, outline="", tags=tag)
            self.cv.create_rectangle(x - 1, y - 1, x + w, y + h, fill="white", outline="#b3bfc1", tags=tag)
            if marks:
                img = img.copy()
                for (x0, y0, x1, y1), col in marks:
                    box = (max(0, int(x0 * s - dx)), max(0, int(y0 * s - dy)),
                           min(img.width, int(x1 * s - dx) + 1), min(img.height, int(y1 * s - dy) + 1))
                    if box[0] < box[2] and box[1] < box[3]:
                        part = img.crop(box)
                        img.paste(ImageChops.multiply(part, Image.new("RGB", part.size, col)), box)
            keep = [ImageTk.PhotoImage(img), got[0]]
            self.cv.create_image(x + dx, y + dy, image=keep[0], anchor="nw", tags=tag)
            for ov in p.overlays:
                if ov.kind != "ocr" and ov.uid != hide:
                    k = min(s, (MAX_WHOLE / (ov.w * ov.h)) ** .5)
                    x0, y0, *_ = E.view_box(p, ov)
                    o, px, py = E.render_overlay(ov, p.rot, k, (x0 * k, y0 * k))
                    if k < s:
                        o = o.resize((round(o.width * s / k), round(o.height * s / k)))
                        px, py = round(x0 * s), round(y0 * s)
                    im = ImageTk.PhotoImage(o)
                    keep.append(im)
                    self.cv.create_image(x + px, y + py, image=im, anchor="nw",
                                         tags=(tag, f"o{ov.uid}"))
            self.shown[i] = (sig, keep, (x, y))
        self.draw_handles()
        self.cv.tag_raise("editor")
        self.cv.tag_raise("replacer")
        # The page under the upper third of the window is "the current page".
        y = self.cv.canvasy(0) + self.cv.winfo_height() / 3
        cur = max(0, min(bisect.bisect_right(self.tops, y) - 1, len(self.pages) - 1))
        if self.cv.canvasy(0) <= 1:
            cur = 0
        elif self.cv.yview()[1] >= .9999:
            cur = max(cur, vis[-1] if len(vis) else cur)
        if self.pin in vis:
            cur = self.pin
        else:
            self.pin = None
        if cur != self.cur:
            self.cur = cur
            self.show_thumb(cur)
            self.draw_thumbs()
        if self.focused() is not self.page_box:
            self.page_var.set(str(self.cur + 1))

    # ------------------------------------------------------------ thumbnails

    def draw_thumbs(self):
        if self.thumb_job:
            self.after_cancel(self.thumb_job)
            self.thumb_job = None
        c, k = self.side, self.k
        y0 = c.canvasy(0)
        first = max(0, int(y0 // self.th))
        last = min(len(self.pages), int((y0 + c.winfo_height()) // self.th) + 1)
        want = (first, last, self.cur, self.pages)
        if self.thumbs_shown and want[:3] == self.thumbs_shown[:3] and want[3] is self.thumbs_shown[3]:
            return
        self.thumbs_shown = want
        c.delete("all")
        self.thumb_keep = []
        for i in range(first, last):
            p, y = self.pages[i], i * self.th
            key = (p.src, p.index, p.rot, p.erased, tuple(o.uid for o in p.overlays if o.kind != "ocr"))
            if key not in self.thumbs:
                w, h = p.size
                s = min(118 * k / w, 148 * k / h)
                self.thumbs[key] = ImageTk.PhotoImage(E.render_page(p, s))
                while len(self.thumbs) > 200:
                    self.thumbs.popitem(last=False)
            im = self.thumbs[key]
            self.thumb_keep.append(im)
            cx, cy = self.tw // 2, y + int(84 * k)
            w, h = im.width() / 2, im.height() / 2
            on = i == self.cur
            if on:
                back = ImageTk.PhotoImage(T.rounded(self.tw - int(16 * k), self.th - int(6 * k), int(7 * k), T.SOFT))
                self.thumb_keep.append(back)
                c.create_image(cx, y + self.th // 2, image=back)
            c.create_rectangle(cx - w - 1, cy - h - 1, cx + w, cy + h, fill="white",
                               outline=ACCENT if on else "#c3cfd1")
            c.create_image(cx, cy, image=im)
            c.create_text(cx, y + self.th - int(16 * k), text=str(i + 1), fill=T.DEEP if on else DIM,
                          font=("Segoe UI Semibold" if on else "Segoe UI", 9))

    def show_thumb(self, i):
        y0, y1 = self.side.canvasy(0), self.side.canvasy(self.side.winfo_height())
        if i * self.th < y0 or (i + 1) * self.th > y1:
            total = max(len(self.pages) * self.th, 1)
            self.side.yview_moveto(max(0, (i + .5) * self.th - (y1 - y0) / 2) / total)

    def side_wheel(self, e):
        if len(self.pages) * self.th > self.side.winfo_height():
            self.side.yview_scroll(-1 if e.delta > 0 else 1, "units")

    def thumb_at(self, e):
        i = int(self.side.canvasy(e.y) // self.th)
        return i if 0 <= i < len(self.pages) else None

    def thumb_down(self, e):
        self.end_edit()
        self.cv.focus_set()
        self.tdrag = None
        i = self.thumb_at(e)
        if i is not None:
            self.goto(i)
            self.tdrag = [i, e.y, None]

    def thumb_drag(self, e):
        if not self.tdrag or (self.tdrag[2] is None and abs(e.y - self.tdrag[1]) < 8):
            return
        if e.y < 20 or e.y > self.side.winfo_height() - 20:
            self.side.yview_scroll(-1 if e.y < 20 else 1, "units")
        slot = max(0, min(len(self.pages), round(self.side.canvasy(e.y) / self.th)))
        self.tdrag[2] = slot
        self.side.delete("slot")
        self.side.create_line(8, slot * self.th + 1, self.tw - 8, slot * self.th + 1, fill=ACCENT, width=4, tags="slot")

    def thumb_up(self, _):
        d, self.tdrag = self.tdrag, None
        self.side.delete("slot")
        if d and d[2] is not None and d[2] not in (d[0], d[0] + 1):
            self.reorder(d[0], d[2] - (d[2] > d[0]))

    def thumb_menu(self, e):
        i = self.thumb_at(e)
        if i is None:
            return
        self.goto(i)
        m = tk.Menu(self, tearoff=0)
        m.add_command(label="Rotate right", command=lambda: self.rotate(90))
        m.add_command(label="Rotate left", command=lambda: self.rotate(-90))
        m.add_separator()
        m.add_command(label="Move up", command=lambda: self.move_page(-1))
        m.add_command(label="Move down", command=lambda: self.move_page(1))
        m.add_separator()
        m.add_command(label="Delete page", command=self.delete_page)
        m.tk_popup(e.x_root, e.y_root)

    # ------------------------------------------------------------ moving around

    def goto(self, i, y=0):
        if self.pages:
            i = max(0, min(i, len(self.pages) - 1))
            refit = self.fit and self.pages[i].size != self.pages[self.cur].size
            self.pin = self.cur = i     # stays current until the user scrolls
            if refit or (self.fit and self.zoom != self.fit_zoom()):
                self.relayout()
            self.cv.yview_moveto(max(0, self.tops[i] + y * self.scale - 14 * self.k) / self.full_h)
            self.show_thumb(i)
            self.redraw()

    def page_typed(self, _):
        try:
            self.goto(int(self.page_var.get()) - 1)
        except ValueError:
            pass
        self.cv.focus_set()
        self.page_var.set(str(self.cur + 1))

    def wheel(self, e):
        self.pin = None
        self.cv.yview_scroll(int(-e.delta * self.k), "units")

    def arrow(self, dx, dy):
        if self.sel and self.tool is None:
            i, ov = self.sel_index()
            vx, vy = E.to_view(self.pages[i], ov.cx, ov.cy)
            self.move_overlay(i, ov, vx + dx, vy + dy)
        else:
            self.pin = None
            self.cv.yview_scroll(int(dy * 60 * self.k), "units")
            self.cv.xview_scroll(int(dx * 60 * self.k), "units")

    def resized(self, _):
        self.cv.coords("welcome", self.cv.winfo_width() // 2, self.cv.winfo_height() // 2)
        if self.pages:
            self.end_edit()
            if self.settle_job:
                self.after_cancel(self.settle_job)
            self.settle_job = self.after(150, self.settled)
            self.relayout(self.anchor_top())

    def settled(self):
        """The window has stopped changing size: draw the pages sharply."""
        self.settle_job = None
        self.quick.clear()
        self.refresh()

    def anchor_top(self):
        i = self.cur
        return i, 0, (self.cv.canvasy(0) - self.tops[i]) / self.scale, 0, 0

    def anchor_at(self, sx, sy):
        x, y = self.cv.canvasx(sx), self.cv.canvasy(sy)
        i = max(0, bisect.bisect_right(self.tops, y) - 1)
        ox, oy = self.origin(i)
        return i, (x - ox) / self.scale, (y - oy) / self.scale, sx, sy

    def set_zoom(self, z, at=None):
        if self.pages:
            self.end_edit()
            a = self.anchor_at(*(at or (self.cv.winfo_width() // 2, self.cv.winfo_height() // 3)))
            self.fit, self.zoom = None, max(.05, min(z, 8))
            self.relayout(a)

    def step_zoom(self, d, at=None):
        z = [v for v in ZOOMS if (v > self.zoom * 1.01 if d > 0 else v < self.zoom * .99)]
        if z:
            self.set_zoom(z[0] if d > 0 else z[-1], at)

    def zoom_wheel(self, e):
        self.step_zoom(e.delta, (e.x, e.y))
        return "break"

    def set_fit(self, how):
        self.fit = how
        if self.pages:
            self.end_edit()
            i = self.cur
            self.relayout()
            self.goto(i)

    def zoom_typed(self, _):
        t = self.zoom_var.get().strip().lower()
        self.cv.focus_set()
        if t in ("fit width", "fit page"):
            self.set_fit(t[4:])
            return
        try:
            self.set_zoom(float(t.rstrip("% ")) / 100)
        except ValueError:
            self.relayout(self.anchor_top()) if self.pages else None

    # ------------------------------------------------------------ page operations

    def rotate(self, deg):
        self.end_edit()
        if self.editable():
            i, p = self.cur, self.pages[self.cur]
            self.set_page(i, replace(p, rot=(p.rot + deg) % 360), layout=True)
            self.goto(i)

    def reorder(self, a, b):
        self.end_edit()
        if self.editable() and 0 <= b < len(self.pages) and a != b:
            ps = list(self.pages)
            ps.insert(b, ps.pop(a))
            self.commit(ps, layout=True)
            self.goto(b)

    def move_page(self, d):
        self.reorder(self.cur, self.cur + d)

    def delete_page(self):
        self.end_edit()
        if self.editable():
            i = self.cur
            self.commit(self.pages[:i] + self.pages[i + 1:], layout=True)
            self.goto(i)
            self.say(f"Page {i + 1} deleted. Ctrl+Z brings it back.")

    # ------------------------------------------------------------ overlays: selecting and moving

    def sel_index(self):
        for i, p in enumerate(self.pages):
            for o in p.overlays:
                if o.uid == self.sel:
                    return i, o
        return None, None

    def sel_overlay(self):
        return self.sel_index()[1] if self.sel else None

    def swap(self, i, old, new, layout=False):
        """Replace, add (old=None) or remove (new=None) an overlay on page i."""
        p = self.pages[i]
        if old is None:
            ovs = p.overlays + (new,)
        else:
            ovs = tuple(new if o is old else o for o in p.overlays)
        self.sel = new.uid if new else None
        self.set_page(i, replace(p, overlays=tuple(o for o in ovs if o)), layout)

    def move_overlay(self, i, ov, vx, vy, k=1):
        """Put an overlay's center at view point (vx, vy), scaled by k."""
        p = self.pages[i]
        w, h = p.size
        cx, cy = E.to_base(p, max(0, min(vx, w)), max(0, min(vy, h)))
        self.swap(i, ov, E.moved(ov, cx, cy, k))

    def handles(self):
        """{name: (x, y)} on the canvas for the selected overlay, plus its box."""
        i, ov = self.sel_index()
        if not ov or i not in self.shown:
            return None, {}
        s, (ox, oy) = self.scale, self.origin(i)
        x0, y0, x1, y1 = (v * s for v in E.view_box(self.pages[i], ov))
        box = ox + x0, oy + y0, ox + x1, oy + y1
        if ov.kind == "image":
            return box, {"nw": box[:2], "ne": (box[2], box[1]), "sw": (box[0], box[3]), "se": box[2:]}
        if (ov.rot + self.pages[i].rot) % 360 == 0:
            return box, {"wrap": (box[2], (box[1] + box[3]) / 2)}
        return box, {}

    def draw_handles(self):
        self.cv.delete("handle")
        if not self.sel or self.editor:
            return
        box, hs = self.handles()
        if box:
            self.cv.create_rectangle(*box, outline=ACCENT, dash=(4, 3), tags="handle")
            r = 4 * self.k
            for x, y in hs.values():
                self.cv.create_rectangle(x - r, y - r, x + r, y + r, fill="white", outline=ACCENT,
                                         width=2, tags="handle")

    def locate(self, e):
        """(page index, x, y in view points) for a mouse event, or None off the page."""
        x, y = self.cv.canvasx(e.x), self.cv.canvasy(e.y)
        i = bisect.bisect_right(self.tops, y) - 1
        if not self.pages or i < 0:
            return None
        ox, oy = self.origin(i)
        w, h = self.dim[i]
        if ox <= x < ox + w and y < oy + h:
            return i, (x - ox) / self.scale, (y - oy) / self.scale
        return None

    def overlay_at(self, i, x, y):
        for o in reversed(self.pages[i].overlays):
            if o.kind != "ocr":
                x0, y0, x1, y1 = E.view_box(self.pages[i], o)
                if x0 <= x <= x1 and y0 <= y <= y1:
                    return o
        return None

    def handle_at(self, e):
        x, y, r = self.cv.canvasx(e.x), self.cv.canvasy(e.y), 9 * self.k
        for name, (hx, hy) in self.handles()[1].items():
            if abs(x - hx) <= r and abs(y - hy) <= r:
                return name
        return None

    def hover(self, e):
        if self.drag:
            return
        at, cur = self.locate(e), ""
        if self.tool == "text":
            ov = at and self.overlay_at(*at)
            cur = "fleur" if ov and ov.kind == "text" else "xterm" if at else ""
        elif self.sel and (h := self.handle_at(e)):
            cur = {"wrap": "sb_h_double_arrow", "nw": "size_nw_se", "se": "size_nw_se"}.get(h, "size_ne_sw")
        elif at and self.overlay_at(*at):
            cur = "fleur"
        elif at and self.word_at(*at, exact=True) is not None:
            cur = "xterm"
        if self.cv["cursor"] != cur:
            self.cv["cursor"] = cur

    def mouse_down(self, e):
        editing = self.editor is not None
        self.end_edit()
        self.cv.focus_set()
        self.drag = None
        if self.sel and self.tool is None and (h := self.handle_at(e)):
            i, ov = self.sel_index()
            self.drag = dict(kind="wrap" if h == "wrap" else "size", i=i, ov=ov, x=e.x, y=e.y, live=False)
            return
        at = self.locate(e)
        if self.tool == "text":
            exact = bool(e.state & 0x20000)
            ov = at and self.overlay_at(*at)
            if ov and ov.kind == "text" and not exact:
                # Drag it to move it; a plain click opens it for editing.
                self.drag = dict(kind="move", i=at[0], ov=ov, x=e.x, y=e.y, live=False, click=True)
            elif at:
                self.place_text(*at, snapping=not exact)
            return
        ov = at and self.overlay_at(*at)
        old, self.sel, self.tsel = self.sel, ov.uid if ov else None, None
        if ov:
            self.drag = dict(kind="move", i=at[0], ov=ov, x=e.x, y=e.y, live=False)
            self.show_format(ov)
        elif at and not editing:
            n = self.word_at(*at)
            if n is not None:
                self.drag = dict(kind="select", start=(at[0], n), x=e.x, y=e.y, live=False)
        if old != self.sel:
            self.idle_status()
        self.refresh()

    def mouse_drag(self, e):
        d = self.drag
        if not d:
            return
        dx, dy = e.x - d["x"], e.y - d["y"]
        if not d["live"] and abs(dx) + abs(dy) < 4:
            return
        d["live"] = True
        if d["kind"] == "select":
            h = self.cv.winfo_height()
            if e.y < 0 or e.y > h:
                self.pin = None
                self.cv.yview_scroll(int((e.y if e.y < 0 else e.y - h) / 2), "units")
            at = self.locate(e)
            if at and (n := self.word_at(*at)) is not None:
                self.tsel = (d["start"], (at[0], n))
                self.refresh()
            return
        self.cv.delete("ghost")
        i, ov, s = d["i"], d["ov"], self.scale
        ox, oy = self.origin(i)
        x0, y0, x1, y1 = E.view_box(self.pages[i], ov)
        if d["kind"] == "move":
            self.cv.coords(f"o{ov.uid}", ox + round(x0 * s) + dx, oy + round(y0 * s) + dy)
            box = [x0 * s + dx, y0 * s + dy, x1 * s + dx, y1 * s + dy]
        elif d["kind"] == "wrap":
            d["wrap"] = max(20, x1 - x0 + dx / s)
            box = [x0 * s, y0 * s, (x0 + d["wrap"]) * s, y1 * s]
        else:
            # The corner opposite the one being dragged stays put.
            sx, sy = self.cv.canvasx(d["x"]) - ox, self.cv.canvasy(d["y"]) - oy
            fx = x1 if abs(sx - x0 * s) < abs(sx - x1 * s) else x0
            fy = y1 if abs(sy - y0 * s) < abs(sy - y1 * s) else y0
            gx, gy = x0 + x1 - fx, y0 + y1 - fy
            k = max(((gx + dx / s) - fx) / (gx - fx), ((gy + dy / s) - fy) / (gy - fy))
            k = d["k"] = max(k, 10 / max(x1 - x0, y1 - y0))
            nx, ny = fx + (gx - fx) * k, fy + (gy - fy) * k
            d["c"] = (fx + nx) / 2, (fy + ny) / 2
            box = [fx * s, fy * s, nx * s, ny * s]
        self.cv.delete("handle")
        self.cv.create_rectangle(ox + box[0], oy + box[1], ox + box[2], oy + box[3], outline=ACCENT,
                                 dash=(4, 3), width=2, tags="ghost")

    def mouse_up(self, e):
        d, self.drag = self.drag, None
        self.cv.delete("ghost")
        if d and not d["live"] and d.get("click"):
            self.edit_overlay(d["i"], d["ov"])
            return
        if not d or not d["live"] or d["kind"] == "select":
            return
        if not self.editable():
            return
        i, ov, s = d["i"], d["ov"], self.scale
        if d["kind"] == "move":
            vx, vy = E.to_view(self.pages[i], ov.cx, ov.cy)
            self.move_overlay(i, ov, vx + (e.x - d["x"]) / s, vy + (e.y - d["y"]) / s)
            if self.tool == "text":     # still adding text, so nothing stays selected
                self.sel = None
                self.refresh()
        elif d["kind"] == "size":
            self.move_overlay(i, ov, *d["c"], d["k"])
        else:
            self.retext(i, ov, wrap=d["wrap"] - 2 * E.PAD)

    def double_click(self, e):
        if self.tool == "text":
            return
        at = self.locate(e)
        ov = at and self.overlay_at(*at)
        self.drag = None
        if ov and ov.kind == "text":
            self.edit_overlay(at[0], ov)
        elif at and not ov and (n := self.word_at(*at, exact=True)) is not None:
            self.tsel = ((at[0], n), (at[0], n))
            self.idle_status()
            self.refresh()

    def delete_selected(self):
        i, ov = self.sel_index() if self.sel else (None, None)
        if ov and self.editable():
            self.swap(i, ov, None)

    def escape(self):
        self.end_edit()
        self.set_tool(None)
        self.sel = self.tsel = None
        self.clear_find()
        self.idle_status()

    # ------------------------------------------------------------ text

    def set_tool(self, tool):
        self.tool = tool
        self.b["text"].set(on=tool == "text")
        self.cv["cursor"] = ""
        self.idle_status()

    def toggle_text(self):
        self.end_edit()
        if self.tool:
            self.set_tool(None)
        elif self.editable():
            self.sel, self.picked = None, False
            self.set_tool("text")
            self.refresh()

    def place_text(self, i, x, y, snapping=True):
        """Start typing at a click, lined up with and styled like what's around it."""
        spot = None
        if snapping:
            try:
                spot = snap.find(self.pages[i], x, y)
            except Exception:       # never let a strange page stop someone from typing
                self.log(traceback.format_exc())
        extra, picked = {}, self.picked
        if spot and spot.props and not picked:
            p = spot.props
            self.show_format(p)
            extra = dict(whole=True, track=p.get("track"), family=p["family"])
        else:
            self.settings.update(self.mine)
            self.sync_format()
        size = self.settings["size"]
        base = spot.base if spot and spot.base is not None else None
        if spot:
            x = spot.x - E.PAD
        self.start_edit(i, x, y - size * .6, base=base, extra=extra)
        where = {"line": "On the line", "after": "Lined up with the text", "below": "Under the text"}.get(
            spot.why if spot else "", "")
        name = self.settings["family"].split(" (from")[0]
        if where or extra:
            look = f"{'matching' if where else 'Matching'} {name} {size:g}" if extra else ""
            self.say(", ".join(t for t in (where, look) if t) + ". Type your text, then press Ctrl+Enter or click elsewhere.", 0)

    def text_props(self):
        s = self.settings
        rgb = tuple(int(s["color"][n:n + 2], 16) / 255 for n in (1, 3, 5))
        return dict(family=s["family"], size=s["size"], bold=s["bold"], italic=s["italic"], color=rgb)

    def show_format(self, what):
        """Make the format controls reflect some text: an overlay or its props."""
        p = what if isinstance(what, dict) else what.props if what.kind == "text" else None
        if p:
            self.settings.update(family=p["family"], size=p["size"], bold=p["bold"], italic=p["italic"],
                                 color="#%02x%02x%02x" % tuple(round(c * 255) for c in p["color"]))
            self.sync_format()

    def sync_format(self):
        s = self.settings
        self.family.set(s["family"])
        self.size.set(f"{s['size']:g}")
        self.bold.set(on=s["bold"])
        self.italic.set(on=s["italic"])
        self.swatch.configure(bg=s["color"])

    def format_changed(self, _=None):
        try:
            size = max(2.0, min(float(self.size.get()), 500))
        except ValueError:
            size = self.settings["size"]
        self.settings.update(size=size, family=self.family.get())
        self.apply_format()

    def size_left(self, _):
        if self.size.get() != f"{self.settings['size']:g}":
            self.format_changed()

    def toggle_style(self, name):
        self.settings[name] = not self.settings[name]
        self.apply_format()

    def pick_color(self, _):
        c = colorchooser.askcolor(self.settings["color"], parent=self, title="Text color")[1]
        if c:
            self.settings["color"] = c
            self.apply_format()

    def apply_format(self):
        self.sync_format()
        self.mine = {k: self.settings[k] for k in LOOK}
        self.picked = self.tool == "text"       # chosen while filling things in: use it from here on
        if self.editor:
            self.style_editor()
            self.editor["box"].focus_set()
            return
        i, ov = self.sel_index() if self.sel else (None, None)
        if ov and ov.kind == "text":
            new = self.text_props()
            if any(ov.props[k] != v for k, v in new.items()) and self.editable():
                self.retext(i, ov, **new)

    def retext(self, i, ov, **changes):
        p = dict(ov.props, **changes)
        if p["family"] != ov.props["family"]:
            p.pop("track", None)
            p.pop("xs", None)
        if p["color"] != ov.props["color"]:     # a color picked by hand replaces a link's blue
            p.pop("plain", None)
            p["marks"] = tuple(k for k in p.get("marks") or () if k[2] != "tint")
        text = p.pop("text")
        self.swap(i, ov, E.make_text(text, *E.text_origin(ov), ov.rot, p))

    def edit_overlay(self, i, ov):
        if not self.editable():
            return
        self.show_format(ov)
        # Typing happens upright on screen, at the top-left of where the text sits now.
        x0, y0, *_ = E.view_box(self.pages[i], ov)
        self.start_edit(i, x0, y0, ov)

    def start_edit(self, i, x, y, ov=None, base=None, extra=None):
        s, (ox, oy) = self.scale, self.origin(i)
        box = tk.Text(self.cv, bd=0, highlightthickness=1, highlightcolor=ACCENT, highlightbackground=ACCENT,
                      wrap="none", undo=True, padx=max(0, round(E.PAD * s) - 1), pady=0, spacing1=0)
        # App shortcuts first, so Ctrl+T and friends don't also edit the text.
        box.bindtags((str(box), ".", "Text", "all"))
        if ov:
            box.insert("1.0", ov.props["text"])
        win = self.cv.create_window(ox + x * s, oy + y * s, window=box, anchor="nw", tags="editor")
        grip = tk.Canvas(self.cv, width=T.px(12), height=10, bg=ACCENT, highlightthickness=0, cursor="fleur")
        Tip(grip, "Drag to move this text")
        grip.bind("<ButtonPress-1>", self.grip_down)
        grip.bind("<B1-Motion>", self.grip_drag)
        hold = self.cv.create_window(0, 0, window=grip, anchor="ne", tags="editor")
        self.editor = dict(grip=grip, hold=hold, moved=(0, 0), box=box, win=win, i=i, x=x, y=y, ov=ov, uid=ov.uid if ov else None,
                           wrap=ov.props.get("wrap") if ov else None, base=base,
                           extra=extra if extra is not None else dict(ov.props) if ov else {})
        box.bind("<KeyRelease>", lambda e: self.fit_editor())
        box.bind("<<Paste>>", lambda e: self.after_idle(self.fit_editor))
        for keys in ("<Control-Return>", "<Control-KP_Enter>"):
            box.bind(keys, lambda e: (self.end_edit(), "break")[1])
        # Esc finishes the text; with nothing typed, it leaves Add text as well.
        box.bind("<Escape>", lambda e: (self.end_edit() if box.get("1.0", "end").strip() else self.escape(), "break")[1])
        self.style_editor()
        box.focus_set()
        self.say("Type your text, then press Ctrl+Enter or click elsewhere.", 0)
        self.refresh()

    def style_editor(self):
        s, ed = self.settings, self.editor
        style = " ".join(n for n in ("bold", "italic") if s[n]) or "normal"
        face = E.get_font(s["family"], s["bold"], s["italic"])
        family = face.tk or s["family"]
        if face.tk and "bold" in s["family"].lower():
            style = "bold"
        if ed["base"] is not None:      # changing the size keeps the letters on their line
            ed["y"] = ed["base"] - E.PAD - face.ascender * s["size"]
        # Keep pale text readable while typing.
        light = sum(int(s["color"][n:n + 2], 16) for n in (1, 3, 5)) > 600
        ed["box"].configure(font=(family, -max(1, round(s["size"] * self.scale)), style),
                            fg=s["color"], insertbackground="white" if light else "black",
                            bg="#4a4e55" if light else "white")
        self.place_editor()
        self.fit_editor()

    def place_editor(self):
        ed, (ox, oy) = self.editor, self.origin(self.editor["i"])
        for n in ("win", "hold"):
            self.cv.coords(ed[n], ox + ed["x"] * self.scale, oy + ed["y"] * self.scale)

    def grip_down(self, e):
        self.editor["from"] = e.x_root, e.y_root

    def grip_drag(self, e):
        """Move the text being typed."""
        ed, (w, h) = self.editor, self.pages[self.editor["i"]].size
        x, y = (max(0, min(ed[k] + (now - was) / self.scale, top - 10))
                for k, now, was, top in (("x", e.x_root, ed["from"][0], w), ("y", e.y_root, ed["from"][1], h)))
        dx, dy = x - ed["x"], y - ed["y"]
        ed["from"] = ed["from"][0] + dx * self.scale, ed["from"][1] + dy * self.scale
        ed.update(x=x, y=y, moved=(ed["moved"][0] + dx, ed["moved"][1] + dy))
        if ed["base"] is not None:
            ed["base"] += dy
        self.place_editor()

    def fit_editor(self):
        ed = self.editor
        if not ed:
            return
        s, p = self.scale, self.edit_props(ed)
        text = ed["box"].get("1.0", "end-1c")
        font = E.get_face(p, text)
        lines = E.wrap_lines(text, font, p["size"], ed["wrap"])
        w = ed["wrap"] or max([font.text_length(t, p["size"]) for t in lines] + [p["size"] * 2]) + p["size"]
        h = len(lines) * (font.ascender - font.descender) * p["size"]
        ed["box"].configure(wrap="word" if ed["wrap"] else "none")
        high = int((h + 2 * E.PAD) * s) + 4
        self.cv.itemconfigure(ed["win"], width=int((w + 2 * E.PAD) * s) + 4, height=high)
        self.cv.itemconfigure(ed["hold"], height=high)
        ed["grip"].delete("all")
        n, d = T.px(6), max(1, T.px(1))
        for y in range(high // 2 - n, high // 2 + n + 1, n):
            for x in (T.px(4), T.px(8)):
                ed["grip"].create_rectangle(x - d, y - d, x + d, y + d, fill="white", width=0)

    def edit_props(self, ed):
        """Props for what's being typed: the toolbar's, plus the matched font's spacing."""
        p, x = dict(self.text_props(), wrap=ed["wrap"]), ed["extra"]
        if x.get("family") == p["family"]:
            p.update({k: x[k] for k in ("track", "whole") if x.get(k)})
        return p

    def end_edit(self):
        """Finish typing, if we are, and turn it into an overlay."""
        ed, before = self.editor, len(self.undo_stack)
        self.finish_edit()
        if ed and ed["ov"] and any(ed["moved"]) and (ov := self.sel_overlay()):
            i = ed["i"]
            vx, vy = E.to_view(self.pages[i], ov.cx, ov.cy)
            self.move_overlay(i, ov, vx + ed["moved"][0], vy + ed["moved"][1])
            del self.undo_stack[before + 1:]        # edited and moved: one step to undo
        if ed and self.tool == "text":      # on to the next spot, so later choices don't change this one
            self.sel = None
            self.refresh()

    def finish_edit(self):
        self.close_replacer()
        ed = self.editor
        if not ed:
            return
        self.editor = None
        text = ed["box"].get("1.0", "end-1c").rstrip()
        self.cv.delete(ed["win"], ed["hold"])
        ed["box"].destroy()
        ed["grip"].destroy()
        self.cv.focus_set()
        i, old = ed["i"], ed["ov"]
        props = self.edit_props(ed)
        if old and old.props.get("marks"):
            props["marks"] = links.remap(old.props["marks"], old.props["text"], text)
            if "plain" in old.props and props["color"] == old.props["color"]:
                props["plain"] = old.props["plain"]
        if old and text == old.props["text"] and all(
                old.props.get(k) == v for k, v in props.items()):
            self.sel = old.uid
        elif text.strip():
            p = self.pages[i]
            again = retype.OverlayTarget(p, old) if old else None
            if again and (again.first or old in retype.inline) and "\n" not in text and all(
                    old.props.get(k) == v for k, v in props.items() if k != "marks"):
                text = " ".join(text.split())
                page, new = again.apply(text, "" if again.implied else again.preview(text))     # the rest of the line moves to fit
                self.sel = new.uid if new else None
                self.set_page(i, page)
                self.idle_status()
                return
            if old:
                new = E.make_text(text, *E.text_origin(old), old.rot, props)
            else:
                new = E.make_text(text, *E.to_base(p, ed["x"], ed["y"]), -p.rot % 360, props)
            self.swap(i, old, new)
        elif old:
            self.swap(i, old, None)
        self.idle_status()
        self.refresh()

    # ------------------------------------------------------------ replacing text already on the page

    def page_menu(self, e):
        self.end_edit()
        at = self.locate(e)
        if not at:
            return
        m = tk.Menu(self, tearoff=0)
        self.add_link_item(m, *at)
        n = None if self.overlay_at(*at) else self.word_at(*at, exact=True)
        if n is not None:
            here = (at[0], n)
            if not self.tsel or not min(self.tsel) <= here <= max(self.tsel):
                self.sel, self.tsel = None, (here, here)
                self.refresh()
            if m.index("end") is not None:
                m.add_separator()
            m.add_command(label="Replace text…", command=self.start_replace)
            m.add_command(label="Copy", command=self.copy)
        if m.index("end") is not None:
            m.tk_popup(e.x_root, e.y_root)

    def add_link_item(self, m, i, x, y):
        """Menu item to follow the link under a point. It shows where the link really goes."""
        to = E.link_at(self.pages[i], x, y)
        if to is None:
            return
        if isinstance(to, int):
            src = self.pages[i].src
            n = next((n for n, p in enumerate(self.pages) if p.src is src and p.index == to), None)
            if n is None:
                m.add_command(label="Links to a page that was removed", state="disabled")
            else:
                m.add_command(label=f"Go to page {n + 1}", command=lambda: self.goto(n))
            return
        to = links.clean("".join(c for c in to if c.isprintable()))
        short = to if len(to) <= 90 else to[:87] + "…"
        # Only web, email and phone links: others can start programs or open files.
        if to.split(":")[0].lower() in ("http", "https", "mailto", "tel"):
            m.add_command(label=f"Open {short}", command=lambda: self.open_link(to))
        else:
            m.add_command(label=f"Can't open this kind of link{': ' + short if to else ''}", state="disabled")

    def open_link(self, uri):
        try:
            os.startfile(uri)
        except OSError:
            self.say("Windows has no app set up to open that link.")

    def start_replace(self):
        if self.tool:
            self.set_tool(None)
        self.end_edit()
        if not self.editable():
            return
        ov = self.sel_overlay()
        if ov and ov.kind == "text":
            i = self.sel_index()[0]
            if "\n" not in ov.props["text"] and not ov.props.get("wrap"):
                x0, y0, x1, y1 = E.view_box(self.pages[i], ov)
                self.ask_replacement(retype.OverlayTarget(self.pages[i], ov), i, (x0, y0, x1, y1), (x0, y0, x1, y1))
            else:
                self.edit_overlay(i, ov)
            return
        if not self.tsel:
            self.say("Double-click the word to change, or drag across several, then choose Replace text.")
            return
        a, b = sorted(self.tsel)
        if a[0] != b[0]:
            self.say("Select words on a single line, then choose Replace text.")
            return
        self.config(cursor="watch")
        self.update_idletasks()
        try:
            t = retype.target(self.pages[a[0]], range(a[1], b[1] + 1))
            t.note(t.text)
        except E.PdfError as e:
            messagebox.showinfo(APP, str(e), parent=self)
            return
        finally:
            self.config(cursor="")
        boxes = self.line_boxes(a[0], range(a[1], b[1] + 1))
        self.ask_replacement(t, a[0], boxes[0], boxes[-1])

    def ask_replacement(self, t, i, top, low):
        """The little panel by the words: new text, and the address they link to, if any."""
        s = self.scale
        ox, oy = self.origin(i)
        f = tk.Frame(self.cv, bg=BAR, padx=T.px(12), pady=T.px(10), highlightthickness=1, highlightbackground=ACCENT)
        var = tk.StringVar(value=t.text)
        box = ttk.Entry(f, textvariable=var, font=("Segoe UI", 11), width=max(24, min(len(t.text) + 6, 60)))
        box.grid(row=0, column=0, padx=(0, 8))
        go = T.button(f, "Replace", self.do_replace, primary=True)
        go.grid(row=0, column=1)
        note = tk.Label(f, bg="white", fg=DIM, font=("Segoe UI", 9), anchor="w", justify="left",
                        wraplength=int(380 * self.k))
        note.grid(row=3, column=0, columnspan=2, sticky="w", pady=(6, 0))
        look = tk.BooleanVar(value=t.look)
        row = tk.Frame(f, bg="white")
        row.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        ttk.Checkbutton(f, text="Underlined link", variable=look).grid(row=2, column=0, columnspan=2, sticky="w", pady=(4, 0))
        tk.Label(row, text="Links to", bg="white", fg=INK, font=("Segoe UI", 9)).pack(side="left", padx=(0, 8))
        uri = tk.StringVar(value=t.link)
        where = ttk.Entry(row, textvariable=uri, font=("Segoe UI", 9))
        where.pack(side="left", fill="x", expand=True)
        where.bind("<Return>", lambda e: self.do_replace())
        where.bind("<Escape>", lambda e: (self.close_replacer(), "break")[1])
        guess = [t.link]

        def show(*_):
            blank = not var.get().strip()
            go.configure(text="Remove" if blank else "Replace")
            note.configure(text="Leave this blank to remove the text." if blank else t.note(var.get()))
            # The address follows the words until someone edits it by hand.
            if uri.get() == guess[0]:
                guess[0] = t.preview(" ".join(var.get().split()))
                uri.set(guess[0])
        var.trace_add("write", show)
        uri.trace_add("write", lambda *_: note.configure(     # clears a complaint about the address
            text=t.note(var.get()) if var.get().strip() else note.cget("text")))
        show()
        win = self.cv.create_window(0, 0, window=f, anchor="nw", tags="replacer")

        # Just under the word, or above it when there's no room, and always on screen.
        f.update_idletasks()
        vx0, vy0, vx1, vy1 = self.view_rect()
        x = max(vx0 + 6, min(ox + top[0] * s, vx1 - f.winfo_reqwidth() - 6))
        y = oy + low[3] * s + 6
        if y + f.winfo_reqheight() > vy1:
            y = oy + top[1] * s - f.winfo_reqheight() - 6
        self.cv.coords(win, x, max(vy0 + 6, min(y, vy1 - f.winfo_reqheight() - 6)))
        self.replacer = dict(frame=f, win=win, var=var, target=t, i=i, box=box, note=note, uri=uri, look=look)
        box.bind("<Return>", lambda e: self.do_replace())
        box.bind("<Escape>", lambda e: (self.close_replacer(), "break")[1])
        box.focus_set()
        box.select_range(0, "end")
        box.icursor("end")

    def close_replacer(self):
        r, self.replacer = self.replacer, None
        if r:
            self.cv.delete(r["win"])
            r["frame"].destroy()
            self.cv.focus_set()

    def do_replace(self):
        r = self.replacer
        new = " ".join(r["var"].get().split())
        uri, look = links.clean(r["uri"].get()), r["look"].get()
        if new and look and not uri and (r["target"].implied or not r["target"].look):
            r["note"].configure(text="Type the web or email address it should open.")
            return
        if new and uri != r["target"].link and not links.usable(uri):
            r["note"].configure(text="That doesn't look like a web or email address.")
            return
        self.close_replacer()
        t, i = r["target"], r["i"]
        if not new:
            if self.pages[i] is t.page:
                self.sel = self.tsel = None
                self.clear_find()
                self.set_page(i, t.remove())
                self.say("Removed. " + ("The rest of the line couldn't be moved cleanly, so it stays put. "
                                        if t.stuck else "") + "Ctrl+Z to undo.")
            return
        same = new == t.text and look == t.look and uri == ("" if t.implied else t.link)
        if same or self.pages[i] is not t.page:
            return
        t.look = look
        page, ov = t.apply(new, uri)
        self.tsel = None
        self.clear_find()
        self.sel = ov.uid if ov else None
        self.set_page(i, page)
        if ov:
            self.show_format(ov)
        if ov and not t.fits(ov):
            self.say("Replaced, but the line now runs off the page. Try a smaller size, or Ctrl+Z.", 9000)
        elif new == t.text:
            self.say((f"This now links to {uri}." if uri else "The link is gone.")
                     + " Ctrl+Z to undo.")
        else:
            self.say("Replaced" + (f", and it now links to {uri}" if uri and (t.implied or uri != t.link) else
                                   ", and the link is gone" if uri == "" and not t.implied else "")
                     + ". Drag to adjust it, or Ctrl+Z to undo.")

    # ------------------------------------------------------------ images

    def ask_image(self):
        self.end_edit()
        if self.editable():
            p = filedialog.askopenfilename(parent=self, filetypes=IMAGE_TYPES + [("All files", "*.*")])
            if p:
                self.add_image(p)

    def add_image(self, source):
        i, p = self.cur, self.pages[self.cur]
        w, h = p.size
        # Center it in the part of the page that's on screen.
        x0, y0, x1, y1 = self.view_rect()
        (ox, oy), s = self.origin(i), self.scale
        vx = (max(x0, ox) + min(x1, ox + w * s)) / 2 - ox
        vy = (max(y0, oy) + min(y1, oy + h * s)) / 2 - oy
        try:
            ov = E.make_image(source, *E.to_base(p, vx / s, vy / s), w * .5, h * .5, -p.rot % 360)
        except Exception as e:
            messagebox.showerror(APP, f"Couldn't use that image.\n\n{e}", parent=self)
            return
        self.set_tool(None)
        self.swap(i, None, ov)

    def paste(self):
        if not self.pages:
            return
        got = ImageGrab.grabclipboard()
        if isinstance(got, list):
            got = next((f for f in got if f.lower().endswith(
                (".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff", ".webp"))), None)
        if got is not None:
            if self.editable():
                self.add_image(got)
            return
        try:
            text = self.clipboard_get()
        except tk.TclError:
            return
        if text.strip() and self.editable():
            p = self.pages[self.cur]
            a = self.anchor_at(self.cv.winfo_width() // 2, self.cv.winfo_height() // 3)
            w, h = p.size
            props = dict(self.text_props(), wrap=None)
            ov = E.make_text(text.replace("\r", "").rstrip(), 0, 0, 0, props)
            if ov.w > w * .8:
                props["wrap"] = w * .8
            y = max(20, min(a[2] if a[0] == self.cur else 20, h - 40))
            x = max(10, (w - min(ov.w, w * .8)) / 2)
            self.swap(self.cur, None, E.make_text(text.replace("\r", "").rstrip(), *E.to_base(p, x, y),
                                                  -p.rot % 360, props))

    # ------------------------------------------------------------ selecting and finding text

    def word_at(self, i, x, y, exact=False):
        best, bd = None, 1e9
        for n, (x0, y0, x1, y1, *_) in enumerate(E.words(self.pages[i])):
            dx, dy = max(x0 - x, 0, x - x1), max(y0 - y, 0, y - y1)
            if dx + dy == 0:
                return n
            if dx + dy * 4 < bd:
                best, bd = n, dx + dy * 4
        return None if exact else best

    def select_all(self):
        if self.pages and (n := len(E.words(self.pages[self.cur]))):
            self.tsel = ((self.cur, 0), (self.cur, n - 1))
            self.refresh()

    def copy(self):
        if not self.tsel:
            return
        a, b = sorted(self.tsel)
        out, last = "", None
        for i in range(a[0], b[0] + 1):
            ws = E.words(self.pages[i])
            for n in range(a[1] if i == a[0] else 0, (b[1] if i == b[0] else len(ws) - 1) + 1):
                line = (i, ws[n][6])
                out += ("" if last is None else " " if line == last else "\n") + ws[n][4]
                last = line
        self.clipboard_clear()
        self.clipboard_append(out)
        self.say("Copied.", 2000)

    def focus_find(self):
        self.end_edit()
        self.find_box.focus_set()
        self.find_box.select_range(0, "end")

    def clear_find(self):
        self.hits, self.hit = [], -1
        self.find_info.configure(text="")
        self.refresh()

    def find_next(self, d):
        needle = self.find_var.get().strip()
        if not needle or not self.pages:
            return
        if not self.hits:
            self.hits = [(i, h) for i, p in enumerate(self.pages) for h in E.find(p, needle)]
            if not self.hits:
                scans = any(not E.has_text(p) for p in self.pages)
                self.find_info.configure(text="No matches")
                self.say("Some pages are scans without recognized text. Run OCR to search them." if scans else "")
                return
            later = [n for n, (i, _) in enumerate(self.hits) if i >= self.cur]
            self.hit = (later[0] if later else 0) if d > 0 else (later[0] - 1 if later else -1) % len(self.hits)
        else:
            self.hit = (self.hit + d) % len(self.hits)
        i, idx = self.hits[self.hit]
        self.find_info.configure(text=f"{self.hit + 1} of {len(self.hits)}")
        self.goto(i, max(0, E.words(self.pages[i])[idx[0]][1] - self.cv.winfo_height() / self.scale / 3))

    # ------------------------------------------------------------ OCR

    def ocr_button(self):
        if self.pages:
            m = tk.Menu(self, tearoff=0)
            m.add_command(label="Recognize text on this page", command=lambda: self.start_ocr(False))
            m.add_command(label="Recognize text on all pages", command=lambda: self.start_ocr(True))
            b = self.b["ocr"]
            m.tk_popup(b.winfo_rootx(), b.winfo_rooty() + b.winfo_height())

    def start_ocr(self, every):
        self.end_edit()
        if not self.editable():
            return
        if not E.find_tesseract():
            messagebox.showerror(APP, "Tesseract OCR isn't installed on this PC.", parent=self)
            return
        if every:
            todo = [p for p in self.pages if not E.has_text(p)]
            if not todo:
                self.say("Every page already has text you can search and copy.")
                return
        else:
            p = self.pages[self.cur]
            if len("".join(p.src.doc[p.index].get_text().split())) > 15:
                self.say("This page already has text you can search and copy.")
                return
            todo = [p]
        self.queue_ocr(todo)

    def queue_ocr(self, pages):
        for p in pages:
            if p.uid not in self.ocr_pending:
                self.ocr_pending[p.uid] = p
                self.ocr_total += 1
                self.jobs.put(p.uid)
        self.idle_status()

    def ocr_worker(self):
        """Asks the UI thread for each page's image, since only that thread may use the PDF library."""
        while True:
            uid = self.jobs.get()
            reply = queue.Queue()
            self.inbox.put(("render", uid, reply))
            got = reply.get()
            if got is None:
                self.inbox.put(("ocr", uid, None, None, None))
                continue
            page, img, dpi = got
            try:
                self.inbox.put(("ocr", uid, page, E.run_tesseract(img, dpi), None))
            except Exception as e:
                self.inbox.put(("ocr", uid, page, None, e))

    def poll(self):
        try:
            while True:
                kind, *a = self.inbox.get_nowait()
                getattr(self, "on_" + kind)(*a)
        except queue.Empty:
            pass
        finally:
            self.after(60, self.poll)

    def on_render(self, uid, reply):
        page = next((p for p in self.pages if p.uid == uid), None) if uid in self.ocr_pending else None
        try:
            reply.put((page, *E.ocr_image(page)) if page else None)
        except Exception:
            reply.put(None)
            raise

    def on_ocr(self, uid, page, data, error):
        self.ocr_done += 1
        wanted = self.ocr_pending.pop(uid, None)
        if data and wanted:
            layer = E.ocr_overlay(page, data)
            # Applies to every undo state too: recognizing text isn't something to step back through.
            seen = {}

            def add(pages):
                if id(pages) not in seen:
                    seen[id(pages)] = tuple(E.with_ocr(p, layer) if p.uid == uid else p for p in pages) \
                        if any(p.uid == uid for p in pages) else pages
                return seen[id(pages)]
            self.undo_stack[:] = [add(s) for s in self.undo_stack]
            self.redo_stack[:] = [add(s) for s in self.redo_stack]
            self.pages = add(self.pages)
        if self.ocr_done >= self.ocr_total:
            n, self.ocr_total, self.ocr_done = self.ocr_total, 0, 0
            finished = f"Text recognized on {n} page{'s' * (n != 1)}. You can search and copy it now."
        else:
            finished = None
        if data and wanted:
            self.changed()
        if finished and not error and not self.editor:
            self.say(finished)
        if error:
            messagebox.showerror(APP, str(error), parent=self)

    # ------------------------------------------------------------ scanning

    def ask_add_page(self):
        self.end_edit()
        if not self.pages or self.editable():
            AddPageDialog(self)

    def spot(self, where):
        """Index for new pages: 'before' or 'after' the current page, or at the 'end'."""
        return {"before": self.cur, "after": self.cur + 1}.get(where, len(self.pages)) if self.pages else 0

    def insert_pages(self, new, where):
        at = self.spot(where)
        self.commit(self.pages[:at] + tuple(new) + self.pages[at:], layout=True)
        self.goto(at)
        n = len(new)
        self.say(f"Added {n} page{'s' * (n != 1)}, starting at page {at + 1}.")
        return at + 1

    def open_scan(self, where="end"):
        self.end_edit()
        if self.pages and not self.editable():
            return
        if self.scan_win and self.scan_win.winfo_exists():
            self.scan_win.where.set(where)
            self.scan_win.lift()
            return
        self.scan_win = ScanWindow(self, where)

    def add_scan(self, img, dpi, where):
        page = E.page_from_image(img, dpi)
        n = self.insert_pages([page], where)
        if self.settings["auto_ocr"] and E.find_tesseract():
            self.queue_ocr([page])
        return n

    def on_scanners(self, found, error):
        if self.scan_win and self.scan_win.winfo_exists():
            self.scan_win.found(found, error)

    def on_scanned(self, img, dpi, error, where):
        win = self.scan_win if self.scan_win and self.scan_win.winfo_exists() else None
        if error:
            messagebox.showerror(APP, str(error), parent=win or self)
            if win:
                win.ready("Nothing was added.")
            return
        self.end_edit()
        n = self.add_scan(img, dpi, where)
        if win:
            if win.where.get() == "before":     # so the pages that follow stay in order
                win.where.set("after")
            win.ready(f"Page {n} added. Scan another page?", again=True)


class Question(T.Dialog):
    """A dialog that hands back an answer."""
    choice = None

    def pick(self, value):
        self.choice = value
        self.destroy()

    def ask(self):
        self.wait_window()
        return self.choice


class DropDialog(Question):
    """A PDF was dropped while another is open."""

    def __init__(self, app, files):
        super().__init__(app, APP)
        name = os.path.basename(files[0])
        name = name if len(name) < 50 else name[:46] + "…"
        many = len(files) > 1
        T.label(self.body, f"{len(files)} PDFs dropped" if many else name, font=T.HEAD).pack(anchor="w")
        T.label(self.body, "Add to the end of the open document, or open separately?",
                dim=True).pack(anchor="w", pady=(T.px(4), 0))
        self.buttons(("Append", lambda: self.pick("append")),
                     ("Open in new windows" if many else "Open in new window", lambda: self.pick("window")),
                     ("Cancel", lambda: self.pick(None)))
        self.bind("<Return>", lambda e: self.pick("append"))
        self.show(180)


class PasswordDialog(Question):
    def __init__(self, app, name, again):
        super().__init__(app, "Password")
        T.label(self.body, name if len(name) < 50 else name[:46] + "…", font=T.HEAD).pack(anchor="w")
        T.label(self.body, "That password didn't work. Try again." if again else "This PDF needs a password to open.",
                dim=True).pack(anchor="w", pady=(T.px(4), T.px(10)))
        self.box = ttk.Entry(self.body, show="•", width=40, font=T.UI)
        self.box.pack(fill="x")
        self.buttons(("Open", lambda: self.pick(self.box.get())), ("Cancel", self.destroy))
        self.bind("<Return>", lambda e: self.pick(self.box.get()))
        self.show(180)
        self.box.focus_set()


class AddPageDialog(T.Dialog):
    """Where from, and where to."""

    def __init__(self, app):
        super().__init__(app, "Add page")
        self.got, ui = None, T.UI
        self.source = tk.StringVar(value="scanner")
        self.where = tk.StringVar(value="after" if app.pages else "end")
        self.range = tk.StringVar(value="All")

        def title(text, top=0):
            T.label(self.body, text, font=T.HEAD).pack(anchor="w", pady=(T.px(top), T.px(2)))

        def radio(text, var, value, cmd=None):
            ttk.Radiobutton(self.body, text=text, variable=var, value=value, command=cmd or "").pack(anchor="w")

        title("Add from")
        radio("The scanner", self.source, "scanner", self.sync)
        radio("Another document (PDF or picture)", self.source, "file", self.picked_file)
        f = self.file_row = tk.Frame(self.body, bg=BAR)
        f.pack(anchor="w", padx=(T.px(24), 0))
        self.file_name = tk.Label(f, bg=BAR, fg=DIM, font=ui, anchor="w")
        self.file_name.grid(row=0, column=0, columnspan=3, sticky="w")
        self.pages_label = tk.Label(f, text="Pages", bg=BAR, fg=INK, font=ui)
        self.pages_box = ttk.Entry(f, textvariable=self.range, width=12, font=ui)
        self.pages_hint = tk.Label(f, text="for example 1-3, 5", bg=BAR, fg=DIM, font=("Segoe UI", 9))
        self.browse = T.button(f, "Choose file…", self.choose)
        if app.pages:
            title("Put it", 14)
            n = app.cur + 1
            radio(f"Before the current page ({n})", self.where, "before")
            radio(f"After the current page ({n})", self.where, "after")
            radio("At the end", self.where, "end")
        tk.Frame(self.body, bg=BAR, width=T.px(330)).pack()
        self.go, _ = self.buttons(("Add", self.add), ("Cancel", self.destroy))
        self.bind("<Return>", lambda e: self.add())
        self.sync()
        self.show(140)

    def sync(self):
        is_file = self.source.get() == "file"
        for w in (self.file_name, self.browse, self.pages_label, self.pages_box, self.pages_hint):
            w.grid_remove()
        if is_file:
            self.file_name.grid()
            self.browse.grid(row=1, column=0, sticky="w", pady=2)
            self.file_name.configure(text=self.name if self.got else "No file chosen yet")
            if self.got and len(self.got) > 1:
                self.pages_label.grid(row=2, column=0, sticky="w", pady=2)
                self.pages_box.grid(row=2, column=1, sticky="w", padx=6)
                self.pages_hint.grid(row=2, column=2, sticky="w")
        self.go.configure(text="Add" if is_file else "Next: scan",
                          state="disabled" if is_file and not self.got else "normal")

    def picked_file(self):
        self.sync()
        if not self.got:
            self.choose()

    def choose(self):
        exts = PDF_TYPES[0][1] + " " + IMAGE_TYPES[0][1]
        path = filedialog.askopenfilename(parent=self, filetypes=[("PDFs and pictures", exts), ("All files", "*.*")])
        if path:
            self.use(path)

    def use(self, path):
        if path.lower().endswith(tuple(e[1:] for e in IMAGE_TYPES[0][1].split())):
            try:
                pages = (E.open_image(path),)
            except Exception as e:
                messagebox.showerror(APP, f"Couldn't use that picture.\n\n{e}", parent=self)
                return
        else:
            got = self.app.read_pdf(path, self)
            if not got:
                return
            pages = got[1]
        self.got, name = pages, os.path.basename(path)
        self.name = (name if len(name) < 46 else name[:42] + "…") + (
            f"  ({len(pages)} pages)" if len(pages) > 1 else "")
        self.range.set("All")
        self.sync()

    def add(self):
        if str(self.go["state"]) == "disabled":
            return
        app, where = self.app, self.where.get()
        if self.source.get() == "scanner":
            self.destroy()
            app.open_scan(where)
            return
        try:
            idx = E.parse_pages(self.range.get(), len(self.got))
        except E.PdfError as e:
            messagebox.showinfo(APP, str(e), parent=self)
            self.pages_box.focus_set()
            return
        # Fresh page objects, so naming a page twice gives two separate pages.
        new = [E.Page(self.got[i].src, self.got[i].index) for i in idx]
        self.destroy()
        app.insert_pages(new, where)


class ScanWindow(T.Dialog):
    def __init__(self, app, where="end"):
        super().__init__(app, "Scan")
        s, box, ui = app.settings, self.body, T.UI
        self.devices = []
        self.v = {k: tk.StringVar(value=str(s[k])) for k in ("mode", "dpi", "paper")}
        # Always start with the everyday setting; the other is one click away.
        picks = [("Grayscale document", "Grayscale", "150"), ("High DPI color", "Color", "300")]
        self.v["mode"].set(picks[0][1])
        self.v["dpi"].set(picks[0][2])
        top = tk.Frame(box, bg=BAR)
        top.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 10))
        self.picks = []
        for n, (name, mode, dpi) in enumerate(picks):
            top.columnconfigure(n, weight=1, uniform="pick")
            b = T.button(top, f"{name}\n{dpi} dpi", lambda m=mode, d=dpi: (self.v["mode"].set(m), self.v["dpi"].set(d)))
            b.grid(row=0, column=n, sticky="ew", padx=(0 if n == 0 else 8, 0))
            self.picks.append((b, mode, dpi))

        def mark(*_):
            for b, mode, dpi in self.picks:
                on = (self.v["mode"].get(), self.v["dpi"].get()) == (mode, dpi)
                b.configure(style="Picked.TButton" if on else "Pick.TButton")
        self.v["mode"].trace_add("write", mark)
        self.v["dpi"].trace_add("write", mark)
        mark()
        self.v["dev"] = tk.StringVar(value="Looking for scanners…")
        rows = [("Scanner", "dev", []), ("Color", "mode", list(scanner.MODES)),
                ("Resolution (dpi)", "dpi", scanner.DPIS), ("Page size", "paper", list(scanner.SIZES))]
        for r, (name, key, vals) in enumerate(rows):
            T.label(box, name, anchor="w").grid(row=r + 1, column=0, sticky="w", pady=4)
            c = ttk.Combobox(box, textvariable=self.v[key], values=vals, state="readonly", width=26, font=ui)
            c.grid(row=r + 1, column=1, sticky="ew", padx=(14, 0), pady=4)
            if key == "dev":
                self.dev_box = c
        self.where = tk.StringVar(value=where)
        f = tk.Frame(box, bg=BAR)
        f.grid(row=5, column=1, sticky="w", padx=(14, 0), pady=4)
        T.label(box, "Add page").grid(row=5, column=0, sticky="w")
        for text, val in (("Before current", "before"), ("After current", "after"), ("At the end", "end")):
            ttk.Radiobutton(f, text=text, value=val, variable=self.where).pack(side="left", padx=(0, T.px(12)))
        self.ocr = tk.BooleanVar(value=s["auto_ocr"])
        ttk.Checkbutton(box, text="Recognize text after each page (OCR)", variable=self.ocr).grid(row=6, column=0, columnspan=2, sticky="w", pady=(4, 8))
        self.note = T.label(box, dim=True, anchor="w", justify="left",
                             wraplength=int(360 * app.k))
        self.note.grid(row=7, column=0, columnspan=2, sticky="w")
        self.hint = T.label(box, dim=True, anchor="w")
        self.hint.grid(row=8, column=0, columnspan=2, sticky="w")
        self.go, self.done = self.buttons(("Scan page", self.scan), ("Done", self.destroy))
        self.go.configure(state="disabled")
        self.bind("<Return>", lambda e: self.scan())
        self.show(120, right=True, modal=False)

        def look():
            try:
                app.inbox.put(("scanners", scanner.list_scanners(), None))
            except Exception as e:
                app.inbox.put(("scanners", [], e))
        threading.Thread(target=look, daemon=True).start()

    def found(self, devices, error):
        self.devices = devices
        if devices:
            self.dev_box.configure(values=[n for _, n in devices])
            self.dev_box.current(0)
            self.ready("Put the first page face down on the glass.")
        else:
            self.v["dev"].set("No scanner found")
            self.note.configure(text=str(error or "Check that the scanner is on and connected, then reopen this window."))

    def ready(self, text, again=False):
        self.go.configure(state="normal", text="Yes, scan another" if again else "Scan page")
        self.done.configure(text="No, I'm done" if again else "Done")
        self.note.configure(text=text, fg=INK if again else DIM, font=("Segoe UI", 12 if again else 10,
                                                                     "bold" if again else "normal"))
        self.hint.configure(text="Put the next page on the glass before you choose Yes." if again else "")
        self.lift()
        self.focus_set()

    def scan(self):
        if str(self.go["state"]) == "disabled":
            return
        s, app = self.app.settings, self.app
        s.update(mode=self.v["mode"].get(), dpi=int(self.v["dpi"].get()), paper=self.v["paper"].get(),
                 auto_ocr=self.ocr.get())
        app.save_settings()
        self.go.configure(state="disabled", text="Scanning…")
        self.done.configure(text="Done")
        self.hint.configure(text="")
        self.note.configure(text="Scanning. This can take up to a minute at high resolution.",
                            fg=DIM, font=("Segoe UI", 10))
        dev, where = self.devices[self.dev_box.current()][0], self.where.get()
        mode, dpi, paper = s["mode"], s["dpi"], s["paper"]

        def work():
            try:
                app.inbox.put(("scanned", scanner.scan(dev, mode, dpi, paper), dpi, None, where))
            except Exception as e:
                app.inbox.put(("scanned", None, dpi, e, where))
        threading.Thread(target=work, daemon=True).start()


if __name__ == "__main__":
    args = sys.argv[1:]
    near = args.pop(0)[7:] if args and args[0].startswith("--near=") else None
    printing_it = args[:1] == ["--print"]       # Print on a file's right-click menu
    app = App(args[-1] if args[printing_it:] else None, near)
    if printing_it:
        app.after(200, app.ask_print)
    app.mainloop()
