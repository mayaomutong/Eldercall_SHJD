"""Load the Windows ICU ABI required by Qt, independently of the caller's PATH."""
from __future__ import annotations

import ctypes
import os
from pathlib import Path

_system_icu = None


def prepare_qt() -> str | None:
    global _system_icu
    if os.name != "nt":
        return None
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetSystemDirectoryW.argtypes = [wintypes.LPWSTR, wintypes.UINT]
    kernel.GetSystemDirectoryW.restype = wintypes.UINT
    directory = ctypes.create_unicode_buffer(32768)
    length = kernel.GetSystemDirectoryW(directory, len(directory))
    if not length or length >= len(directory):
        raise ctypes.WinError(ctypes.get_last_error())
    if _system_icu is None:
        # Qt imports unsuffixed Windows ICU C functions. Poppler's ICU exports
        # version-suffixed symbols and cannot replace this library.
        _system_icu = ctypes.WinDLL(str(Path(directory.value) / "icuuc.dll"), winmode=0x00000800)
        getattr(_system_icu, "ucnv_open")
    kernel.GetModuleFileNameW.argtypes = [wintypes.HMODULE, wintypes.LPWSTR, wintypes.DWORD]
    kernel.GetModuleFileNameW.restype = wintypes.DWORD
    filename = ctypes.create_unicode_buffer(32768)
    if not kernel.GetModuleFileNameW(_system_icu._handle, filename, len(filename)):
        raise ctypes.WinError(ctypes.get_last_error())
    return filename.value
