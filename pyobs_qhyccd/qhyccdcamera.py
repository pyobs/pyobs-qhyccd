import asyncio
import logging
import math
import threading
from datetime import UTC, datetime
from typing import Any

from pyobs.images import Image
from pyobs.interfaces import (
    Binning,
    BinningCapabilities,
    BinningState,
    GainState,
    IAbortable,
    IBinning,
    ICamera,
    ICooling,
    IGain,
    ITemperatures,
    IWindow,
    SensorReading,
    TemperaturesState,
    WindowCapabilities,
    WindowState,
)
from pyobs.mixins import CoolingRampMixin
from pyobs.modules.camera.basecamera import BaseCamera
from pyobs.utils.exceptions import AbortedError, GrabImageError
from pyobs.utils.frameheader import FrameSettings, make_frame_header
from pyobs.utils.parallel import event_wait

from .blocking import SDK_CALL_TIMEOUT, BlockingSdkMixin
from .qhyccddriver import (
    Control,
    EmptyFrameError,
    QHYCCDDriver,
    is_close_patched,
    is_library_loaded,
    patch_close,
    set_log_level,
    set_sdk_path,
)
from .usbreset import CameraResetError, reset_camera

log = logging.getLogger(__name__)

# after a failed readout: how long to wait for the SDK call to return (a hanging camera takes about 60 s), and the time
# limit for resetting the camera and opening it again (takes about 8 s, the reset alone gives up after 30 s)
HUNG_READOUT_WAIT = 90.0
REOPEN_TIMEOUT = 50.0
# time limit for the USB reset before the camera is opened (reset_on_open)
RESET_TIMEOUT = 45.0
UNPLUG = "Unplug USB and power of the camera."

# GetQHYCCDParam(CONTROL_COOLER) returns the last target that this process set, and -100 if it set none, even if the
# camera is still cooling to the target of an earlier process (measured on a QHY294PRO-M)
_COOLER_UNSET = -99.0
# a cooler that was left on is taken over if the sensor is at most this much warmer than the saved setpoint
_TAKEOVER_TOLERANCE = 5.0
# CONTROL_CURPWM and CONTROL_MANULPWM range
_PWM_MAX = 255.0
# GetQHYCCDParam returns this if it fails, which it always does after the camera disconnected
_PARAM_ERROR = float(0xFFFFFFFF)
# so many failed temperature readings in a row (one per second) mean that the camera is gone, and how long to wait
# between attempts to open it again
_LOST_AFTER = 3
_RECONNECT_DELAY = 10.0
_COOLING_CONTROLS = ("cooler", "temperature")


class QHYCCDCamera(
    CoolingRampMixin, BlockingSdkMixin, BaseCamera, ICamera, IWindow, IBinning, IAbortable, ICooling, IGain
):
    """A pyobs module for QHYCCD cameras."""

    __module__ = "pyobs_qhyccd"

    # the camera regulates by itself while it is closed (tested on a QHY294PRO-M), and open() takes the cooler over
    _cooling_survives_restart = True

    def __init__(
        self,
        setpoint: float = -10,
        params: dict[str, float] | None = None,
        cooling_step: float | None = None,
        cooling_wait: float | None = None,
        default_gain: float = 10,
        default_offset: float = 140,
        cooling_control: str = "cooler",
        pwm_wrap_workaround: bool = False,
        sdk: str | None = None,
        reset_on_open: bool = False,
        **kwargs: Any,
    ):
        """Initializes a new QHYCCDCamera.

        Cooling is ramped by CoolingRampMixin, see its cooling_* options (cooling_rate_warm, cooling_rate_cool,
        cooling_ramp_step, ...). The cooling rate defaults to 1 degC/min when cooling down, as before.

        Args:
            setpoint: Setpoint in degC that full_reset() cools to.
            cooling_step: Deprecated, use cooling_ramp_step.
            cooling_wait: Deprecated, use cooling_rate_warm/cooling_rate_cool (step / wait * 60 degC/min).
            default_gain: Gain applied on connect and restored by reset(), if the camera
                exposes a gain control.
            default_offset: Offset applied on connect and restored by reset(), if the camera
                exposes an offset control.
            cooling_control: How the setpoint is given to the camera. "cooler" (default) writes it to CONTROL_COOLER
                once per ramp step and the camera regulates by itself. "temperature" uses the SDK's
                ControlQHYCCDTemp, which the SDK wants to be called about once per second, so it is repeated every
                second with the commanded setpoint.
            pwm_wrap_workaround: Park the setpoint 5 degC above the sensor and ramp back when the cooler PWM is read
                above 250. This worked around a QHY bug where the cooler is reported to stop at high PWM, but on a
                QHY294PRO-M with a sufficient power supply a PWM of 255 for several minutes did no harm, and a supply
                that is too small gives the same symptom. Off by default; check the supply before enabling it.
            sdk: Path of libqhyccd.so of the QHYCCD SDK. None uses the environment variable QHYCCD_SDK, else
                /usr/local/lib/libqhyccd.so.
            reset_on_open: Reset the USB chip of the camera when the module starts, see usbreset. This clears the hang
                with empty frames after a reboot of the PC, takes about 5 s and switches the cooler off. Only done for
                firmware versions known to support it, and not if another module in this process uses the SDK. No
                other process may have the camera open, it would crash.
        """
        set_sdk_path(sdk)
        if cooling_control not in _COOLING_CONTROLS:
            raise ValueError(f"cooling_control must be one of {_COOLING_CONTROLS}, not {cooling_control!r}.")
        if cooling_step is not None or cooling_wait is not None:
            step = cooling_step if cooling_step is not None else 1.0
            wait = cooling_wait if cooling_wait is not None else 60.0
            log.warning("cooling_step and cooling_wait are deprecated, use cooling_ramp_step and cooling_rate_*.")
            kwargs.setdefault("cooling_ramp_step", step)
            kwargs.setdefault("cooling_rate_warm", step / wait * 60.0)
            kwargs.setdefault("cooling_rate_cool", step / wait * 60.0)
        kwargs.setdefault("cooling_rate_cool", 1.0)
        CoolingRampMixin.__init__(self, **kwargs)

        self._driver: QHYCCDDriver | None = None
        self._driver_lock = threading.Lock()
        self._setpoint = setpoint
        self._window = (0, 0, 0, 0)
        self._binning = (1, 1)
        self._effective_area = (0, 0, 0, 0)
        self._params = params
        self._cooling_control = cooling_control
        self._pwm_wrap_workaround = pwm_wrap_workaround
        self._wanted_setpoint = setpoint
        self._cooling_off = False
        self._current_temperature: float = 0.0
        self._default_gain = default_gain
        self._default_offset = default_offset
        self._gain: float | None = None
        self._offset: float | None = None
        self._reset_on_open = reset_on_open
        # True from opening the camera again after a failed readout until the next good frame
        self._reopened = False
        # whether the last reopen included a USB reset
        self._was_reset = False

        self.add_background_task(self._update_cooling)

    async def open(self) -> None:
        """Open module."""
        # before BaseCamera.open() starts the background tasks, which need the driver
        if self._reset_on_open:
            await self._run_blocking_or_raise(self._reset_camera, timeout=RESET_TIMEOUT)

        await BaseCamera.open(self)

        saved = await self._load_cooling()

        def _connect() -> tuple[int, int, bool]:
            set_log_level(0)
            patch_close()
            self._driver = driver = self._open_driver(self._default_gain, self._default_offset)
            take_over = self._init_cooling_state(driver, saved["commanded"] if saved is not None else None)

            chip = driver.get_chip_info()
            log.info("Chip  size:     %.3fx%.3f [mm]", chip[0], chip[1])
            log.info("Pixel size:     %.3fx %.3f [um]", chip[4], chip[5])
            log.info("Image size:     %dx%d", chip[2], chip[3])
            overscan = driver.get_overscan_area()
            log.info("Overscan Area:  %dx%d from %d,%d", overscan[2], overscan[3], overscan[0], overscan[1])
            effective = driver.get_effective_area()
            log.info("Effective Area: %dx%d from %d,%d", effective[2], effective[3], effective[0], effective[1])

            return chip[2], chip[3], take_over

        full_width, full_height, take_over = await self._run_blocking_or_raise(_connect)
        if take_over and saved is not None:
            # ramps from the sensor temperature
            await self.set_cooling(saved["setpoint"] is not None, saved["setpoint"] or 0.0)
        self._window = (0, 0, full_width, full_height)

        # publish static capabilities
        await self.comm.set_capabilities(
            IWindow,
            WindowCapabilities(
                full_frame_x=0, full_frame_y=0, full_frame_width=full_width, full_frame_height=full_height
            ),
        )
        await self.comm.set_capabilities(IBinning, BinningCapabilities(binnings=await self._available_binnings()))

        # publish initial states
        await self.comm.set_state(IWindow, WindowState(x=0, y=0, width=full_width, height=full_height))
        await self.comm.set_state(IBinning, BinningState(x=self._binning[0], y=self._binning[1]))

        def _get_gain_offset() -> tuple[float, float]:
            assert self._driver is not None
            return float(self._driver.get_param(Control.CONTROL_GAIN)), float(
                self._driver.get_param(Control.CONTROL_OFFSET)
            )

        gain, offset = await self._run_blocking_or_raise(_get_gain_offset)
        self._gain, self._offset = gain, offset
        await self.comm.set_state(IGain, GainState(gain=gain, offset=offset))

    @staticmethod
    def _reset_camera() -> None:
        """Reset the USB chip of the camera before the SDK is loaded (blocking). Problems are only logged."""
        if is_library_loaded():
            log.warning("Not resetting the camera, the QHYCCD SDK is already loaded in this process.")
            return
        try:
            reset_camera()
        except CameraResetError as e:
            log.warning("Resetting the camera failed: %s", e)

    @staticmethod
    def _open_driver(gain: float | None, offset: float | None) -> QHYCCDDriver:
        """Open the first camera and set USB traffic, gain, offset and 16 bit (blocking)."""
        devices = QHYCCDDriver.list_devices()
        if not devices:
            raise ValueError("No camera found.")
        driver = QHYCCDDriver(devices[0])
        driver.open()

        if driver.is_control_available(Control.CAM_COLOR):
            raise ValueError("Color cams are not supported.")

        if driver.is_control_available(Control.CONTROL_USBTRAFFIC):
            driver.set_param(Control.CONTROL_USBTRAFFIC, 60)

        if gain is not None and driver.is_control_available(Control.CONTROL_GAIN):
            driver.set_param(Control.CONTROL_GAIN, gain)

        if offset is not None and driver.is_control_available(Control.CONTROL_OFFSET):
            driver.set_param(Control.CONTROL_OFFSET, offset)

        if driver.is_control_available(Control.CONTROL_TRANSFERBIT):
            driver.set_bits_mode(16)

        return driver

    def _reopen_driver(self, reset: bool = True) -> None:
        """Close the camera, reset it and open it again with the current gain, offset, setpoint and params (blocking).

        Binning and window need nothing, they are written before every exposure. If the camera cannot be reset, it is
        only opened again. Without reset, the setpoint is left to the caller.
        """
        old, self._driver = self._driver, None
        if old is not None:
            try:
                old.close()
            except ValueError as e:
                log.warning("Closing the camera failed: %s", e)

        self._was_reset = False
        if reset and is_close_patched():
            try:
                reset_camera()
                self._was_reset = True
            except CameraResetError as e:
                log.warning("The camera was not reset: %s", e)

        driver = self._open_driver(self._gain, self._offset)
        if self._params is not None:
            self._set_custom_params(driver, self._params)
        if driver.is_control_available(Control.CONTROL_COOLER):
            if self._cooling_off:
                driver.set_param(Control.CONTROL_MANULPWM, 0)
            elif reset:
                # the cooler is off after a reset
                self._write_setpoint(driver, self._commanded_setpoint())
        self._driver = driver

    async def _reconnect(self, lost: QHYCCDDriver | None) -> None:
        """Open the camera again after it disconnected, or after opening it failed. Waits if that does not work.

        Args:
            lost: The driver that does not work any more, or None if there is none.
        """

        def _reopen() -> bool:
            # _recover_from_failed_readout() may have opened it in the meantime
            if self._driver is not lost:
                return False
            self._reopen_driver(reset=False)
            log.info("Camera is connected again.")
            return self._driver is not None and self._driver.is_control_available(Control.CONTROL_COOLER)

        try:
            if await self._run_blocking_or_raise(_reopen, timeout=REOPEN_TIMEOUT) and not self._cooling_off:
                # the sensor may be warm, so ramp from its temperature
                setpoint = self._commanded_setpoint()
                self._cooling_commanded = None
                if self._cooling_target is None:
                    await self.set_cooling(True, setpoint)
        except Exception as e:
            # the first attempt sets the driver to None
            log.log(logging.DEBUG if lost is None else logging.ERROR, "Could not open the camera, will retry: %s", e)
            await asyncio.sleep(_RECONNECT_DELAY)

    async def _recover_from_failed_readout(self, error: Exception) -> str:
        """Open the camera again after a readout that timed out or gave an empty frame, unless that did not help before.

        A hanging QHY294PRO-M returns an all-zero frame about 60 s late while the SDK reports success. A reset of the
        device under an open handle gives the same, and opening the camera again cleared that (measured). The hang after
        a reboot of the PC needs a reset of the USB chip (see usbreset), so that is done before opening.

        Returns:
            The message for the GrabImageError.
        """
        log.error("Readout failed (%s), the camera may hang.", error)
        # a readout that timed out still holds the driver lock until the SDK returns
        if not await self._run_blocking(lambda: None, timeout=HUNG_READOUT_WAIT):
            return (
                f"Readout failed ({error}) and the SDK did not return within {HUNG_READOUT_WAIT:.0f} s. "
                f"{self._restart_hint()}"
            )
        if self._reopened:
            return f"Readout failed again after opening the camera again ({error}). {self._restart_hint()}"
        log.info("Resetting the camera and opening it again...")
        try:
            await self._run_blocking_or_raise(self._reopen_driver, timeout=REOPEN_TIMEOUT)
        except Exception as e:
            log.exception("Opening the camera again failed.")
            return f"Readout failed ({error}) and opening the camera again failed ({e}). {self._restart_hint()}"
        self._reopened = True
        log.warning("Camera opened again after a failed readout.")
        return f"Readout failed ({error}). The camera was opened again, the exposure can be repeated."

    def _restart_hint(self) -> str:
        """What to do if opening the camera again did not help."""
        if self._was_reset:
            return UNPLUG
        if self._reset_on_open:
            return f"Restart the module, which resets the camera. If that does not help: {UNPLUG}"
        return f"Restart the module with reset_on_open set to true. If that does not help: {UNPLUG}"

    @property
    def _cooling_file(self) -> str:
        """VFS path of the saved cooling state. Computed lazily, the module name depends on comm."""
        return f"/pyobs/modules/{self.name or 'qhyccd'}/cooling.yaml"

    async def _load_cooling(self) -> dict[str, float | None] | None:
        """Read what _save_cooling() wrote, or None if the cooler was off or nothing usable was saved."""
        try:
            state = await self.vfs.read_yaml(self._cooling_file)
            if state["commanded"] is None:
                return None
            setpoint = state["setpoint"]
            return {
                "commanded": float(state["commanded"]),
                "setpoint": float(setpoint) if setpoint is not None else None,
            }
        except FileNotFoundError:
            return None
        except Exception as e:
            log.warning("Could not read the cooling state from %s: %s", self._cooling_file, e)
            return None

    async def _save_cooling(self, commanded: float | None) -> None:
        """Save the cooling state, since a new process cannot read it from the camera. A failure is only logged.

        Args:
            commanded: Setpoint that the camera has now, None if the cooler is off.
        """
        # where a running ramp ends, None if it warms up and switches the cooler off
        setpoint = self._cooling_target[1] if self._cooling_target is not None else commanded
        try:
            await self.vfs.write_yaml(self._cooling_file, {"commanded": commanded, "setpoint": setpoint})
        except Exception as e:
            log.warning("Could not write the cooling state to %s: %s", self._cooling_file, e)

    def _init_cooling_state(self, driver: QHYCCDDriver, commanded: float | None = None) -> bool:
        """Find out whether the cooler was left running (blocking).

        The camera keeps cooling to its last target when the process ends, but a new process cannot read that target. If
        one was saved and the sensor is still cold, the cooler is taken over. Otherwise it is switched off with PWM 0,
        which also makes CONTROL_CURPWM read a defined value (it reads garbage until a PWM was set).

        Args:
            driver: The open camera.
            commanded: Saved setpoint of the cooler, None if it was off or is not known.

        Returns:
            Whether the caller has to continue the saved cooling.
        """
        if not driver.is_control_available(Control.CONTROL_COOLER):
            return False
        if float(driver.get_param(Control.CONTROL_COOLER)) > _COOLER_UNSET:
            return False
        if commanded is not None:
            temperature = float(driver.get_param(Control.CONTROL_CURTEMP))
            if temperature <= commanded + _TAKEOVER_TOLERANCE:
                log.info("The cooler was left on at %.1f°C, continuing at %.1f°C.", commanded, temperature)
                return True
            log.warning("The cooler was left on at %.1f°C, but the sensor is at %.1f°C.", commanded, temperature)
        driver.set_param(Control.CONTROL_MANULPWM, 0)
        self._cooling_off = True
        return False

    async def reset(self, **kwargs: Any) -> None:
        """Reset gain and offset to their configured defaults."""
        await BaseCamera.reset(self, **kwargs)
        await self.set_gain(self._default_gain)
        await self.set_offset(self._default_offset)

    async def full_reset(self, **kwargs: Any) -> None:
        """Reset the device completely, including cooling and any custom SDK parameters."""
        await self.reset(**kwargs)

        if self._setpoint is not None:
            await self.set_cooling(True, self._setpoint)

        if self._params is not None:
            params = self._params
            if self._driver is None:
                raise ValueError("No camera driver.")
            driver = self._driver
            await self._run_blocking_or_raise(lambda: self._set_custom_params(driver, params))

    @staticmethod
    def _set_custom_params(driver: QHYCCDDriver, params: dict[str, float]) -> None:
        """Write the params of the configuration, e.g. {"usbtraffic": 30} to CONTROL_USBTRAFFIC (blocking)."""
        for key, value in params.items():
            p = "CONTROL_" + key.upper()
            if hasattr(Control, p):
                control_param = getattr(Control, p)
                log.info("Setting %s to %s.", control_param, value)
                driver.set_param(control_param, value)

    async def _available_binnings(self) -> list[Binning]:
        if self._driver is None:
            return []
        driver = self._driver

        def _get() -> list[Binning]:
            binnings = []
            if driver.is_control_available(Control.CAM_BIN1X1MODE):
                binnings.append(Binning(x=1, y=1))
            if driver.is_control_available(Control.CAM_BIN2X2MODE):
                binnings.append(Binning(x=2, y=2))
            if driver.is_control_available(Control.CAM_BIN3X3MODE):
                binnings.append(Binning(x=3, y=3))
            if driver.is_control_available(Control.CAM_BIN4X4MODE):
                binnings.append(Binning(x=4, y=4))
            return binnings

        return await self._run_blocking_or_raise(_get)

    async def close(self) -> None:
        """Close the module."""
        await super().close()

        if self._driver:
            if not await self._run_blocking(self._driver.close):
                log.error("Timed out closing QHYCCD camera after %.1fs.", SDK_CALL_TIMEOUT)

    async def set_window(self, left: int, top: int, width: int, height: int, **kwargs: Any) -> None:
        """Set the camera window.

        Args:
            left: X offset of window.
            top: Y offset of window.
            width: Width of window.
            height: Height of window.
        """
        self._window = (left, top, width, height)
        log.info("Setting window to %dx%d at %d,%d...", width, height, left, top)
        await self.comm.set_state(IWindow, WindowState(x=left, y=top, width=width, height=height))

    async def set_binning(self, x: int, y: int, **kwargs: Any) -> None:
        """Set the camera binning.

        Args:
            x: X binning.
            y: Y binning.
        """
        self._binning = (x, y)
        log.info("Setting binning to %dx%d...", x, y)
        await self.comm.set_state(IBinning, BinningState(x=x, y=y))

    async def _prepare_driver_for_exposure(self, exposure_time: float) -> None:
        if self._driver is None:
            raise ValueError("No camera driver.")
        driver = self._driver

        log.info("Set binning to %dx%d.", self._binning[0], self._binning[1])

        width = int(math.floor(self._window[2]) / self._binning[0])
        height = int(math.floor(self._window[3]) / self._binning[1])
        log.info(
            "Set window to %dx%d (binned %dx%d) at %d,%d.",
            self._window[2],
            self._window[3],
            width,
            height,
            self._window[0],
            self._window[1],
        )

        def _prepare() -> tuple[int, int, int, int]:
            driver.set_bin_mode(*self._binning)
            driver.set_resolution(self._window[0], self._window[1], width, height)
            driver.set_param(Control.CONTROL_EXPOSURE, int(exposure_time * 1000.0 * 1000.0))
            return driver.get_effective_area()

        eff = await self._run_blocking_or_raise(_prepare)
        self._effective_area = (eff[0], eff[1], eff[2] * self._binning[0], eff[3] * self._binning[1])

    async def _get_image_with_header(self, image_data: Any, date_obs: str, exposure_time: float) -> Image:
        image = Image(image_data)
        image.header.update(
            make_frame_header(
                FrameSettings(
                    date_obs=date_obs,
                    exposure_time=exposure_time,
                    binning=self._binning,
                    window=self._window,
                    gain=self._gain,
                    offset=self._offset,
                    temperature=self._current_temperature,
                    cooler_power=await self._get_cooling_power(),
                    setpoint=None if self._cooling_off else self._commanded_setpoint(),
                    data=image_data,
                )
            )
        )

        self.set_biassec_trimsec(image.header, *self._effective_area)
        log.info("Readout finished.")
        return image

    async def _expose(self, exposure_time: float, open_shutter: bool, abort_event: asyncio.Event) -> Image:
        """Actually do the exposure, should be implemented by derived classes.

        Args:
            exposure_time: The requested exposure time in seconds.
            open_shutter: Whether to open the shutter.
            abort_event: Event that gets triggered when exposure should be aborted.

        Returns:
            The actual image.

        Raises:
            GrabImageError: If exposure was not successful.
        """
        if self._driver is None:
            raise ValueError("No camera driver.")
        driver = self._driver

        await self._prepare_driver_for_exposure(exposure_time)
        log.info(
            "Starting exposure with %s shutter for %.2f seconds...", "open" if open_shutter else "closed", exposure_time
        )
        date_obs = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")
        await self._run_blocking_or_raise(driver.expose_single_frame)
        aborted = await self._wait_exposure(abort_event, exposure_time, open_shutter)
        if aborted:
            # a cancelled exposure must not be read out (see cancel_exposure/_abort_exposure)
            raise AbortedError()
        try:
            image_data = await self._run_blocking_or_raise(driver.get_single_frame)
        except (TimeoutError, EmptyFrameError) as e:
            # a hanging camera delivers zeros about 60 s late, so the timeout usually comes first
            raise GrabImageError(await self._recover_from_failed_readout(e)) from e
        self._reopened = self._was_reset = False
        return await self._get_image_with_header(image_data, date_obs, exposure_time)

    async def _wait_exposure(self, abort_event: asyncio.Event, exposure_time: float, open_shutter: bool) -> bool:
        """Wait for exposure to finish.

        Returns:
            True if the exposure was aborted, False if it ran to completion.
        """
        return await event_wait(abort_event, exposure_time - 0.5)

    async def _abort_exposure(self) -> None:
        """Abort the running exposure."""
        if self._driver is None:
            raise ValueError("No camera driver.")
        driver = self._driver
        if not await self._run_blocking(driver.cancel_exposure):
            log.error("Timed out cancelling QHYCCD exposure after %.1fs.", SDK_CALL_TIMEOUT)

    async def _get_cooling_power(self) -> float:
        """Cooler drive level in percent (CONTROL_CURPWM is 0 to 255)."""
        if self._driver is None:
            raise ValueError("No camera driver.")
        driver = self._driver

        def _get() -> float:
            return self._pwm_percent(float(driver.get_param(Control.CONTROL_CURPWM)))

        return await self._run_blocking_or_raise(_get)

    @staticmethod
    def _pwm_percent(pwm: float) -> float:
        return min(max(pwm, 0.0), _PWM_MAX) / _PWM_MAX * 100

    async def set_cooling(self, enabled: bool, setpoint: float, **kwargs: Any) -> None:
        """Enables/disables cooling and sets setpoint, see CoolingRampMixin."""
        if enabled:
            self._wanted_setpoint = setpoint
        await CoolingRampMixin.set_cooling(self, enabled, setpoint, **kwargs)
        # a new target for a cooler that is on (everything else is saved when it is written to the camera)
        if self._cooling_target is not None and self._cooling_commanded is not None:
            await self._save_cooling(self._cooling_commanded)

    def _commanded_setpoint(self) -> float:
        """Setpoint last written to the camera, or the configured one if nothing was written yet."""
        return self._cooling_commanded if self._cooling_commanded is not None else self._setpoint

    def _write_setpoint(self, driver: QHYCCDDriver, setpoint: float) -> None:
        """Give the setpoint to the camera (blocking)."""
        if self._cooling_control == "cooler":
            driver.set_param(Control.CONTROL_COOLER, setpoint)
        else:
            driver.set_temperature(setpoint)

    async def _set_cooling_hardware(self, enabled: bool, setpoint: float | None) -> None:
        if self._driver is None:
            raise ValueError("No camera driver.")
        driver = self._driver

        self._cooling_off = not enabled
        if enabled and setpoint is not None:
            await self._run_blocking_or_raise(lambda: self._write_setpoint(driver, setpoint))
        else:
            # PWM 0 stops the cooler, and a later setpoint takes over again (measured on a QHY294PRO-M)
            await self._run_blocking_or_raise(lambda: driver.set_param(Control.CONTROL_MANULPWM, 0))
        await self._save_cooling(setpoint if enabled else None)

    async def _get_cooling_hardware(self) -> tuple[bool, float | None, int | None]:
        if self._driver is None:
            return not self._cooling_off, None, None
        driver = self._driver

        def _read() -> tuple[float, float]:
            return float(driver.get_param(Control.CONTROL_COOLER)), float(driver.get_param(Control.CONTROL_CURPWM))

        target, pwm = await self._run_blocking_or_raise(_read)
        # the camera keeps reporting the last target after the cooler was switched off
        setpoint = target if not self._cooling_off and target > _COOLER_UNSET else None
        return not self._cooling_off, setpoint, round(self._pwm_percent(pwm))

    async def _get_sensor_temperature(self) -> float | None:
        if self._driver is None:
            return None
        driver = self._driver
        # not the last polled value, there is none after the start and an old one after a disconnect
        temperature = await self._run_blocking_or_raise(lambda: float(driver.get_param(Control.CONTROL_CURTEMP)))
        if temperature == _PARAM_ERROR:
            raise ValueError("Could not read the sensor temperature.")
        self._current_temperature = temperature
        return temperature

    async def _publish_cooling(self, power: int | None, cooler_available: bool) -> None:
        enabled = cooler_available and not self._cooling_off
        await self.comm.set_state(
            ICooling,
            self._cooling_state(power, enabled, self._commanded_setpoint() if enabled else None),
        )

    async def _update_cooling(self) -> None:
        await asyncio.sleep(5)
        if self._driver is None:
            raise ValueError("No camera driver.")

        failed = 0
        timed_out = False
        while True:
            try:
                await asyncio.sleep(1.0)
                # looked up every time, the driver is replaced when the camera is opened again after a failed readout
                driver = self._driver
                if driver is None:
                    await self._reconnect(None)
                    continue

                def _poll() -> tuple[float, float, bool]:
                    current_temp = float(driver.get_param(Control.CONTROL_CURTEMP))
                    power_raw = float(driver.get_param(Control.CONTROL_CURPWM))
                    cooler_available = driver.is_control_available(Control.CONTROL_COOLER)
                    # ControlQHYCCDTemp has to be called about once per second
                    commanded = self._cooling_commanded
                    if self._cooling_control == "temperature" and not self._cooling_off and commanded is not None:
                        driver.set_temperature(commanded)
                    return current_temp, power_raw, cooler_available

                temperature, power_raw, cooler_available = await self._run_blocking_or_raise(_poll)
                timed_out = False
                if temperature == _PARAM_ERROR:
                    failed += 1
                    if failed >= _LOST_AFTER:
                        failed = 0
                        log.error("The camera does not respond, it was probably disconnected. Opening it again...")
                        await self._reconnect(driver)
                    continue
                failed = 0
                self._current_temperature = temperature

                # publish live temperatures and cooling state
                await self.comm.set_state(
                    ITemperatures,
                    TemperaturesState(readings=[SensorReading(name="CCD", value=self._current_temperature)]),
                )
                await self._publish_cooling(round(self._pwm_percent(power_raw)), cooler_available)

                if self._pwm_wrap_workaround and power_raw > 250 and not self._cooling_off:
                    # Park the setpoint above the sensor to stop the cooler, then ramp back to the wanted setpoint.
                    log.warning(
                        "Cooler PWM is %.0f. Setting temperature to %.2f°C. Current temperature is %.2f°C.",
                        power_raw,
                        self._current_temperature + 5.0,
                        self._current_temperature,
                    )
                    await CoolingRampMixin.set_cooling(self, True, self._current_temperature + 5.0, ramp=False)
                    await CoolingRampMixin.set_cooling(self, True, self._wanted_setpoint)

            except TimeoutError as e:
                # a hanging readout blocks the SDK for about a minute, so only log the first one
                log.log(logging.DEBUG if timed_out else logging.WARNING, "Could not update cooling: %s", e)
                timed_out = True
            except Exception:
                log.exception("Error updating cooling.")

    async def set_gain(self, gain: float, device: int = 0, **kwargs: Any) -> None:
        """Set the camera gain.

        Args:
            gain: New camera gain.
            device: Only 0 exists, the camera has one gain.

        Raises:
            ValueError: If the device is not 0.
        """
        if device != 0:
            raise ValueError(f"Unknown gain device {device}, the camera has only device 0.")
        if self._driver is None:
            raise ValueError("No camera driver.")
        driver = self._driver

        def _set() -> float:
            driver.set_param(Control.CONTROL_GAIN, gain)
            return float(driver.get_param(Control.CONTROL_OFFSET))

        offset = await self._run_blocking_or_raise(_set)
        self._gain, self._offset = gain, offset
        await self.comm.set_state(IGain, GainState(gain=gain, offset=offset))

    async def set_offset(self, offset: float, device: int = 0, **kwargs: Any) -> None:
        """Set the camera offset.

        Args:
            offset: New camera offset.
            device: Only 0 exists, the camera has one gain.

        Raises:
            ValueError: If the device is not 0.
        """
        if device != 0:
            raise ValueError(f"Unknown gain device {device}, the camera has only device 0.")
        if self._driver is None:
            raise ValueError("No camera driver.")
        driver = self._driver

        def _set() -> float:
            driver.set_param(Control.CONTROL_OFFSET, offset)
            return float(driver.get_param(Control.CONTROL_GAIN))

        gain = await self._run_blocking_or_raise(_set)
        self._gain, self._offset = gain, offset
        await self.comm.set_state(IGain, GainState(gain=gain, offset=offset))


__all__ = ["QHYCCDCamera"]
