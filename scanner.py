"""Flatbed scanning through Windows' built-in WIA. Call these from a worker thread."""
import io
from contextlib import contextmanager

import pythoncom
import win32com.client
from PIL import Image

MODES = {"Color": (1, "RGB"), "Grayscale": (2, "L"), "Black & white": (4, "1")}
SIZES = {"Letter  8.5 × 11": (8.5, 11), "A4  210 × 297 mm": (8.27, 11.69),
         "Half letter  5.5 × 8.5": (5.5, 8.5), "Full glass": None}
DPIS = (150, 200, 300, 600)

ERRORS = {
    0x80210001: "The scanner reported a general error. Turn it off and on, then try again.",
    0x80210005: "The scanner is offline. Check that it's on and connected.",
    0x80210006: "The scanner is busy. Close any other scanning program and try again.",
    0x80210007: "The scanner is warming up. Try again in a moment.",
    0x80210009: "Lost contact with the scanner. Check that it's on and connected.",
    0x8021000A: "Couldn't talk to the scanner. Check that it's on and connected.",
    0x8021000D: "The scanner is locked by another program.",
    0x80210015: "No scanner found. Check that it's on and connected.",
    0x80210016: "The scanner's cover is open.",
    0x80210017: "The scanner's lamp is off.",
}


class ScanError(Exception):
    pass


@contextmanager
def _com():
    pythoncom.CoInitialize()
    try:
        yield win32com.client.Dispatch("WIA.DeviceManager")
    except pythoncom.com_error as e:
        code = (e.excepinfo[5] if e.excepinfo and e.excepinfo[5] else e.hresult) & 0xFFFFFFFF
        raise ScanError(ERRORS.get(code, f"The scanner returned an error (0x{code:08X}).")) from None
    finally:
        pythoncom.CoUninitialize()


def list_scanners():
    """[(device id, name)]"""
    with _com() as m:
        return [(d.DeviceID, str(d.Properties.Item("Name").Value))
                for d in m.DeviceInfos if d.Type == 1]


def _transfer(item):
    return item.Transfer("{B96B3CAB-0728-11D3-9D7B-0000F81EF32E}")  # BMP


def scan(device_id, mode, dpi, size):
    """One page from the glass as a PIL image."""
    intent, pil_mode = MODES[mode]
    with _com() as m:
        info = next((d for d in m.DeviceInfos if d.DeviceID == device_id), None)
        if info is None:
            raise ScanError(ERRORS[0x80210015])
        dev = info.Connect()
        item = dev.Items.Item(1)

        def put(prop, value):
            item.Properties.Item(str(prop)).Value = value

        bed_w = dev.Properties.Item("3074").Value / 1000
        bed_h = dev.Properties.Item("3075").Value / 1000
        w, h = SIZES[size] or (bed_w, bed_h)
        put(6146, intent)
        put(6147, dpi)
        put(6148, dpi)
        put(6149, 0)
        put(6150, 0)
        put(6151, int(min(w, bed_w) * dpi))
        put(6152, int(min(h, bed_h) * dpi))
        result = _transfer(item)
        if result is None:      # how a driver says it gave up without giving a reason
            raise ScanError("The scanner didn't respond to the scan command.\n\nWake it or turn it off "
                            "and on, check its display for an error, then try again.")
        with Image.open(io.BytesIO(bytes(result.FileData.BinaryData))) as img:
            return img.convert(pil_mode)
