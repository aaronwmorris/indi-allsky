import sys
import types
import unittest
from unittest.mock import patch

from indi_allsky import constants
from indi_allsky.devices.shutters import (
    blinka_shutter_dual_relay,
    blinka_shutter_single_pin,
    motorkit_shutter,
    mqtt_shutter,
    shutter_simulator,
)
from indi_allsky.devices.exceptions import DeviceControlException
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

    def _mock_motorkit(self):
        class _FakeMotor:
            def __init__(self):
                self._throttle = None
                self.history = []

            @property
            def throttle(self):
                return self._throttle

            @throttle.setter
            def throttle(self, val):
                self._throttle = val
                self.history.append(val)

        class _FakeMotorKit:
            def __init__(self, i2c=None, address=0x60):
                self.i2c = i2c
                self.address = address
                self.motor1 = _FakeMotor()
                self.motor2 = _FakeMotor()
                self.motor3 = _FakeMotor()
                self.motor4 = _FakeMotor()

        motorkit_mod = types.ModuleType('adafruit_motorkit')
        motorkit_mod.MotorKit = _FakeMotorKit

        mocks = self._mock_gpio()
        mocks['board'].I2C = lambda: 'fake_i2c'
        mocks['adafruit_motorkit'] = motorkit_mod
        return mocks

    def test_motorkit_shutter_open_close_and_invert(self):
        with patch.dict(sys.modules, self._mock_motorkit()):
            shutter = motorkit_shutter(
                {},
                i2c_address='0x60',
                motor_channel='motor2',
                motor_throttle=0.8,
                open_seconds=0.1,
                close_seconds=0.1,
                deadtime_seconds=0.0,
            )
            shutter.open()
            shutter._worker_thread.join(timeout=2.0)
            self.assertEqual(shutter.state, shutter.STATE_OPEN)
            self.assertIn(0.8, shutter.motor.history)
            self.assertEqual(shutter.motor.throttle, 0)

            shutter.close()
            shutter._worker_thread.join(timeout=2.0)
            self.assertEqual(shutter.state, shutter.STATE_CLOSED)
            self.assertIn(-0.8, shutter.motor.history)
            self.assertEqual(shutter.motor.throttle, 0)

            # Inverted polarity swaps forward/reverse throttle
            shutter_inv = motorkit_shutter(
                {},
                motor_channel='motor1',
                motor_throttle=1.0,
                invert_output=True,
                open_seconds=0.1,
                close_seconds=0.1,
                deadtime_seconds=0.0,
            )
            shutter_inv.open()
            shutter_inv._worker_thread.join(timeout=2.0)
            self.assertIn(-1.0, shutter_inv.motor.history)

            # Invalid channel rejected
            with self.assertRaises(DeviceControlException):
                motorkit_shutter({}, motor_channel='motor9')

    def test_check_shutter_policy_persists_completed_state(self):
        cfg = {
            'SHUTTER': {
                'CLASSNAME': 'shutter_simulator',
                'SUN_ALT_THRESHOLD': -1.0,
            }
        }
        astro_av = [0.0] * 10
        astro_av[constants.ASTRO_SUN_ALT] = 5.0  # daytime -> closed
        sensors_user_av = [0.0] * 120
        worker = SensorWorker(1, cfg, None, None, [0.0] * 60, sensors_user_av, [0, 0], astro_av)

        class _AsyncFakeShutter:
            STATE_UNKNOWN = 'unknown'
            STATE_OPEN = 'open'
            STATE_CLOSED = 'closed'
            STATE_MOVING = 'moving'

            def __init__(self):
                self.state = self.STATE_UNKNOWN

            def open(self):
                self.state = self.STATE_MOVING

            def close(self):
                self.state = self.STATE_MOVING

        worker.shutter = _AsyncFakeShutter()
        worker._shutter_enabled = True

        saved_states = []

        class _FakeMiscDb:
            def __init__(self, _cfg):
                pass

            def getState(self, key, default=''):
                return 'auto' if key == 'SHUTTER_MODE' else default

            def setState(self, key, val):
                if key == 'SHUTTER_STATE':
                    saved_states.append(val)

        class _FakeAppCtx:
            def push(self):
                pass

            def pop(self):
                pass

        class _FakeApp:
            def app_context(self):
                return _FakeAppCtx()

        fake_flask = types.ModuleType('indi_allsky.flask')
        fake_flask.create_app = lambda: _FakeApp()
        fake_miscdb = types.ModuleType('indi_allsky.flask.miscDb')
        fake_miscdb.miscDb = _FakeMiscDb

        with patch.dict(sys.modules, {'indi_allsky.flask': fake_flask, 'indi_allsky.flask.miscDb': fake_miscdb}):
            # Poll 1: unknown -> triggers close -> persists 'moving'
            worker.check_shutter_policy()
            self.assertEqual(saved_states, ['unknown', 'moving'])

            # Poll 2: still moving -> no duplicate write, no second command
            worker.check_shutter_policy()
            self.assertEqual(saved_states, ['unknown', 'moving'])

            # Background thread completes -> state is now 'closed'
            worker.shutter.state = 'closed'

            # Poll 3: state == target, yet 'closed' MUST be persisted
            worker.check_shutter_policy()
            self.assertEqual(saved_states, ['unknown', 'moving', 'closed'])

            # Poll 4: unchanged 'closed' -> no redundant DB write
            worker.check_shutter_policy()
            self.assertEqual(saved_states, ['unknown', 'moving', 'closed'])

    def test_mqtt_shutter_failure_resets_state_to_unknown(self):
        shutter = mqtt_shutter({'DEVICE': {}})
        fake_publish_mod = types.ModuleType('paho.mqtt.publish')

        def _boom(*args, **kwargs):
            raise RuntimeError('broker unreachable')

        fake_publish_mod.single = _boom
        fake_mqtt_mod = types.ModuleType('paho.mqtt')
        fake_mqtt_mod.publish = fake_publish_mod
        fake_paho_mod = types.ModuleType('paho')
        fake_paho_mod.mqtt = fake_mqtt_mod

        with patch.dict(sys.modules, {
            'paho': fake_paho_mod,
            'paho.mqtt': fake_mqtt_mod,
            'paho.mqtt.publish': fake_publish_mod,
        }):
            shutter.close()
            shutter._worker_thread.join(timeout=2.0)
            self.assertEqual(shutter.state, shutter.STATE_UNKNOWN)


if __name__ == '__main__':
    unittest.main()
