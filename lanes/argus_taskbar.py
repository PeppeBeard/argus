"""ARGUS TASKBAR IDENTITY - make Windows show the Argus eye, not Python's.

The board runs inside pythonw.exe, so by default Windows groups its taskbar
button under Python and borrows python's icon. Three layers fix that, each
covering a case the others can miss:

  1. set_process_aumid()  - process-wide AppUserModelID, called before the
     window exists, so the button never starts life in Python's group.
  2. stamp_window(hwnd)   - the same ID written onto the window itself, plus
     relaunch properties (icon, name, command). The taskbar reads these
     straight from the window, so the eye shows even where the process ID
     is not honoured, and pinning Argus relaunches Argus (not bare python).
  3. WM_SETICON           - the eye loaded from assets/argus.ico at the
     system's real big/small sizes, independent of the GUI toolkit.

install.ps1 stamps the same ID on the Start Menu shortcut, which lets the
taskbar take name + icon from the shortcut. Everything here is best-effort:
a failure only costs the icon, never the board.
"""
import ctypes
import os
import sys
from ctypes import wintypes

AUMID = "Argus.HUD.Board"
DISPLAY_NAME = "Argus HUD"


class _GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_ulong), ("Data2", ctypes.c_ushort),
                ("Data3", ctypes.c_ushort), ("Data4", ctypes.c_ubyte * 8)]

    def __init__(self, s):
        super().__init__()
        ctypes.oledll.ole32.CLSIDFromString(ctypes.c_wchar_p(s),
                                            ctypes.byref(self))


class _PROPERTYKEY(ctypes.Structure):
    _fields_ = [("fmtid", _GUID), ("pid", ctypes.c_ulong)]


class _PROPVARIANT(ctypes.Structure):
    # vt + 3 reserved WORDs, then a 16-byte union; we only use the LPWSTR arm
    _fields_ = [("vt", ctypes.c_ushort), ("r1", ctypes.c_ushort),
                ("r2", ctypes.c_ushort), ("r3", ctypes.c_ushort),
                ("pwsz", ctypes.c_void_p), ("pad", ctypes.c_void_p)]


_VT_LPWSTR = 31
_FMTID_AUMID = "{9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3}"
# pids in the System.AppUserModel property set
_PID_RELAUNCH_CMD, _PID_RELAUNCH_ICON, _PID_RELAUNCH_NAME, _PID_ID = 2, 3, 4, 5
_IID_IPROPERTYSTORE = "{886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99}"


def set_process_aumid():
    if sys.platform != "win32":
        return False
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(AUMID)
        return True
    except Exception:
        return False


def _call(obj, index, restype, *args):
    """Call vtable slot `index` on a raw COM pointer."""
    vtbl = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    fn = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p,
                            *[type(a) for a in args])(vtbl[index])
    return fn(obj, *args)


def _set_window_props(hwnd, props):
    shell32 = ctypes.windll.shell32
    shell32.SHGetPropertyStoreForWindow.argtypes = [
        wintypes.HWND, ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p)]
    shell32.SHGetPropertyStoreForWindow.restype = ctypes.c_long
    store = ctypes.c_void_p()
    hr = shell32.SHGetPropertyStoreForWindow(
        hwnd, ctypes.byref(_GUID(_IID_IPROPERTYSTORE)), ctypes.byref(store))
    if hr != 0 or not store:
        raise OSError(f"SHGetPropertyStoreForWindow hr=0x{hr & 0xFFFFFFFF:08X}")
    keep = []   # buffers must outlive SetValue
    try:
        for pid, value in props:   # relaunch props first, ID last
            buf = ctypes.create_unicode_buffer(value)
            keep.append(buf)
            pv = _PROPVARIANT(vt=_VT_LPWSTR,
                              pwsz=ctypes.cast(buf, ctypes.c_void_p).value)
            key = _PROPERTYKEY(_GUID(_FMTID_AUMID), pid)
            hr = _call(store, 6, ctypes.c_long,             # SetValue
                       ctypes.pointer(key), ctypes.pointer(pv))
            if hr != 0:
                raise OSError(f"SetValue pid={pid} hr=0x{hr & 0xFFFFFFFF:08X}")
        _call(store, 7, ctypes.c_long)                      # Commit
    finally:
        _call(store, 2, ctypes.c_ulong)                     # Release


def _set_window_icons(hwnd, ico):
    user32 = ctypes.windll.user32
    user32.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR,
                                  wintypes.UINT, ctypes.c_int, ctypes.c_int,
                                  wintypes.UINT]
    user32.LoadImageW.restype = wintypes.HANDLE
    user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT,
                                    wintypes.WPARAM, wintypes.LPARAM]
    user32.SendMessageW.restype = wintypes.LPARAM
    IMAGE_ICON, LR_LOADFROMFILE, WM_SETICON = 1, 0x10, 0x80
    for which, cx_metric, cy_metric in ((1, 11, 12),   # ICON_BIG: SM_CXICON
                                        (0, 49, 50)):  # ICON_SMALL: SM_CXSMICON
        cx = user32.GetSystemMetrics(cx_metric)
        cy = user32.GetSystemMetrics(cy_metric)
        h = user32.LoadImageW(None, ico, IMAGE_ICON, cx, cy, LR_LOADFROMFILE)
        if h:   # the window owns it now; never destroyed while it lives
            user32.SendMessageW(hwnd, WM_SETICON, which, h)


def stamp_window(hwnd, ico, launcher=None):
    """Give the board window the Argus taskbar identity. Returns a list of
    the layers that failed (empty = all good)."""
    if sys.platform != "win32" or not hwnd:
        return ["not windows / no hwnd"]
    failed = []
    ico = str(ico)
    ctypes.windll.ole32.CoInitializeEx(None, 2)   # STA; harmless if already
    props = []
    if launcher and os.path.isfile(str(launcher)):
        ps = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"),
                          r"System32\WindowsPowerShell\v1.0\powershell.exe")
        props.append((_PID_RELAUNCH_CMD,
                      f'"{ps}" -NoProfile -ExecutionPolicy Bypass '
                      f'-WindowStyle Hidden -File "{launcher}"'))
        props.append((_PID_RELAUNCH_NAME, DISPLAY_NAME))
    if os.path.isfile(ico):
        props.append((_PID_RELAUNCH_ICON, ico + ",0"))
    props.append((_PID_ID, AUMID))
    try:
        _set_window_props(hwnd, props)
    except Exception as e:
        failed.append(f"window props: {e!r}")
    if os.path.isfile(ico):
        try:
            _set_window_icons(hwnd, ico)
        except Exception as e:
            failed.append(f"icons: {e!r}")
    else:
        failed.append(f"icon file missing: {ico}")
    return failed
