"""Accept files dragged from Explorer onto a Tk window, using plain Win32."""
import ctypes
from ctypes import wintypes as w

WM_DROPFILES, WM_NCDESTROY = 0x233, 0x82
_PROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, w.HWND, w.UINT, w.WPARAM, w.LPARAM, ctypes.c_size_t, ctypes.c_size_t)
_com, _shell = ctypes.WinDLL("comctl32"), ctypes.WinDLL("shell32")
_com.SetWindowSubclass.argtypes = [w.HWND, _PROC, ctypes.c_size_t, ctypes.c_size_t]
_com.RemoveWindowSubclass.argtypes = [w.HWND, _PROC, ctypes.c_size_t]
_com.DefSubclassProc.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]
_com.DefSubclassProc.restype = ctypes.c_ssize_t
_shell.DragAcceptFiles.argtypes = [w.HWND, w.BOOL]
_shell.DragQueryFileW.argtypes = [w.WPARAM, w.UINT, w.LPWSTR, w.UINT]
_shell.DragFinish.argtypes = [w.WPARAM]
_keep = []      # Windows holds only a raw pointer to the callback


def accept(window, callback):
    """callback([paths]) runs inside Windows' message handling, so it must not touch Tk."""
    hwnd = int(window.wm_frame(), 16)

    @_PROC
    def proc(h, msg, wp, lp, ident, _):
        if msg == WM_DROPFILES:
            files = []
            for i in range(_shell.DragQueryFileW(wp, 0xFFFFFFFF, None, 0)):
                buf = ctypes.create_unicode_buffer(_shell.DragQueryFileW(wp, i, None, 0) + 1)
                _shell.DragQueryFileW(wp, i, buf, len(buf))
                files.append(buf.value)
            _shell.DragFinish(wp)
            callback(files)
            return 0
        if msg == WM_NCDESTROY:
            _com.RemoveWindowSubclass(h, proc, ident)
        return _com.DefSubclassProc(h, msg, wp, lp)

    _keep.append(proc)
    _com.SetWindowSubclass(hwnd, proc, 1, 0)
    _shell.DragAcceptFiles(hwnd, True)
