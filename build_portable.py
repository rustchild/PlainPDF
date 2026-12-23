"""Makes dist/Plain PDF, a folder that runs on any 64-bit Windows 10 or 11 PC with nothing
installed, and a zip of it. Everything is copied from this PC; nothing is downloaded."""
import compileall
import os
import py_compile
import shutil
import struct
import sys
import zipfile

import build_launcher
import engine

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "dist", "Plain PDF")
BASE = sys.base_prefix
SITE = os.path.join(BASE, "Lib", "site-packages")
SYSTEM = os.path.join(os.environ["WINDIR"], "System32")
APP = ["app.pyw", "engine.py", "scanner.py", "dropfiles.py", "snap.py", "retype.py", "links.py", "shift.py",
       "theme.py", "printwin.py", "printing.py", "label.py", "plainpdf.ico"]
README = """Plain PDF

Double-click PlainPDF.exe to start, or drop a PDF on it. Nothing needs to be installed.

- Keep everything in this folder together. You can put the folder anywhere, including a USB drive.
- It needs 64-bit Windows 10 or 11.
- Windows may say it doesn't recognize the app the first time. Choose More info, then Run anyway.
- Printers and scanners need their usual Windows drivers installed.
- The licenses folder covers the free software inside. The app's own source code is in the app folder.
"""


def imports(path):
    """The DLLs a program asks for, from its import tables."""
    with open(path, "rb") as f:
        b = f.read()
    pe = struct.unpack_from("<I", b, 60)[0]
    count, opt = struct.unpack_from("<H", b, pe + 6)[0], struct.unpack_from("<H", b, pe + 20)[0]
    top = pe + 24
    tables = top + (112 if struct.unpack_from("<H", b, top)[0] == 0x20B else 96)
    parts = [struct.unpack_from("<IIII", b, top + opt + 40 * i + 8) for i in range(count)]

    def at(rva):
        return next(rva - va + raw for size, va, rsize, raw in parts if va <= rva < va + max(size, rsize))

    out = set()
    for which, step, name in ((1, 20, 12), (13, 32, 4)):       # ordinary and delay-loaded
        rva = struct.unpack_from("<I", b, tables + 8 * which)[0]
        if rva:
            p = at(rva)
            while struct.unpack_from("<I", b, p + name)[0]:
                s = at(struct.unpack_from("<I", b, p + name)[0])
                out.add(b[s:b.index(b"\0", s)].decode().lower())
                p += step
    return out


def copy(src, dst, skip=()):
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pdb", "*.lib", *skip))


def runtime():
    r = os.path.join(OUT, "runtime")
    os.makedirs(r)
    for f in ("python.exe", "pythonw.exe", "python3.dll", "python311.dll", "vcruntime140.dll", "vcruntime140_1.dll"):
        shutil.copy2(os.path.join(BASE, f), r)
    copy(os.path.join(BASE, "Lib"), os.path.join(r, "Lib"),
         ("site-packages", "test", "tests", "idlelib", "idle_test", "ensurepip", "lib2to3", "turtledemo", "distutils",
          "pydoc_data", "venv"))
    copy(os.path.join(BASE, "DLLs"), os.path.join(r, "DLLs"), ("_test*", "py*.ico", "*.cat"))
    copy(os.path.join(BASE, "tcl"), os.path.join(r, "tcl"), ("demos", "tzdata", "nmake", "tix*"))
    site = os.path.join(r, "Lib", "site-packages")
    for name in ("pymupdf", "PIL", "numpy", "numpy.libs", "win32", "win32com", "pywin32_system32"):
        copy(os.path.join(SITE, name), os.path.join(site, name),
             ("tests", "test", "Demos", "demos", "HTML", "mupdf-devel", "include", "f2py"))
    for f in ("pywin32.pth", "pythoncom.py"):
        shutil.copy2(os.path.join(SITE, f), site)
    # Look only in here, whatever Python or settings the other PC has.
    with open(os.path.join(r, "python311._pth"), "w") as f:
        f.write("Lib\nDLLs\nLib\\site-packages\n..\\app\nimport site\n")
    compileall.compile_dir(os.path.join(r, "Lib"), quiet=2, stripdir=r, workers=4,
                           invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH)


def tesseract():
    exe = engine.find_tesseract()
    src, dst = os.path.dirname(exe), os.path.join(OUT, "tesseract")
    os.makedirs(os.path.join(dst, "tessdata", "configs"))
    todo, done = ["tesseract.exe"], set()
    while todo:
        f = todo.pop()
        if f not in done and os.path.exists(os.path.join(src, f)):
            done.add(f)
            shutil.copy2(os.path.join(src, f), dst)
            todo += imports(os.path.join(src, f))
    for f in ("eng.traineddata", "pdf.ttf", r"configs\pdf"):
        shutil.copy2(os.path.join(src, "tessdata", f), os.path.join(dst, "tessdata", f))


def missing():
    """{dll: who wants it} for anything that isn't in the folder or part of Windows itself."""
    files = [os.path.join(d, f) for d, _, fs in os.walk(OUT) for f in fs if f.lower().endswith((".exe", ".dll", ".pyd"))]
    have, out = {os.path.basename(f).lower() for f in files}, {}
    for f in files:
        for d in imports(f):
            ours = d in have or d.startswith("api-ms-") or d.startswith("ext-ms-")
            # The C++ runtime is often there, but only because something installed it.
            extra = d.startswith(("msvcp", "vcruntime", "concrt", "vcomp", "mfc"))
            if not ours and (extra or not os.path.exists(os.path.join(SYSTEM, d))):
                out.setdefault(d, []).append(os.path.relpath(f, OUT))
    return out


def licenses():
    dst = os.path.join(OUT, "licenses")
    os.makedirs(dst)
    shutil.copy2(os.path.join(BASE, "LICENSE.txt"), os.path.join(dst, "Python.txt"))
    for info in os.listdir(SITE):
        name = info.split("-")[0].lower()
        if info.endswith(".dist-info") and name in ("pymupdf", "pillow", "numpy", "pywin32"):
            for d, _, fs in os.walk(os.path.join(SITE, info)):
                for f in fs:
                    if f.upper().startswith(("LICENSE", "COPYING", "METADATA")):
                        shutil.copy2(os.path.join(d, f), os.path.join(dst, f"{name} {os.path.splitext(f)[0]}.txt"))
    shutil.copy2(os.path.join(os.path.dirname(engine.find_tesseract()), "doc", "LICENSE"), os.path.join(dst, "Tesseract.txt"))


def main():
    if os.path.exists(OUT):
        shutil.rmtree(OUT)
    os.makedirs(os.path.join(OUT, "app"))
    for f in APP:
        shutil.copy2(os.path.join(HERE, f), os.path.join(OUT, "app"))
    with open(os.path.join(OUT, "Read me.txt"), "w", encoding="utf8") as f:
        f.write(README)
    build_launcher.launcher(os.path.join(OUT, "PlainPDF.exe"), "pythonw.exe")
    runtime()
    tesseract()
    licenses()
    for dll in missing():       # C++ runtime files Microsoft allows apps to carry
        if dll.startswith(("msvcp", "vcruntime", "concrt")) and os.path.exists(os.path.join(SYSTEM, dll)):
            shutil.copy2(os.path.join(SYSTEM, dll), os.path.join(OUT, "runtime"))
    print("missing:", missing() or "nothing")
    zipped = OUT + ".zip"
    with zipfile.ZipFile(zipped, "w", zipfile.ZIP_DEFLATED, compresslevel=5) as z:
        for d, _, fs in os.walk(OUT):
            for f in fs:
                p = os.path.join(d, f)
                z.write(p, os.path.relpath(p, os.path.dirname(OUT)))
    size = sum(os.path.getsize(os.path.join(d, f)) for d, _, fs in os.walk(OUT) for f in fs)
    print(f"{OUT}: {size / 1e6:.0f} MB, zip {os.path.getsize(zipped) / 1e6:.0f} MB")


if __name__ == "__main__":
    main()
