import time
import logging

from .shutterBase import ShutterBase
from ..exceptions import DeviceControlException


logger = logging.getLogger('indi_allsky')


class ShutterDualRelay(ShutterBase):
    """Dual-pin timed relay / H-bridge shutter driver with dead-time interlock."""

    POLL_INTERVAL = 0.05

    def __init__(self, *args, **kwargs):
        super(ShutterDualRelay, self).__init__(*args, **kwargs)

        import board
        import digitalio

        pin_open_name = kwargs['pin_open']
        pin_close_name = kwargs['pin_close']
        pin_limit_open_name = kwargs.get('pin_limit_open') or ''
        pin_limit_close_name = kwargs.get('pin_limit_close') or ''
        invert_output = bool(kwargs.get('invert_output', False))

        self.open_seconds = max(0.1, float(kwargs.get('open_seconds', 5.0)))
        self.close_seconds = max(0.1, float(kwargs.get('close_seconds', 5.0)))
        self.deadtime_seconds = max(0.0, float(kwargs.get('deadtime_seconds', 0.25)))

        self.ON = 0 if invert_output else 1
        self.OFF = 1 if invert_output else 0

        try:
            self.pin_open = digitalio.DigitalInOut(getattr(board, pin_open_name))
            self.pin_open.direction = digitalio.Direction.OUTPUT
            self.pin_open.value = self.OFF

            self.pin_close = digitalio.DigitalInOut(getattr(board, pin_close_name))
            self.pin_close.direction = digitalio.Direction.OUTPUT
            self.pin_close.value = self.OFF

            self.pin_limit_open = None
            if pin_limit_open_name:
                self.pin_limit_open = digitalio.DigitalInOut(getattr(board, pin_limit_open_name))
                self.pin_limit_open.direction = digitalio.Direction.INPUT
                self.pin_limit_open.pull = digitalio.Pull.UP

            self.pin_limit_close = None
            if pin_limit_close_name:
                self.pin_limit_close = digitalio.DigitalInOut(getattr(board, pin_limit_close_name))
                self.pin_limit_close.direction = digitalio.Direction.INPUT
                self.pin_limit_close.pull = digitalio.Pull.UP
        except Exception as e:
            logger.error('Shutter GPIO exception: %s', str(e))
            raise DeviceControlException from e

    def _all_off(self):
        self.pin_open.value = self.OFF
        self.pin_close.value = self.OFF

    def _limit_triggered(self, limit_pin):
        # Active-low limit switch with internal pull-up
        return limit_pin is not None and not bool(limit_pin.value)

    def _run_timed_pulse(self, drive_pin, duration, limit_pin, target_state):
        with self._lock:
            self._all_off()
            if self.deadtime_seconds > 0 and self._stop_event.wait(self.deadtime_seconds):
                self._state = self.STATE_UNKNOWN
                return

            try:
                if not self._limit_triggered(limit_pin):
                    drive_pin.value = self.ON
                    deadline = time.monotonic() + duration
                    while time.monotonic() < deadline:
                        if self._stop_event.is_set() or self._limit_triggered(limit_pin):
                            break
                        self._stop_event.wait(min(self.POLL_INTERVAL, max(0.0, deadline - time.monotonic())))
            finally:
                self._all_off()

            if self._stop_event.is_set():
                self._state = self.STATE_UNKNOWN
            else:
                self._state = target_state

    def open(self):
        logger.warning('Opening shutter (dual relay, %0.1fs)', self.open_seconds)
        self._start_async_move(
            lambda: self._run_timed_pulse(self.pin_open, self.open_seconds, self.pin_limit_open, self.STATE_OPEN)
        )

    def close(self):
        logger.warning('Closing shutter (dual relay, %0.1fs)', self.close_seconds)
        self._start_async_move(
            lambda: self._run_timed_pulse(self.pin_close, self.close_seconds, self.pin_limit_close, self.STATE_CLOSED)
        )

    def stop(self):
        super(ShutterDualRelay, self).stop()
        self._all_off()

    def deinit(self):
        super(ShutterDualRelay, self).deinit()
        for p in (self.pin_open, self.pin_close, self.pin_limit_open, self.pin_limit_close):
            if p is not None:
                p.deinit()
