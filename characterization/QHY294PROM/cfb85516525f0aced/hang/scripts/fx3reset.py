"""Reset the USB chip of the camera, so that the PC loads its firmware again (see pyobs_qhyccd/usbreset.py).

Nothing else may have the camera open. Usage: fx3reset.py
"""

import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[5]))
from pyobs_qhyccd.usbreset import CameraResetError, reset_camera  # noqa: E402


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        reset_camera()
    except CameraResetError as e:
        print(e)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
