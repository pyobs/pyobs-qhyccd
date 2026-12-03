"""Open in mode 0 and take 2 s frames (2x2, telescope window) until killed. Prints one line per frame.

Usage: killee.py SDK. Exit 3 if the first frame is bad (empty or > 30 s late).
"""

import sys
import time

sys.path.insert(0, "tools")
import characterize as c  # noqa: E402

cam = c.Camera(sys.argv[1], 0, c.DEFAULT_USB_TRAFFIC)
cam.set_param(c.CONTROL_GAIN, 1600)
cam.set_param(c.CONTROL_OFFSET, 15)
cam.set_param(c.CONTROL_EXPOSURE, 2_000_000)
cam.set_roi(0, 0, 2106, 1425, 2)
n = 0
while True:
    n += 1
    t = time.monotonic()
    print(f"START {n} {time.time():.3f}", flush=True)
    try:
        a = cam.expose()
        took, mean = time.monotonic() - t, float(a.mean())
    except RuntimeError as e:
        took, mean = time.monotonic() - t, 0.0
        print(f"ERR {e}", flush=True)
    ok = mean > 100 and took < 32
    print(f"FRAME {n} {time.time():.3f} took={took:.1f} mean={mean:.1f} ok={ok}", flush=True)
    if not ok:
        sys.exit(3)
