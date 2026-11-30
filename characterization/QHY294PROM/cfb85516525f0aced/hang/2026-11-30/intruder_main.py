"""Short exposures while the 12 V plug of the camera is pulled and plugged in again by hand.

Usage: powerpull.py DURATION_S [SDK]

longrun2.py with exposures of 0, 2 and 5 s in binning 1x1 and 2x2. Logs the start of each exposure and the cooler
(temperature, PWM) every 0.5 s between frames with millisecond times, so a pull shows up in the log. Bad frames and
recovery as in longrun2.py.
"""

import json
import random
import subprocess
import sys
import threading
import time

import numpy as np

sys.path.insert(0, "tools")
import characterize as c  # noqa: E402

S = "."
LIB = sys.argv[2] if len(sys.argv) > 2 else "libqhyccd.so.25.6.16.15"
EXPOSURES = [(0.0, 1), (2.0, 2), (5.0, 1)]
GAIN, OFFSET = 1600, 15
WIDTH, HEIGHT = 4212, 2850
BINNINGS = [(2, 1), (1, 1)]
SETPOINT = -5.0

duration = float(sys.argv[1])
lock = threading.RLock()
for name in ("get_param", "set_param", "set_roi", "expose"):
    orig = getattr(c.Camera, name)

    def wrapped(self, *a, _orig=orig, **k):
        with lock:
            return _orig(self, *a, **k)

    setattr(c.Camera, name, wrapped)

seed = int(time.time())
rng = random.Random(seed)
out = open(f"{S}/intruder_main.jsonl", "a")


loglock = threading.Lock()


def log(**rec) -> None:
    rec["time"] = time.strftime("%F %T") + f".{int(time.time() % 1 * 1000):03d}"
    with loglock:
        out.write(json.dumps(rec) + "\n")
        out.flush()


def pick(choices):
    return rng.choices([c_ for c_, _ in choices], [w for _, w in choices])[0]


state = {"temp": None, "pwm": None}
stop = threading.Event()


def poller(cam_ref: list) -> None:
    while not stop.wait(0.5):
        cam = cam_ref[0]
        if cam is None:
            continue
        try:
            state["temp"], state["pwm"] = cam.temperature(), cam.power()
            log(event="poll", temp=state["temp"], pwm=state["pwm"])
        except Exception as e:
            state["temp"] = f"error {e}"
            log(event="poll", error=str(e)[:80])


def frame(cam: c.Camera, exposure: float, bins: int) -> dict:
    w, h = WIDTH, HEIGHT
    cam.set_param(c.CONTROL_GAIN, GAIN)
    cam.set_param(c.CONTROL_OFFSET, OFFSET)
    cam.set_param(c.CONTROL_EXPOSURE, max(int(exposure * 1e6), cam.min_exposure_us))
    cam.set_roi(0, 0, w // bins, h // bins, bins)
    t = time.monotonic()
    log(event="expstart", exp=exposure, bin=bins)
    try:
        a = cam.expose()
    except RuntimeError as e:
        return dict(ok=False, why=str(e)[:60], took=round(time.monotonic() - t, 1), mean=0.0)
    took = time.monotonic() - t
    mean = float(a.mean())
    rec = dict(ok=True, took=round(took, 1), mean=round(mean, 1), shape=list(a.shape))
    if took - exposure > 30 or mean < 100:
        rows = np.flatnonzero(a.any(axis=1))
        rec.update(
            ok=False,
            why="late" if took - exposure > 30 else "low mean",
            zeros=int((a == 0).sum()),
            size=int(a.size),
            min=int(a.min()),
            max=int(a.max()),
            nonzero_rows=len(rows),
            first_rows=rows[:10].tolist(),
        )
        np.save(f"{S}/intruder_main_bad_{time.strftime('%m%d_%H%M%S')}.npy", a)
    return rec


def reopen(cam_ref: list, mode: int) -> c.Camera:
    old = cam_ref[0]
    cam_ref[0] = None
    with lock:
        old.close()
    cam = c.Camera(LIB, mode, c.DEFAULT_USB_TRAFFIC)
    cam.set_param(c.CONTROL_COOLER, SETPOINT)
    cam_ref[0] = cam
    return cam


log(event="start", seed=seed, duration=duration, sdk=LIB, gain=GAIN, offset=OFFSET, window=[WIDTH, HEIGHT])
cam_ref = [c.Camera(LIB, 0, c.DEFAULT_USB_TRAFFIC)]
cam_ref[0].set_param(c.CONTROL_COOLER, SETPOINT)
log(event="info", read_mode=cam_ref[0].info["ReadMode"])
threading.Thread(target=poller, args=(cam_ref,), daemon=True).start()
end = time.time() + duration
n = bad = 0
try:
    while time.time() < end:
        n += 1
        exposure, bins = pick(EXPOSURES), pick(BINNINGS)
        rec = frame(cam_ref[0], exposure, bins)
        log(event="frame", n=n, exp=exposure, bin=bins, temp=state["temp"], pwm=state["pwm"], **rec)
        if rec["ok"]:
            continue
        bad += 1
        kern = subprocess.run(["journalctl", "-k", "--since", "-5min"], capture_output=True, text=True).stdout
        usb = subprocess.run(["lsusb"], capture_output=True, text=True).stdout
        log(
            event="hang",
            n=n,
            kernel_usb=[line for line in kern.splitlines() if "usb" in line.lower()][-10:],
            lsusb=[line for line in usb.splitlines() if "1618" in line],
        )
        recovered = None
        for how, mode in (
            ("retry same handle", None),
            ("reopen same mode", 0),
            ("other mode", 1),
            ("back to mode 0", 0),
        ):
            cam = cam_ref[0] if mode is None else reopen(cam_ref, mode)
            r = frame(cam, 0.0, 2)
            log(event="recover", how=how, mode=mode, **r)
            if r["ok"] and mode in (None, 0):
                recovered = how
                break
        if recovered is None:
            log(event="stop", reason="recovery failed")
            sys.exit(3)
finally:
    stop.set()
    cam = cam_ref[0]
    if cam is not None:
        with lock:
            cam.set_param(c.CONTROL_MANULPWM, 0)
            cam.close()
    log(event="end", frames=n, bad=bad)
