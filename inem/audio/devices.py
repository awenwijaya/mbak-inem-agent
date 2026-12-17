"""Which microphone macOS is using right now (Control Center > Sound / System Settings > Sound > Input).

PortAudio reads the device list and the default only once, so it never notices when Master puts on AirPods.
CoreAudio is asked directly instead (a cheap call, fine to poll every second). No extra dependencies: ctypes.
"""
from __future__ import annotations

import ctypes
import sys

_CA = _CF = None


class _Addr(ctypes.Structure):
    _fields_ = [("mSelector", ctypes.c_uint32), ("mScope", ctypes.c_uint32), ("mElement", ctypes.c_uint32)]


def _cc(s: str) -> int:
    return int.from_bytes(s.encode("ascii"), "big")


SYSTEM_OBJECT = 1
DEFAULT_INPUT = _cc("dIn ")
NAME = _cc("lnam")
GLOBAL = _cc("glob")
UTF8 = 0x08000100


def _libs():
    global _CA, _CF
    if _CA is None:
        _CA = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/CoreAudio.framework/CoreAudio")
        _CF = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        _CA.AudioObjectGetPropertyData.argtypes = [ctypes.c_uint32, ctypes.POINTER(_Addr), ctypes.c_uint32,
                                                   ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32), ctypes.c_void_p]
        _CA.AudioObjectGetPropertyData.restype = ctypes.c_int32
        _CF.CFStringGetCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
        _CF.CFStringGetCString.restype = ctypes.c_bool
        _CF.CFRelease.argtypes = [ctypes.c_void_p]
    return _CA, _CF


def default_input() -> tuple[int, str] | None:
    """(CoreAudio device id, name) of the input macOS uses now, or None if unknown / not macOS."""
    if sys.platform != "darwin":
        return None
    try:
        ca, cf = _libs()
        dev = ctypes.c_uint32(0)
        size = ctypes.c_uint32(ctypes.sizeof(dev))
        addr = _Addr(DEFAULT_INPUT, GLOBAL, 0)
        if ca.AudioObjectGetPropertyData(SYSTEM_OBJECT, ctypes.byref(addr), 0, None, ctypes.byref(size),
                                         ctypes.byref(dev)) != 0 or not dev.value:
            return None
        ref = ctypes.c_void_p()
        size = ctypes.c_uint32(ctypes.sizeof(ref))
        addr = _Addr(NAME, GLOBAL, 0)
        if ca.AudioObjectGetPropertyData(dev.value, ctypes.byref(addr), 0, None, ctypes.byref(size),
                                         ctypes.byref(ref)) != 0 or not ref.value:
            return dev.value, ""
        buf = ctypes.create_string_buffer(512)
        ok = cf.CFStringGetCString(ref, buf, len(buf), UTF8)
        cf.CFRelease(ref)
        return dev.value, buf.value.decode("utf-8", "replace") if ok else ""
    except Exception:
        return None
