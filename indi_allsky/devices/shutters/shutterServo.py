import logging

from .shutterBase import ShutterBase
from ..exceptions import DeviceControlException


logger = logging.getLogger('indi_allsky')


class ShutterServo(ShutterBase):
    """PWM servo flip-cover shutter driver."""

    def __init__(self, *args, **kwargs):
        super(ShutterServo, self).__init__(*args, **kwargs)

        import board
        import pwmio

        pin_open_name = kwargs['pin_open']
        self.open_duty = float(kwargs.get('open_duty', 2.5))
        self.close_duty = float(kwargs.get('close_duty', 12.5))
        self.settle_seconds = max(0.2, float(kwargs.get('open_seconds', 2.0)))

        try:
            self.pwm = pwmio.PWMOut(getattr(board, pin_open_name), frequency=50, duty_cycle=0)
        except Exception as e:
            logger.error('Shutter PWM exception: %s', str(e))
            raise DeviceControlException from e

    def _move_servo(self, duty_pct, target_state):
        with self._lock:
            try:
                duty_cycle = int(max(0.0, min(100.0, duty_pct)) / 100.0 * 65535)
                self.pwm.duty_cycle = duty_cycle
                self._stop_event.wait(self.settle_seconds)
            finally:
                self.pwm.duty_cycle = 0
            self._state = self.STATE_UNKNOWN if self._stop_event.is_set() else target_state

    def open(self):
        logger.warning('Opening shutter (servo duty=%0.1f%%)', self.open_duty)
        self._start_async_move(lambda: self._move_servo(self.open_duty, self.STATE_OPEN))

    def close(self):
        logger.warning('Closing shutter (servo duty=%0.1f%%)', self.close_duty)
        self._start_async_move(lambda: self._move_servo(self.close_duty, self.STATE_CLOSED))

    def deinit(self):
        super(ShutterServo, self).deinit()
        self.pwm.duty_cycle = 0
        self.pwm.deinit()
