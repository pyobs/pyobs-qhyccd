"""Log the cooler in a new process: coolreset.py SECONDS [SETPOINT]. Opens the camera, optionally writes a setpoint,
prints target, PWM (0 to 255) and sensor temperature every 5 s, and leaves the cooler as it is."""

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[5]))
from pyobs_qhyccd.qhyccddriver import Control, QHYCCDDriver, set_log_level  # noqa: E402

set_log_level(0)
driver = QHYCCDDriver(QHYCCDDriver.list_devices()[0])
driver.open()
if len(sys.argv) > 2:
    driver.set_param(Control.CONTROL_COOLER, float(sys.argv[2]))
end = time.monotonic() + float(sys.argv[1])
while True:
    values = [driver.get_param(c) for c in (Control.CONTROL_COOLER, Control.CONTROL_CURPWM, Control.CONTROL_CURTEMP)]
    print(time.strftime("%T"), "target {:.1f} pwm {:.0f} temp {:.1f}".format(*values), flush=True)
    if time.monotonic() >= end:
        break
    time.sleep(5)
driver.close()
