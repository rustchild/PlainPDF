"""Makes plainpdf.ico and PlainPDF.exe (a tiny launcher). Rerun if Python moves."""
import os
import subprocess
import sys

from PIL import Image, ImageDraw, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))


def launcher(out, python):
    """Compile the launcher. python: where to look for pythonw.exe when it has none beside it."""
    with open(os.path.join(HERE, "PlainPDF.cs"), encoding="utf8") as f:
        code = f.read().replace("PYTHONW", python.replace("\\", "\\\\"))
    temp = os.path.join(HERE, "_launcher.cs")
    with open(temp, "w", encoding="utf8") as f:
        f.write(code)
    csc = os.path.expandvars(r"%WINDIR%\Microsoft.NET\Framework64\v4.0.30319\csc.exe")
    try:
        subprocess.run([csc, "/nologo", "/target:winexe", "/win32icon:" + os.path.join(HERE, "plainpdf.ico"),
                        "/out:" + out, "/r:System.Windows.Forms.dll", temp], check=True)
    finally:
        os.remove(temp)


def icon():
    im = Image.new("RGBA", (256, 256))
    d = ImageDraw.Draw(im)
    d.polygon([(44, 12), (160, 12), (212, 64), (212, 244), (44, 244)], fill="white", outline="#6f8589", width=6)
    d.polygon([(160, 12), (212, 64), (160, 64)], fill="#c5d3d5")
    d.rounded_rectangle((16, 118, 240, 206), 14, fill="#0b7a75")
    d.text((128, 162), "PDF", font=ImageFont.truetype("arialbd.ttf", 78), fill="white", anchor="mm")
    im.save(os.path.join(HERE, "plainpdf.ico"), sizes=[(n, n) for n in (16, 24, 32, 48, 64, 256)])


if __name__ == "__main__":
    icon()
    launcher(os.path.join(HERE, "PlainPDF.exe"), os.path.join(os.path.dirname(sys.executable), "pythonw.exe"))
