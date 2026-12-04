"""Encrypts secrets for the current Windows user (DPAPI), so the token is never stored in clear text."""
import base64
import ctypes
from ctypes import wintypes


class _Blob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _to_blob(data: bytes) -> _Blob:
    buf = ctypes.create_string_buffer(data, len(data))
    return _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))


def _from_blob(blob: _Blob) -> bytes:
    data = ctypes.string_at(blob.pbData, blob.cbData)
    ctypes.windll.kernel32.LocalFree(blob.pbData)
    return data


def protect(text: str) -> str:
    if not text:
        return ""
    src, out = _to_blob(text.encode("utf-8")), _Blob()
    if not ctypes.windll.crypt32.CryptProtectData(ctypes.byref(src), "PBI_Assistant", None, None, None, 0x01, ctypes.byref(out)):
        raise OSError("Could not encrypt the token")
    return base64.b64encode(_from_blob(out)).decode()


def unprotect(stored: str) -> str:
    if not stored:
        return ""
    try:
        src, out = _to_blob(base64.b64decode(stored)), _Blob()
        if not ctypes.windll.crypt32.CryptUnprotectData(ctypes.byref(src), None, None, None, None, 0x01, ctypes.byref(out)):
            return ""
        return _from_blob(out).decode("utf-8")
    except Exception:  # noqa: BLE001
        return ""
