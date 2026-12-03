"""Reset the camera (fx3reset.py) between close and open within one process, like the module's recovery.

Usage: resetreopen.py CYCLES. Uses the pyobs_qhyccd driver (no CloseQHYCCD, so each cycle leaks a handle).

Does not work with SDK 25.9.29.10 (3 Dec 2026): when the camera disconnects, the SDK's own unplug handler calls
CloseQHYCCD on the leaked handle and the process aborts. With that handler disabled, the first frame after the reset
fails. A new process works, and so does patch_close() of the driver (see recover_module.py).
"""

import sys
import time
from pathlib import Path

sys.path[:0] = [str(Path(__file__).parent), str(Path(__file__).parents[5])]
import fx3reset  # noqa: E402

from pyobs_qhyccd.qhyccddriver import Control, QHYCCDDriver, set_log_level  # noqa: E402

set_log_level(0)


def open_and_expose(label: str) -> QHYCCDDriver:
    t = time.monotonic()
    devices = QHYCCDDriver.list_devices()
    driver = QHYCCDDriver(devices[0])
    driver.open()
    opened = time.monotonic() - t
    driver.set_param(Control.CONTROL_GAIN, 1600)
    driver.set_param(Control.CONTROL_OFFSET, 15)
    driver.set_bits_mode(16)
    driver.set_param(Control.CONTROL_EXPOSURE, 1_000_000)
    driver.set_bin_mode(1, 1)
    driver.set_resolution(0, 0, 4212, 2850)
    t = time.monotonic()
    driver.expose_single_frame()
    mean = float(driver.get_single_frame().mean())
    print(f"{label}: open {opened:.1f}s, frame {time.monotonic() - t:.1f}s, mean {mean:.1f}", flush=True)
    return driver


driver = open_and_expose("start")
for n in range(1, int(sys.argv[1]) + 1):
    driver.close()
    if fx3reset.main() != 0:
        sys.exit("reset failed")
    time.sleep(3)
    driver = open_and_expose(f"cycle {n}")
driver.close()
print("done")
