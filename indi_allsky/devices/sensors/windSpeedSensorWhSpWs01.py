import logging
import time
from threading import Lock

from .sensorBase import SensorBase
from ... import constants
from ..exceptions import SensorException

logger = logging.getLogger('indi_allsky')


class WindSpeedSensorWhSpWs01(SensorBase):

    MPS_PER_HZ = 2.4 / 3.6  # 2.4 km/h per Hz

    METADATA = {
        'name': 'WH-SP-WS01 Cup Anemometer',
        'description': 'WH-SP-WS01 cup anemometer (pulse output)',
        'count': 1,
        'labels': (
            'Wind Speed',
        ),
        'types': (
            constants.SENSOR_WIND_SPEED,
        ),
    }


    def __init__(self, *args, **kwargs):
        """Initialize the pulse input and start the first measurement window.

        The callback only counts edges; elapsed time is measured later by update(),
        keeping GPIO handling independent of the sensor polling interval.
        """
        super(WindSpeedSensorWhSpWs01, self).__init__(*args, **kwargs)

        pin_1_name = kwargs.get('pin_1_name')
        if not pin_1_name:
            raise SensorException('WH-SP-WS01 sensor pin not configured (TEMP_SENSOR.__*_PIN_1)')

        try:
            import board
            from gpiozero import Button
            from gpiozero.exc import GPIOZeroError
        except ImportError as e:
            raise SensorException('WH-SP-WS01 sensor requires board/gpiozero support: %s' % str(e)) from e

        if not hasattr(board, pin_1_name):
            raise SensorException('WH-SP-WS01 sensor pin name "%s" is not valid' % pin_1_name)

        self._pulse_lock = Lock()
        self._pulse_count = 0
        self.input_device = None
        self._pin_name = pin_1_name

        try:
            self.input_device = Button(
                getattr(board, pin_1_name).id,
                pull_up=True,
                bounce_time=0.02,
            )
            self.last_update = time.monotonic()
            self.input_device.when_pressed = self._count_pulse
        except (OSError, ValueError, TypeError, AttributeError, RuntimeError, GPIOZeroError) as e:
            # A cleanup failure must not replace the SensorException, which lets SensorWorker fall back to a simulator.
            try:
                self.deinit()
            except (OSError, ValueError, TypeError, AttributeError, RuntimeError, GPIOZeroError) as cleanup_error:
                logger.exception(
                    '[%s] Unable to release WH-SP-WS01 GPIO after failed initialization '
                    '(GPIO pin %s): %s',
                    self.name, pin_1_name, cleanup_error,
                )
                self.input_device = None
            logger.exception(
                '[%s] WH-SP-WS01 initialization failed on GPIO pin %s',
                self.name, pin_1_name,
            )
            raise SensorException(
                'Unable to initialize WH-SP-WS01 sensor on GPIO pin %s: %s'
                % (pin_1_name, str(e))
            ) from e

        logger.info('[%s] Initialized WH-SP-WS01 cup anemometer on pin %s with pull-up', self.name, pin_1_name)


    def _count_pulse(self):
        """Count one debounced anemometer pulse under the shared lock.

        The same lock protects the update-time snapshot and reset, ensuring each
        pulse belongs to exactly one measurement interval.
        """
        with self._pulse_lock:
            self._pulse_count += 1


    def _convert_wind_speed(self, wind_speed_mps):
        """Convert metres per second to the configured display unit when requested.

        The sensor calculation remains in SI units; conversion happens only at the
        output boundary so the pulse-frequency formula is independent of preferences.
        """
        convert = {
            'mph': self.mps2miph,
            'knots': self.mps2knots,
            'kph': self.mps2kmph,
        }.get(self.config.get('WINDSPEED_DISPLAY'))
        return convert(wind_speed_mps) if convert else wind_speed_mps


    def update(self):
        """Calculate wind speed from pulses received since the previous update.

        A monotonic interval avoids wall-clock adjustments affecting the result, and
        taking the count and resetting it under one lock prevents lost or double-counted
        pulses at the boundary between measurement windows.
        """
        # The pulse window is timed with a monotonic clock because the wall clock can
        # jump (NTP sync after boot on a Pi without an RTC, manual changes), which would
        # inflate the speed or produce a negative interval.
        # Reading the clock and resetting the count under the callback lock assigns a
        # pulse arriving during update() to exactly one window.
        with self._pulse_lock:
            now = time.monotonic()
            elapsed = now - self.last_update
            pulse_count = self._pulse_count
            self.last_update = now
            self._pulse_count = 0

        if elapsed <= 0:
            wind_speed_mps = 0.0
        else:
            wind_speed_mps = (pulse_count / elapsed) * self.MPS_PER_HZ

        wind_speed = self._convert_wind_speed(wind_speed_mps)

        logger.debug('[%s] WH-SP-WS01 wind speed: %0.1f (%d pulses in %0.3f seconds)', self.name, wind_speed, pulse_count, elapsed)

        return {
            'wind_speed': wind_speed,
            'data': (
                wind_speed,
            ),
        }


    def deinit(self):
        """Close the GPIO input when the sensor worker shuts down or setup fails."""
        if self.input_device is not None:
            try:
                self.input_device.close()
            except Exception:
                logger.exception(
                    '[%s] Unable to close WH-SP-WS01 GPIO device on pin %s',
                    self.name, self._pin_name,
                )
                raise
            else:
                self.input_device = None
