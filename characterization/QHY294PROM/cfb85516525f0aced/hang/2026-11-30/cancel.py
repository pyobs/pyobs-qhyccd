"""Open in mode 0, call CancelQHYCCDExposingAndReadout, take a 2 s frame; twice. Usage: cancel.py SDK"""

import sys
import time

sys.path.insert(0, "tools")
import characterize as c  # noqa: E402

t = time.monotonic()
cam = c.Camera(sys.argv[1], 0, c.DEFAULT_USB_TRAFFIC)
print(f"OPEN {time.monotonic() - t:.1f}s", flush=True)
cam.set_param(c.CONTROL_GAIN, 1600)
cam.set_param(c.CONTROL_OFFSET, 15)
cam.set_param(c.CONTROL_EXPOSURE, 2_000_000)
cam.set_roi(0, 0, 2106, 1425, 2)
for i in (1, 2):
    t = time.monotonic()
    r = cam.lib.CancelQHYCCDExposingAndReadout(cam.handle)
    print(f"CANCEL {i} ret={r} {time.monotonic() - t:.1f}s", flush=True)
    t = time.monotonic()
    try:
        mean = float(cam.expose().mean())
    except RuntimeError as e:
        mean = 0.0
        print(f"ERR {e}", flush=True)
    print(f"FRAME {i} took={time.monotonic() - t:.1f} mean={mean:.1f}", flush=True)
    if mean > 100:
        break
cam.close()
