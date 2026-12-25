import time
import logging

from .shutterBase import ShutterBase
from ..exceptions import DeviceControlException


logger = logging.getLogger('indi_allsky')


class ShutterSinglePin(ShutterBase):
    """Single-pin shutter driver (latching when open_seconds <= 0, pulsed when > 0)."""

    def __init__(self, *args, **kwargs):
        super(ShutterSinglePin, self).__init__(*args, **kwargs)

        import board
        import digitalio

        pin_open_name = kwargs['pin_open']
        invert_output = bool(kwargs.get('invert_output', False))
        self.pulse_seconds = max(0.0, float(kwargs.get('open_seconds', 0.0)))

        self.ON = 0 if invert_output else 1
        self.OFF = 1 if invert_output else 0

        try:
            self.pin = digitalio.DigitalInOut(getattr(board, pin_open_name))
            self.pin.direction = digitalio.Direction.OUTPUT
            self.pin.value = self.OFF
        except Exception as e:
            logger.error('Shutter GPIO exception: %s', str(e))
            raise DeviceControlException from e

    def _pulse(self, target_state):
        with self._lock:
            try:
                self.pin.value = self.ON
                self._stop_event.wait(self.pulse_seconds)
            finally:
                self.pin.value = self.OFF
            self._state = self.STATE_UNKNOWN if self._stop_event.is_set() else target_state

    def open(self):
        if self.pulse_seconds <= 0:
            logger.warning('Opening shutter (single-pin latch)')
            self.pin.value = self.ON
            self._state = self.STATE_OPEN
        else:
            logger.warning('Opening shutter (single-pin pulse %0.1fs)', self.pulse_seconds)
            self._start_async_move(lambda: self._pulse(self.STATE_OPEN))

    def close(self):
        if self.pulse_seconds <= 0:
            logger.warning('Closing shutter (single-pin latch)')
            self.pin.value = self.OFF
            self._state = self.STATE_CLOSED
        else:
            logger.warning('Closing shutter (single-pin pulse %0.1fs)', self.pulse_seconds)
            self._start_async_move(lambda: self._pulse(self.STATE_CLOSED))

    def deinit(self):
        super(ShutterSinglePin, self).deinit()
        self.pin.value = self.OFF
        self.pin.deinit()
