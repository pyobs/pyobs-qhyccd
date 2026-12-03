"""Open in mode 0, take N 2 s frames (2x2, telescope window, gain 1600, offset 15), close normally (no CloseQHYCCD).

Usage: frames.py SDK N. Prints the open time and one line per frame; exit 3 on a bad frame (empty or > 30 s late).
"""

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
bad = False
for n in range(1, int(sys.argv[2]) + 1):
    t = time.monotonic()
    try:
        mean = float(cam.expose().mean())
    except RuntimeError as e:
        mean = 0.0
        print(f"ERR {e}", flush=True)
    took = time.monotonic() - t
    ok = mean > 100 and took < 32
    print(f"FRAME {n} {time.strftime('%T')} took={took:.1f} mean={mean:.1f} ok={ok}", flush=True)
    if not ok:
        bad = True
        break
t = time.monotonic()
cam.close()
print(f"CLOSED {time.monotonic() - t:.1f}s", flush=True)
sys.exit(3 if bad else 0)
