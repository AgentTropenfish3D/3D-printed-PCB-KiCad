"""Ordner öffnen und das Dateimanager-Fenster nach vorne holen (nur Windows)."""
import ctypes
import os
import time
from ctypes import wintypes


def _windows(u):
    found = {}

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def collect(hwnd, _):
        if u.IsWindowVisible(hwnd):
            buf = ctypes.create_unicode_buffer(512)
            u.GetWindowTextW(hwnd, buf, 512)
            if buf.value:
                found[hwnd] = buf.value
        return True

    u.EnumWindows(collect, 0)
    return found


def open_in_front(folder):
    u = ctypes.WinDLL("user32")
    u.IsWindowVisible.argtypes = u.IsIconic.argtypes = [wintypes.HWND]
    u.SetForegroundWindow.argtypes = [wintypes.HWND]
    u.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    u.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]

    before = _windows(u)
    os.startfile(str(folder))
    target = None
    for _ in range(30):  # bis zu 3 s auf ein neues Fenster warten
        time.sleep(0.1)
        new = [h for h in _windows(u) if h not in before]
        if new:
            target = new[0]
            break
    if target is None:  # vorhandenes Fenster wurde wiederverwendet
        skip = ("KiCad", "PCB Editor", "Schematic", "3D-PCB")
        target = next((h for h, t in _windows(u).items()
                       if folder.name.lower() in t.lower() and not any(x in t for x in skip)), None)
    if target is None:
        return
    # Kurzer Alt-Druck: sonst verbietet Windows den Fokuswechsel aus dem Hintergrund
    u.keybd_event(0x12, 0, 0, 0)
    if u.IsIconic(target):
        u.ShowWindow(target, 9)
    u.SetForegroundWindow(target)
    u.keybd_event(0x12, 0, 2, 0)
