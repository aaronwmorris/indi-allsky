import time
import logging

from .shutterBase import ShutterBase
from ..exceptions import DeviceControlException


logger = logging.getLogger('indi_allsky')


class ShutterMotorKit(ShutterBase):
    """Adafruit Motor HAT (MotorKit) bidirectional DC motor shutter driver."""

    POLL_INTERVAL = 0.05
    VALID_CHANNELS = ('motor1', 'motor2', 'motor3', 'motor4')

    def __init__(self, *args, **kwargs):
        super(ShutterMotorKit, self).__init__(*args, **kwargs)

        import board
        from adafruit_motorkit import MotorKit

        i2c_address_str = kwargs.get('i2c_address', '0x60')
        motor_channel = str(kwargs.get('motor_channel', 'motor1'))
        pin_limit_open_name = kwargs.get('pin_limit_open') or ''
        pin_limit_close_name = kwargs.get('pin_limit_close') or ''
        invert_output = bool(kwargs.get('invert_output', False))

        if motor_channel not in self.VALID_CHANNELS:
            raise DeviceControlException('Invalid MotorKit channel: {0}'.format(motor_channel))

        self.open_seconds = max(0.1, float(kwargs.get('open_seconds', 5.0)))
        self.close_seconds = max(0.1, float(kwargs.get('close_seconds', 5.0)))
        self.deadtime_seconds = max(0.0, float(kwargs.get('deadtime_seconds', 0.25)))

        throttle = min(1.0, max(0.1, float(kwargs.get('motor_throttle', 1.0))))
        self._open_throttle = -throttle if invert_output else throttle
        self._close_throttle = throttle if invert_output else -throttle

        try:
            i2c_address = int(i2c_address_str, 16)
            i2c = board.I2C()
            kit = MotorKit(i2c=i2c, address=i2c_address)
            self.motor = getattr(kit, motor_channel)
            self.motor.throttle = 0
        except Exception as e:
            logger.error('Shutter MotorKit exception: %s', str(e))
            raise DeviceControlException from e

        self.pin_limit_open = None
        self.pin_limit_close = None
        if pin_limit_open_name or pin_limit_close_name:
            import digitalio

            try:
                if pin_limit_open_name:
                    self.pin_limit_open = digitalio.DigitalInOut(getattr(board, pin_limit_open_name))
                    self.pin_limit_open.direction = digitalio.Direction.INPUT
                    self.pin_limit_open.pull = digitalio.Pull.UP

                if pin_limit_close_name:
                    self.pin_limit_close = digitalio.DigitalInOut(getattr(board, pin_limit_close_name))
                    self.pin_limit_close.direction = digitalio.Direction.INPUT
                    self.pin_limit_close.pull = digitalio.Pull.UP
            except Exception as e:
                logger.error('Shutter limit switch GPIO exception: %s', str(e))
                raise DeviceControlException from e

    def _all_off(self):
        self.motor.throttle = 0

    def _limit_triggered(self, limit_pin):
        # Active-low limit switch with internal pull-up
        return limit_pin is not None and not bool(limit_pin.value)

    def _run_timed_motor(self, throttle_val, duration, limit_pin, target_state):
        with self._lock:
            self._all_off()
            if self.deadtime_seconds > 0 and self._stop_event.wait(self.deadtime_seconds):
                self._state = self.STATE_UNKNOWN
                return

            try:
                if not self._limit_triggered(limit_pin):
                    self.motor.throttle = throttle_val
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
        logger.warning('Opening shutter (MotorKit, %0.1fs)', self.open_seconds)
        self._start_async_move(
            lambda: self._run_timed_motor(self._open_throttle, self.open_seconds, self.pin_limit_open, self.STATE_OPEN)
        )

    def close(self):
        logger.warning('Closing shutter (MotorKit, %0.1fs)', self.close_seconds)
        self._start_async_move(
            lambda: self._run_timed_motor(self._close_throttle, self.close_seconds, self.pin_limit_close, self.STATE_CLOSED)
        )

    def stop(self):
        super(ShutterMotorKit, self).stop()
        self._all_off()

    def deinit(self):
        super(ShutterMotorKit, self).deinit()
        self._all_off()
        for p in (self.pin_limit_open, self.pin_limit_close):
            if p is not None:
                p.deinit()
