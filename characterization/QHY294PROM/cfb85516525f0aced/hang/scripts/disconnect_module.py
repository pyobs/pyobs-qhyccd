"""Run the camera module with the cooler on and make the camera disconnect (fx3reset.py)."""

import asyncio
import logging
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[5]))
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
from pyobs_qhyccd import QHYCCDCamera  # noqa: E402

H = str(Path(__file__).with_name("fx3reset.py"))


async def main():
    cam = QHYCCDCamera(default_gain=1600, default_offset=15, cooling_warmup_on_close=False)
    await cam.open()
    await cam.set_cooling(True, 12.0, ramp=False)
    await asyncio.sleep(45)
    print("RESULT cooling", cam._current_temperature, await cam._get_cooling_hardware(), flush=True)
    print("RESULT open", flush=True)
    p = await asyncio.create_subprocess_exec(sys.executable, H)
    await p.wait()
    print("RESULT disconnected and back, temp", cam._current_temperature, flush=True)
    await asyncio.sleep(10)
    print("RESULT still alive after 10 s, temp", cam._current_temperature, flush=True)
    for k in range(4):
        t = time.monotonic()
        try:
            img = await cam._expose(1.0, False, asyncio.Event())
            r = f"mean {img.data.mean():.1f}"
        except Exception as e:
            r = f"{type(e).__name__}: {e}"
        print(f"RESULT frame {k} {time.monotonic()-t:.1f}s {r}", flush=True)
    await asyncio.sleep(45)
    print(
        "RESULT cooling", cam._current_temperature, await cam._get_cooling_hardware(), cam._cooling_target, flush=True
    )
    await cam._set_cooling_hardware(False, None)
    await cam.close()
    print("RESULT closed", flush=True)


asyncio.run(main())
