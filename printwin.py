"""The print window: settings on the left, the sheet as it will come out on the right."""
import os
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import pymupdf as fitz
from PIL import Image, ImageTk

import engine as E
import label
import printing as P
import theme as T

APP = "Plain PDF"
FIT, ACTUAL, CUSTOM = "Fit to paper", "Actual size", "Custom scale"


class PrintDialog(T.Dialog):
    def __init__(self, app):
        super().__init__(app, "Print")
        self.printer, self.job, self.at, self.busy, self.pics = None, None, 0, False, {}
        s, n = app.settings, len(app.pages)
        self.found = P.printers()
        self.name = tk.StringVar()
        self.paper = tk.StringVar()
        self.copies = tk.StringVar(value="1")
        self.which = tk.StringVar(value="all")
        self.range = tk.StringVar(value=f"1-{n}" if n > 1 else "1")
        self.scale = tk.StringVar(value=s["print_size"] if s["print_size"] in (FIT, ACTUAL, CUSTOM) else FIT)
        self.percent = tk.StringVar(value=f"{s['print_percent']:g}")
        self.gray, self.both, self.label = tk.BooleanVar(), tk.BooleanVar(), tk.BooleanVar()
        self.crops, self.framing, self.drag, self.usual = {}, False, None, None

        left = tk.Frame(self.body, bg=T.BAR)
        left.pack(side="left", fill="y")
        left.columnconfigure(1, weight=1)
        self.rows = {}

        def row(r, text, w, **kw):
            t = T.label(left, text, anchor="w")
            t.grid(row=r, column=0, sticky="nw", padx=(0, T.px(16)), pady=T.px(9))
            w.grid(row=r, column=1, sticky="ew", pady=T.px(5), **kw)
            return t, w

        f = tk.Frame(left, bg=T.BAR)
        c = self.printer_box = ttk.Combobox(f, textvariable=self.name, values=[n for n, _ in self.found],
                                            state="readonly", width=26, font=T.UI)
        c.pack(side="left", fill="x", expand=True)
        c.bind("<<ComboboxSelected>>", lambda e: self.printer_picked())
        self.props = T.button(f, "Properties…", self.properties)
        self.props.pack(side="left", padx=(T.px(8), 0))
        row(0, "Printer", f)
        c = self.paper_box = ttk.Combobox(left, textvariable=self.paper, state="readonly", font=T.UI)
        c.bind("<<ComboboxSelected>>", lambda e: (self.printer.set_paper(self.paper.get()), self.sync()))
        row(1, "Paper", c)

        f = tk.Frame(left, bg=T.BAR)
        self.copies_box = ttk.Entry(f, textvariable=self.copies, width=5, justify="center", font=T.UI)
        T.Btn(f, "minus", "", lambda: self.step(-1), size=(28, 28), icon_size=12).pack(side="left")
        self.copies_box.pack(side="left", padx=T.px(2))
        T.Btn(f, "plus", "", lambda: self.step(1), size=(28, 28), icon_size=12).pack(side="left")
        row(2, "Copies", f)

        f = tk.Frame(left, bg=T.BAR)
        for text, val in ((f"All {n} pages" if n > 1 else "The whole document", "all"),
                          (f"Current page ({app.cur + 1})", "current")):
            ttk.Radiobutton(f, text=text, value=val, variable=self.which, command=self.sync).pack(anchor="w")
        g = tk.Frame(f, bg=T.BAR)
        g.pack(anchor="w")
        ttk.Radiobutton(g, text="Pages", value="some", variable=self.which,
                        command=lambda: (self.sync(), self.range_box.focus_set())).pack(side="left")
        self.range_box = ttk.Entry(g, textvariable=self.range, width=12, font=T.UI)
        self.range_box.pack(side="left", padx=T.px(6))
        T.label(g, "like 1-3, 5", dim=True, font=T.SMALL).pack(side="left")
        self.range_box.bind("<FocusIn>", lambda e: self.which.get() != "some" and (self.which.set("some"), self.sync()))
        self.range.trace_add("write", lambda *_: self.which.get() == "some" and self.sync())
        row(3, "Print", f)[0].grid(pady=T.px(8))

        f = tk.Frame(left, bg=T.BAR)
        c = ttk.Combobox(f, textvariable=self.scale, values=[FIT, ACTUAL, CUSTOM], state="readonly", font=T.UI)
        c.pack(side="left", fill="x", expand=True)
        c.bind("<<ComboboxSelected>>", lambda e: self.pick_scale())
        g = self.percent_row = tk.Frame(f, bg=T.BAR)
        self.percent_box = ttk.Entry(g, textvariable=self.percent, width=5, justify="center", font=T.UI)
        self.percent_box.pack(side="left", padx=(T.px(8), T.px(4)))
        T.label(g, "%").pack(side="left")
        T.label(g, "10 to 100", dim=True, font=T.SMALL).pack(side="left", padx=(T.px(8), 0))
        self.percent.trace_add("write", lambda *_: self.sync())
        if self.scale.get() == CUSTOM:
            g.pack(side="left")
        row(4, "Size", f)
        f = tk.Frame(left, bg=T.BAR)
        f.grid(row=6, column=1, sticky="w", pady=(T.px(2), 0))
        ttk.Checkbutton(f, text="This is a label", variable=self.label, command=self.label_picked).pack(side="left")
        self.frame_btn = T.button(f, "Change area…", self.toggle_framing)
        f = tk.Frame(left, bg=T.BAR)
        f.grid(row=5, column=1, sticky="w", pady=(T.px(4), 0))
        self.gray_box = ttk.Checkbutton(f, text="Black and white", variable=self.gray, command=self.sync)
        self.both_box = ttk.Checkbutton(f, text="Both sides of the paper", variable=self.both)
        tk.Frame(left, bg=T.BAR, height=1, width=T.px(390)).grid(row=7, column=0, columnspan=2)

        right = tk.Frame(self.body, bg=T.BAR)
        right.pack(side="left", padx=(T.px(24), 0))
        self.vw, self.vh = T.px(300), T.px(350)
        self.view = tk.Canvas(right, width=self.vw, height=self.vh, bg=T.DESK, highlightthickness=0)
        self.view.pack()
        self.view.bind("<MouseWheel>", lambda e: self.turn(-1 if e.delta > 0 else 1))
        self.view.bind("<ButtonPress-1>", self.frame_start)
        self.view.bind("<B1-Motion>", self.frame_drag)
        self.view.bind("<ButtonRelease-1>", self.frame_end)
        nav = tk.Frame(right, bg=T.BAR)
        nav.pack(pady=(T.px(8), 0))
        self.back = T.Btn(nav, "back", "", lambda: self.turn(-1), "Previous page", icon_size=12)
        self.back.pack(side="left")
        self.where = T.label(nav, dim=True, font=T.SMALL, width=30)
        self.where.pack(side="left")
        self.next = T.Btn(nav, "next", "", lambda: self.turn(1), "Next page", icon_size=12)
        self.next.pack(side="left")

        self.go, self.stop = self.buttons(("Print", self.start), ("Cancel", self.destroy))
        self.note = T.label(self.foot, dim=True, font=T.SMALL, anchor="w", justify="left", wraplength=T.px(480))
        self.note.pack(side="left")
        self.bind("<Return>", lambda e: self.start())
        self.protocol("WM_DELETE_WINDOW", self.destroy)
        self.name.set(P.first_choice(self.found, s["printer"]) or "")
        self.pick_printer()
        self.show(top=90)

    # ------------------------------------------------------------ settings

    def printer_picked(self):
        self.usual = None
        self.pick_printer()
        p = self.printer
        # A full page on a label printer only makes sense as a label.
        if p and p.for_labels and not self.label.get() and min(self.app.pages[self.app.cur].size) > 5 * 72:
            self.label.set(True)
            self.label_picked()

    def label_picked(self):
        """Labels go to the label printer, and back to the other one if it's unticked again."""
        self.framing = False
        if self.label.get():
            self.scale.set(FIT)
            self.which.set("current")
            if not (self.printer and self.printer.for_labels):
                name = P.label_printer(self.found, self.app.settings["label_printer"])
                if name:
                    self.usual = self.name.get()
                    self.name.set(name)
                    self.pick_printer()
        elif self.usual:
            self.name.set(self.usual)
            self.usual = None
            self.pick_printer()
        self.pick_scale()

    def pick_printer(self):
        self.printer = None
        try:
            if self.name.get():
                self.printer = P.Printer(self.name.get(), dict(self.found)[self.name.get()])
        except P.PrintError as e:
            self.problem = str(e)
        else:
            self.problem = "" if self.printer else "No printers are set up on this PC."
        self.show_printer()

    def show_printer(self):
        p = self.printer
        self.paper_box.configure(values=[n for _, n in p.papers] if p else [])
        for box, var, able, on in ((self.gray_box, self.gray, p and p.color, p and p.mode.color == 1),
                                   (self.both_box, self.both, p and p.duplex, p and p.mode.duplex > 1)):
            box.pack_forget()
            var.set(bool(able and on))
            if able:
                box.pack(anchor="w")
        self.sync()

    def properties(self):
        """The driver's own window runs on another thread; this one waits for it."""
        if not self.printer or self.busy:
            return
        got, owner = [], int(self.wm_frame(), 16)
        t = threading.Thread(target=lambda: got.append(self.printer.ask_properties(owner)), daemon=True)
        self.lock(True)
        t.start()

        def wait():
            if t.is_alive():
                self.after(50, wait)
                return
            self.lock(False)
            if got and got[0]:
                self.copies.set(str(got[0]))
                try:
                    self.printer.settle()
                except P.PrintError as e:
                    self.problem = str(e)
                self.show_printer()
            self.focus_force()
        wait()

    def lock(self, on):
        self.busy = on
        for b in (self.go, self.props):
            b.configure(state="disabled" if on else "normal")

    def step(self, d):
        try:
            n = int(self.copies.get())
        except ValueError:
            n = 1
        self.copies.set(str(max(1, min(n + d, 999))))

    def pick_scale(self):
        if self.scale.get() == CUSTOM:
            self.percent_row.pack(side="left")
            self.percent_box.focus_set()
            self.percent_box.select_range(0, "end")
        else:
            self.percent_row.pack_forget()
        self.sync()

    def factor(self):
        """The size to print at: 1 is actual size, None fits the paper."""
        how = self.scale.get()
        if how != CUSTOM:
            return None if how == FIT else 1
        try:
            n = float(self.percent.get().strip().rstrip("%"))
        except ValueError:
            n = 0
        if not 10 <= n <= 100:
            raise E.PdfError("Enter a scale from 10 to 100 percent.")
        return n / 100

    def chosen(self):
        """Indexes of the pages to print. Raises PdfError when the box doesn't make sense."""
        app, which = self.app, self.which.get()
        return ([app.cur] if which == "current" else
                E.parse_pages(self.range.get() if which == "some" else "", len(app.pages)))

    # ------------------------------------------------------------ preview

    def crop(self, page):
        """The part of a page to print: (box, text runs down it)."""
        if page not in self.crops:
            self.crops[page] = label.find(page), label.reads_down(page)
        return self.crops[page]

    def toggle_framing(self):
        self.framing = not self.framing
        self.sync()

    def show_framing(self, page):
        """The whole page, with the area that will print outlined."""
        w, h = page.size
        k = self.frame_k = min((self.vw - T.px(20)) / w, (self.vh - T.px(20)) / h)
        im = E.render_page(page, k * 2).resize((round(w * k), round(h * k)), Image.LANCZOS)
        self.shown = ImageTk.PhotoImage(im)
        ox, oy = self.frame_at = (self.vw - im.width) // 2, (self.vh - im.height) // 2
        self.view.create_image(ox, oy, image=self.shown, anchor="nw")
        x0, y0, x1, y1 = self.crop(page)[0]
        self.view.create_rectangle(ox + x0 * k, oy + y0 * k, ox + x1 * k, oy + y1 * k, outline=T.ACCENT, width=2, tags="area")
        self.where.configure(text="Drag a box around the label")

    def frame_start(self, e):
        self.drag = (e.x, e.y) if self.framing else None

    def frame_drag(self, e):
        if self.drag:
            self.view.coords("area", *self.drag, e.x, e.y)

    def frame_end(self, e):
        start, self.drag = self.drag, None
        if not start:
            return
        (ox, oy), k = self.frame_at, self.frame_k
        page = self.app.pages[self.chosen()[self.at]]
        xs, ys = sorted((start[0], e.x)), sorted((start[1], e.y))
        if xs[1] - xs[0] > 5 and ys[1] - ys[0] > 5:
            box = label.tighten(page, ((xs[0] - ox) / k, (ys[0] - oy) / k, (xs[1] - ox) / k, (ys[1] - oy) / k))
            if box and min(box[2] - box[0], box[3] - box[1]) > 5:
                self.crops[page] = box, self.crop(page)[1]
                self.framing = False
        self.sync()

    def turn(self, d):
        self.at += d
        self.sync()

    def sync(self):
        """Show the sheet that will come out, and whether everything is in order."""
        v, p, problem, pages, scale = self.view, self.printer, self.problem, [], None
        try:
            pages = self.chosen()
            scale = self.factor()
        except E.PdfError as e:
            problem = problem or str(e)
        self.at = max(0, min(self.at, len(pages) - 1))
        self.note.configure(text=problem)
        self.go.configure(state="disabled" if problem or self.busy else "normal")
        self.back.set(enabled=self.at > 0)
        self.next.set(enabled=self.at < len(pages) - 1)
        v.delete("all")
        self.paper.set(p.paper if p else "")
        if not p or not pages:
            self.where.configure(text="")
            return
        page = self.app.pages[pages[self.at]]
        as_label = self.label.get()
        self.view["cursor"] = "crosshair" if as_label and self.framing else ""
        if as_label:
            self.frame_btn.configure(text="Done" if self.framing else "Change area…")
            self.frame_btn.pack(side="left", padx=(T.px(14), 0))
            if self.framing:
                self.show_framing(page)
                return
        else:
            self.frame_btn.pack_forget()
        area, down = self.crop(page) if as_label else ((0, 0, *page.size), False)
        wide, high = area[2] - area[0], area[3] - area[1]
        turned, x, y, w, h = P.layout((wide, high), p, scale, as_label)
        iw, ih = p.inches
        flat = turned and not as_label           # show a sideways page the right way up, with the paper turned
        k = min((self.vw - T.px(36)) / (ih if flat else iw), (self.vh - T.px(36)) / (iw if flat else ih))  # px per inch
        sw, sh = max(1, round(iw * k)), max(1, round(ih * k))
        sheet = Image.new("RGB", (sw, sh), "white")
        kx, ky = k / p.dpi[0], k / p.dpi[1]
        size = max(1, round(w * kx)), max(1, round(h * ky))
        key = page, size, turned, self.gray.get(), area
        if key not in self.pics:
            z = max(size) / max(wide, high) * 2
            im = E.render_page(page, z)
            if as_label:
                im = im.crop([round(v * z) for v in area])
            if turned:
                im = im.rotate(90 if down else -90, expand=True)
            im = im.resize(size, Image.LANCZOS)
            self.pics[key] = im.convert("L").convert("RGB") if self.gray.get() or not p.color else im
        at = round((x + p.margin[0]) * kx), round((y + p.margin[1]) * ky)
        sheet.paste(self.pics[key], at)
        # What falls outside the printable area won't come out.
        edge = [round(v) for v in (p.margin[0] * kx, p.margin[1] * ky, (p.margin[0] + p.area[0]) * kx,
                                   (p.margin[1] + p.area[1]) * ky)]
        clean = Image.new("RGB", (sw, sh), "white")
        clean.paste(sheet.crop(edge), edge[:2])
        if flat:
            clean = clean.rotate(90, expand=True)
        self.shown = ImageTk.PhotoImage(clean)
        cx, cy = self.vw // 2, self.vh // 2
        w2, h2 = clean.width / 2, clean.height / 2
        v.create_rectangle(cx - w2 + 2, cy - h2 + 3, cx + w2 + 2, cy + h2 + 3, fill="#c3cdcf", outline="")
        v.create_image(cx, cy, image=self.shown)
        pct = round(100 * w / p.dpi[0] * 72 / (high if turned else wide))
        if scale and scale != 1:
            pct = f"{scale * 100:g}"
        self.where.configure(text=(f"Page {self.at + 1} of {len(pages)}" if self.which.get() == "all" else
                                   f"Page {pages[self.at] + 1}  ({self.at + 1} of {len(pages)})") + f",  {pct}% size")

    # ------------------------------------------------------------ printing

    def start(self):
        if self.busy or str(self.go["state"]) == "disabled":
            return
        app, p = self.app, self.printer
        try:
            copies = int(self.copies.get())
            if not 1 <= copies <= 999:
                raise ValueError
        except ValueError:
            self.note.configure(text="Enter how many copies, from 1 to 999.")
            self.copies_box.focus_set()
            return
        title, output = os.path.basename(app.path) if app.path else "Untitled", None
        if p.to_file:
            output = filedialog.asksaveasfilename(
                parent=self, title="Print to file", defaultextension=".pdf", filetypes=[("PDF files", "*.pdf")],
                initialfile=os.path.splitext(title)[0] + " (printed).pdf")
            if not output:
                return
            output = os.path.abspath(output)
            if app.path and os.path.normcase(output) == os.path.normcase(app.path):
                self.note.configure(text="That's the document you have open. Choose another name.")
                return
        try:
            p.choose(self.gray.get(), self.both.get())
            # The same thing saving would write, so what prints is what was on screen.
            pages = tuple(app.pages[i] for i in self.chosen())
            crops = [self.crop(pg) for pg in pages] if self.label.get() else None
            doc = fitz.open(stream=E.build(pages, app.original), filetype="pdf")
            if doc.needs_pass:
                doc.authenticate(app.original.password or "")
            self.job = P.job(doc, p, copies, self.factor(), self.gray.get() or not p.color, title, output,
                             crops)
        except Exception as e:
            self.failed(e)
            return
        if self.label.get():            # doesn't change what ordinary documents start with
            app.settings["label_printer"] = p.name
        else:
            app.settings.update(printer=p.name, print_size=self.scale.get())
        if self.scale.get() == CUSTOM:
            app.settings["print_percent"] = round(self.factor() * 100, 2)
        app.save_settings()
        self.lock(True)
        self.printed = 0
        self.after(1, self.work)

    def work(self):
        if not self.job:
            return
        try:
            n, total = next(self.job)
        except StopIteration:
            self.job = None
            app, name, n = self.app, self.printer.name, self.printed
            self.destroy()
            app.say(f"Sent {n} page{'' if n == 1 else 's'} to {name}.", 8000)
            return
        except Exception as e:
            self.failed(e)
            return
        self.printed = total
        self.note.configure(text=f"Sending page {n} of {total}…" if n else "Starting…")
        self.after(1, self.work)

    def failed(self, e):
        self.job = None
        self.lock(False)
        self.note.configure(text="")
        if str(e):          # blank: they cancelled it themselves
            messagebox.showerror(APP, f"Couldn't print.\n\n{e}", parent=self)

    def destroy(self):
        job, self.job = self.job, None
        if job:
            job.close()
            self.app.say("Printing canceled.")
        super().destroy()
