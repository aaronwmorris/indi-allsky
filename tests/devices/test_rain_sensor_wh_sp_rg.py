import ast
import logging
import math
import re
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from multiprocessing import Array
from pathlib import Path
from types import SimpleNamespace

import pytest
from wtforms.validators import ValidationError

from indi_allsky import constants, sensor_slots, sensors_mapping
from indi_allsky.devices import sensors
from indi_allsky.devices.exceptions import SensorException, SensorReadException
from indi_allsky.devices.sensors import rainSensorWhSpRg
from indi_allsky.sensor import SensorWorker
from tests.test_sensor_slots import execute, make_sensor_form, method


ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope='module')
def sensor_form():
    return make_sensor_form()


@pytest.fixture
def caplog(caplog, monkeypatch):
    monkeypatch.setattr(logging.getLogger('indi_allsky'), 'propagate', True)
    return caplog


@pytest.fixture
def gauge_factory(monkeypatch, tmp_path):
    clock = SimpleNamespace(now=200000.0)
    monkeypatch.setattr(rainSensorWhSpRg.time, 'time', lambda: clock.now)

    class Button:
        def __init__(self, pin, **kwargs):
            self.pin = pin
            self.options = kwargs
            self.when_pressed = None
            self.closed = False

        def close(self):
            self.closed = True
            self.when_pressed = None

    monkeypatch.setitem(sys.modules, 'board', SimpleNamespace(D25=SimpleNamespace(id=25), D26=SimpleNamespace(id=26)))
    monkeypatch.setitem(sys.modules, 'gpiozero', SimpleNamespace(Button=Button))
    monkeypatch.setitem(sys.modules, 'gpiozero.exc', SimpleNamespace(GPIOZeroError=RuntimeError))
    gauges = []

    def create(pin='D25', **config):
        gauge = rainSensorWhSpRg.RainSensorWhSpRg(
            {'VARLIB_FOLDER': str(tmp_path), **config}, 'test', [], [], pin_1_name=pin,
        )
        gauges.append(gauge)
        return gauge

    yield create, clock, tmp_path
    for gauge in gauges:
        gauge.deinit()


def tip(gauge, clock, timestamp):
    clock.now = timestamp
    gauge.input_device.when_pressed()


def test_registration_and_gpio(gauge_factory):
    create, _, _ = gauge_factory
    gauge = create()
    assert sensors.blinka_rain_sensor_wh_sp_rg is rainSensorWhSpRg.RainSensorWhSpRg
    assert gauge.input_device.pin == 25
    assert gauge.input_device.options == {'pull_up': True, 'bounce_time': 0.02}
    assert gauge.METADATA['count'] == 2
    assert gauge.METADATA['types'] == (constants.SENSOR_PRECIPITATION_RATE, constants.SENSOR_PRECIPITATION)


def test_dry_reading_has_exact_shape(gauge_factory):
    create, _, _ = gauge_factory
    assert create().update() == {'rain_rate': 0.0, 'rain_24h': 0.0, 'data': (0.0, 0.0)}


def test_factory_calibration_not_update_interval_extrapolation(gauge_factory):
    create, clock, _ = gauge_factory
    gauge = create()
    gauge.input_device.when_pressed()
    clock.now += 15
    assert gauge.update()['data'] == pytest.approx((0.3, 0.3))
    clock.now += 15
    assert gauge.update()['data'] == pytest.approx((0.3, 0.3))


@pytest.mark.parametrize('age, expected', [
    (0, (0.3, 0.3)),
    (3599.999, (0.3, 0.3)),
    (3600, (0.0, 0.3)),
    (3600.001, (0.0, 0.3)),
    (86399.999, (0.0, 0.3)),
    (86400, (0.0, 0.0)),
    (86400.001, (0.0, 0.0)),
])
def test_rolling_window_boundaries(gauge_factory, age, expected):
    create, clock, _ = gauge_factory
    gauge = create()
    gauge.input_device.when_pressed()
    clock.now += age
    assert gauge.update()['data'] == pytest.approx(expected)


def test_windows_count_different_tips_and_prune(gauge_factory):
    create, clock, _ = gauge_factory
    gauge = create()
    tip(gauge, clock, 100000)
    tip(gauge, clock, 180000)
    tip(gauge, clock, 199000)
    tip(gauge, clock, 200000)
    assert gauge.update()['data'] == pytest.approx((0.6, 0.9))
    assert gauge._history.execute('SELECT COUNT(*) FROM tips').fetchone()[0] == 3


def test_history_survives_restart_and_expires_during_downtime(gauge_factory):
    create, clock, _ = gauge_factory
    first = create()
    first.input_device.when_pressed()
    first.update()
    first.deinit()
    clock.now += 7200
    second = create()
    assert second.update()['data'] == pytest.approx((0.0, 0.3))
    second.deinit()
    clock.now += 86400
    assert create().update()['data'] == (0.0, 0.0)


def test_clean_shutdown_flushes_pending_tips(gauge_factory):
    create, _, _ = gauge_factory
    first = create()
    device = first.input_device
    device.when_pressed()
    first.deinit()
    assert device.closed
    first.deinit()
    assert create().update()['data'] == pytest.approx((0.3, 0.3))


@pytest.mark.parametrize('history_fails', [False, True])
def test_gpio_close_failure_still_flushes_and_closes_history(gauge_factory, monkeypatch, caplog, history_fails):
    create, _, _ = gauge_factory
    gauge = create()
    device = gauge.input_device
    connection = gauge._history
    device.when_pressed()
    if history_fails:
        connection.execute('PRAGMA query_only = ON')

    def fail_close():
        raise RuntimeError('GPIO cleanup failed')

    with monkeypatch.context() as patch:
        patch.setattr(device, 'close', fail_close)
        with pytest.raises(RuntimeError, match='GPIO cleanup failed'):
            gauge.deinit()

    assert gauge._history is None
    with pytest.raises(sqlite3.ProgrammingError, match='closed database'):
        connection.execute('SELECT COUNT(*) FROM tips')
    if history_fails:
        assert 'Unable to save WH-SP-RG rainfall history on shutdown' in caplog.text
        assert len(gauge._pending_tips) == 1
    else:
        assert create().update()['data'] == pytest.approx((0.3, 0.3))


def test_history_is_per_gpio_not_label_or_user_slot(gauge_factory):
    create, _, _ = gauge_factory
    first = create()
    first.input_device.when_pressed()
    first.deinit()
    assert create('D26').update()['data'] == (0.0, 0.0)
    assert create('D25').update()['data'] == pytest.approx((0.3, 0.3))


@pytest.mark.parametrize('display', ['mm', 'in'])
def test_readings_remain_metric(gauge_factory, display):
    create, _, _ = gauge_factory
    gauge = create(PRECIPITATION_DISPLAY=display)
    gauge.input_device.when_pressed()
    assert gauge.update()['data'] == pytest.approx((0.3, 0.3))


def test_concurrent_callbacks_do_not_lose_tips(gauge_factory):
    create, _, _ = gauge_factory
    gauge = create()
    with ThreadPoolExecutor(max_workers=4) as executor:
        list(executor.map(lambda _: gauge._count_tip(), range(100)))
    assert gauge.update()['data'] == pytest.approx((30.0, 30.0))


def test_history_failure_is_error_and_pending_tips_are_retried(gauge_factory):
    create, _, _ = gauge_factory
    gauge = create()
    gauge.input_device.when_pressed()
    connection = gauge._history
    connection.execute('PRAGMA query_only = ON')
    with pytest.raises(SensorReadException, match='history failure'):
        gauge.update()
    assert len(gauge._pending_tips) == 1
    connection.execute('PRAGMA query_only = OFF')
    assert gauge.update()['data'] == pytest.approx((0.3, 0.3))
    assert gauge.update()['data'] == pytest.approx((0.3, 0.3))


def test_shutdown_history_failure_is_logged(gauge_factory, caplog):
    create, _, _ = gauge_factory
    gauge = create()
    gauge._history.execute('PRAGMA query_only = ON')
    gauge.input_device.when_pressed()
    gauge.deinit()
    assert 'Unable to save WH-SP-RG rainfall history on shutdown' in caplog.text


@pytest.mark.parametrize('pin', [None, '', 'INVALID'])
def test_invalid_pins_are_explicit_errors(gauge_factory, pin):
    create, _, _ = gauge_factory
    with pytest.raises(SensorException, match='pin'):
        create(pin)


def test_unwritable_state_directory_is_explicit_error(gauge_factory):
    create, _, tmp_path = gauge_factory
    invalid_dir = tmp_path.joinpath('file')
    invalid_dir.write_text('not a directory', encoding='ascii')
    with pytest.raises(SensorException, match='Unable to initialize'):
        create(VARLIB_FOLDER=str(invalid_dir))


def test_corrupt_history_is_not_silently_reset(gauge_factory):
    create, _, tmp_path = gauge_factory
    state_dir = tmp_path.joinpath('rain-gauges')
    state_dir.mkdir()
    state_dir.joinpath('wh-sp-rg-25.sqlite3').write_bytes(b'not a sqlite database')
    with pytest.raises(SensorException, match='Unable to initialize'):
        create()


def test_failed_gpio_initialization_is_explicit_error(gauge_factory, monkeypatch):
    create, _, _ = gauge_factory

    def fail(*args, **kwargs):
        raise RuntimeError('No GPIO backend')

    monkeypatch.setattr(sys.modules['gpiozero'], 'Button', fail)
    with pytest.raises(SensorException, match='No GPIO backend'):
        create()


@pytest.mark.parametrize('temp_display', ['c', 'f', 'k'])
@pytest.mark.parametrize('rain_rate,rain_24h', [(0.0, 0.0), (1.2, 4.5)])
def test_named_sensor_units_and_values(temp_display, rain_rate, rain_24h):
    config = {'TEMP_DISPLAY': temp_display, 'TEMP_SENSOR': {
        'A_CLASSNAME': 'blinka_rain_sensor_wh_sp_rg',
        'A_USER_VAR_SLOT': 'sensor_user_20',
        'A_LABEL': 'Gauge',
    }}
    values = [0.0] * 60
    values[20:22] = [rain_rate, rain_24h]
    payload = sensors_mapping.format_named_sensors([0.0] * 60, values, config)
    assert payload['sensor_a_rain_rate'] == {
        'name': 'MISOL WH-SP-RG (DO) Rain Gauge - Gauge - Rain Rate', 'value': rain_rate, 'unit': 'mm/h',
        'device_class': 'precipitation_intensity', 'slot': 20,
    }
    assert payload['sensor_a_rain_24h'] == {
        'name': 'MISOL WH-SP-RG (DO) Rain Gauge - Gauge - Rain 24h', 'value': rain_24h, 'unit': 'mm',
        'device_class': 'precipitation', 'slot': 21,
    }


def test_rain_gauge_honors_configured_sensor_title_template():
    config = {'TEMP_SENSOR': {
        'Z_CLASSNAME': 'blinka_rain_sensor_wh_sp_rg',
        'Z_USER_VAR_SLOT': 'sensor_user_20',
        'Z_LABEL': 'Roof',
        'Z_TITLE_TEMPLATE': '{label:s}: {probe:s}',
    }}
    payload = sensors_mapping.format_named_sensors([0.0] * 60, [0.0] * 60, config)
    assert payload['sensor_z_rain_rate']['name'] == 'Roof: Rain Rate'
    assert payload['sensor_z_rain_24h']['name'] == 'Roof: Rain 24h'


def test_fahrenheit_weather_sensor_retains_inches_alongside_metric_rain_gauge():
    config = {'TEMP_DISPLAY': 'f', 'TEMP_SENSOR': {
        'A_CLASSNAME': 'blinka_rain_sensor_wh_sp_rg',
        'A_USER_VAR_SLOT': 'sensor_user_20',
        'B_CLASSNAME': 'temp_api_ambientweather',
        'B_USER_VAR_SLOT': 'sensor_user_30',
    }}
    values = [0.0] * 60
    values[21] = 4.5
    values[36] = 0.25
    payload = sensors_mapping.format_named_sensors([0.0] * 60, values, config)
    assert payload['sensor_a_rain_24h']['unit'] == 'mm'
    assert payload['sensor_b_1_hour_rain']['unit'] == 'in'


def test_worker_populates_both_slots_and_aliases_without_changing_fc37(gauge_factory):
    create, _, _ = gauge_factory
    gauge = create()
    gauge.slot = 20
    gauge.input_device.when_pressed()
    worker = SensorWorker.__new__(SensorWorker)
    worker.sensors = [
        SimpleNamespace(slot=30, update=lambda: {'rain': 1, 'data': (1,)}),
        gauge,
    ]
    worker.sensors_user_av = Array('f', [0.0] * 110)
    worker.update_sensors()
    assert list(worker.sensors_user_av[20:22]) == pytest.approx([0.3, 0.3])
    assert worker.sensors_user_av[constants.SENSOR_USER_RAIN] == 1
    assert worker.sensors_user_av[constants.SENSOR_USER_RAIN_RATE] == pytest.approx(0.3)
    assert worker.sensors_user_av[constants.SENSOR_USER_RAIN_24H] == pytest.approx(0.3)


@pytest.mark.parametrize('letter', ['G', 'Z'])
def test_extended_slot_initializes_and_reads_rain_gauge(gauge_factory, letter):
    _, _, state_dir = gauge_factory
    config = {'VARLIB_FOLDER': str(state_dir), 'TEMP_SENSOR': {
        letter + '_CLASSNAME': 'blinka_rain_sensor_wh_sp_rg',
        letter + '_PIN_1': 'D25',
        letter + '_USER_VAR_SLOT': 'sensor_user_58',
    }}
    devices = sensor_slots.initialize_sensors(config, [], [])
    gauge = devices[-1]
    try:
        assert isinstance(gauge, rainSensorWhSpRg.RainSensorWhSpRg)
        gauge.input_device.when_pressed()
        worker = SimpleNamespace(sensors=devices, sensors_user_av=Array('f', [0.0] * 110))
        SensorWorker.update_sensors(worker)
        assert list(worker.sensors_user_av[58:60]) == pytest.approx([0.3, 0.3])
        assert worker.sensors_user_av[constants.SENSOR_USER_RAIN_RATE] == pytest.approx(0.3)
        assert worker.sensors_user_av[constants.SENSOR_USER_RAIN_24H] == pytest.approx(0.3)
    finally:
        gauge.deinit()


def test_worker_logs_history_errors_instead_of_publishing_zero(gauge_factory, caplog):
    caplog.set_level('INFO', logger='indi_allsky')
    create, _, _ = gauge_factory
    gauge = create()
    gauge.slot = 20
    worker = SensorWorker.__new__(SensorWorker)
    worker.sensors = [gauge]
    worker.sensors_user_av = Array('f', [0.0] * 110)
    gauge.input_device.when_pressed()
    worker.update_sensors()
    assert math.isfinite(worker.sensors_user_av[constants.SENSOR_USER_RAIN_RATE])
    assert math.isfinite(worker.sensors_user_av[constants.SENSOR_USER_RAIN_24H])

    gauge._history.execute('PRAGMA query_only = ON')
    worker.update_sensors()
    worker.update_sensors()

    error_records = [
        record for record in caplog.records
        if 'SensorReadException: WH-SP-RG rainfall history failure' in record.getMessage()
    ]
    assert len(error_records) == 1
    assert 'GPIO pin D25' in caplog.text
    assert str(gauge._history_path) in caplog.text
    assert 'Traceback' in caplog.text
    assert math.isnan(worker.sensors_user_av[20])
    assert math.isnan(worker.sensors_user_av[constants.SENSOR_USER_RAIN_RATE])
    assert math.isnan(worker.sensors_user_av[constants.SENSOR_USER_RAIN_24H])

    gauge._history.execute('PRAGMA query_only = OFF')
    worker.update_sensors()
    assert 'Sensor read recovered after' in caplog.text
    assert math.isfinite(worker.sensors_user_av[constants.SENSOR_USER_RAIN_RATE])
    assert math.isfinite(worker.sensors_user_av[constants.SENSOR_USER_RAIN_24H])


@pytest.mark.parametrize('name', ['IMAGE_LABEL_TEMPLATE_validator', 'WEB_STATUS_TEMPLATE_validator'])
def test_rain_aliases_pass_template_validation(name):
    source = ROOT.joinpath('indi_allsky', 'flask', 'forms.py')
    tree = ast.parse(source.read_text(encoding='utf-8'))
    validator = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == name)
    namespace = {'ValidationError': ValidationError, 'datetime': datetime, 'timezone': timezone, 're': re}
    exec(compile(ast.Module(body=[validator], type_ignores=[]), str(source), 'exec'), namespace)
    namespace[name](None, SimpleNamespace(
        data='Cloud {cloudiness_index:s}; Rain {rain_rate:0.1f} mm/hr / {rain_24h:0.1f} mm',
    ))


@pytest.mark.parametrize('metadata,expected', [
    ({'sensor_user_103': 1.2, 'sensor_user_104': 4.5}, '1.2 / 4.5'),
    ({}, '0.0 / 0.0'),
    (None, '0.0 / 0.0'),
])
def test_rain_aliases_render_in_web_status(metadata, expected):
    source = 'indi_allsky/flask/base_views.py'
    functions = [method(source, name, 'BaseView') for name in ('get_image_data', 'get_status_text')]
    namespace = execute(functions, {'constants': constants, 'app': SimpleNamespace(logger=logging.getLogger(__name__))})
    image = (SimpleNamespace(data=metadata, exposure=0.0, exp_elapsed=0.0, gain=0.0,
                             binmode=1, temp=0.0, adu=0.0, sqm=0.0, stars=0,
                             detections=0, process_elapsed=0.0)
             if metadata is not None else None)
    view = SimpleNamespace(latest_image_entry=image, cardinal_directions=('N', 'N'),
                           indi_allsky_config={'WEB_STATUS_TEMPLATE': '{rain_rate:0.1f} / {rain_24h:0.1f}'})
    assert namespace['get_status_text'](view, namespace['get_image_data'](view)) == f'<div>{expected}</div>'


@pytest.mark.parametrize('letter', list('ABCDEFGHIJKLMNOPQRSTUVWXYZ'))
@pytest.mark.parametrize('classname', [
    'blinka_rain_sensor_fc37', 'blinka_rain_sensor_wh_sp_rg',
    'blinka_wind_speed_sensor_wh_sp_ws01',
])
@pytest.mark.parametrize('address', ['', 'not-an-i2c-address'])
def test_gpio_sensors_skip_i2c_validation(sensor_form, letter, classname, address):
    form = sensor_form(data={
        'TEMP_SENSOR__' + letter + '_CLASSNAME': classname,
        'TEMP_SENSOR__' + letter + '_I2C_ADDRESS': address,
    })
    field = getattr(form, 'TEMP_SENSOR__' + letter + '_I2C_ADDRESS')
    assert field.validate(form), field.errors


@pytest.mark.parametrize('letter', list('ABCDEFGHIJKLMNOPQRSTUVWXYZ'))
@pytest.mark.parametrize('address, valid', [('', False), (' ', False), ('invalid', False), ('0x80', False), ('-1', False), ('0x40', True)])
def test_other_sensors_keep_required_i2c_validation(sensor_form, letter, address, valid):
    form = sensor_form(data={
        'TEMP_SENSOR__' + letter + '_CLASSNAME': 'blinka_temp_sensor_bme280_i2c',
        'TEMP_SENSOR__' + letter + '_I2C_ADDRESS': address,
    })
    field = getattr(form, 'TEMP_SENSOR__' + letter + '_I2C_ADDRESS')
    assert field.validate(form) is valid


def test_dropdown_places_gauge_beside_fc37():
    tree = ast.parse(ROOT.joinpath('indi_allsky', 'flask', 'forms.py').read_text(encoding='utf-8'))
    form = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == 'IndiAllskyConfigForm')
    choices = next(node.value for node in form.body if isinstance(node, ast.Assign)
                   and any(isinstance(target, ast.Name) and target.id == 'TEMP_SENSOR__CLASSNAME_choices' for target in node.targets))
    rain = next(value for key, value in zip(choices.keys, choices.values)
                if isinstance(key, ast.Constant) and key.value == 'Rain Sensors')
    assert [entry[0] for entry in ast.literal_eval(rain)] == [
        'blinka_rain_sensor_fc37', 'blinka_rain_sensor_wh_sp_rg',
    ]


def test_failed_init_closes_history_even_if_gpio_close_fails(gauge_factory, monkeypatch, caplog):
    create, _, _ = gauge_factory
    closed = []
    real_connect = sqlite3.connect

    class Connection:
        def __init__(self, *args):
            self._real = real_connect(*args)

        def execute(self, *args):
            return self._real.execute(*args)

        def commit(self):
            self._real.commit()

        def close(self):
            closed.append(True)
            self._real.close()

    monkeypatch.setattr(rainSensorWhSpRg.sqlite3, 'connect', lambda *a: Connection(*a))
    original_button = sys.modules['gpiozero'].Button

    class FailingButton(original_button):
        def __setattr__(self, name, value):
            if name == 'when_pressed' and value is not None:
                raise RuntimeError('callback setup failed')
            super().__setattr__(name, value)

        def close(self):
            super().close()
            raise RuntimeError('GPIO cleanup failed')

    monkeypatch.setattr(sys.modules['gpiozero'], 'Button', FailingButton)
    with pytest.raises(SensorException, match='callback setup failed'):
        create()
    assert closed == [True]
    assert 'GPIO cleanup failed' in caplog.text



def test_initialization_failure_logs_pin_database_and_traceback(gauge_factory, tmp_path, caplog):
    create, _, _ = gauge_factory
    invalid_dir = tmp_path.joinpath('not-a-directory')
    invalid_dir.write_text('file', encoding='ascii')

    with pytest.raises(SensorException):
        create(VARLIB_FOLDER=str(invalid_dir))

    assert 'WH-SP-RG initialization failed' in caplog.text
    assert 'GPIO pin D25' in caplog.text
    assert 'Traceback' in caplog.text


def test_successful_rain_reading_is_debug_not_info(gauge_factory, caplog):
    create, _, _ = gauge_factory
    gauge = create()

    caplog.set_level('DEBUG', logger='indi_allsky')
    gauge.update()

    record = next(record for record in caplog.records if 'WH-SP-RG rain:' in record.message)
    assert record.levelname == 'DEBUG'
