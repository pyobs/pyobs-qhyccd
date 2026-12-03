"""Work around a bug in CloseQHYCCD of the QHYCCD SDK, in memory and without changing the library file.

CloseQHYCCD waits for a thread whose handle it never set (seen in SDK 25.9.29.10), which hangs or crashes the process.
The SDK also calls it by itself when a camera disconnects, so a USB reset (see usbreset) killed the process.

The library calls pthread_create and pthread_join through a table of addresses. patch_thread_join() replaces both
entries: threads that the library created are remembered, and waiting for any other "thread" is skipped.
"""

from __future__ import annotations

import atexit
import ctypes
import os
import platform
import struct
from typing import Any

_PT_DYNAMIC = 2
_DT_PLTRELSZ, _DT_STRTAB, _DT_SYMTAB, _DT_JMPREL = 2, 5, 6, 23
_R_X86_64_JUMP_SLOT = 7

_CREATE = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)
_JOIN = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_size_t, ctypes.c_void_p)

# the library calls these until the process ends, so they must never be garbage collected
_callbacks: list[Any] = []


class SdkPatchError(RuntimeError):
    """The library could not be patched, it is unchanged."""


class _DlInfo(ctypes.Structure):
    """Dl_info"""

    _fields_ = [
        ("dli_fname", ctypes.c_char_p),
        ("dli_fbase", ctypes.c_void_p),
        ("dli_sname", ctypes.c_char_p),
        ("dli_saddr", ctypes.c_void_p),
    ]


def _find_slots(mem: int, base: int, names: set[str]) -> dict[str, int]:
    """Addresses of the table entries for the given functions, in the library that is loaded at base (64 bit ELF)."""

    def read(address: int, fmt: str) -> tuple[Any, ...]:
        return struct.unpack(fmt, os.pread(mem, struct.calcsize(fmt), address))

    (phoff,), (phentsize, phnum) = read(base + 32, "<Q"), read(base + 54, "<HH")
    dynamic: dict[int, int] = {}
    for i in range(phnum):
        p_type, _, _, vaddr = read(base + phoff + i * phentsize, "<IIQQ")
        if p_type == _PT_DYNAMIC:
            address = base + vaddr
            while (entry := read(address, "<QQ"))[0] != 0:
                dynamic[entry[0]] = entry[1]
                address += 16

    # depending on its version, glibc has already added the base to these
    strtab, symtab, jmprel = (
        dynamic[tag] if dynamic[tag] >= base else base + dynamic[tag] for tag in (_DT_STRTAB, _DT_SYMTAB, _DT_JMPREL)
    )
    slots = {}
    for address in range(jmprel, jmprel + dynamic[_DT_PLTRELSZ], 24):
        offset, info = read(address, "<QQ")
        if info & 0xFFFFFFFF != _R_X86_64_JUMP_SLOT:
            continue
        (name_offset,) = read(symtab + (info >> 32) * 24, "<I")
        name = os.pread(mem, 32, strtab + name_offset).split(b"\0")[0].decode(errors="replace")
        if name in names:
            slots[name] = base + offset
    return slots


def patch_thread_join(function: Any) -> None:
    """Make a library skip pthread_join for threads that it did not create.

    Args:
        function: Any ctypes function of the library. Call this before the library creates threads.

    Raises:
        SdkPatchError: If this is not possible (only Linux on x86_64 is supported).
    """
    if platform.system() != "Linux" or platform.machine() != "x86_64":
        raise SdkPatchError("Only supported on Linux x86_64.")

    libc = ctypes.CDLL(None)
    info = _DlInfo()
    libc.dladdr.argtypes = [ctypes.c_void_p, ctypes.POINTER(_DlInfo)]
    if not libc.dladdr(ctypes.cast(function, ctypes.c_void_p), ctypes.byref(info)) or not info.dli_fbase:
        raise SdkPatchError("Could not find the library in memory.")

    real_create = _CREATE(("pthread_create", libc))
    real_join = _JOIN(("pthread_join", libc))
    threads: set[int] = set()

    def create(thread: int, attr: int | None, start: int | None, arg: int | None) -> int:
        result = real_create(thread, attr, start, arg)
        if result == 0:
            threads.add(ctypes.c_size_t.from_address(thread).value)
        return int(result)

    def join(thread: int, value: int | None) -> int:
        if thread not in threads:
            return 0
        threads.discard(thread)
        return int(real_join(thread, value))

    callbacks = {"pthread_create": _CREATE(create), "pthread_join": _JOIN(join)}

    # reading and writing through this file gives an error instead of a crash if an address is wrong
    try:
        mem = os.open("/proc/self/mem", os.O_RDWR)
    except OSError as e:
        raise SdkPatchError(f"Could not access the memory of the process: {e}") from e
    original: dict[int, bytes] = {}

    def restore() -> None:
        # Python functions cannot be called any more when the interpreter is gone
        for address, value in original.items():
            os.pwrite(mem, value, address)

    try:
        slots = _find_slots(mem, info.dli_fbase, set(callbacks))
        if set(slots) != set(callbacks):
            raise SdkPatchError("The library does not call pthread_create and pthread_join as expected.")
        for name, address in slots.items():
            value = os.pread(mem, 8, address)
            os.pwrite(mem, struct.pack("<Q", ctypes.cast(callbacks[name], ctypes.c_void_p).value), address)
            original[address] = value
    except (OSError, KeyError, struct.error, SdkPatchError) as e:
        restore()
        os.close(mem)
        raise e if isinstance(e, SdkPatchError) else SdkPatchError(f"Could not patch the library: {e}") from e

    _callbacks.extend(callbacks.values())
    atexit.register(restore)
