import logging
import math
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from indi_allsky.devices.sensors import windSpeedSensorWhSpWs01 as wind_sensor
from indi_allsky.devices.exceptions import SensorException, SensorReadException
from indi_allsky.sensors_mapping import format_named_sensors


class GPIOBackendError(Exception):
    pass


@pytest.fixture(autouse=True)
def capture_sensor_logs(monkeypatch):
    monkeypatch.setattr(logging.getLogger('indi_allsky'), 'propagate', True)


@pytest.fixture
def gpio_backend(monkeypatch):
    device = Mock()
    factory = Mock(return_value=device)
    monkeypatch.setitem(sys.modules, 'board', SimpleNamespace(
        D24=SimpleNamespace(id=24), D25=SimpleNamespace(id=25),
    ))
    monkeypatch.setitem(sys.modules, 'gpiozero', SimpleNamespace(Button=factory))
    monkeypatch.setitem(sys.modules, 'gpiozero.exc', SimpleNamespace(GPIOZeroError=GPIOBackendError))
    return device, factory


@pytest.mark.parametrize('units, expected, expected_unit', [
    ('ms', 10.0 / 3.0, 'm/s'),
    ('kph', 12.0, 'km/h'),
    ('mph', (10.0 / 3.0) * 2.2369362921, 'mph'),
    ('knots', (10.0 / 3.0) * 1.9438444924, 'kn'),
    (None, 10.0 / 3.0, 'm/s'),
    ('invalid', 10.0 / 3.0, 'm/s'),
])
@pytest.mark.parametrize('pin_name, gpio_number', [('D24', 24), ('D25', 25)])
def test_pulse_count_and_units(gpio_backend, monkeypatch, units, expected, expected_unit, pin_name, gpio_number):
    device, factory = gpio_backend
    clock = iter([100.0, 100.0, 102.0, 104.0, 106.0])
    monkeypatch.setattr(wind_sensor.time, 'monotonic', lambda: next(clock))
    config = {'TEMP_SENSOR': {
        'A_CLASSNAME': 'blinka_wind_speed_sensor_wh_sp_ws01',
        'A_USER_VAR_SLOT': 'sensor_user_10',
        'A_PIN_1': pin_name,
    }}
    if units is not None:
        config['WINDSPEED_DISPLAY'] = units
    sensor = wind_sensor.WindSpeedSensorWhSpWs01(
        config, 'Wind', None, None, pin_1_name=pin_name,
    )
    factory.assert_called_once_with(gpio_number, pull_up=True, bounce_time=0.02)
    assert sensor.update()['wind_speed'] == 0.0

    for pulse_index in range(10):
        device.when_pressed()

    result = sensor.update()
    assert result['wind_speed'] == pytest.approx(expected, rel=1e-5)
    assert result['data'] == (result['wind_speed'],)

    readings = [0.0] * 60
    readings[10] = result['data'][0]
    named_sensor = format_named_sensors([], readings, config)['sensor_a_wind_speed']
    assert named_sensor['value'] == round(result['wind_speed'], 2)
    assert named_sensor['unit'] == expected_unit
    assert named_sensor['device_class'] == 'wind_speed'
    assert named_sensor['slot'] == 10

    assert sensor.update()['wind_speed'] == 0.0

    device.when_pressed()
    assert sensor.update()['wind_speed'] == pytest.approx(expected / 10.0, rel=1e-5)
    sensor.deinit()
    device.close.assert_called_once()


def test_first_update_counts_pulses_since_gpio_initialization(gpio_backend, monkeypatch):
    device, factory = gpio_backend
    clock = [100.0]
    monkeypatch.setattr(wind_sensor.time, 'monotonic', lambda: clock[0])
    sensor = wind_sensor.WindSpeedSensorWhSpWs01(
        {'WINDSPEED_DISPLAY': 'ms'}, 'Wind', None, None, pin_1_name='D24',
    )

    for pulse_index in range(5):
        device.when_pressed()
    clock[0] = 130.0

    result = sensor.update()
    assert result['wind_speed'] == pytest.approx((5.0 / 30.0) * (2.4 / 3.6))
    assert result['data'] == (result['wind_speed'],)
    assert sensor.last_update == 130.0
    assert sensor._pulse_count == 0

    for pulse_index in range(10):
        device.when_pressed()
    clock[0] = 132.0
    assert sensor.update()['wind_speed'] == pytest.approx(10.0 / 3.0)
    sensor.deinit()


@pytest.mark.parametrize('temperature, pressure, windspeed, expected_units', [
    ('c', 'hPa', 'ms', ['\u00b0C', 'hPa', 'm/s', 'mm']),
    ('f', 'inHg', 'mph', ['\u00b0F', 'inHg', 'mph', 'in']),
    ('k', 'psi', 'knots', ['K', 'psi', 'kn', 'mm']),
    ('c', 'mmHg', 'kph', ['\u00b0C', 'mmHg', 'km/h', 'mm']),
    (None, None, None, ['\u00b0C', 'hPa', 'm/s', 'mm']),
    ('invalid', 'invalid', 'invalid', ['\u00b0C', 'hPa', 'm/s', 'mm']),
])
def test_named_sensor_units_use_shared_display_settings(
    monkeypatch, temperature, pressure, windspeed, expected_units,
):
    from indi_allsky import constants
    from indi_allsky.devices import sensors
    from indi_allsky.sensors_mapping import build_slot_label_map

    sensor = SimpleNamespace(
        METADATA={
            'name': 'Unit test sensor',
            'count': 4,
            'labels': ['Temperature', 'Pressure', 'Wind Speed', 'Precipitation'],
            'types': [
                constants.SENSOR_TEMPERATURE,
                constants.SENSOR_ATMOSPHERIC_PRESSURE,
                constants.SENSOR_WIND_SPEED,
                constants.SENSOR_PRECIPITATION,
            ],
        },
        get_labels=lambda pin: ['Temperature', 'Pressure', 'Wind Speed', 'Precipitation'],
    )
    monkeypatch.setattr(sensors, 'unit_test_sensor', sensor, raising=False)
    config = {
        'TEMP_DISPLAY': temperature,
        'PRESSURE_DISPLAY': pressure,
        'WINDSPEED_DISPLAY': windspeed,
        'TEMP_SENSOR': {
            'A_CLASSNAME': 'unit_test_sensor',
            'A_USER_VAR_SLOT': 'sensor_user_10',
        },
    }

    slot_map = build_slot_label_map(config)

    assert [slot_map[slot]['unit'] for slot in range(10, 14)] == expected_units


@pytest.mark.parametrize('units', ['ms', 'kph', 'mph', 'knots'])
@pytest.mark.parametrize('sensor_slot, classname', [
    (None, ''),
    ('A', 'blinka_temp_sensor_dht22'),
    ('F', 'temp_api_ecowitt'),
    *((slot, 'blinka_wind_speed_sensor_wh_sp_ws01') for slot in 'ABCDEF'),
])
def test_windspeed_settings_group_visibility_and_units(sensor_slot, classname, units):
    from jinja2 import Environment
    from wtforms import Form, SelectField, StringField

    source = Path(__file__).resolve().parents[2] / 'indi_allsky' / 'flask' / 'templates' / 'config' / 'sensors.html'
    template = source.read_text(encoding='utf-8')
    section = template.split('<!-- WH-SP-WS01 settings -->', 1)[1].split('<!-- SHT3x', 1)[0]
    form_fields = {'TEMP_SENSOR__' + slot + '_CLASSNAME': StringField() for slot in 'ABCDEF'}
    form_fields['WINDSPEED_DISPLAY'] = SelectField('Wind Speed Display', choices=[
        ('ms', 'm/s'), ('kph', 'km/h'), ('mph', 'mph'), ('knots', 'kn'),
    ])
    form_type = type('WindSpeedVisibilityForm', (Form,), form_fields)
    form_data = {'WINDSPEED_DISPLAY': units}
    if sensor_slot is not None:
        form_data['TEMP_SENSOR__' + sensor_slot + '_CLASSNAME'] = classname
    rendered = Environment(autoescape=True).from_string(section).render(form_config=form_type(**form_data))
    group = rendered.split('<div id="windspeed-sensor-settings"', 1)[1]
    camera_template = (source.parent / 'camera.html').read_text(encoding='utf-8')
    display_units = camera_template.split('<!-- Display Units', 1)[1].split('<!-- Advanced Queue', 1)[0]
    windspeed_control = display_units.split('<div class="tw:flex tw:flex-col tw:gap-1">')[3].split('</div>', 1)[0]
    rendered_control = Environment(autoescape=True).from_string(windspeed_control).render(form_config=form_type(**form_data))

    assert 'class="tw:hidden ' in group.split('>', 1)[0]
    assert 'style=' not in group.split('>', 1)[0]
    assert 'data-sensor-classname="blinka_wind_speed_sensor_wh_sp_ws01"' in group.split('>', 1)[0]
    assert 'WH-SP-WS01 Cup Anemometer' in group
    assert 'global Wind Speed Display setting' in Environment().filters['striptags'](group)
    assert '{wind_speed:0.1f}' in group
    assert '{windspeed' not in group
    assert 'form_config.WINDSPEED_DISPLAY' not in template
    assert 'style="display: none;"' not in rendered_control.split('<div id="WINDSPEED_DISPLAY-error"', 1)[0]
    assert 'id="WINDSPEED_DISPLAY"' in rendered_control
    assert '<option selected value="' + units + '">' in rendered_control
    assert camera_template.count('form_config.WINDSPEED_DISPLAY(') == 1


def _label_processor(config, sensors_temp_av, sensors_user_av, night_av):
    # Execute the real get_image_label() without the processing module's flask/dbus imports.
    import ast
    import io
    import logging
    from collections import defaultdict
    from fractions import Fraction
    from multiprocessing import Array

    from indi_allsky import constants
    from indi_allsky.cloudiness import format_cloudiness_index_label, is_star_only_cloudiness

    source = Path(__file__).resolve().parents[2] / 'indi_allsky' / 'processing.py'
    cls = next(node for node in ast.parse(source.read_text(encoding='utf-8')).body
               if isinstance(node, ast.ClassDef) and node.name == 'ImageProcessor')
    cls.body = [node for node in cls.body if (
        isinstance(node, ast.Assign) and node.targets[0].id == 'cardinal_directions'
    ) or (isinstance(node, ast.FunctionDef) and node.name in (
        'astrometric_data', 'camera_sqm_raw_mag', 'get_image_label', 'get_extra_text',
        'get_adsb_aircraft_text', 'get_satellite_tracking_text',
    ))]
    namespace = dict(
        constants=constants, Fraction=Fraction, Path=Path, io=io, math=math, logger=logging.getLogger('indi_allsky'),
        format_cloudiness_index_label=format_cloudiness_index_label,
        is_star_only_cloudiness=is_star_only_cloudiness,
    )
    exec(compile(ast.Module(body=[cls], type_ignores=[]), 'processing-label-methods', 'exec'), namespace)

    processor = namespace['ImageProcessor']()
    processor.config = config
    processor.sensors_temp_av = sensors_temp_av
    processor.sensors_user_av = sensors_user_av
    processor.night_av = night_av
    processor.position_av = Array('f', [0.0, 0.0, 0.0, 0.0, 0.0])
    processor.stack_count = 1
    processor._camera_sqm_raw_mag = 0.0
    processor._astrometric_data = defaultdict(float)
    return processor


@pytest.mark.parametrize('letter', ['A', 'G', 'Z'])
def test_wind_speed_flows_from_sensor_worker_to_image_label(gpio_backend, monkeypatch, letter):
    from datetime import datetime
    from multiprocessing import Array

    from indi_allsky import constants
    from indi_allsky.sensor import SensorWorker

    device, factory = gpio_backend
    clock = [100.0]
    monkeypatch.setattr(wind_sensor.time, 'monotonic', lambda: clock[0])
    config = {
        'WINDSPEED_DISPLAY': 'kph',
        'IMAGE_LABEL_TEMPLATE': 'Wind {wind_speed:0.1f} km/h\nSlot {sensor_user_10:0.1f}\nCloud {cloudiness_index:s}',
        'TEMP_SENSOR': {
            f'{letter}_CLASSNAME': 'blinka_wind_speed_sensor_wh_sp_ws01',
            f'{letter}_USER_VAR_SLOT': 'sensor_user_10',
            f'{letter}_PIN_1': 'D24',
        },
    }
    sensors_temp_av = Array('f', [0.0] * 60)
    sensors_user_av = Array('f', [0.0] * 110)
    night_av = Array('i', [0, 0])
    worker = SensorWorker(
        0, config, None, None, sensors_temp_av, sensors_user_av, night_av, Array('f', [0.0] * 10),
    )
    worker.init_sensors()
    wind = next(sensor for sensor in worker.sensors if isinstance(sensor, wind_sensor.WindSpeedSensorWhSpWs01))
    factory.assert_called_once_with(24, pull_up=True, bounce_time=0.02)

    for pulse_index in range(10):
        device.when_pressed()
    clock[0] = 102.0
    worker.update_sensors()

    assert sensors_user_av[constants.SENSOR_USER_WIND_SPEED] == pytest.approx(12.0, rel=1e-5)
    assert sensors_user_av[10] == pytest.approx(12.0, rel=1e-5)

    processor = _label_processor(config, sensors_temp_av, sensors_user_av, night_av)
    now = datetime(2026, 1, 1, 12, 0, 0)
    i_ref = SimpleNamespace(
        exposure=1.0, gain=0, exp_date=now, exp_date_utc=now, day_date=now.date(),
        sqm_value=0.0, stars=[], lines=[], owner='', location='', kpindex=0.0, ovation_max=0,
        aurora_mag_bt=0.0, aurora_mag_gsm_bz=0.0, aurora_plasma_density=0.0,
        aurora_plasma_speed=0.0, aurora_plasma_temp=0, aurora_n_hemi_gw=0, aurora_s_hemi_gw=0,
        smoke_rating=constants.SMOKE_RATING_NODATA, cloudiness_index=37.0,
    )
    assert processor.get_image_label(i_ref, [], {}) == 'Wind 12.0 km/h\nSlot 12.0\nCloud 37'

    clock[0] = 104.0
    worker.update_sensors()
    i_ref.cloudiness_index = None
    assert processor.get_image_label(i_ref, [], {}) == 'Wind 0.0 km/h\nSlot 0.0\nCloud N/A'
    wind.deinit()
    device.close.assert_called_once()


def test_invalid_pin(gpio_backend):
    device, factory = gpio_backend
    with pytest.raises(SensorException, match='not valid'):
        wind_sensor.WindSpeedSensorWhSpWs01({}, 'Wind', None, None, pin_1_name='D99')
    factory.assert_not_called()


@pytest.mark.parametrize('error_type', [RuntimeError, OSError, ValueError, TypeError, AttributeError, GPIOBackendError])
def test_initialization_failure(gpio_backend, error_type):
    device, factory = gpio_backend
    factory.side_effect = error_type('GPIO unavailable')
    with pytest.raises(SensorException, match='GPIO unavailable') as excinfo:
        wind_sensor.WindSpeedSensorWhSpWs01({}, 'Wind', None, None, pin_1_name='D25')
    assert isinstance(excinfo.value.__cause__, error_type)
    device.close.assert_not_called()


def test_unexpected_initialization_errors_propagate(gpio_backend):
    _, factory = gpio_backend
    factory.side_effect = KeyError('Unexpected driver bug')
    with pytest.raises(KeyError, match='Unexpected driver bug'):
        wind_sensor.WindSpeedSensorWhSpWs01({}, 'Wind', None, None, pin_1_name='D25')


@pytest.mark.parametrize('error_type', [ImportError, RuntimeError])
def test_import_errors_are_wrapped_only_for_missing_dependencies(monkeypatch, error_type):
    import builtins

    original_import = builtins.__import__

    def failing_import(name, *args, **kwargs):
        if name == 'board':
            raise error_type('board import failed')
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, '__import__', failing_import)
    expected_error = SensorException if error_type is ImportError else error_type
    with pytest.raises(expected_error, match='board import failed'):
        wind_sensor.WindSpeedSensorWhSpWs01({}, 'Wind', None, None, pin_1_name='D25')


def test_repeated_cleanup_closes_device_only_once(gpio_backend):
    device, _ = gpio_backend
    sensor = wind_sensor.WindSpeedSensorWhSpWs01({}, 'Wind', None, None, pin_1_name='D25')

    sensor.deinit()
    sensor.deinit()

    device.close.assert_called_once()
    assert sensor.input_device is None


def test_cleanup_failure_propagates_and_can_be_retried(gpio_backend):
    device, _ = gpio_backend
    sensor = wind_sensor.WindSpeedSensorWhSpWs01({}, 'Wind', None, None, pin_1_name='D25')
    device.close.side_effect = GPIOBackendError('GPIO cleanup failed')

    with pytest.raises(GPIOBackendError, match='GPIO cleanup failed'):
        sensor.deinit()
    assert sensor.input_device is device

    device.close.side_effect = None
    sensor.deinit()
    assert sensor.input_device is None


def _edge_detection_failure_device(close_error=None):
    class FailingDevice:
        close = Mock(side_effect=close_error)

        @property
        def when_pressed(self):
            return None

        @when_pressed.setter
        def when_pressed(self, callback):
            raise RuntimeError('Edge detection unavailable')

    return FailingDevice()


def test_callback_setup_failure_closes_device(gpio_backend):
    device, factory = gpio_backend
    failing_device = _edge_detection_failure_device()
    factory.return_value = failing_device
    with pytest.raises(SensorException, match='Edge detection unavailable'):
        wind_sensor.WindSpeedSensorWhSpWs01({}, 'Wind', None, None, pin_1_name='D25')
    failing_device.close.assert_called_once()


def test_cleanup_failure_after_failed_initialization_keeps_sensor_error(gpio_backend, caplog):
    _, factory = gpio_backend
    failing_device = _edge_detection_failure_device(GPIOBackendError('GPIO cleanup failed'))
    factory.return_value = failing_device
    with pytest.raises(SensorException, match='Edge detection unavailable') as excinfo:
        wind_sensor.WindSpeedSensorWhSpWs01({}, 'Wind', None, None, pin_1_name='D25')
    assert isinstance(excinfo.value.__cause__, RuntimeError)
    failing_device.close.assert_called_once()
    assert 'GPIO cleanup failed' in caplog.text


@pytest.mark.parametrize('failure', ['constructor', 'callback', 'callback_and_cleanup'])
def test_sensor_worker_falls_back_when_gpio_initialization_fails(gpio_backend, failure):
    from multiprocessing import Array

    from indi_allsky.devices import sensors as indi_allsky_sensors
    from indi_allsky.sensor import SensorWorker

    device, factory = gpio_backend
    if failure == 'constructor':
        factory.side_effect = GPIOBackendError('GPIO busy')
    else:
        device = _edge_detection_failure_device(
            GPIOBackendError('GPIO cleanup failed') if failure == 'callback_and_cleanup' else None)
        factory.return_value = device
    config = {
        'TEMP_SENSOR': {
            'A_CLASSNAME': 'blinka_wind_speed_sensor_wh_sp_ws01',
            'A_USER_VAR_SLOT': 'sensor_user_10',
            'A_PIN_1': 'D24',
        },
    }
    worker = SensorWorker(
        0, config, None, None, Array('f', [0.0] * 60), Array('f', [0.0] * 110),
        Array('i', [0, 0]), Array('f', [0.0] * 10),
    )
    worker.init_sensors()

    assert isinstance(worker.sensors[0], indi_allsky_sensors.sensor_simulator)
    worker.update_sensors()
    for sensor in worker.sensors:
        sensor.deinit()
    # The failed GPIO device is released once during initialization and never again at shutdown.
    if failure == 'constructor':
        device.close.assert_not_called()
    else:
        device.close.assert_called_once()

def test_pulse_arriving_during_update_is_counted_in_exactly_one_window(gpio_backend, monkeypatch):
    import threading

    device, _ = gpio_backend
    clock = [100.0]
    in_flight = []

    def monotonic():
        if in_flight == ['arm']:
            # Deliver a GPIO callback while update() is reading and resetting the window.
            thread = threading.Thread(target=device.when_pressed)
            thread.start()
            thread.join(0.2)
            in_flight[:] = [thread, thread.is_alive()]
        return clock[0]

    monkeypatch.setattr(wind_sensor, 'time', SimpleNamespace(monotonic=monotonic))
    sensor = wind_sensor.WindSpeedSensorWhSpWs01({'WINDSPEED_DISPLAY': 'ms'}, 'Wind', None, None, pin_1_name='D24')
    for pulse_index in range(4):
        device.when_pressed()

    in_flight.append('arm')
    clock[0] = 101.0
    first = sensor.update()
    thread, blocked_during_update = in_flight
    thread.join(1.0)

    assert blocked_during_update, 'the callback must wait for update() to finish resetting the window'
    assert not thread.is_alive()
    assert first['wind_speed'] == pytest.approx(4 * 2.4 / 3.6)
    clock[0] = 102.0
    assert sensor.update()['wind_speed'] == pytest.approx(1 * 2.4 / 3.6)
    sensor.deinit()


@pytest.fixture
def real_gpiozero(monkeypatch):
    # Real gpiozero device and pin-reservation code over its software pin backend.
    pytest.importorskip('gpiozero')
    from gpiozero import Device
    from gpiozero.pins.mock import MockFactory, MockPin

    class EventDetectPin(MockPin):
        fail_event_detect = False

        def _enable_event_detect(self):
            # RPi.GPIO raises here when add_event_detect() is rejected by the kernel.
            if EventDetectPin.fail_event_detect:
                raise RuntimeError('Failed to add edge detection')
            super()._enable_event_detect()

    factory = MockFactory(pin_class=EventDetectPin)
    monkeypatch.setattr(Device, 'pin_factory', factory)
    monkeypatch.setitem(sys.modules, 'board', SimpleNamespace(D24=SimpleNamespace(id=24)))
    yield factory, EventDetectPin
    factory.close()


def test_real_gpiozero_counts_pin_edges_and_releases_pin(real_gpiozero, monkeypatch):
    factory, _ = real_gpiozero
    clock = [100.0]
    monkeypatch.setattr(wind_sensor, 'time', SimpleNamespace(monotonic=lambda: clock[0]))
    sensor = wind_sensor.WindSpeedSensorWhSpWs01({'WINDSPEED_DISPLAY': 'ms'}, 'Wind', None, None, pin_1_name='D24')
    pin = factory.pin(24)
    assert pin.pull == 'up'

    for pulse_index in range(3):
        pin.drive_low()
        pin.drive_high()
    clock[0] = 101.0
    assert sensor.update()['wind_speed'] == pytest.approx(3 * 2.4 / 3.6)

    device = sensor.input_device
    sensor.deinit()
    sensor.deinit()
    assert device.closed
    replacement = wind_sensor.WindSpeedSensorWhSpWs01({}, 'Wind', None, None, pin_1_name='D24')
    replacement.deinit()


def test_real_gpiozero_pin_in_use_leaves_existing_sensor_working(real_gpiozero):
    from gpiozero.exc import GPIOPinInUse

    factory, _ = real_gpiozero
    sensor = wind_sensor.WindSpeedSensorWhSpWs01({}, 'Wind', None, None, pin_1_name='D24')
    with pytest.raises(SensorException, match='Unable to initialize') as excinfo:
        wind_sensor.WindSpeedSensorWhSpWs01({}, 'Wind 2', None, None, pin_1_name='D24')
    assert isinstance(excinfo.value.__cause__, GPIOPinInUse)

    factory.pin(24).drive_low()
    assert sensor._pulse_count == 1
    sensor.deinit()


def test_real_gpiozero_edge_detection_failure_releases_pin(real_gpiozero):
    from multiprocessing import Array

    from indi_allsky.devices import sensors as indi_allsky_sensors
    from indi_allsky.sensor import SensorWorker

    factory, pin_class = real_gpiozero
    pin_class.fail_event_detect = True
    worker = SensorWorker(
        0, {'TEMP_SENSOR': {
            'A_CLASSNAME': 'blinka_wind_speed_sensor_wh_sp_ws01',
            'A_USER_VAR_SLOT': 'sensor_user_10',
            'A_PIN_1': 'D24',
        }}, None, None, Array('f', [0.0] * 60), Array('f', [0.0] * 110),
        Array('i', [0, 0]), Array('f', [0.0] * 10),
    )
    worker.init_sensors()
    # gpiozero closes the Button itself before re-raising, so the sensor has nothing left to release.
    assert isinstance(worker.sensors[0], indi_allsky_sensors.sensor_simulator)
    for sensor in worker.sensors:
        sensor.deinit()

    pin_class.fail_event_detect = False
    sensor = wind_sensor.WindSpeedSensorWhSpWs01({}, 'Wind', None, None, pin_1_name='D24')
    factory.pin(24).drive_low()
    assert sensor._pulse_count == 1
    sensor.deinit()


def test_initialization_failure_logs_gpio_pin_and_traceback(gpio_backend, caplog):
    _, factory = gpio_backend
    factory.side_effect = GPIOBackendError('GPIO unavailable')

    with pytest.raises(SensorException, match='GPIO unavailable'):
        wind_sensor.WindSpeedSensorWhSpWs01({}, 'Wind', None, None, pin_1_name='D25')

    assert 'WH-SP-WS01 initialization failed on GPIO pin D25' in caplog.text
    assert 'Traceback' in caplog.text


def test_successful_wind_reading_is_debug_not_info(gpio_backend, monkeypatch, caplog):
    device, _ = gpio_backend
    clock = [100.0]
    monkeypatch.setattr(wind_sensor.time, 'monotonic', lambda: clock[0])
    sensor = wind_sensor.WindSpeedSensorWhSpWs01({}, 'Wind', None, None, pin_1_name='D25')

    caplog.set_level('DEBUG', logger='indi_allsky')
    device.when_pressed()
    clock[0] = 101.0
    sensor.update()

    record = next(record for record in caplog.records if 'WH-SP-WS01 wind speed:' in record.message)
    assert record.levelname == 'DEBUG'
    sensor.deinit()


def test_cleanup_failure_logs_pin_and_traceback(gpio_backend, caplog):
    device, _ = gpio_backend
    sensor = wind_sensor.WindSpeedSensorWhSpWs01({}, 'Wind', None, None, pin_1_name='D25')
    device.close.side_effect = GPIOBackendError('GPIO cleanup failed')

    with pytest.raises(GPIOBackendError, match='GPIO cleanup failed'):
        sensor.deinit()

    assert 'Unable to close WH-SP-WS01 GPIO device on pin D25' in caplog.text
    assert 'Traceback' in caplog.text



def test_sensor_worker_logs_read_failure_once_and_logs_recovery(caplog):
    from multiprocessing import Array

    from indi_allsky import constants
    from indi_allsky.sensor import SensorWorker

    caplog.set_level('INFO', logger='indi_allsky')
    outcomes = [
        {'data': (2.0,), 'wind_speed': 2.0},
        SensorReadException('temporary GPIO read failure'),
        SensorReadException('temporary GPIO read failure'),
        {'data': (1.0,), 'wind_speed': 1.0},
    ]

    def update():
        result = outcomes.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    sensor = SimpleNamespace(
        name='Test anemometer',
        slot=10,
        METADATA={'count': 1, 'types': (constants.SENSOR_WIND_SPEED,), 'alias_slots': (constants.SENSOR_USER_WIND_SPEED,)},
        update=update,
    )
    worker = SensorWorker.__new__(SensorWorker)
    worker.sensors = [sensor]
    worker.sensors_user_av = Array('f', [0.0] * 110)

    worker.update_sensors()
    assert worker.sensors_user_av[10] == pytest.approx(2.0)
    assert worker.sensors_user_av[constants.SENSOR_USER_WIND_SPEED] == pytest.approx(2.0)

    worker.update_sensors()
    worker.update_sensors()
    assert math.isnan(worker.sensors_user_av[10])
    assert math.isnan(worker.sensors_user_av[constants.SENSOR_USER_WIND_SPEED])

    worker.update_sensors()

    assert sum(
        'SensorReadException: temporary GPIO read failure' in record.getMessage()
        for record in caplog.records
    ) == 1
    assert 'Sensor read recovered after' in caplog.text
    assert worker.sensors_user_av[10] == pytest.approx(1.0)
    assert worker.sensors_user_av[constants.SENSOR_USER_WIND_SPEED] == pytest.approx(1.0)

def test_sensor_worker_invalidates_wind_readings_after_oserror_and_recovers():
    from multiprocessing import Array

    from indi_allsky import constants
    from indi_allsky.sensor import SensorWorker

    outcomes = [
        {'data': (3.5,), 'wind_speed': 3.5},
        OSError('temporary GPIO read failure'),
        {'data': (1.5,), 'wind_speed': 1.5},
    ]

    def update():
        result = outcomes.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    sensor = SimpleNamespace(
        name='Test anemometer',
        slot=10,
        METADATA={
            'count': 1,
            'types': (constants.SENSOR_WIND_SPEED,),
            'alias_slots': (constants.SENSOR_USER_WIND_SPEED,),
        },
        update=update,
    )
    worker = SensorWorker.__new__(SensorWorker)
    worker.sensors = [sensor]
    worker.sensors_user_av = Array('f', [0.0] * 110)

    worker.update_sensors()
    assert worker.sensors_user_av[10] == pytest.approx(3.5)
    assert worker.sensors_user_av[constants.SENSOR_USER_WIND_SPEED] == pytest.approx(3.5)

    # IOError is an alias of OSError, so this also exercises the legacy IOError path.
    worker.update_sensors()
    assert math.isnan(worker.sensors_user_av[10])
    assert math.isnan(worker.sensors_user_av[constants.SENSOR_USER_WIND_SPEED])

    worker.update_sensors()
    assert worker.sensors_user_av[10] == pytest.approx(1.5)
    assert worker.sensors_user_av[constants.SENSOR_USER_WIND_SPEED] == pytest.approx(1.5)
