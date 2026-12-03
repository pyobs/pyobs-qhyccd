"""Reset the USB chip of a hanging camera, so that the PC loads its firmware again.

After a reboot of the PC with the camera powered, a QHY294PRO-M gives only empty frames. Its firmware has a vendor
request that makes the USB chip restart: the camera disconnects, comes back as the bootloader, and udev loads the
firmware. That cleared the hang (measured once, on 3 Dec 2026). It also switches the cooler off.

No other process may have the camera open: when the camera disconnects, the SDK (25.9.29.10) calls CloseQHYCCD by
itself, which aborts the process. In this process the SDK may be loaded if that was worked around (see sdkpatch).
"""

from __future__ import annotations

import ctypes
import fcntl
import logging
import os
import time
from pathlib import Path

log = logging.getLogger(__name__)

# firmware versions (USB product names) whose code was checked for the request; other numbers do other things
KNOWN_FIRMWARE = ("QHY294P-V241226",)
_VENDOR_ID = "1618"
_RESET_REQUEST = 0xDF
_SYSFS = Path("/sys/bus/usb/devices")
_USB_NODES = Path("/dev/bus/usb")


class CameraResetError(RuntimeError):
    """The camera was not reset, or it did not come back."""


class _CtrlTransfer(ctypes.Structure):
    """struct usbdevfs_ctrltransfer"""

    _fields_ = [
        ("bRequestType", ctypes.c_uint8),
        ("bRequest", ctypes.c_uint8),
        ("wValue", ctypes.c_uint16),
        ("wIndex", ctypes.c_uint16),
        ("wLength", ctypes.c_uint16),
        ("timeout", ctypes.c_uint32),
        ("data", ctypes.c_void_p),
    ]


# _IOWR('U', 0, struct usbdevfs_ctrltransfer)
_USBDEVFS_CONTROL = 0xC0005500 | ctypes.sizeof(_CtrlTransfer) << 16


def _read(device: Path, name: str) -> str:
    try:
        return (device / name).read_text().strip()
    except OSError:
        return ""


def _cameras() -> list[Path]:
    """Sysfs paths of the cameras running a known firmware."""
    return [d for d in _SYSFS.iterdir() if _read(d, "idVendor") == _VENDOR_ID and _read(d, "product") in KNOWN_FIRMWARE]


def _send_reset(node: Path) -> None:
    fd = os.open(node, os.O_RDWR)
    try:
        fcntl.ioctl(fd, _USBDEVFS_CONTROL, _CtrlTransfer(0x40, _RESET_REQUEST, 0, 0, 0, 2000, None))
    finally:
        os.close(fd)


def reset_camera(timeout: float = 30.0, settle: float = 2.0) -> None:
    """Reset the only camera with a known firmware and wait until it is back (takes about 5 s).

    Args:
        timeout: How long to wait for the camera to come back, in seconds.
        settle: How long to wait after that, in seconds.

    Raises:
        CameraResetError: If there is not exactly one such camera, the request failed, or the camera did not come back.
    """
    cameras = _cameras()
    if len(cameras) != 1:
        raise CameraResetError(f"Found {len(cameras)} cameras with firmware {', '.join(KNOWN_FIRMWARE)}, need one.")
    try:
        node = _USB_NODES / f"{int(_read(cameras[0], 'busnum')):03d}" / f"{int(_read(cameras[0], 'devnum')):03d}"
        _send_reset(node)
    except (OSError, ValueError) as e:
        raise CameraResetError(f"Could not send the reset to the camera: {e}") from e

    start = time.monotonic()
    gone = False
    while time.monotonic() - start < timeout:
        present = bool(_cameras())
        if gone and present:
            log.info("Camera came back %.1f s after the USB reset.", time.monotonic() - start)
            time.sleep(settle)
            return
        gone = gone or not present
        time.sleep(0.02)
    raise CameraResetError("The camera did not come back after the USB reset, unplug and replug its USB cable.")
