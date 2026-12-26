import logging
import sqlite3
import time
from pathlib import Path
from threading import Lock

from .sensorBase import SensorBase
from ... import constants
from ..exceptions import SensorException, SensorReadException

logger = logging.getLogger('indi_allsky')


class RainSensorWhSpRg(SensorBase):

    MM_PER_TIP = 0.3
    HOUR_SECONDS = 3600
    DAY_SECONDS = 86400

    METADATA = {
        'name': 'MISOL WH-SP-RG (DO) Rain Gauge',
        'description': 'WH-SP-RG tipping bucket rain gauge (pulse output)',
        'count': 2,
        'i2c': False,
        'alias_slots': (constants.SENSOR_USER_RAIN_RATE, constants.SENSOR_USER_RAIN_24H),
        'labels': (
            'Rain Rate',
            'Rain 24h',
        ),
        'types': (
            constants.SENSOR_PRECIPITATION_RATE,
            constants.SENSOR_PRECIPITATION,
        ),
    }


    def __init__(self, *args, **kwargs):
        """Initialize the pulse input and persistent tip history as one device.

        Both resources are required for reliable totals: GPIO captures new tips,
        while SQLite preserves them across process restarts. Partial setup is cleaned
        up before the sensor reports an initialization failure.
        """
        super(RainSensorWhSpRg, self).__init__(*args, **kwargs)

        pin_1_name = kwargs.get('pin_1_name')
        if not pin_1_name:
            raise SensorException('WH-SP-RG sensor pin not configured (TEMP_SENSOR.__*_PIN_1)')

        try:
            import board
            from gpiozero import Button
            from gpiozero.exc import GPIOZeroError
        except ImportError as e:
            raise SensorException('WH-SP-RG sensor requires board/gpiozero support: %s' % str(e)) from e

        if not hasattr(board, pin_1_name):
            raise SensorException('WH-SP-RG sensor pin name "%s" is not valid' % pin_1_name)

        self._pulse_lock = Lock()
        self._pending_tips = []
        self.input_device = None
        self._history = None
        self._pin_name = pin_1_name
        self._history_path = None

        try:
            pin_id = getattr(board, pin_1_name).id
            self.input_device = Button(pin_id, pull_up=True, bounce_time=0.02)
            self._initialize_history(pin_id)
            self.input_device.when_pressed = self._count_tip
        except (OSError, sqlite3.Error, ValueError, TypeError, AttributeError, RuntimeError, GPIOZeroError) as e:
            # Best effort: a cleanup failure must not skip the other resource or replace the SensorException.
            for resource in (self.input_device, self._history):
                try:
                    if resource is not None:
                        resource.close()
                except (OSError, sqlite3.Error, ValueError, TypeError, AttributeError, RuntimeError, GPIOZeroError) as cleanup_error:
                    logger.exception(
                        '[%s] Unable to release WH-SP-RG resource after failed initialization '
                        '(GPIO pin %s, history database %s): %s',
                        self.name, pin_1_name, self._history_path or 'not created', cleanup_error,
                    )
            self.input_device = None
            self._history = None
            logger.exception(
                '[%s] WH-SP-RG initialization failed (GPIO pin %s, history database %s)',
                self.name, pin_1_name, self._history_path or 'not created',
            )
            raise SensorException(
                'Unable to initialize WH-SP-RG sensor on GPIO pin %s (history database %s): %s'
                % (pin_1_name, self._history_path or 'not created', str(e))
            ) from e

        logger.info('[%s] Initialized WH-SP-RG rain gauge on pin %s (%0.1f mm/tip)', self.name, pin_1_name, self.MM_PER_TIP)


    def _initialize_history(self, pin_id):
        """Open the per-GPIO history database and prepare timestamp lookups.

        The pin-specific file keeps separate gauges independent and retains recent
        tips across restarts so rolling rainfall totals do not reset with the process.
        """
        state_dir = Path(self.config.get('VARLIB_FOLDER', '/var/lib/indi-allsky')).joinpath('rain-gauges')
        self._history_path = state_dir.joinpath('wh-sp-rg-{0:d}.sqlite3'.format(pin_id))
        state_dir.mkdir(parents=True, exist_ok=True)
        self._history = sqlite3.connect(str(self._history_path))
        self._history.execute('CREATE TABLE IF NOT EXISTS tips (timestamp REAL NOT NULL)')
        self._history.execute('CREATE INDEX IF NOT EXISTS tips_timestamp ON tips (timestamp)')
        self._history.commit()


    def _count_tip(self):
        """Queue a tip timestamp without doing database work in the GPIO callback.

        Keeping callbacks short avoids blocking the GPIO event thread; the sensor
        worker persists queued tips during its normal update cycle.
        """
        with self._pulse_lock:
            self._pending_tips.append(time.time())


    def _flush_and_read(self):
        """Store pending tips, expire old ones and return rolling totals in mm.

        GPIO callbacks only enqueue timestamps; keeping SQLite access in the sensor
        thread avoids sharing a database connection with the GPIO event thread.
        """
        with self._pulse_lock:
            now = time.time()
            pending = self._pending_tips
            self._pending_tips = []

        try:
            with self._history:
                self._history.executemany('INSERT INTO tips (timestamp) VALUES (?)', ((tip,) for tip in pending))
                self._history.execute('DELETE FROM tips WHERE timestamp <= ?', (now - self.DAY_SECONDS,))
                hour_tips, day_tips = self._history.execute(
                    'SELECT COALESCE(SUM(timestamp > ?), 0), COUNT(*) FROM tips WHERE timestamp <= ?',
                    (now - self.HOUR_SECONDS, now),
                ).fetchone()
        except sqlite3.Error as e:
            with self._pulse_lock:
                self._pending_tips = pending + self._pending_tips
            raise SensorReadException(
                'WH-SP-RG rainfall history failure (GPIO pin %s, database %s): %s'
                % (self._pin_name, self._history_path, str(e))
            ) from e

        return hour_tips * self.MM_PER_TIP, day_tips * self.MM_PER_TIP


    def update(self):
        """Return rolling rainfall rate and 24-hour accumulation in millimetres.

        Both values come from stored tip timestamps, so the reported rate is a
        trailing one-hour total rather than an extrapolation from the latest interval.
        """
        rain_rate, rain_24h = self._flush_and_read()
        logger.debug('[%s] WH-SP-RG rain: %0.1f mm/hr (last hour), %0.1f mm (last 24h)', self.name, rain_rate, rain_24h)
        return {
            'rain_rate': rain_rate,
            'rain_24h': rain_24h,
            'data': (
                rain_rate,
                rain_24h,
            ),
        }


    def deinit(self):
        """Release GPIO and database resources while preserving queued tips.

        The final flush gives callbacks already received a chance to reach persistent
        history before the database connection is closed.
        """
        try:
            if self.input_device is not None:
                self.input_device.close()
                self.input_device = None
        finally:
            if self._history is not None:
                try:
                    self._flush_and_read()
                except SensorReadException:
                    logger.exception('[%s] Unable to save WH-SP-RG rainfall history on shutdown', self.name)
                finally:
                    self._history.close()
                    self._history = None
