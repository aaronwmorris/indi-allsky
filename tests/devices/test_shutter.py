import sys
import types
import unittest
from unittest.mock import patch

from indi_allsky import constants
from indi_allsky.devices.shutters import (
    blinka_shutter_dual_relay,
    blinka_shutter_single_pin,
    shutter_simulator,
)
from indi_allsky.sensor import SensorWorker


class _FakePin:
    def __init__(self, pin_id):
        self.pin_id = pin_id
        self.direction = None
        self.pull = None
        self.history = []
        self._value = None
        self.deinited = False

    @property
    def value(self):
        return self._value

    @value.setter
    def value(self, val):
        self._value = val
        self.history.append(val)

    def deinit(self):
        self.deinited = True


class TestShutterDriversAndPolicy(unittest.TestCase):
    def _mock_gpio(self):
        fake_board = types.SimpleNamespace(D5='D5', D6='D6', D13='D13', D19='D19')
        fake_digitalio = types.SimpleNamespace(
            DigitalInOut=_FakePin,
            Direction=types.SimpleNamespace(OUTPUT='OUTPUT', INPUT='INPUT'),
            Pull=types.SimpleNamespace(UP='UP'),
        )
        return {'board': fake_board, 'digitalio': fake_digitalio}

    def test_dual_relay_timed_interlock_and_invert(self):
        with patch.dict(sys.modules, self._mock_gpio()):
            shutter = blinka_shutter_dual_relay(
                {},
                pin_open='D5',
                pin_close='D6',
                open_seconds=0.1,
                close_seconds=0.1,
                deadtime_seconds=0.01,
                invert_output=True,
            )
            # Active-low: OFF is 1, ON is 0
            self.assertEqual(shutter.pin_open.value, 1)
            self.assertEqual(shutter.pin_close.value, 1)

            shutter.open()
            shutter._worker_thread.join(timeout=2.0)
            self.assertEqual(shutter.state, shutter.STATE_OPEN)
            self.assertEqual(shutter.pin_open.value, 1)
            self.assertEqual(shutter.pin_close.value, 1)
            self.assertIn(0, shutter.pin_open.history)
            self.assertNotIn(0, shutter.pin_close.history)

            shutter.close()
            shutter._worker_thread.join(timeout=2.0)
            self.assertEqual(shutter.state, shutter.STATE_CLOSED)
            self.assertIn(0, shutter.pin_close.history)
            self.assertEqual(shutter.pin_close.value, 1)

            shutter.deinit()
            self.assertTrue(shutter.pin_open.deinited)
            self.assertTrue(shutter.pin_close.deinited)

    def test_single_pin_latch_mode(self):
        with patch.dict(sys.modules, self._mock_gpio()):
            shutter = blinka_shutter_single_pin({}, pin_open='D5', open_seconds=0.0)
            self.assertEqual(shutter.pin.value, 0)
            shutter.open()
            self.assertEqual(shutter.state, shutter.STATE_OPEN)
            self.assertEqual(shutter.pin.value, 1)
            shutter.close()
            self.assertEqual(shutter.state, shutter.STATE_CLOSED)
            self.assertEqual(shutter.pin.value, 0)

    def test_sensor_worker_shutter_policy_sun_and_rain(self):
        cfg = {
            'SHUTTER': {
                'CLASSNAME': 'shutter_simulator',
                'SUN_ALT_THRESHOLD': -1.0,
                'CLOSE_ON_RAIN': True,
                'RAIN_DRY_HOLD_SECONDS': 300,
            }
        }
        astro_av = [0.0] * 10
        sensors_user_av = [0.0] * 120
        worker = SensorWorker(1, cfg, None, None, [0.0] * 60, sensors_user_av, [0, 0], astro_av)
        worker.shutter = shutter_simulator(cfg)
        worker._shutter_enabled = True

        # Daytime (sun +5 deg) -> closed
        astro_av[constants.ASTRO_SUN_ALT] = 5.0
        self.assertEqual(worker._evaluate_shutter_target('auto', now=1000.0), 'closed')

        # Nighttime (sun -5 deg, dry) -> open
        astro_av[constants.ASTRO_SUN_ALT] = -5.0
        self.assertEqual(worker._evaluate_shutter_target('auto', now=1000.0), 'open')

        # Rain detected -> closed, and held closed during dry-hold cooldown
        sensors_user_av[constants.SENSOR_USER_RAIN] = 1.0
        self.assertEqual(worker._evaluate_shutter_target('auto', now=1010.0), 'closed')
        sensors_user_av[constants.SENSOR_USER_RAIN] = 0.0
        self.assertEqual(worker._evaluate_shutter_target('auto', now=1100.0), 'closed')
        self.assertEqual(worker._evaluate_shutter_target('auto', now=1400.0), 'open')

        # Manual override wins
        self.assertEqual(worker._evaluate_shutter_target('closed', now=1400.0), 'closed')


if __name__ == '__main__':
    unittest.main()
