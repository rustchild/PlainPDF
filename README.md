# Plain PDF

A small PDF app for Windows that covers the everyday jobs: read, fix text, fill things in, scan, and print. It has no account, no subscription and no ads, and your files stay on your PC.

**[Download Plain PDF for Windows](https://github.com/rustchild/PlainPDF/releases/latest/download/Plain-PDF.zip)** (98 MB, 64-bit Windows 10 or 11)

There's nothing to install: unzip it anywhere and run `PlainPDF.exe`. If Windows says it doesn't recognize the app, choose **More info**, then **Run anyway**.

![Plain PDF with a flyer open and the Replace text box showing](docs/screenshot.png)

## What it does

- **Read:** zoom, rotate, search, and follow links.
- **Add text and images:** new text lines up with what's next to it, such as a blank line on a form, and copies its font and size.
- **Replace text:** change or remove words already on the page, in a matching font. You can also add or change links.
- **Scan:** build a PDF page by page from a flatbed scanner.
- **Recognize text (OCR):** make scanned pages searchable, so you can also copy and replace their text.
- **Organize pages:** add pages from a scanner or another file, and reorder, rotate or delete them.
- **Print:** fit to page, actual size or a custom scale. **This is a label** prints just the shipping label from a full page, sized for a label printer.

## Run it from the source code

You only need this if you want to change the app. Otherwise, use the download at the top.

You need 64-bit Windows 10 or 11 and [Python 3.11](https://www.python.org/downloads/) or newer.

1. Download this repository and put the folder where you want to keep it.
2. In that folder, install the Python packages:

   ```powershell
   python -m pip install pymupdf pillow numpy pywin32
   ```

3. Create `PlainPDF.exe`:

   ```powershell
   python build_launcher.py
   ```

4. For OCR, also install [Tesseract](https://github.com/UB-Mannheim/tesseract/wiki). Everything else works without it.

Then double-click `PlainPDF.exe`, or drop a PDF on it.

### Make it your default PDF app

These steps are for the source code version.

1. Register it with Windows, for your user account only:

   ```powershell
   powershell -ExecutionPolicy Bypass -File .\register.ps1
   ```

2. Open **Settings > Apps > Default apps**, search for `.pdf`, and choose **Plain PDF**.

If you move the folder, run `register.ps1` again. If you move or reinstall Python, run `build_launcher.py` again. To unregister, add `-Remove` to the end of the command in step 1.

### Build the download yourself

```powershell
python build_portable.py
```

This makes `dist\Plain PDF.zip`, which includes Python and Tesseract. You need Tesseract installed to build it.

## How to

| To do this | Do this |
| --- | --- |
| Fill in a form or add text | Click **Add text**, then click each spot and type. It stays on until you press Esc or click **Add text** again. |
| Move text you added | Drag it. While you're still typing, drag the green handle on its left. |
| Change a word | Double-click the word, then click **Replace text**. |
| Remove a word | Do the same, but leave the box blank. |
| Make a word a link | Do the same, and fill in **Links to**. |
| Follow a link | Right-click it. |
| Scan several pages | Click **Scan**. After each page it asks if you want another. |
| Combine PDFs | Drop a second PDF on the window and choose **Append**, or click **Add page**. |
| Reorder pages | Drag the small pages on the left. |
| Print a shipping label | Click **Print**, then check **This is a label**. |

### Keyboard shortcuts

| Keys | Action |
| --- | --- |
| Ctrl+O, Ctrl+S, Ctrl+P | Open, save, print |
| Ctrl+Shift+S | Save as |
| Ctrl+F | Find |
| Ctrl+T, Ctrl+I, Ctrl+H | Add text, add image, replace text |
| Ctrl+Shift+A, Ctrl+Shift+N | Add page, scan |
| Ctrl+R, Ctrl+Shift+R | Rotate right, rotate left |
| Ctrl+Shift+Up, Ctrl+Shift+Down | Move the page up, down |
| Ctrl+0, Ctrl+1, Ctrl+2 | Fit page, actual size, fit width |
| Ctrl+Z, Ctrl+Y | Undo, redo |

## Good to know

- **Text you replace or remove is really gone from the saved file**, on scans as well as regular PDFs. This applies to the copy you save, so delete or keep private any earlier copies. Covering text with an added image doesn't remove it.
- Text and images you add can be moved until you close the file. After that they're a permanent part of the page.
- OCR reads English only.
- Scanning uses the scanner's flatbed, not its document feeder. The scanner needs its normal Windows driver.
- If something goes wrong, look for details in `error.log`, in the app's folder.

## For developers

| File | What it handles |
| --- | --- |
| `app.pyw` | Main window |
| `theme.py` | Colors, icons and controls |
| `engine.py` | PDF editing, saving and OCR |
| `retype.py` | Replacing text and matching fonts |
| `shift.py` | Closing the gap after a word is removed from a scan |
| `snap.py` | Lining up and matching new text |
| `links.py` | Keeping links in step with edited text |
| `scanner.py` | Scanning |
| `printwin.py`, `printing.py` | Print window, Windows printing |
| `label.py` | Finding the shipping label on a page |
| `dropfiles.py` | Drag and drop |
| `PlainPDF.cs` | Source for `PlainPDF.exe` |

Each `test_*.py` file is a separate set of checks. Run one directly, for example `python test_engine.py`. The print tests write to files and never use paper.

## License

Plain PDF is free software under the [GNU AGPL v3](LICENSE). You can use, share and change it, as long as you share your version of the code on the same terms. The download also includes other free software, such as PyMuPDF and Tesseract; their licenses are in its `licenses` folder.
