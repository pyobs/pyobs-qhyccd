"""Unit tests for the USB reset, with a fake sysfs and no hardware."""

import threading
from pathlib import Path
from typing import Any

import pytest

from pyobs_qhyccd import usbreset
from pyobs_qhyccd.usbreset import CameraResetError, reset_camera


def _add_camera(sysfs: Path, name: str = "2-7", product: str = "QHY294P-V241226", devnum: int = 7) -> None:
    device = sysfs / name
    device.mkdir()
    for key, value in {"idVendor": "1618", "product": product, "busnum": "2", "devnum": str(devnum)}.items():
        (device / key).write_text(f"{value}\n")


def _remove_camera(sysfs: Path, name: str = "2-7") -> None:
    for f in (sysfs / name).iterdir():
        f.unlink()
    (sysfs / name).rmdir()


@pytest.fixture
def sysfs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(usbreset, "_SYSFS", tmp_path)
    return tmp_path


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    nodes: list[Path] = []
    monkeypatch.setattr(usbreset, "_send_reset", nodes.append)
    return nodes


def test_control_request_number() -> None:
    # value of the kernel header for 64 bit
    if usbreset.ctypes.sizeof(usbreset.ctypes.c_void_p) == 8:
        assert usbreset._USBDEVFS_CONTROL == 0xC0185500


def test_waits_until_the_camera_is_back(sysfs: Path, sent: list[Path]) -> None:
    _add_camera(sysfs)
    threading.Timer(0.1, _remove_camera, [sysfs]).start()
    threading.Timer(0.3, _add_camera, [sysfs], {"devnum": 8}).start()

    reset_camera(timeout=5, settle=0)

    assert sent == [Path("/dev/bus/usb/002/007")]


def test_unknown_firmware_is_never_reset(sysfs: Path, sent: list[Path]) -> None:
    _add_camera(sysfs, product="QHY600-V230101")
    with pytest.raises(CameraResetError, match="Found 0 cameras"):
        reset_camera(timeout=0.1)
    assert sent == []


def test_two_cameras_are_not_reset(sysfs: Path, sent: list[Path]) -> None:
    _add_camera(sysfs)
    _add_camera(sysfs, "2-8", devnum=9)
    with pytest.raises(CameraResetError, match="Found 2 cameras"):
        reset_camera(timeout=0.1)
    assert sent == []


def test_camera_that_stays_away(sysfs: Path, sent: list[Path]) -> None:
    _add_camera(sysfs)
    threading.Timer(0.05, _remove_camera, [sysfs]).start()
    with pytest.raises(CameraResetError, match="did not come back"):
        reset_camera(timeout=0.3)


def test_usb_error(sysfs: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(_: Any) -> None:
        raise PermissionError("denied")

    _add_camera(sysfs)
    monkeypatch.setattr(usbreset, "_send_reset", fail)
    with pytest.raises(CameraResetError, match="denied"):
        reset_camera(timeout=0.1)
