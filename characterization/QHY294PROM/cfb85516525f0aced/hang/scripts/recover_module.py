"""Run the camera module, provoke empty frames with usbreset and let it recover. Usage: recover_module.py CYCLES"""

import asyncio
import logging
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[5]))
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
from pyobs_qhyccd import QHYCCDCamera  # noqa: E402


async def frame(cam, label):
    t = time.monotonic()
    try:
        img = await cam._expose(1.0, False, asyncio.Event())
        r = f"mean {img.data.mean():.1f}"
    except Exception as e:
        r = f"{type(e).__name__}: {e}"
    print(f"RESULT {label} frame {time.monotonic()-t:.1f}s {r}", flush=True)


async def main():
    cam = QHYCCDCamera(default_gain=1600, default_offset=15, cooling_warmup_on_close=False)
    t = time.monotonic()
    await cam.open()
    print(f"RESULT open {time.monotonic()-t:.1f}s", flush=True)
    await cam.set_cooling(True, 10.0, ramp=False)
    await asyncio.sleep(60)
    print(f"RESULT temp {cam._current_temperature:.1f} cooling {await cam._get_cooling_hardware()}", flush=True)
    for n in range(int(sys.argv[1])):
        await frame(cam, "good")
        print(
            "RESULT",
            subprocess.run(["usbreset", "1618:c297"], capture_output=True, text=True).stdout.strip(),
            flush=True,
        )
        await asyncio.sleep(3)
        await frame(cam, f"cycle {n} provoked")
        print(
            f"RESULT temp after recovery {cam._current_temperature:.1f} cooling {await cam._get_cooling_hardware()}",
            flush=True,
        )
        for _ in range(3):
            await frame(cam, f"cycle {n} after")
        await asyncio.sleep(40)
        print(
            f"RESULT temp 40s later {cam._current_temperature:.1f} cooling {await cam._get_cooling_hardware()}",
            flush=True,
        )
    await cam._set_cooling_hardware(False, None)
    await cam.close()
    print("RESULT closed", flush=True)


asyncio.run(main())
