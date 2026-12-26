"""Demangle Itanium kernel names. The mangled name is always kept.

``abi::__cxa_demangle`` from libstdc++ is tried first, then ``c++filt`` on
PATH, then the mangled name itself. A name that does not start with
``_Z`` is stored as-is. Template arguments stay in the demangled name.
"""
from __future__ import annotations

import ctypes
import shutil
import subprocess
from dataclasses import dataclass

DEMANGLE_CXXABI = "cxxabi"
DEMANGLE_CXXFILT = "c++filt"
DEMANGLE_NONE = "none"


@dataclass(frozen=True)
class DemangleResult:
    name: str
    name_mangled: str
    demangler: str


_cxa = None
_cxa_failed = False
_libc = None


def _load_cxa():
    global _cxa, _cxa_failed, _libc
    if _cxa is not None or _cxa_failed:
        return _cxa
    try:
        lib = ctypes.CDLL("libstdc++.so.6")
        fn = lib.__cxa_demangle
        fn.argtypes = [
            ctypes.c_char_p, ctypes.c_char_p,
            ctypes.POINTER(ctypes.c_size_t), ctypes.POINTER(ctypes.c_int),
        ]
        fn.restype = ctypes.c_void_p
        _libc = ctypes.CDLL("libc.so.6")
        _libc.free.argtypes = [ctypes.c_void_p]
        _cxa = fn
        return _cxa
    except (OSError, AttributeError):
        _cxa_failed = True
        return None


def _demangle_cxxabi(mangled: str) -> str | None:
    fn = _load_cxa()
    if fn is None or _libc is None:
        return None
    status = ctypes.c_int(0)
    ptr = fn(mangled.encode("utf-8"), None, None, ctypes.byref(status))
    if not ptr or status.value != 0:
        if ptr:
            _libc.free(ptr)
        return None
    try:
        return ctypes.cast(ptr, ctypes.c_char_p).value.decode("utf-8", "replace")
    finally:
        _libc.free(ptr)


def _demangle_cxxfilt(mangled: str) -> str | None:
    exe = shutil.which("c++filt")
    if not exe:
        return None
    try:
        proc = subprocess.run(
            [exe, mangled], capture_output=True, text=True, timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    text = (proc.stdout or "").strip()
    if not text or text == mangled:
        return None
    return text


def demangle(mangled: str) -> DemangleResult:
    """Return the demangled name, the original mangled name, and which tool ran."""
    if not mangled.startswith("_Z"):
        return DemangleResult(name=mangled, name_mangled=mangled,
                              demangler=DEMANGLE_NONE)
    got = _demangle_cxxabi(mangled)
    if got:
        return DemangleResult(name=got, name_mangled=mangled,
                              demangler=DEMANGLE_CXXABI)
    got = _demangle_cxxfilt(mangled)
    if got:
        return DemangleResult(name=got, name_mangled=mangled,
                              demangler=DEMANGLE_CXXFILT)
    return DemangleResult(name=mangled, name_mangled=mangled,
                          demangler=DEMANGLE_NONE)


def demangler_used(results: list[DemangleResult]) -> str:
    """The demangler recorded in ``gpu_witness_limits.demangler``."""
    order = (DEMANGLE_CXXABI, DEMANGLE_CXXFILT, DEMANGLE_NONE)
    seen = {r.demangler for r in results}
    for name in order:
        if name in seen:
            return name
    return DEMANGLE_NONE
