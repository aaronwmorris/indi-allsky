import ast
import copy
import io
import json
import logging
import math
import sys
import time
from functools import lru_cache
from multiprocessing import Array
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

from indi_allsky import constants, sensors_mapping
from indi_allsky import cloudiness
from indi_allsky.cloudiness import CloudinessTracker
from indi_allsky.sensor import SensorWorker
from indi_allsky.devices.exceptions import SensorReadException


_SOURCE_ROOT = Path(__file__).resolve().parents[1] / 'indi_allsky'


@lru_cache(maxsize=None)
def _source_tree(relative_path):
    return ast.parse((_SOURCE_ROOT / relative_path).read_text(encoding='utf-8'))


def _source_member(relative_path, *names):
    node = _source_tree(relative_path)
    for name in names:
        node = next(child for child in node.body if getattr(child, 'name', None) == name)
    return node


def _source_assignment(nodes, target):
    return next(node for node in nodes if isinstance(node, ast.Assign)
                and any(ast.unparse(name) == target for name in node.targets))


def _exec_source(relative_path, body, namespace):
    exec(compile(ast.Module(body=body, type_ignores=[]), str(_SOURCE_ROOT / relative_path), 'exec'), namespace)


def _tracker(config, readings):
    values = Array('d', [0.0] * 110)
    read_times = Array('d', [0.0] * 110)
    now = time.monotonic()
    for index, value in readings.items():
        if value is not None:
            values[index] = value
            read_times[index] = now
    return CloudinessTracker(config, values, read_times)


def _calculate_cloudiness(config, readings):
    return _tracker(config, readings).calculate(17)


@pytest.mark.parametrize('current, history, expected', [
    (100.0, [], 100.0),
    (100.0, [10.0], 82.0),
    (100.0, [10.0, 20.0], 83.0),
    (100.0, [10.0, 20.0, 30.0], 84.0),
    (100.0, [90.0, 10.0, 20.0, 30.0], 84.0),
    (0.0, [100.0, 100.0, 100.0], 20.0),
    (None, [10.0, 20.0, 30.0], None),
])
def test_cloudiness_smoothing_weights_only_the_previous_three_values(current, history, expected):
    original = history[:]
    result = sensors_mapping.apply_cloudiness_smoothing(current, history)
    assert result == pytest.approx(expected) if expected is not None else result is None
    assert history == original


@pytest.mark.parametrize('invalid', [None, '20', True, False, float('nan'), float('inf'), -float('inf')])
def test_cloudiness_smoothing_ignores_invalid_recent_history(invalid):
    history = [90.0, 10, invalid, 30.0]
    assert sensors_mapping.apply_cloudiness_smoothing(100.0, history) == 84.0
    assert sensors_mapping.apply_cloudiness_smoothing(100.0, [invalid]) == 100.0
    assert history[2] is invalid


def test_cloudiness_smoothing_configuration_and_form_default_to_off():
    from wtforms import BooleanField, Form

    default = next(value for node in ast.walk(_source_tree('config.py')) if isinstance(node, ast.Dict)
                   for key, value in zip(node.keys, node.values)
                   if isinstance(key, ast.Constant) and key.value == 'CLOUDINESS_INDEX_SMOOTHING')
    assert ast.literal_eval(default) is False
    field_name = 'TEMP_SENSOR__CLOUDINESS_INDEX_SMOOTHING'
    field = _source_assignment(_source_member('flask/forms.py', 'IndiAllskyConfigForm').body, field_name)
    namespace = {'BooleanField': BooleanField}
    _exec_source('flask/forms.py', [field], namespace)
    form_type = type('CloudinessSmoothingForm', (Form,), {field_name: namespace[field_name]})
    assert getattr(form_type(), field_name).data is False
    assert getattr(form_type(), field_name).label.text == 'Index Smoothing (20% History)'


def _config(**temp_sensor):
    settings = {
        'A_CLASSNAME': 'blinka_temp_sensor_mlx90614_i2c',
        'A_USER_VAR_SLOT': 'sensor_user_10',
        'B_CLASSNAME': 'blinka_temp_sensor_dht22',
        'B_USER_VAR_SLOT': 'sensor_user_12',
        'CLOUDINESS_INDEX_ENABLE': True,
        'CLOUDINESS_INDEX_TEMP_UNIT': 'c',
        'CLOUDINESS_INDEX_CLEAR_TEMP': -20.0,
        'CLOUDINESS_INDEX_CLOUDY_TEMP': 10.0,
        'CLOUDINESS_INDEX_CLEAR_GROUND_TEMP': 10.0,
        'CLOUDINESS_INDEX_CLOUDY_GROUND_TEMP': 10.0,
        'CLOUDINESS_INDEX_COEFFICIENT': 1.0,
        'CLOUDINESS_INDEX_OFFSET': 0.0,
    }
    settings.update(temp_sensor)
    return {'TEMP_SENSOR': settings}


@pytest.mark.parametrize('display, unit', [
    ('c', '\u00b0C'), ('f', '\u00b0F'), ('k', 'K'),
    (None, '\u00b0C'), ('invalid', '\u00b0C'),
])
def test_mlx_and_ground_sensor_labels_follow_display_temperature_units(display, unit):
    config = _config()
    config['TEMP_DISPLAY'] = display

    slots = sensors_mapping.build_slot_label_map(config)

    assert [slots[index]['unit'] for index in (0, 10, 11, 12)] == [unit] * 4
    assert slots[13]['unit'] == '%'


def _validate_cloudiness_form(form):
    validate = _source_member('flask/forms.py', 'IndiAllskyConfigForm', 'validate')
    namespace = {'self': form, 'math': math, 'sensors_mapping': sensors_mapping, 'result': True}
    _exec_source('flask/forms.py', [validate.body[1]], namespace)
    return namespace['result']


def _cloudiness_ground_form(config, ground_slot, enabled):
    from wtforms import BooleanField, Form, SelectField
    from wtforms.validators import ValidationError

    form_class = _source_member('flask/forms.py', 'IndiAllskyConfigForm')
    slots_helper = _source_member('flask/forms.py', '_cloudiness_sensor_slots')
    validator = _source_member('flask/forms.py', 'CLOUDINESS_INDEX_GROUND_SENSOR_validator')
    field = _source_assignment(form_class.body, 'TEMP_SENSOR__CLOUDINESS_INDEX_GROUND_SENSOR')
    namespace = {'SelectField': SelectField, 'ValidationError': ValidationError,
                 'constants': constants, 'sensors_mapping': sensors_mapping}
    _exec_source('flask/forms.py', [slots_helper, validator, field], namespace)
    form_type = type('CloudinessGroundForm', (Form,), {
        'TEMP_SENSOR__CLOUDINESS_INDEX_ENABLE': BooleanField(),
        'TEMP_SENSOR__CLOUDINESS_INDEX_GROUND_SENSOR': namespace['TEMP_SENSOR__CLOUDINESS_INDEX_GROUND_SENSOR'],
    })
    form = form_type(TEMP_SENSOR__CLOUDINESS_INDEX_ENABLE=enabled,
                     TEMP_SENSOR__CLOUDINESS_INDEX_GROUND_SENSOR=ground_slot)
    form.SENSOR_SLOT_choices = {'User Sensors': [(str(index), str(index)) for index in range(110)]}
    namespace['self'] = form
    namespace['data'] = {
        f'TEMP_SENSOR__{letter}_{key}': config['TEMP_SENSOR'].get(f'{letter}_{key}', '')
        for letter in ('A', 'B', 'C', 'D', 'E', 'F')
        for key in ('CLASSNAME', 'USER_VAR_SLOT')
    }
    initialize = _source_member('flask/forms.py', 'IndiAllskyConfigForm', '__init__')
    temp_sensors = _source_assignment(initialize.body, 'temp_sensors')
    start = initialize.body.index(_source_assignment(initialize.body, 'ground_sensor_choices'))
    _exec_source('flask/forms.py', [temp_sensors] + initialize.body[start:start + 3], namespace)
    return form


@pytest.mark.parametrize('show_tuning', [False, True, None])
@pytest.mark.parametrize('field_name', [
    'TEMP_SENSOR__CLOUDINESS_INDEX_ENABLE', 'TEMP_SENSOR__CLOUDINESS_INDEX_SHOW_TUNING',
    'TEMP_SENSOR__CLOUDINESS_INDEX_SMOOTHING',
])
def test_cloudiness_tuning_preference_survives_save_and_reload(show_tuning, field_name):
    from wtforms import BooleanField, Form

    config_key = field_name.split('__', 1)[1]
    config_view = _source_member('flask/views.py', 'ConfigView')
    load_value = next(value for node in ast.walk(config_view) if isinstance(node, ast.Dict)
                      for key, value in zip(node.keys, node.values)
                      if isinstance(key, ast.Constant) and key.value == field_name)
    namespace = {'self': SimpleNamespace(indi_allsky_config={'TEMP_SENSOR': {}})}
    load_expression = compile(ast.Expression(load_value), 'flask/views.py', 'eval')
    assert eval(load_expression, namespace) is False
    namespace['request'] = SimpleNamespace(json={} if show_tuning is None else {field_name: show_tuning})
    save = _source_assignment(ast.walk(_source_member('flask/views.py', 'AjaxConfigView')),
                              "self.indi_allsky_config['TEMP_SENSOR']['{0}']".format(config_key))
    _exec_source('flask/views.py', [save], namespace)
    restored = eval(load_expression, namespace)
    assert restored is (show_tuning is True)

    namespace['BooleanField'] = BooleanField
    field = _source_assignment(_source_member('flask/forms.py', 'IndiAllskyConfigForm').body, field_name)
    _exec_source('flask/forms.py', [field], namespace)
    form_type = type('CloudinessTuningForm', (Form,), {field_name: namespace[field_name]})
    assert getattr(form_type(**{field_name: restored}), field_name).data is restored


@pytest.mark.parametrize('enabled', [False, True])
@pytest.mark.parametrize('use_ground_sensor', [False, True])
@pytest.mark.parametrize('show_tuning', [False, True])
@pytest.mark.parametrize('classname', [
    None, *constants.CLOUD_SENSOR_CLASSNAMES,
    'blinka_temp_sensor_dht22', 'temp_api_ecowitt',
])
def test_cloudiness_settings_initial_visibility_follows_enable_toggle(enabled, use_ground_sensor, show_tuning, classname):
    from jinja2 import Environment, nodes
    from wtforms import BooleanField, Form, StringField

    source = _SOURCE_ROOT / 'flask' / 'templates' / 'config' / 'sensors.html'
    card = source.read_text(encoding='utf-8').split('<!-- Cloudiness Index Card -->', 1)[1]
    environment = Environment(autoescape=True)
    field_names = {
        node.attr for node in environment.parse(card).find_all(nodes.Getattr)
        if isinstance(node.node, nodes.Name) and node.node.name == 'form_config'
        and node.attr.startswith('TEMP_SENSOR__')
    }
    enable_field = 'TEMP_SENSOR__CLOUDINESS_INDEX_ENABLE'
    external_field = 'TEMP_SENSOR__CLOUDINESS_INDEX_USE_GROUND_SENSOR'
    tuning_field = 'TEMP_SENSOR__CLOUDINESS_INDEX_SHOW_TUNING'
    form_type = type('CloudinessVisibilityForm', (Form,), {
        name: BooleanField() if name in (enable_field, external_field, tuning_field) else StringField()
        for name in field_names
    })
    form = form_type(**{enable_field: enabled, external_field: use_ground_sensor, tuning_field: show_tuning})
    form.cloud_sensor_classnames = constants.CLOUD_SENSOR_CLASSNAMES
    has_cloud_sensor = classname in constants.CLOUD_SENSOR_CLASSNAMES
    form.TEMP_SENSOR__CLOUDINESS_INDEX_SENSOR.choices = {
        'MLX Cloudiness Sensors': [('sensor_user_10', classname)] if has_cloud_sensor else [],
    }
    rendered = environment.from_string(card).render(form_config=form)
    panel = rendered.split('<div id="cloudiness-index-panel"', 1)[1]
    assert ('style="display: none;"' in panel.split('>', 1)[0]) is not has_cloud_sensor
    before_settings, settings = rendered.split('<div id="cloudiness-index-settings"', 1)

    assert 'This is a local IR cloudiness indicator, not a percentage of sky covered by clouds.' in before_settings
    assert 'id="' + enable_field + '"' in before_settings
    assert ('style="display: none;"' in settings.split('>', 1)[0]) is not enabled
    for name in field_names - {enable_field}:
        assert 'id="' + name + '"' in settings

    ground_sensor = settings.split('<div id="cloudiness-index-ground-sensor"', 1)[1]
    assert ('style="display: none;"' in ground_sensor.split('>', 1)[0]) is not use_ground_sensor
    assert 'id="TEMP_SENSOR__CLOUDINESS_INDEX_GROUND_SENSOR"' in ground_sensor

    before_tuning, tuning = settings.split('<div id="cloudiness-index-tuning"', 1)
    toggle = before_tuning.split('id="' + tuning_field + '"', 1)[0].rsplit('<input', 1)[1]
    assert ('checked' in toggle) is show_tuning
    assert 'aria-expanded="' + ('true' if show_tuning else 'false') + '"' in toggle
    assert 'aria-describedby="cloudiness-index-tuning-description"' in before_tuning
    assert 'Optional empirical tuning, not physical sensor corrections' in before_tuning
    assert 'the index bias offset shifts the live sky reading only; ambient readings are unchanged.' in before_tuning
    assert 'Enter raw sensor readings for clear-sky and cloudy-sky calibration; optional tuning adjustments are applied automatically.' in before_tuning
    assert ('style="display: none;"' in tuning.split('>', 1)[0]) is not show_tuning
    for name in ('TEMP_SENSOR__CLOUDINESS_INDEX_COEFFICIENT', 'TEMP_SENSOR__CLOUDINESS_INDEX_OFFSET', 'TEMP_SENSOR__CLOUDINESS_INDEX_SMOOTHING'):
        assert 'id="' + name + '"' not in before_tuning
        assert 'id="' + name + '"' in tuning
    assert 'Temporal smoothing: 80% of the current raw cloudiness index and 20% of the mean of up to three preceding valid raw indices.' in tuning
    assert 'This reduces short-term fluctuations without recursively filtering the result.' in tuning
    coefficient_field = tuning.split('id="TEMP_SENSOR__CLOUDINESS_INDEX_COEFFICIENT"', 1)[1].split('</div>', 1)[0]
    assert 'Arbitrary empirical scaling parameter' in coefficient_field
    assert 'not a physical correction for IR signal loss or cover transmission' in coefficient_field
    assert 'signal loss (i.e.' not in coefficient_field
    forms_source = (_SOURCE_ROOT / 'flask' / 'forms.py').read_text(encoding='utf-8')
    assert "FloatField('Sky Temperature Scaling (Empirical)'" in forms_source
    assert "FloatField('Index Bias Offset (°C)'" in forms_source
    offset_field = tuning.split('id="TEMP_SENSOR__CLOUDINESS_INDEX_OFFSET"', 1)[1].split('</div>', 1)[0]
    assert 'Index bias adjustment, not a sensor calibration correction.' in offset_field
    assert 'calibration reference temperatures are not changed, so enter them as raw sensor readings.' in offset_field
    assert 'A positive value biases the index towards cloudy; a negative value biases it towards clear.' in offset_field
    assert 'Corrects the live IR' not in offset_field


@pytest.mark.parametrize('read_time, expected', [(100.0, 50.0), (40.0, None), (0.0, None), (None, None)])
@pytest.mark.parametrize('enabled', [True, False, None])
@pytest.mark.parametrize('smoothing', [False, True, None])
def test_image_cloudiness_calculation_uses_snapshot_after_releasing_lock(monkeypatch, read_time, expected, enabled, smoothing):
    from threading import Lock

    sensor_lock = Lock()

    class SensorArray(list):
        def __init__(self, values):
            super().__init__(values)
            self.read_indices = []

        def get_lock(self):
            assert enabled
            return sensor_lock

        def __getitem__(self, index):
            assert sensor_lock.locked()
            assert index in (10, 11), 'Only the selected cloudiness channels should be copied'
            self.read_indices.append(index)
            return super().__getitem__(index)

    values = SensorArray([0.0] * 110)
    values[10:12] = [10.0, -5.0]
    read_times = SensorArray([read_time] * 110)

    tracker = CloudinessTracker(
        _config(CLOUDINESS_INDEX_ENABLE=enabled, CLOUDINESS_INDEX_SMOOTHING=smoothing),
        values, read_times if read_time is not None else None,
    )
    tracker.history = {17: [10.0, 20.0, 30.0], 18: [90.0, 90.0, 90.0]}
    if enabled is None:
        del tracker.config['TEMP_SENSOR']['CLOUDINESS_INDEX_ENABLE']
    if smoothing is None:
        del tracker.config['TEMP_SENSOR']['CLOUDINESS_INDEX_SMOOTHING']
    calculate = sensors_mapping.calculate_cloudiness_from_temperatures

    def calculate_from_snapshot(config, sky_temp, ground_temp):
        assert enabled
        assert not sensor_lock.locked()
        values[10:12] = [40.0, -20.0]
        read_times[:] = [0.0] * 110
        return calculate(config, sky_temp, ground_temp)

    def snapshot_time():
        assert enabled
        return 101.0

    monkeypatch.setattr(sensors_mapping, 'calculate_cloudiness_from_temperatures', calculate_from_snapshot)
    monkeypatch.setattr(cloudiness, 'time', SimpleNamespace(monotonic=snapshot_time))
    actual = tracker.calculate(17)
    result = 0.8 * expected + 0.2 * 20.0 if enabled and smoothing and expected is not None else expected
    assert actual == (result if enabled else None)
    assert sorted(values.read_indices) == ([10, 11] if enabled else [])
    assert sorted(read_times.read_indices) == ([10, 11] if enabled and read_time is not None else [])
    assert tracker.history[18] == [90.0, 90.0, 90.0]
    if enabled and smoothing:
        # An unavailable reading resets history so recovery is not smoothed against stale values.
        assert tracker.history[17] == ([20.0, 30.0, expected] if expected is not None else [])
    elif enabled:
        assert 17 not in tracker.history


@pytest.mark.parametrize('value_count, time_count', [(11, 110), (110, 11), (0, 0)])
def test_image_cloudiness_snapshot_preserves_unavailable_out_of_range_channels(monkeypatch, value_count, time_count):
    tracker = CloudinessTracker(_config(), Array('f', [10.0] * value_count), Array('d', [100.0] * time_count))
    monkeypatch.setattr(cloudiness, 'time', SimpleNamespace(monotonic=lambda: 101.0))
    assert tracker.calculate(17) is None


def test_smoothing_restarts_after_cloudiness_becomes_unavailable(monkeypatch):
    values = Array('f', [0.0] * 110)
    read_times = Array('d', [100.0] * 110)
    tracker = CloudinessTracker(_config(CLOUDINESS_INDEX_SMOOTHING=True), values, read_times)
    monkeypatch.setattr(cloudiness, 'time', SimpleNamespace(monotonic=lambda: 101.0))
    results = []
    for sky, timestamp in [(4.0, 100.0), (4.0, 100.0), (4.0, 0.0), (-14.0, 100.0)]:
        values[10:12] = [10.0, sky]
        read_times[11] = timestamp
        results.append(tracker.calculate(17))

    # The post-outage reading is reported raw, not pulled towards the pre-outage 80%.
    assert results == [80.0, 80.0, None, 20.0]
    assert tracker.history[17] == [20.0]


@pytest.mark.parametrize('config', [{}, {'TEMP_SENSOR': {}}, _config(CLOUDINESS_INDEX_ENABLE=False)])
def test_returns_none_until_calibration_is_enabled(monkeypatch, config):
    import builtins

    original_import = builtins.__import__

    def import_without_sensors(name, *args, **kwargs):
        assert name != 'devices'
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, '__import__', import_without_sensors)
    values = Mock()
    assert CloudinessTracker(config, values, None).calculate(17) is None
    values.get_lock.assert_not_called()


def test_paired_ambient_calibration_interpolates_live_temperature_difference():
    # A live ground-to-sky difference of 15 C is halfway between 30 C clear
    # and 0 C cloudy reference differences.
    cloudiness_index = _calculate_cloudiness(
        _config(),
        {10: 10.0, 11: -5.0},
    )

    assert cloudiness_index == 50.0


def test_index_calculation_accepts_temperatures_without_resolving_sensors(monkeypatch):
    def unexpected_resolution(config):
        pytest.fail('The temperature calculation must not resolve sensor channels')

    monkeypatch.setattr(sensors_mapping, 'resolve_cloudiness_sensor_indices', unexpected_resolution)
    assert sensors_mapping.calculate_cloudiness_from_temperatures(_config(), -5.0, 10.0) == 50.0
    assert sensors_mapping.calculate_cloudiness_from_temperatures(_config(), None, 10.0) is None


def test_clamps_values_outside_calibrated_range():
    config = _config()

    assert _calculate_cloudiness(config, {10: 10.0, 11: -25.0}) == 0.0
    assert _calculate_cloudiness(config, {10: 10.0, 11: 15.0}) == 100.0


def test_rejects_equal_calibration_references():
    config = _config(CLOUDINESS_INDEX_CLOUDY_TEMP=-20.0)

    assert _calculate_cloudiness(config, {10: 10.0, 11: -5.0}) is None


@pytest.mark.parametrize('slot', ['missing', None, '', 'invalid', 'sensor_user_999', 999])
def test_cloudiness_does_not_read_slot_ten_for_malformed_cloud_sensor_slot(slot):
    config = _config(A_USER_VAR_SLOT=slot)
    if slot == 'missing':
        del config['TEMP_SENSOR']['A_USER_VAR_SLOT']
    values = MagicMock()
    values.__len__.return_value = 110
    tracker = CloudinessTracker(config, values, Array('d', [100.0] * 110))
    assert tracker.calculate(17) is None
    values.__getitem__.assert_not_called()


def test_cloudiness_ignores_malformed_slot_when_another_mlx_is_valid():
    config = _config(
        A_USER_VAR_SLOT='invalid',
        B_CLASSNAME='blinka_temp_sensor_mlx90615_i2c',
        B_USER_VAR_SLOT='sensor_user_20',
    )
    assert _calculate_cloudiness(
        config, {20: 10.0, 21: -5.0}) == 50.0


@pytest.mark.parametrize('unit', ['c', 'f', 'k'])
@pytest.mark.parametrize('clear_delta,cloudy_delta,valid', [
    (4.0, 3.9, False), (1.9, 0.0, False), (2.0, 0.0, False),
    (2.1, 0.0, True), (6.0, 3.9, True), (0.0, 4.0, False),
])
def test_calibration_span_must_exceed_two_celsius(clear_delta, cloudy_delta, valid, unit):
    def reference(temperature):
        if unit == 'f':
            return temperature * 9.0 / 5.0 + 32.0
        if unit == 'k':
            return temperature + 273.15
        return temperature

    config = _config(
        CLOUDINESS_INDEX_TEMP_UNIT=unit,
        CLOUDINESS_INDEX_CLEAR_TEMP=reference(10.0 - clear_delta),
        CLOUDINESS_INDEX_CLEAR_GROUND_TEMP=reference(10.0),
        CLOUDINESS_INDEX_CLOUDY_TEMP=reference(15.0 - cloudy_delta),
        CLOUDINESS_INDEX_CLOUDY_GROUND_TEMP=reference(15.0),
    )
    midpoint = (clear_delta + cloudy_delta) / 2.0
    result = _calculate_cloudiness(
        config, {10: 10.0, 11: 10.0 - midpoint})

    if valid:
        assert result == pytest.approx(50.0)
    else:
        assert result is None


@pytest.mark.parametrize('unit', ['c', 'f', 'k'])
@pytest.mark.parametrize('span,valid', [
    (0.0, False), (-3.0, False), (1.9, False), (2.0, False),
    (2.000001, True), (30.0, True),
])
def test_shared_cloudiness_calibration_validation_normalizes_units(unit, span, valid):
    def reference(temperature):
        if unit == 'f':
            return temperature * 9.0 / 5.0 + 32.0
        if unit == 'k':
            return temperature + 273.15
        return temperature

    assert sensors_mapping.validate_cloudiness_calibration(
        reference(10.0 - span), reference(10.0), reference(10.0), reference(10.0),
        temp_unit=unit) is valid


@pytest.mark.parametrize('position', range(4))
@pytest.mark.parametrize('value', [None, 'invalid', math.nan, math.inf, -math.inf, 10 ** 1000])
def test_shared_cloudiness_calibration_validation_rejects_invalid_references(position, value):
    references = [-20.0, 10.0, 10.0, 10.0]
    references[position] = value
    assert sensors_mapping.validate_cloudiness_calibration(*references) is False


@pytest.mark.parametrize('span, valid', [
    (math.nextafter(2.0, -math.inf), False),
    (2.0, False),
    (math.nextafter(2.0, math.inf), True),
])
def test_cloudiness_calibration_uses_strict_two_degree_boundary(span, valid):
    assert sensors_mapping.validate_cloudiness_calibration(-span, 0.0, 0.0, 0.0) is valid


def test_shared_cloudiness_calibration_validation_rejects_overflowing_span():
    assert sensors_mapping.validate_cloudiness_calibration(-1e308, 0.0, 1e308, 0.0) is False


@pytest.mark.parametrize('unit', ['c', 'f', 'k'])
@pytest.mark.parametrize('clear_delta,cloudy_delta,coefficient,valid', [
    (4.0, 3.9, 1.0, False), (1.9, 0.0, 1.0, False), (2.0, 0.0, 1.0, False),
    (2.1, 0.0, 1.0, True), (6.0, 3.9, 1.0, True), (0.0, 4.0, 1.0, False),
    (2.1, 0.0, 0.5, False), (1.9, 0.0, 2.0, True),
])
@pytest.mark.parametrize('offset', [0.0, 10.0])
def test_form_rejects_weak_calibration_on_clear_sky_field(clear_delta, cloudy_delta, coefficient, valid, unit, offset):
    scale = 1.8 if unit == 'f' else 1.0
    base = 50.0 if unit == 'f' else 283.15 if unit == 'k' else 10.0
    settings = _config(
        CLOUDINESS_INDEX_TEMP_UNIT=unit,
        CLOUDINESS_INDEX_COEFFICIENT=coefficient,
        CLOUDINESS_INDEX_OFFSET=offset,
        CLOUDINESS_INDEX_CLEAR_TEMP=base - clear_delta * scale,
        CLOUDINESS_INDEX_CLEAR_GROUND_TEMP=base,
        CLOUDINESS_INDEX_CLOUDY_TEMP=base - cloudy_delta * scale,
        CLOUDINESS_INDEX_CLOUDY_GROUND_TEMP=base,
        CLOUDINESS_INDEX_SENSOR='sensor_user_10',
        CLOUDINESS_INDEX_USE_GROUND_SENSOR=False,
        CLOUDINESS_INDEX_GROUND_SENSOR='',
    )['TEMP_SENSOR']
    form = SimpleNamespace(**{
        'TEMP_SENSOR__' + key: SimpleNamespace(data=value, errors=[])
        for key, value in settings.items()
    })
    form.TEMP_SENSOR__CLOUDINESS_INDEX_SENSOR.choices = {
        'MLX Cloudiness Sensors': [('sensor_user_10', 'MLX')],
    }
    form.cloud_sensor_auto_ground_slots = {'sensor_user_10'}

    assert _validate_cloudiness_form(form) is valid
    errors = form.TEMP_SENSOR__CLOUDINESS_INDEX_CLEAR_TEMP.errors
    if valid:
        assert errors == []
    else:
        assert 'more than 2.0 C (3.6 F)' in errors[0]
        assert 'greater than under cloudy skies' in errors[0]
        assert 'sensor may be having problems' in errors[0]
    assert form.TEMP_SENSOR__CLOUDINESS_INDEX_CLOUDY_GROUND_TEMP.errors == []


@pytest.mark.parametrize('enabled,sensor_count,selected,expected_error', [
    (True, 0, '', 'Configure an MLX sky-temperature sensor first.'),
    (True, 0, 'sensor_user_10', 'Configure an MLX sky-temperature sensor first.'),
    (False, 0, '', None),
    (True, 1, '', None),
    (True, 1, 'sensor_user_10', None),
    (True, 2, '', 'Select the MLX sensor used for this cloudiness index'),
    (True, 2, 'sensor_user_10', None),
])
def test_form_requires_configured_cloud_sensor_when_enabled(enabled, sensor_count, selected, expected_error):
    settings = _config(
        CLOUDINESS_INDEX_ENABLE=enabled,
        CLOUDINESS_INDEX_SENSOR=selected,
        CLOUDINESS_INDEX_USE_GROUND_SENSOR=False,
        CLOUDINESS_INDEX_GROUND_SENSOR='',
    )['TEMP_SENSOR']
    form = SimpleNamespace(**{
        'TEMP_SENSOR__' + key: SimpleNamespace(data=value, errors=[])
        for key, value in settings.items()
    })
    choices = [('sensor_user_10', 'MLX A'), ('sensor_user_20', 'MLX B')][:sensor_count]
    form.TEMP_SENSOR__CLOUDINESS_INDEX_SENSOR.choices = {'MLX Cloudiness Sensors': choices}
    form.cloud_sensor_auto_ground_slots = {slot for slot, label in choices}

    assert _validate_cloudiness_form(form) is (expected_error is None)
    assert form.TEMP_SENSOR__CLOUDINESS_INDEX_SENSOR.errors == (
        [] if expected_error is None else [expected_error])


@pytest.mark.parametrize('coefficient,ground_temp,expected', [
    (0.5, 10.0, 50.0), (0.5, 12.0, 100.0 * 5.5 / 15.0),
    (1.0, 12.0, 100.0 * 13.0 / 30.0), (2.0, 12.0, 100.0 * 28.0 / 60.0),
])
@pytest.mark.parametrize('offset', [-10.0, 0.0, 10.0])
@pytest.mark.parametrize('reference_unit,display_unit', [('c', 'c'), ('f', 'k'), ('k', 'f')])
def test_coefficient_and_offset_correct_raw_sky_temperatures(coefficient, ground_temp, expected, offset, reference_unit, display_unit):
    config = _config(CLOUDINESS_INDEX_COEFFICIENT=coefficient, CLOUDINESS_INDEX_OFFSET=offset,
                     CLOUDINESS_INDEX_TEMP_UNIT=reference_unit)
    conversions = {'c': (1.0, 0.0), 'f': (1.8, 32.0), 'k': (1.0, 273.15)}
    scale, shift = conversions[reference_unit]
    for key in ('CLOUDINESS_INDEX_CLEAR_TEMP', 'CLOUDINESS_INDEX_CLOUDY_TEMP',
                'CLOUDINESS_INDEX_CLEAR_GROUND_TEMP', 'CLOUDINESS_INDEX_CLOUDY_GROUND_TEMP'):
        config['TEMP_SENSOR'][key] = config['TEMP_SENSOR'][key] * scale + shift
    config['TEMP_DISPLAY'] = display_unit
    scale, shift = conversions[display_unit]
    cloudiness_index = _calculate_cloudiness(
        config, {10: ground_temp * scale + shift, 11: -5.0 * scale + shift},
    )

    # The Celsius offset shifts only the live sky reading; calibration span is 30 C * coefficient.
    shifted = expected + offset * 100.0 / (30.0 * coefficient)
    assert cloudiness_index == pytest.approx(max(0.0, min(100.0, shifted)))


@pytest.mark.parametrize('display_unit', ['c', 'f', 'k'])
@pytest.mark.parametrize('offset,expected', [
    (0.0, 50.0), (3.0, 60.0), (-3.0, 40.0), (15.0, 100.0), (-15.0, 0.0), (100.0, 100.0), (-100.0, 0.0),
])
def test_offset_shifts_live_sky_reading_only(display_unit, offset, expected):
    config = _config(CLOUDINESS_INDEX_OFFSET=offset)
    config['TEMP_DISPLAY'] = display_unit
    scale, shift = {'c': (1.0, 0.0), 'f': (1.8, 32.0), 'k': (1.0, 273.15)}[display_unit]

    cloudiness_index = _calculate_cloudiness(
        config, {10: 10.0 * scale + shift, 11: -5.0 * scale + shift})

    assert cloudiness_index == pytest.approx(expected)


def test_selected_ground_sensor_is_used_when_mlx_has_no_ambient_reference():
    config = {
        'TEMP_SENSOR': {
            'A_CLASSNAME': 'blinka_temp_sensor_mlx90640_i2c',
            'A_USER_VAR_SLOT': 'sensor_user_10',
            'B_CLASSNAME': 'blinka_temp_sensor_dht22',
            'B_USER_VAR_SLOT': 'sensor_user_11',
            'CLOUDINESS_INDEX_ENABLE': True,
            'CLOUDINESS_INDEX_CLEAR_TEMP': -20.0,
            'CLOUDINESS_INDEX_CLOUDY_TEMP': 10.0,
            'CLOUDINESS_INDEX_CLEAR_GROUND_TEMP': 10.0,
            'CLOUDINESS_INDEX_CLOUDY_GROUND_TEMP': 10.0,
            'CLOUDINESS_INDEX_GROUND_SENSOR': 'sensor_user_11',
        },
    }

    assert _calculate_cloudiness(config, {10: -5.0, 11: 10.0}) == 50.0


def test_mlx_without_paired_ambient_requires_a_selected_ground_sensor():
    config = {
        'TEMP_SENSOR': {
            'A_CLASSNAME': 'blinka_temp_sensor_mlx90640_i2c',
            'A_USER_VAR_SLOT': 'sensor_user_10',
            'CLOUDINESS_INDEX_ENABLE': True,
            'CLOUDINESS_INDEX_CLEAR_TEMP': -20.0,
            'CLOUDINESS_INDEX_CLOUDY_TEMP': 10.0,
            'CLOUDINESS_INDEX_CLEAR_GROUND_TEMP': 10.0,
            'CLOUDINESS_INDEX_CLOUDY_GROUND_TEMP': 10.0,
        },
    }

    assert _calculate_cloudiness(config, {10: -5.0}) is None


def test_selected_ground_sensor_overrides_paired_mlx_ambient():
    cloudiness_index = _calculate_cloudiness(
        _config(
            CLOUDINESS_INDEX_USE_GROUND_SENSOR=True,
            CLOUDINESS_INDEX_GROUND_SENSOR='sensor_user_12',
        ),
        {10: 40.0, 11: -5.0, 12: 10.0},
    )

    assert cloudiness_index == 50.0


@pytest.mark.parametrize('classname', [
    'temp_api_ecowitt', 'temp_api_ambientweather', 'temp_api_astrospheric',
    'temp_api_openweathermap', 'temp_api_weatherunderground', 'mqtt_broker_sensor',
])
def test_cloudiness_rejects_cached_external_ambient_sources(classname):
    config = _config(
        B_CLASSNAME=classname,
        CLOUDINESS_INDEX_USE_GROUND_SENSOR=True,
        CLOUDINESS_INDEX_GROUND_SENSOR='sensor_user_12',
    )
    assert _calculate_cloudiness(
        config, {10: 10.0, 11: -5.0, 12: 10.0}) is None


@pytest.mark.parametrize('ground_slot', ['sensor_user_11', 'sensor_user_13', 'sensor_user_20'])
def test_cloudiness_rejects_sky_nontemperature_and_unconfigured_ambient_slots(ground_slot):
    config = _config(
        CLOUDINESS_INDEX_USE_GROUND_SENSOR=True,
        CLOUDINESS_INDEX_GROUND_SENSOR=ground_slot,
    )
    assert _calculate_cloudiness(
        config, {10: 10.0, 11: -5.0, 12: 10.0, 13: 50.0, 20: 10.0}) is None


@pytest.mark.parametrize('classname,expected', [
    ('blinka_temp_sensor_mlx90614_i2c', (0,)),
    ('blinka_temp_sensor_mlx90615_i2c', (0,)),
    ('blinka_temp_sensor_mlx90640_i2c', ()),
    ('blinka_temp_sensor_dht22', (0,)),
    ('kernel_temp_sensor_ds18x20_w1', (0,)),
    ('temp_api_ecowitt', ()), ('mqtt_broker_sensor', ()),
    ('unknown', ()), (None, ()),
])
def test_cloudiness_ambient_outputs_are_hardware_temperature_channels(classname, expected):
    assert sensors_mapping.get_cloudiness_ground_sensor_offsets(classname) == expected


@pytest.mark.parametrize('types, expected', [
    ((constants.SENSOR_TEMPERATURE, constants.SENSOR_RELATIVE_HUMIDITY), None),
    ((constants.SENSOR_TEMPERATURE,), None),
    ((constants.SENSOR_RELATIVE_HUMIDITY, constants.SENSOR_TEMPERATURE), None),
    ((constants.SENSOR_TEMPERATURE, constants.SENSOR_TEMPERATURE), (11, 10)),
])
def test_cloudiness_requires_temperature_types_for_sky_and_paired_ambient(monkeypatch, types, expected):
    from indi_allsky.devices import sensors

    sensor_cls = sensors.blinka_temp_sensor_mlx90614_i2c
    monkeypatch.setattr(sensor_cls, 'METADATA', {**sensor_cls.METADATA, 'types': types})
    sensors_mapping._resolve_cloudiness_sensor_indices.cache_clear()
    try:
        assert sensors_mapping.resolve_cloudiness_sensor_indices(_config()) == expected
    finally:
        sensors_mapping._resolve_cloudiness_sensor_indices.cache_clear()


@pytest.mark.parametrize('enabled', [True, False])
@pytest.mark.parametrize('ground_slot,supported', [
    ('', True), ('sensor_user_10', True), ('sensor_user_11', False),
    ('sensor_user_12', True), ('sensor_user_13', False),
    ('sensor_user_14', False), ('sensor_user_20', False),
])
def test_cloudiness_form_filters_and_validates_ambient_sources(enabled, ground_slot, supported):
    config = _config(C_CLASSNAME='temp_api_ecowitt', C_USER_VAR_SLOT='sensor_user_20')
    form = _cloudiness_ground_form(config, ground_slot, enabled)
    field = form.TEMP_SENSOR__CLOUDINESS_INDEX_GROUND_SENSOR
    assert [slot for slot, label in field.choices['Temperature Sensors']] == ['sensor_user_10', 'sensor_user_12']
    assert form.validate() is (supported or not enabled)
    if enabled and not supported:
        assert 'configured hardware ambient temperature sensor' in field.errors[0]


def test_paired_mlx_ambient_is_used_until_external_sensor_is_enabled():
    cloudiness_index = _calculate_cloudiness(
        _config(CLOUDINESS_INDEX_GROUND_SENSOR='sensor_user_12'),
        {10: 10.0, 11: -5.0, 12: 40.0},
    )

    assert cloudiness_index == 50.0


def test_multiple_cloud_sensors_require_an_explicit_selection():
    config = _config(
        B_CLASSNAME='blinka_temp_sensor_mlx90615_i2c',
        B_USER_VAR_SLOT='sensor_user_20',
    )

    assert _calculate_cloudiness(config, {10: 10.0, 11: -5.0, 20: 10.0, 21: -5.0}) is None


def test_selected_cloud_sensor_is_used_when_multiple_are_configured():
    config = _config(
        B_CLASSNAME='blinka_temp_sensor_mlx90615_i2c',
        B_USER_VAR_SLOT='sensor_user_20',
        CLOUDINESS_INDEX_SENSOR='sensor_user_20',
    )

    cloudiness_index = _calculate_cloudiness(
        config,
        {10: 10.0, 11: -20.0, 20: 10.0, 21: -5.0},
    )

    assert cloudiness_index == 50.0


@pytest.mark.parametrize('unit,ambient,sky', [
    ('c', 10.0, -5.0), ('f', 50.0, 23.0), ('k', 283.15, 268.15),
])
def test_reference_units_are_independent_of_live_display_units(unit, ambient, sky):
    config = _config()
    config['TEMP_DISPLAY'] = unit

    cloudiness_index = _calculate_cloudiness(config, {10: ambient, 11: sky})

    assert cloudiness_index == 50.0


@pytest.mark.parametrize('index', [10, 11])
@pytest.mark.parametrize('value', [float('nan'), float('inf'), -float('inf'), None])
def test_invalid_live_readings_are_unavailable(index, value):
    values = {10: 10.0, 11: -5.0}
    values[index] = value
    assert _calculate_cloudiness(_config(), values) is None


@pytest.mark.parametrize('key', [
    'CLOUDINESS_INDEX_CLEAR_TEMP', 'CLOUDINESS_INDEX_CLOUDY_TEMP',
    'CLOUDINESS_INDEX_CLEAR_GROUND_TEMP', 'CLOUDINESS_INDEX_CLOUDY_GROUND_TEMP',
    'CLOUDINESS_INDEX_COEFFICIENT', 'CLOUDINESS_INDEX_OFFSET',
])
@pytest.mark.parametrize('value', [float('nan'), float('inf'), -float('inf')])
def test_nonfinite_calibration_is_unavailable(key, value):
    assert _calculate_cloudiness(
        _config(**{key: value}), {10: 10.0, 11: -5.0}) is None


@pytest.mark.parametrize('name', [
    'CLOUDINESS_INDEX_TEMP_validator', 'CLOUDINESS_INDEX_COEFFICIENT_validator',
    'CLOUDINESS_INDEX_OFFSET_validator',
])
@pytest.mark.parametrize('value', [float('nan'), float('inf'), -float('inf')])
def test_form_validators_reject_nonfinite_values(name, value):
    functions = [_source_member('flask/forms.py', validator)
                 for validator in {'CLOUDINESS_INDEX_TEMP_validator', name}]
    namespace = {'math': math, 'ValidationError': ValueError}
    _exec_source('flask/forms.py', functions, namespace)
    with pytest.raises(ValueError):
        namespace[name](None, SimpleNamespace(data=value))


_CLOUDINESS_NUMBER_FIELDS = (
    'CLEAR_TEMP', 'CLOUDY_TEMP', 'CLEAR_GROUND_TEMP', 'CLOUDY_GROUND_TEMP',
    'COEFFICIENT', 'OFFSET',
)


def _cloudiness_number_form(enabled, value, formdata):
    from werkzeug.datastructures import MultiDict
    from wtforms import BooleanField, FloatField, Form
    from wtforms.validators import StopValidation, ValidationError
    from wtforms.widgets import NumberInput

    namespace = {'math': math, 'FloatField': FloatField, 'NumberInput': NumberInput,
                 'ValidationError': ValidationError, 'StopValidation': StopValidation}
    functions = [_source_member('flask/forms.py', name) for name in (
        'CLOUDINESS_INDEX_TEMP_validator', 'CLOUDINESS_INDEX_COEFFICIENT_validator',
        'CLOUDINESS_INDEX_OFFSET_validator',
    )]
    fields = [_source_assignment(_source_member('flask/forms.py', 'IndiAllskyConfigForm').body,
                                 'TEMP_SENSOR__CLOUDINESS_INDEX_' + name)
              for name in _CLOUDINESS_NUMBER_FIELDS]
    _exec_source('flask/forms.py', functions + fields, namespace)
    form_type = type('CloudinessNumberForm', (Form,), {
        'TEMP_SENSOR__CLOUDINESS_INDEX_ENABLE': BooleanField(),
        **{field.targets[0].id: namespace[field.targets[0].id] for field in fields},
    })
    data = {'TEMP_SENSOR__CLOUDINESS_INDEX_' + name: value
            for name in _CLOUDINESS_NUMBER_FIELDS}
    data['TEMP_SENSOR__CLOUDINESS_INDEX_ENABLE'] = enabled
    if formdata:
        data.pop('TEMP_SENSOR__CLOUDINESS_INDEX_ENABLE')
        if enabled:
            data['TEMP_SENSOR__CLOUDINESS_INDEX_ENABLE'] = 'on'
        return form_type(formdata=MultiDict(data))
    return form_type(data=data)


@pytest.mark.parametrize('formdata, value', [(False, ''), (False, None), (True, '')])
@pytest.mark.parametrize('enabled', [False, True])
def test_cloudiness_blank_numbers_are_optional_only_when_disabled(formdata, enabled, value):
    form = _cloudiness_number_form(enabled, value, formdata)
    assert form.validate() is (not enabled)
    if not enabled:
        assert all(getattr(form, 'TEMP_SENSOR__CLOUDINESS_INDEX_' + name).data is None
                   for name in _CLOUDINESS_NUMBER_FIELDS)


@pytest.mark.parametrize('enabled', [False, True])
@pytest.mark.parametrize('value', ['invalid', 'nan', 'inf'])
def test_cloudiness_invalid_numbers_are_rejected_even_when_disabled(enabled, value):
    assert not _cloudiness_number_form(enabled, value, True).validate()


@pytest.mark.parametrize('value', ['', None, 0.0, 2.5])
def test_cloudiness_number_save_preserves_blanks_and_saves_valid_values(value):
    view = _source_member('flask/views.py', 'AjaxConfigView', 'dispatch_request')
    start = next(index for index, node in enumerate(view.body)
                 if isinstance(node, ast.Assign) and any(
                     ast.unparse(target) == "self.indi_allsky_config['TEMP_SENSOR']['CLOUDINESS_INDEX_TEMP_UNIT']"
                     for target in node.targets))
    end = next(index for index, node in enumerate(view.body) if isinstance(node, ast.Assign)
               and any(ast.unparse(target) == "self.indi_allsky_config['TEMP_SENSOR']['OPENWEATHERMAP_APIKEY']"
                       for target in node.targets))
    config = _config()
    previous = config['TEMP_SENSOR'].copy()
    form = _cloudiness_number_form(False, value, value == '')
    # Zero is valid for reference temperatures and offset, but not coefficient.
    if value == 0.0:
        form.TEMP_SENSOR__CLOUDINESS_INDEX_COEFFICIENT.data = 1.0
    assert form.validate()
    payload = {field.name: field.data for field in form}
    for name in _CLOUDINESS_NUMBER_FIELDS:
        field_name = 'TEMP_SENSOR__CLOUDINESS_INDEX_' + name
        payload[field_name] = value if value in ('', None) else str(getattr(form, field_name).data)
    payload['TEMP_SENSOR__CLOUDINESS_INDEX_TEMP_UNIT'] = 'c'
    _exec_source('flask/views.py', view.body[start:end], {
        'self': SimpleNamespace(indi_allsky_config=config),
        'request': SimpleNamespace(json=payload), 'form_config': form,
    })
    for name in _CLOUDINESS_NUMBER_FIELDS:
        key = 'CLOUDINESS_INDEX_' + name
        expected = previous[key] if value in ('', None) else getattr(form, 'TEMP_SENSOR__' + key).data
        assert config['TEMP_SENSOR'][key] == expected
        assert isinstance(config['TEMP_SENSOR'][key], float)


def test_disabled_calculation_does_not_access_sensor_values():
    values = Mock()
    tracker = CloudinessTracker(_config(CLOUDINESS_INDEX_ENABLE=False), values, None)
    assert tracker.calculate(17) is None
    values.get_lock.assert_not_called()


@pytest.mark.parametrize('read_time', [
    0.0, 1.0, 102.0, float('nan'), float('inf'), -float('inf'), None, '100.0', 10 ** 400,
])
def test_uninitialized_expired_or_invalid_read_times_are_unavailable(read_time):
    assert sensors_mapping.get_fresh_sensor_value([0.0], [read_time], 0, now=101.0) is None


@pytest.mark.parametrize('index', [1, -2, None, '0', 0.5])
def test_fresh_sensor_value_rejects_invalid_indices(index):
    assert sensors_mapping.get_fresh_sensor_value([0.0], [100.0], index, now=101.0) is None


@pytest.mark.parametrize('index', [-1, -110])
@pytest.mark.parametrize('shared', [False, True])
def test_fresh_sensor_value_rejects_negative_indices_in_full_array(index, shared):
    values = [1.0] * 110
    read_times = [100.0] * 110
    if shared:
        values = Array('f', values)
        read_times = Array('d', read_times)

    assert sensors_mapping.get_fresh_sensor_value(values, read_times, index, now=101.0) is None
    assert sensors_mapping.get_fresh_sensor_value(values, read_times, 109, now=101.0) == 1.0


@pytest.mark.parametrize('values,read_times', [
    ([], [100.0]), ([0.0], []), (None, [100.0]), ([0.0], 100.0),
])
def test_fresh_sensor_value_rejects_missing_or_mismatched_arrays(values, read_times):
    assert sensors_mapping.get_fresh_sensor_value(values, read_times, 0, now=101.0) is None


@pytest.mark.parametrize('value', [
    None, '0.0', float('nan'), float('inf'), -float('inf'), 10 ** 400,
])
def test_fresh_sensor_value_rejects_invalid_readings(value):
    assert sensors_mapping.get_fresh_sensor_value([value], [100.0], 0, now=101.0) is None


def test_fresh_zero_temperature_is_valid():
    assert sensors_mapping.get_fresh_sensor_value([0.0], [100.0], 0, now=101.0) == 0.0
    assert sensors_mapping.get_fresh_sensor_value([0.0], None, 0, now=101.0) is None


@pytest.mark.parametrize('index', [10, 11, 12])
def test_cloudiness_requires_fresh_sky_and_selected_ambient(monkeypatch, index):
    values = Array('d', [0.0] * 110)
    values[10:13] = [10.0, -5.0, 10.0]
    read_times = Array('d', [100.0] * 110)
    read_times[index] = 0.0
    config = _config(
        CLOUDINESS_INDEX_USE_GROUND_SENSOR=index == 12,
        CLOUDINESS_INDEX_GROUND_SENSOR='sensor_user_12',
    )
    monkeypatch.setattr(cloudiness, 'time', SimpleNamespace(monotonic=lambda: 101.0))
    assert CloudinessTracker(config, values, read_times).calculate(17) is None


@pytest.mark.parametrize('data_factory', [tuple, iter])
def test_sensor_failure_invalidates_previous_readings_and_recovers(data_factory):
    class Sensor:
        slot = 10
        METADATA = {'count': 2}
        failed = False

        def update(self):
            if self.failed:
                raise SensorReadException('Disconnected')
            return {'data': data_factory((0.0, -5.0))}

    sensor = Sensor()
    worker = SimpleNamespace(
        sensors=[sensor], sensors_user_av=Array('f', [0.0] * 110),
        sensors_user_read_time_av=Array('d', [0.0] * 110),
    )
    SensorWorker.update_sensors(worker)
    assert worker.sensors_user_read_time_av[10] > 0.0
    assert worker.sensors_user_read_time_av[11] > 0.0

    sensor.failed = True
    SensorWorker.update_sensors(worker)
    assert worker.sensors_user_read_time_av[10:12] == [0.0, 0.0]
    assert all(math.isnan(worker.sensors_user_av[index]) for index in (10, 11))

    sensor.failed = False
    SensorWorker.update_sensors(worker)
    assert worker.sensors_user_read_time_av[10] > 0.0


@pytest.mark.parametrize('readings', [(), (7.0,), (7.0, -9.0)])
def test_partial_sensor_read_invalidates_only_missing_channels(monkeypatch, readings):
    import indi_allsky.sensor as sensor_module

    sensor = SimpleNamespace(slot=10, METADATA={'count': 2},
                             update=lambda: {'data': readings})
    values = Array('f', [1.0] * 110)
    read_times = Array('d', [50.0] * 110)
    monkeypatch.setattr(sensor_module, 'time', SimpleNamespace(monotonic=lambda: 100.0))
    worker = SimpleNamespace(sensors=[sensor], sensors_user_av=values,
                             sensors_user_read_time_av=read_times)

    SensorWorker.update_sensors(worker)

    assert read_times[10:12] == [100.0] * len(readings) + [0.0] * (2 - len(readings))
    assert read_times[9] == read_times[12] == 50.0
    assert values[10:12] == list(readings) + [1.0] * (2 - len(readings))


@pytest.mark.parametrize('error_type', [TypeError, ValueError, OverflowError])
@pytest.mark.parametrize('during_conversion', [False, True])
@pytest.mark.parametrize('with_timestamps', [False, True])
def test_conversion_errors_propagate_and_invalidate_freshness(error_type, during_conversion, with_timestamps):
    class InvalidReading:
        def __float__(self):
            raise error_type('Unexpected sensor error')

    class Sensor:
        slot = 10
        METADATA = {'count': 2}

        def update(self):
            if not during_conversion:
                raise error_type('Unexpected sensor error')
            return {'data': (7.0, InvalidReading())}

    read_times = Array('d', [100.0] * 110) if with_timestamps else None
    worker = SimpleNamespace(
        sensors=[Sensor()], sensors_user_av=Array('f', [0.0] * 110),
        sensors_user_read_time_av=read_times,
    )
    if during_conversion:
        with pytest.raises(error_type, match='Unexpected sensor error'):
            SensorWorker.update_sensors(worker)
    else:
        # Sensor update exceptions are logged and isolated so other sensors continue.
        SensorWorker.update_sensors(worker)
    assert worker.sensors_user_av[:] == [0.0] * 110
    if with_timestamps:
        assert read_times[10:12] == [0.0, 0.0]
        assert read_times[12] == 100.0


@pytest.mark.parametrize('outcome', ['success', 'update_fails', 'write_fails'])
def test_sensor_values_and_timestamps_change_in_one_lock_acquisition(monkeypatch, outcome):
    import indi_allsky.sensor as sensor_module

    class InvalidReading:
        def __float__(self):
            raise ValueError('bad reading')

    class Sensor:
        slot = 10
        METADATA = {'count': 2}

        def update(self):
            if outcome == 'update_fails':
                raise SensorReadException('Disconnected')
            return {'data': (7.0, InvalidReading() if outcome == 'write_fails' else -9.0)}

    values = Array('f', [0.0] * 110)
    values[10:12] = [1.0, -1.0]
    read_times = Array('d', [50.0] * 110)
    snapshots = []

    class RecordingLock:
        def __enter__(self):
            values.get_lock().acquire()

        def __exit__(self, *exc):
            snapshots.append((values[10:12], read_times[10:12]))
            values.get_lock().release()

    class LockedValues:
        def get_lock(self):
            return RecordingLock()

        def __setitem__(self, index, value):
            values[index] = value

    monkeypatch.setattr(sensor_module, 'time', SimpleNamespace(monotonic=lambda: 100.0))
    worker = SimpleNamespace(sensors=[Sensor()], sensors_user_av=LockedValues(),
                             sensors_user_read_time_av=read_times)
    if outcome == 'write_fails':
        with pytest.raises(ValueError):
            SensorWorker.update_sensors(worker)
    else:
        SensorWorker.update_sensors(worker)

    assert len(snapshots) == 1
    for slot_values, slot_times in snapshots:
        for value, original, read_time in zip(slot_values, (1.0, -1.0), slot_times):
            # A changed value must never be published alongside its previous timestamp.
            assert value == original or read_time in (0.0, 100.0)
            assert read_time != 50.0
    expected_times = {'success': [100.0, 100.0], 'update_fails': [0.0, 0.0], 'write_fails': [0.0, 0.0]}
    assert snapshots[-1][1] == expected_times[outcome]
    # A failed conversion must not leave a partial write in the shared array.
    if outcome == 'update_fails':
        assert all(math.isnan(value) for value in values[10:12])
    else:
        expected_values = {'success': [7.0, -9.0], 'write_fails': [1.0, -1.0]}
        assert values[10:12] == expected_values[outcome]


@pytest.mark.parametrize('with_timestamps', [False, True])
def test_failed_ancillary_conversion_leaves_shared_values_untouched(with_timestamps):
    class InvalidReading:
        def __float__(self):
            raise ValueError('bad reading')

    class Sensor:
        slot = 10
        METADATA = {'count': 2}

        def update(self):
            return {'data': (7.0, -9.0), 'dew_point': 3.0, 'rain': InvalidReading()}

    values = Array('f', [1.0] * 110)
    read_times = Array('d', [50.0] * 110) if with_timestamps else None
    worker = SimpleNamespace(sensors=[Sensor()], sensors_user_av=values,
                             sensors_user_read_time_av=read_times)
    with pytest.raises(ValueError):
        SensorWorker.update_sensors(worker)

    assert values[:] == [1.0] * 110
    if with_timestamps:
        assert read_times[10:12] == [0.0, 0.0]


def test_sensor_writes_do_not_record_read_times_when_freshness_tracking_is_disabled(monkeypatch):
    import indi_allsky.sensor as sensor_module

    class Sensor:
        slot = 10
        METADATA = {'count': 2}

        def update(self):
            return {'data': (7.0, -9.0), 'dew_point': 3.0}

    def unexpected(*args):
        raise AssertionError('tracking-only helper used with cloudiness disabled')

    monkeypatch.setattr(sensor_module, '_record_sensor_read_times', unexpected)
    values = Array('f', [1.0] * 110)
    worker = SimpleNamespace(sensors=[Sensor()], sensors_user_av=values, sensors_user_read_time_av=None)
    SensorWorker.update_sensors(worker)

    assert values[10:12] == [7.0, -9.0]
    assert values[constants.SENSOR_USER_DEW_POINT] == 3.0


@pytest.mark.parametrize('key, data, expected', [
    ('cloudiness_index', {}, None),
    ('sensor_user_10', {}, 0),
    ('cloudiness_index', {'cloudiness_index': 0.0}, 0.0),
    ('cloudiness_index', {'cloudiness_index': 50.0}, 50.0),
    ('sensor_user_10', {'sensor_user_10': None}, None),
])
def test_custom_chart_value_preserves_missing_cloudiness_gaps(key, data, expected):
    helper = next(node for node in ast.walk(_source_tree('flask/views.py'))
                  if isinstance(node, ast.FunctionDef) and node.name == 'custom_chart_value')
    namespace = {}
    _exec_source('flask/views.py', [helper], namespace)
    assert namespace['custom_chart_value'](data, key) == expected


def test_cloudiness_channel_resolution_is_reused_without_rescanning_metadata(monkeypatch):
    from indi_allsky.devices import sensors

    class CountingLabels(list):
        calls = 0

        def __iter__(self):
            self.calls += 1
            return super().__iter__()

    sensor_cls = sensors.blinka_temp_sensor_mlx90614_i2c
    labels = CountingLabels(sensor_cls.METADATA['labels'])
    monkeypatch.setattr(sensor_cls, 'METADATA', {**sensor_cls.METADATA, 'labels': labels})
    offsets = Mock(wraps=sensors_mapping.get_cloudiness_ground_sensor_offsets)
    monkeypatch.setattr(sensors_mapping, 'get_cloudiness_ground_sensor_offsets', offsets)
    config = _config(CLOUDINESS_INDEX_USE_GROUND_SENSOR=True,
                     CLOUDINESS_INDEX_GROUND_SENSOR='sensor_user_12')
    sensors_mapping._resolve_cloudiness_sensor_indices.cache_clear()
    try:
        assert sensors_mapping.resolve_cloudiness_sensor_indices(config) == (11, 12)
        initial_calls = (labels.calls, offsets.call_count)
        assert labels.calls > 0 and offsets.call_count > 0
        tracker = _tracker(config, {11: -5.0, 12: 10.0})
        for _ in range(3):
            assert tracker.calculate(17) == 50.0
        assert (labels.calls, offsets.call_count) == initial_calls
    finally:
        sensors_mapping._resolve_cloudiness_sensor_indices.cache_clear()


@pytest.mark.parametrize('changes, expected', [
    ({'A_USER_VAR_SLOT': 'sensor_user_30'}, (31, 30)),
    ({'CLOUDINESS_INDEX_SENSOR': 'sensor_user_20'}, (21, 20)),
    ({'CLOUDINESS_INDEX_USE_GROUND_SENSOR': True,
      'CLOUDINESS_INDEX_GROUND_SENSOR': 'sensor_user_12'}, (11, 12)),
    ({'A_CLASSNAME': 'blinka_temp_sensor_dht22'}, None),
    ({'CLOUDINESS_INDEX_ENABLE': False}, None),
])
def test_cloudiness_channel_cache_follows_in_place_config_changes(changes, expected):
    config = _config(B_CLASSNAME='blinka_temp_sensor_mlx90615_i2c',
                     B_USER_VAR_SLOT='sensor_user_20',
                     C_CLASSNAME='blinka_temp_sensor_dht22',
                     C_USER_VAR_SLOT='sensor_user_12',
                     CLOUDINESS_INDEX_SENSOR='sensor_user_10')
    assert sensors_mapping.resolve_cloudiness_sensor_indices(config) == (11, 10)
    if 'A_USER_VAR_SLOT' in changes:
        changes = {**changes, 'CLOUDINESS_INDEX_SENSOR': changes['A_USER_VAR_SLOT']}
    config['TEMP_SENSOR'].update(changes)
    assert sensors_mapping.resolve_cloudiness_sensor_indices(config) == expected


def test_reload_loop_stops_workers_before_config_reload_and_restarts_afterward():
    run = _source_member('allsky.py', 'IndiAllSky', 'run')
    loop = next(node for node in run.body if isinstance(node, ast.While))
    reload_branch = next(node for node in loop.body if isinstance(node, ast.If)
                         and ast.unparse(node.test) == 'self._reload')
    start = loop.body.index(reload_branch)
    events = []
    worker = SimpleNamespace(_reload=True)
    method_names = [
        '_stopCaptureWorker', '_stopImageWorker', '_stopVideoWorker', '_stopSensorWorker',
        '_stopFileUploadWorkers', 'reload_handler', '_startCaptureWorker', '_startImageWorker',
        '_startVideoWorker', '_startSensorWorker', '_startFileUploadWorkers',
    ]
    for name in method_names:
        setattr(worker, name, lambda name=name: events.append(name))
    from contextlib import nullcontext
    namespace = {'self': worker, 'logger': logging.getLogger('test'),
                 'app': SimpleNamespace(app_context=nullcontext)}
    _exec_source('allsky.py', loop.body[start:start + 6], namespace)
    assert events == method_names
    assert worker._reload is False


@pytest.mark.parametrize('key,value', [
    ('CLOUDINESS_INDEX_COEFFICIENT', 0.0), ('CLOUDINESS_INDEX_COEFFICIENT', -1.0),
    ('CLOUDINESS_INDEX_COEFFICIENT', 10.1), ('CLOUDINESS_INDEX_OFFSET', -100.1),
    ('CLOUDINESS_INDEX_OFFSET', 100.1),
])
def test_runtime_enforces_form_calibration_limits(key, value):
    assert _calculate_cloudiness(
        _config(**{key: value}), {10: 10.0, 11: -5.0}) is None


def test_overflow_from_finite_readings_is_unavailable():
    assert _calculate_cloudiness(
        _config(), {10: -1e308, 11: 1e308}) is None


def _allsky_sensor_controller(config):
    source_class = _source_member('allsky.py', 'IndiAllSky')
    initializer = copy.deepcopy(_source_member('allsky.py', 'IndiAllSky', '__init__'))
    first = initializer.body.index(_source_assignment(initializer.body, 'self.sensors_user_av'))
    last = initializer.body.index(_source_assignment(initializer.body, 'self.exposure_av'))
    initializer.body = initializer.body[first:last]
    methods = [
        node for node in source_class.body
        if getattr(node, 'name', None) in (
            '_configureSensorReadTimes', '_startImageWorker', '_startSensorWorker', 'reload_handler',
        )
    ]
    controller_class = ast.ClassDef(
        name='SensorController', bases=[], keywords=[], body=[initializer, *methods], decorator_list=[],
    )
    ast.fix_missing_locations(controller_class)

    allocations = []

    def tracked_array(typecode, values):
        allocations.append(typecode)
        return Array(typecode, values)

    namespace = {
        '__package__': 'indi_allsky', 'Array': tracked_array,
        'logger': logging.getLogger('test'), '__config_level__': 1,
    }
    _exec_source('allsky.py', [controller_class], namespace)
    controller = namespace['SensorController'].__new__(namespace['SensorController'])
    controller.config = config
    controller.__init__()
    return controller, namespace, allocations


@pytest.mark.parametrize('config, enabled', [
    ({}, False),
    ({'TEMP_SENSOR': {}}, False),
    (_config(CLOUDINESS_INDEX_ENABLE=False), False),
    (_config(CLOUDINESS_INDEX_ENABLE=True), True),
])
def test_sensor_timestamp_allocation_follows_cloudiness_setting(config, enabled):
    controller, _, allocations = _allsky_sensor_controller(config)

    assert allocations == (['f', 'd'] if enabled else ['f'])
    if enabled:
        assert controller.sensors_user_read_time_av[:] == [0.0] * 110
    else:
        assert controller.sensors_user_read_time_av is None


@pytest.mark.parametrize('initial_enabled, reloaded_enabled', [
    (False, False), (False, True), (True, False), (True, True),
])
def test_reload_updates_shared_timestamp_array_before_workers_start(
        monkeypatch, initial_enabled, reloaded_enabled):
    controller, namespace, allocations = _allsky_sensor_controller(
        _config(CLOUDINESS_INDEX_ENABLE=initial_enabled))
    old_config = controller.config
    previous = controller.sensors_user_read_time_av
    if previous is not None:
        previous[10] = 100.0
    config = _config(CLOUDINESS_INDEX_ENABLE=reloaded_enabled)
    namespace['IndiAllSkyConfig'] = lambda: SimpleNamespace(
        config=config, config_level=1, config_id=42)
    clear_cloudiness = Mock()
    namespace['miscUpload'] = lambda *args: SimpleNamespace(mqtt_clear_cloudiness=clear_cloudiness)
    controller.upload_q = controller.night_av = None
    states = []
    controller._miscDb = SimpleNamespace(setState=lambda *args: states.append(args))
    controller.reload_handler()
    clear_cloudiness.assert_called_once_with(old_config)

    timestamps = controller.sensors_user_read_time_av
    assert (timestamps is not None) is reloaded_enabled
    assert allocations.count('d') == int(initial_enabled or reloaded_enabled)
    if initial_enabled and reloaded_enabled:
        assert timestamps is previous
    if not initial_enabled and reloaded_enabled:
        assert timestamps[:] == [0.0] * 110
    assert states == [('CONFIG_ID', 42)]

    class ImageWorker:
        def __init__(self, *args, sensors_user_read_time_av):
            self.sensors_user_read_time_av = sensors_user_read_time_av

        def start(self):
            pass

    image_module = ModuleType('indi_allsky.image')
    image_module.ImageWorker = ImageWorker
    monkeypatch.setitem(sys.modules, 'indi_allsky.image', image_module)
    monkeypatch.setattr(SensorWorker, 'start', lambda self: None)
    controller.image_worker = controller.sensor_worker = None
    controller.image_worker_idx = controller.sensor_worker_idx = 0
    controller.image_error_q = controller.image_q = controller.upload_q = None
    controller.sensor_q = controller.sensor_error_q = None
    controller.position_av = controller.exposure_av = controller.gain_av = controller.binning_av = None
    controller.sensors_temp_av = controller.night_av = controller.astro_av = None
    controller._startImageWorker()
    controller._startSensorWorker()

    assert controller.image_worker.sensors_user_read_time_av is timestamps
    assert controller.sensor_worker.sensors_user_read_time_av is timestamps
    if timestamps is not None:
        assert timestamps[:] == [0.0] * 110


@pytest.mark.parametrize('enabled', [False, True])
def test_sensor_poll_only_locks_and_tracks_freshness_when_enabled(monkeypatch, enabled):
    import indi_allsky.sensor as sensor_module

    class Sensor:
        slot = 10
        METADATA = {'count': 2}

        def update(self):
            return {'data': [10.0, -5.0]}

    class CountingSensorArray:
        def __init__(self):
            self.values = Array('f', [0.0] * 110)
            self.lock_count = 0

        def get_lock(self):
            self.lock_count += 1
            return self.values.get_lock()

        def __setitem__(self, index, value):
            self.values[index] = value

    controller, _, _ = _allsky_sensor_controller(_config(CLOUDINESS_INDEX_ENABLE=enabled))
    controller.sensors_user_av = values = CountingSensorArray()
    controller.sensor_worker = None
    controller.sensor_worker_idx = 0
    controller.sensor_q = controller.sensor_error_q = None
    controller.sensors_temp_av = controller.night_av = controller.astro_av = None
    monkeypatch.setattr(SensorWorker, 'start', lambda self: None)
    controller._startSensorWorker()
    worker = controller.sensor_worker
    worker.sensors = [Sensor()]
    monotonic = Mock(return_value=100.0)
    monkeypatch.setattr(sensor_module, 'time', SimpleNamespace(monotonic=monotonic))
    SensorWorker.update_sensors(worker)

    assert values.values[10:12] == [10.0, -5.0]
    assert values.lock_count == (2 if enabled else 1)
    assert monotonic.call_count == int(enabled)
    timestamps = controller.sensors_user_read_time_av
    if enabled:
        assert timestamps[10] == 100.0
        assert timestamps[10] == timestamps[11]
        assert sensors_mapping.get_fresh_sensor_value(
            values.values[:], timestamps[:], 11, now=101.0) == -5.0
    else:
        assert timestamps is None



@pytest.mark.parametrize('bad_value', [
    'not-a-number',
    object(),
])
def test_malformed_sensor_reading_preserves_values_and_invalidates_freshness(bad_value, caplog):
    from multiprocessing import Array

    class Sensor:
        name = 'Malformed MLX sensor'
        slot = 10
        METADATA = {'count': 2, 'alias_slots': (105,)}

        def update(self):
            return {'data': (bad_value, -5.0)}

    values = Array('f', [42.0] * 110)
    read_times = Array('d', [100.0] * 110)
    worker = SimpleNamespace(
        sensors=[Sensor()], sensors_user_av=values, sensors_user_read_time_av=read_times,
    )

    with pytest.raises((TypeError, ValueError)):
        SensorWorker.update_sensors(worker)

    # Conversion is atomic: no partial value or alias update is published.
    assert values[10] == 42.0
    assert values[11] == 42.0
    assert values[105] == 42.0
    # The old values remain stored but cannot be treated as fresh.
    assert read_times[10] == 0.0
    assert read_times[11] == 0.0
    assert 'Invalid sensor reading on Malformed MLX sensor' in caplog.text

def test_sensor_restart_clears_read_validity_and_passes_shared_timestamps(monkeypatch):
    function = _source_member('allsky.py', 'IndiAllSky', '_startSensorWorker')
    namespace = {'__package__': 'indi_allsky', 'logger': logging.getLogger('test')}
    _exec_source('allsky.py', [function], namespace)
    worker = SimpleNamespace(
        sensor_worker=None, sensor_worker_idx=0, config=_config(), sensor_q=None,
        sensor_error_q=None, sensors_temp_av=Array('f', [0.0] * 60),
        sensors_user_av=Array('f', [0.0] * 110), night_av=[0], astro_av=[],
        sensors_user_read_time_av=Array('d', [100.0] * 110),
    )
    monkeypatch.setattr(SensorWorker, 'start', lambda self: None)
    namespace['_startSensorWorker'](worker)
    assert worker.sensors_user_read_time_av[:] == [0.0] * 110
    assert worker.sensor_worker.sensors_user_read_time_av is worker.sensors_user_read_time_av


def test_legacy_sensor_worker_call_does_not_require_timestamps():
    worker = SensorWorker(1, {}, None, None, None, None, None, None)
    assert worker.sensors_user_read_time_av is None


@pytest.mark.parametrize('config,value,expected', [
    ({}, None, None),
    ({'TEMP_SENSOR': {}}, None, None),
    ({'TEMP_SENSOR': {'CLOUDINESS_INDEX_ENABLE': False}}, 50.04, None),
    ({'TEMP_SENSOR': {'CLOUDINESS_INDEX_ENABLE': True}}, 50.04, 50.0),
    ({'TEMP_SENSOR': {'CLOUDINESS_INDEX_ENABLE': True}}, 0.0, 0.0),
    ({'TEMP_SENSOR': {'CLOUDINESS_INDEX_ENABLE': True}}, None, ''),
])
def test_mqtt_cloudiness_topic_follows_feature_setting(config, value, expected):
    assignment = _source_assignment(ast.walk(_source_tree('image.py')), "mqtt_data['cloudiness_index']")
    process = _source_member('image.py', 'ImageWorker', 'processImage')
    latest = next(node for node in process.body if isinstance(node, ast.If)
                  and isinstance(node.test, ast.Name) and node.test.id == 'latest_file')
    statement = next(node for node in latest.body if any(child is assignment for child in ast.walk(node)))
    namespace = {'mqtt_data': {'other': 12}, 'i_ref': SimpleNamespace(cloudiness_index=value),
                 'self': SimpleNamespace(config=config)}
    _exec_source('image.py', [statement], namespace)

    message_loop = next(
        node for node in _source_member('filetransfer/paho_mqtt.py', 'paho_mqtt', 'put').body
        if isinstance(node, ast.For) and ast.unparse(node.iter) == 'mq_data.items()'
    )
    messages = {'mq_data': namespace['mqtt_data'], 'message_list': [], 'base_topic': 'test', 'qos': 0}
    _exec_source('filetransfer/paho_mqtt.py', [message_loop], messages)
    expected_messages = [{'topic': 'test/other', 'payload': 12, 'qos': 0, 'retain': True}]
    if expected is not None:
        expected_messages.append({
            'topic': 'test/cloudiness_index', 'payload': expected, 'qos': 0, 'retain': True,
        })
    assert messages['message_list'] == expected_messages


@pytest.mark.parametrize('value, expected', [
    (50.0, 50.0), (0.0, 0.0), (None, None), (MagicMock(), None),
])
def test_status_json_includes_numeric_or_null_cloudiness(value, expected, tmp_path):
    function = _source_member('image.py', 'ImageWorker', 'write_status_json')
    namespace = {'constants': constants, 'io': io, 'json': json, 'math': math}
    _exec_source('image.py', [function], namespace)
    attributes = {node.attr: 1 for node in ast.walk(function)
                  if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                  and node.value.id == 'i_ref'}
    attributes.update(
        cloudiness_index=value, stars=[], lines=[],
        exp_date=SimpleNamespace(strftime=lambda format_string: '1'),
        smoke_rating=next(iter(constants.SMOKE_RATING_MAP_STR)),
    )
    worker = SimpleNamespace(
        config={}, sensors_temp_av=[0.0] * 60, sensors_user_av=[0.0] * 110,
        night_av=[0] * 10, position_av=[0.0] * 10, varlib_folder_p=tmp_path,
        exposure_o=SimpleNamespace(target_adu_found=True, current_adu_target=100),
        image_processor=SimpleNamespace(camera_sqm_raw_mag=20.0), adsb_aircraft_list=[],
    )
    namespace['write_status_json'](worker, SimpleNamespace(**attributes), 100, 100)
    status = json.loads((tmp_path / 'indi_allsky_status.json').read_text(encoding='utf-8'))
    assert status['cloudiness_index'] == expected



def test_disabled_cloudiness_form_keeps_legacy_payloads_valid():
    from types import SimpleNamespace

    validator = _source_member('flask/forms.py', 'CLOUDINESS_INDEX_TEMP_UNIT_validator')
    namespace = {}
    _exec_source('flask/forms.py', [validator], namespace)

    form = SimpleNamespace(
        TEMP_SENSOR__CLOUDINESS_INDEX_ENABLE=SimpleNamespace(data=False),
        TEMP_DISPLAY_choices=(('c', 'Celsius'), ('f', 'Fahrenheit'), ('k', 'Kelvin')),
    )
    field = SimpleNamespace(data=None)
    namespace['CLOUDINESS_INDEX_TEMP_UNIT_validator'](form, field)

    assert field.data == 'c'


def test_cloudiness_sensor_field_uses_its_configured_choice_validator():
    field = _source_assignment(
        _source_member('flask/forms.py', 'IndiAllskyConfigForm').body,
        'TEMP_SENSOR__CLOUDINESS_INDEX_SENSOR',
    )
    validate_choice = next(
        keyword.value.value
        for keyword in field.value.keywords
        if keyword.arg == 'validate_choice'
    )

    assert validate_choice is False
