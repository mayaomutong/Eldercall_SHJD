from __future__ import annotations

import ctypes
import json
import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import NamedTemporaryFile
from ctypes import wintypes

from .config import home, validate_server_url


class Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]


def protect(data, encrypt):
    source = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    incoming = Blob(len(data), source)
    outgoing = Blob()
    crypt = ctypes.windll.crypt32
    if encrypt:
        ok = crypt.CryptProtectData(ctypes.byref(incoming), None, None, None, None, 1, ctypes.byref(outgoing))
    else:
        ok = crypt.CryptUnprotectData(ctypes.byref(incoming), None, None, None, None, 1, ctypes.byref(outgoing))
    if not ok:
        raise OSError("无法读取当前 Windows 用户的设备登记")
    try:
        return ctypes.string_at(outgoing.data, outgoing.size)
    finally:
        release = ctypes.windll.kernel32.LocalFree
        release.argtypes = [ctypes.c_void_p]
        release(outgoing.data)


def local_device_key(role, database=None):
    path = Path(database) if database else home(create=False) / "community.sqlite3"
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
            row = db.execute("SELECT value FROM meta WHERE key=?", (f"device:{role}",)).fetchone()
            return row[0] if row else ""
    except sqlite3.Error:
        return ""


def load_registration(role):
    if os.name != "nt":
        return None
    try:
        path = home(create=False) / f"{role}.device-registration"
        return validate_registration(json.loads(protect(path.read_bytes(), False)), role)
    except (OSError, ValueError):
        return None


def remember_registration(role, data):
    if os.name != "nt":
        raise OSError("设备登记需要 Windows 用户存储")
    path = home() / f"{role}.device-registration"
    write_registration(path, protect(json.dumps(data).encode(), True))


def validate_registration(data, role):
    if not isinstance(data, dict) or data.get("version") != 1 or data.get("role") != role:
        raise ValueError("登记文件格式不正确，或与当前终端角色不匹配。")
    if not all(isinstance(data.get(key), str) for key in ("address", "token", "certificate")):
        raise ValueError("登记文件不完整。")
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", data["token"]):
        raise ValueError("登记文件中的设备授权无效。")
    return {**data, "address": validate_server_url(data["address"])}


def write_registration(path, contents):
    path = Path(path)
    with NamedTemporaryFile(dir=path.parent, delete=False) as output:
        temporary = Path(output.name)
        try:
            output.write(contents)
            output.close()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)

