# Plain PDF

Double-click `PlainPDF.exe` (or drop a PDF on it). It needs Python with pymupdf, pillow, numpy and pywin32, plus Tesseract for OCR.

- `app.pyw` window, `theme.py` colors, icons and controls, `printwin.py` print window, `printing.py` Windows printing, `label.py` finding a shipping label on a page, `engine.py` PDF editing and OCR, `scanner.py` WIA flatbed scanning, `dropfiles.py` drag and drop, `snap.py` lining up and matching new text, `retype.py` Replace text and font matching, `links.py` how links follow edited text, `shift.py` closing the gap after removing a word from a scan
- `python test_engine.py`, `python test_retype.py`, `python test_links.py`, `python test_shift.py`, `python test_print.py`, `python test_label.py` (these print to files, never paper) and `python test_snap.py` run the checks; `python build_launcher.py` rebuilds the exe and icon (rerun if Python moves)
- `register.ps1` tells Windows that Plain PDF opens and prints PDFs (this user only, `-Remove` undoes it). Rerun it if this folder moves. The default itself can only be picked in Settings
- `python build_portable.py` makes `dist/Plain PDF` and its zip: the app with its own Python and Tesseract, for PCs that have neither. Rerun it after changing the app
- Added text and images stay movable until the file is closed; saving writes them permanently into the PDF
- Unexpected errors are logged to `error.log`
- Replace text removes the old word from the PDF (leave the new text blank to only remove it); on scans it is painted over, so the original pixels stay inside the file
