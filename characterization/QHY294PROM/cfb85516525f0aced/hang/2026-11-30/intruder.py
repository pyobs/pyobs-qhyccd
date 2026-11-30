"""Second process that touches the camera while another process has it open.

Usage: intruder.py SDK STAGES...   (stage = name:count:interval_s, names scan, open, openinit)

- scan: InitQHYCCDResource, ScanQHYCCD, GetQHYCCDId, ReleaseQHYCCDResource
- open: the same plus OpenQHYCCD and CloseQHYCCD on the camera in between
- openinit: the same plus SetQHYCCDReadMode(1), InitQHYCCD before CloseQHYCCD
Each SDK call is timed and logged to intruder.jsonl. Stops when the main log has a hang or stop.
"""

import ctypes
import json
import sys
import time

S = "."
lib = ctypes.CDLL(sys.argv[1])
lib.OpenQHYCCD.restype = ctypes.c_void_p
lib.OpenQHYCCD.argtypes = [ctypes.c_char_p]
for f in ("CloseQHYCCD", "InitQHYCCD"):
    getattr(lib, f).argtypes = [ctypes.c_void_p]
lib.SetQHYCCDReadMode.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
out = open(f"{S}/intruder.jsonl", "a")


def log(**rec) -> None:
    rec["time"] = time.strftime("%F %T") + f".{int(time.time() % 1 * 1000):03d}"
    out.write(json.dumps(rec) + "\n")
    out.flush()


def call(name, *args):
    t = time.monotonic()
    r = getattr(lib, name)(*args)
    return name, r, round(time.monotonic() - t, 2)


def main_broken() -> bool:
    try:
        with open(f"{S}/intruder_main.jsonl") as f:
            return any('"event": "hang"' in line or '"event": "stop"' in line for line in f)
    except FileNotFoundError:
        return False


def once(stage: str) -> list:
    calls = [call("InitQHYCCDResource"), call("ScanQHYCCD")]
    cam_id = ctypes.create_string_buffer(64)
    calls.append(call("GetQHYCCDId", 0, cam_id))
    if stage in ("open", "openinit"):
        name, h, dt = call("OpenQHYCCD", cam_id.value)
        calls.append((name, h or 0, dt))
        if h:
            if stage == "openinit":
                calls += [call("SetQHYCCDReadMode", h, 1), call("InitQHYCCD", h)]
            calls.append(call("CloseQHYCCD", h))
    calls.append(call("ReleaseQHYCCDResource"))
    return calls


for spec in sys.argv[2:]:
    stage, count, interval = spec.split(":")
    log(event="stage", stage=stage, count=int(count), interval=float(interval))
    for i in range(int(count)):
        if main_broken():
            log(event="stop", reason="main process hangs")
            sys.exit(0)
        calls = once(stage)
        log(event="touch", stage=stage, i=i, calls=[[n, int(r) if r is not None else None, dt] for n, r, dt in calls])
        time.sleep(float(interval))
log(event="end")
