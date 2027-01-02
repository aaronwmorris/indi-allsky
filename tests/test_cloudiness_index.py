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

from indi_allsky import constants, sensor_slots, sensors_mapping
from indi_allsky import cloudiness_constants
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
    namespace.setdefault('cloudiness', cloudiness)
    namespace.update({name: value for name, value in vars(cloudiness_constants).items()
                      if name.startswith('CLOUDINESS_')})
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


@pytest.mark.parametrize('star_count, clear_count, expected', [
    (100, 100, 0.0),
    (55, 100, 50.0),
    (10, 100, 100.0),
    (150, 100, 0.0),
    (9, 100, 100.0),
    (1, 100, 100.0),
    (0, 100, 100.0),
    (-1, 100, None),
    (0, 10, None),
    (0, 9, None),
    (None, 100, None),
    (True, 100, None),
    (10, 10, None),
    (10, 9, None),
])
def test_star_count_cloudiness_requires_a_valid_detection_and_clear_reference(
        star_count, clear_count, expected):
    assert cloudiness.calculate_cloudiness_from_star_count(
        star_count, clear_count) == expected



def test_detect_stars_marks_empty_result_as_success():
    method = _source_member('processing.py', 'ImageProcessor', 'detectStars')
    namespace = {}
    exec(compile(ast.Module(body=[method], type_ignores=[]), 'processing.py', 'exec'), namespace)

    image = SimpleNamespace(stars=None, star_detection_success=False, binning=1)
    processor = SimpleNamespace(
        focus_mode=False,
        getLatestImage=Mock(return_value=image),
        _detectStars=Mock(return_value=[]),
    )

    namespace['detectStars'](processor)

    assert image.stars == []
    assert image.star_detection_success is True


def test_detect_stars_leaves_failed_detection_unavailable():
    method = _source_member('processing.py', 'ImageProcessor', 'detectStars')
    namespace = {}
    exec(compile(ast.Module(body=[method], type_ignores=[]), 'processing.py', 'exec'), namespace)

    image = SimpleNamespace(stars=None, star_detection_success=True, binning=1)
    processor = SimpleNamespace(
        focus_mode=False,
        getLatestImage=Mock(return_value=image),
        _detectStars=Mock(side_effect=RuntimeError('detector failed')),
    )

    with pytest.raises(RuntimeError, match='detector failed'):
        namespace['detectStars'](processor)

    assert image.star_detection_success is False

def test_zero_star_detection_is_100_only_after_successful_detection():
    assert cloudiness.calculate_cloudiness_from_star_count(
        0, 100, detection_success=False) is None
    assert cloudiness.calculate_cloudiness_from_star_count(
        0, 100, detection_success=True) == 100.0
    assert cloudiness.calculate_cloudiness_from_star_count(
        1, 100, detection_success=True) == 100.0


def test_cloudiness_uses_mlx_alone_during_day_and_configurable_night_weighting():
    assert cloudiness.combine_cloudiness_indices(20.0, 100.0, is_night=False) == 20.0
    assert cloudiness.combine_cloudiness_indices(20.0, 100.0, is_night=True) == 60.0
    assert cloudiness.combine_cloudiness_indices(
        20.0, 100.0, is_night=True, star_weight=0.25) == 40.0
    assert cloudiness.combine_cloudiness_indices(20.0, None, is_night=True) == 20.0
    assert cloudiness.combine_cloudiness_indices(None, 80.0, is_night=True) == 80.0
    assert cloudiness.combine_cloudiness_indices(None, None, is_night=True) is None



@pytest.mark.parametrize('star_weight, expected_night', [
    (0.25, 62.5),
    (0.5, 75.0),
])
def test_tracker_applies_configured_star_weight_at_night_and_mlx_only_by_day(
        star_weight, expected_night):
    config = _config(
        CLOUDINESS_INDEX_STARS_CLEAR_COUNT=100,
        CLOUDINESS_INDEX_STARS_WEIGHT=star_weight,
    )
    tracker = _tracker(config, {10: 10.0, 11: -5.0})
    assert tracker.calculate(17, star_count=10, is_night=True, sun_altitude=-18.0, moon_altitude=-1.0) == expected_night
    assert tracker.calculate(17, star_count=10, is_night=False) == 50.0



def test_camera_only_cloudiness_uses_star_count_at_night():
    config = _config(
        A_CLASSNAME='blinka_temp_sensor_bme280_i2c',
        CLOUDINESS_INDEX_STARS_CLEAR_COUNT=100,
        CLOUDINESS_INDEX_STARS_MIN_COUNT=10,
    )
    tracker = _tracker(config, {})
    assert tracker.calculate(17, star_count=55, is_night=True, sun_altitude=-18.0, moon_altitude=-1.0) == 50.0
    assert tracker.calculate(17, star_count=0, is_night=True, star_detection_success=True, sun_altitude=-18.0, moon_altitude=-1.0) == 100.0
    assert tracker.calculate(17, star_count=0, is_night=True, star_detection_success=False, sun_altitude=-18.0, moon_altitude=-1.0) is None
    assert tracker.calculate(17, star_count=None, is_night=True, sun_altitude=-18.0, moon_altitude=-1.0) is None
    assert tracker.calculate(17, star_count=55, is_night=False) is None






def test_star_count_is_ignored_during_astronomical_twilight():
    config = _config(
        A_CLASSNAME='blinka_temp_sensor_bme280_i2c',
        CLOUDINESS_INDEX_STARS_CLEAR_COUNT=100,
    )
    tracker = _tracker(config, {})
    assert tracker.calculate(
        17, star_count=55, is_night=True, sun_altitude=-8.0, moon_altitude=-10.0,
    ) is None


def test_star_count_is_ignored_when_moon_is_above_horizon():
    config = _config(
        A_CLASSNAME='blinka_temp_sensor_bme280_i2c',
        CLOUDINESS_INDEX_STARS_CLEAR_COUNT=100,
    )
    tracker = _tracker(config, {})
    assert tracker.calculate(
        17, star_count=55, is_night=True, sun_altitude=-18.0, moon_altitude=12.0,
    ) is None


@pytest.mark.parametrize('sun_altitude, moon_altitude', [
    (None, -10.0),
    (-18.0, None),
    (None, None),
    (float('nan'), -10.0),
    (-18.0, float('inf')),
])
def test_star_count_is_unavailable_without_valid_solar_and_lunar_altitudes(
        sun_altitude, moon_altitude):
    config = _config(
        A_CLASSNAME='blinka_temp_sensor_bme280_i2c',
        CLOUDINESS_INDEX_STARS_CLEAR_COUNT=100,
    )
    tracker = _tracker(config, {})
    assert tracker.calculate(
        17, star_count=55, is_night=True,
        sun_altitude=sun_altitude, moon_altitude=moon_altitude,
    ) is None


def test_star_count_is_used_after_astronomical_twilight_when_moon_is_down():
    config = _config(
        A_CLASSNAME='blinka_temp_sensor_bme280_i2c',
        CLOUDINESS_INDEX_STARS_CLEAR_COUNT=100,
    )
    tracker = _tracker(config, {})
    assert tracker.calculate(
        17, star_count=55, is_night=True, sun_altitude=-18.0, moon_altitude=-1.0,
    ) == 50.0


def test_mlx_remains_available_when_star_altitudes_are_unavailable():
    config = _config(CLOUDINESS_INDEX_STARS_CLEAR_COUNT=100)
    tracker = _tracker(config, {10: 10.0, 11: -5.0})
    assert tracker.calculate(
        17, star_count=55, is_night=True,
        sun_altitude=None, moon_altitude=None,
    ) == 50.0


def test_mlx_remains_available_when_star_count_is_suppressed():
    config = _config(CLOUDINESS_INDEX_STARS_CLEAR_COUNT=100)
    tracker = _tracker(config, {10: 10.0, 11: -5.0})
    assert tracker.calculate(
        17, star_count=55, is_night=True, sun_altitude=-8.0, moon_altitude=12.0,
    ) == 50.0


def test_disabling_star_count_provider_makes_camera_counts_unavailable():
    config = _config(
        A_CLASSNAME='blinka_temp_sensor_bme280_i2c',
        CLOUDINESS_INDEX_STARS_ENABLE=False,
        CLOUDINESS_INDEX_STARS_CLEAR_COUNT=100,
    )
    tracker = _tracker(config, {})
    assert tracker.calculate(17, star_count=55, is_night=True, sun_altitude=-18.0, moon_altitude=-1.0) is None


def test_configured_minimum_star_count_is_used_for_cloudiness():
    config = _config(
        CLOUDINESS_INDEX_STARS_MIN_COUNT=20,
        CLOUDINESS_INDEX_STARS_CLEAR_COUNT=100,
    )
    tracker = _tracker(config, {})
    assert tracker.calculate(17, star_count=15, is_night=True, sun_altitude=-18.0, moon_altitude=-1.0) == 100.0
    assert tracker.calculate(17, star_count=1, is_night=True, sun_altitude=-18.0, moon_altitude=-1.0) == 100.0
    assert tracker.calculate(17, star_count=20, is_night=True, sun_altitude=-18.0, moon_altitude=-1.0) == 100.0



@pytest.mark.parametrize('validator_name, value', [
    ('CLOUDINESS_INDEX_STARS_MIN_COUNT_validator', 0),
    ('CLOUDINESS_INDEX_STARS_CLEAR_COUNT_validator', '0'),
])
def test_disabled_cloudiness_does_not_validate_star_calibration(validator_name, value):
    from wtforms.validators import StopValidation, ValidationError

    validator = _source_member('flask/forms.py', validator_name)
    namespace = {'StopValidation': StopValidation, 'ValidationError': ValidationError, 'json': json,
                 'CLOUDINESS_STAR_MINIMUM_COUNT': cloudiness_constants.CLOUDINESS_STAR_MINIMUM_COUNT}
    _exec_source('flask/forms.py', [validator], namespace)
    form = SimpleNamespace(
        TEMP_SENSOR__CLOUDINESS_INDEX_ENABLE=SimpleNamespace(data=False),
        TEMP_SENSOR__CLOUDINESS_INDEX_STARS_ENABLE=SimpleNamespace(data=True),
        TEMP_SENSOR__CLOUDINESS_INDEX_SENSOR=SimpleNamespace(
            choices={'MLX Cloudiness Sensors': ()}),
        TEMP_SENSOR__CLOUDINESS_INDEX_STARS_MIN_COUNT=SimpleNamespace(data=10),
    )
    field = SimpleNamespace(data=value)
    with pytest.raises(StopValidation):
        namespace[validator_name](form, field)


def test_camera_only_form_does_not_require_mlx_reference_units():
    from wtforms.validators import ValidationError

    validator = _source_member('flask/forms.py', 'CLOUDINESS_INDEX_TEMP_UNIT_validator')
    namespace = {'ValidationError': ValidationError}
    _exec_source('flask/forms.py', [validator], namespace)
    form = SimpleNamespace(
        TEMP_SENSOR__CLOUDINESS_INDEX_ENABLE=SimpleNamespace(data=True),
        TEMP_SENSOR__CLOUDINESS_INDEX_SENSOR=SimpleNamespace(
            choices={'MLX Cloudiness Sensors': ()}),
        TEMP_DISPLAY_choices=(('c', 'Celsius'), ('f', 'Fahrenheit'), ('k', 'Kelvin')),
    )
    field = SimpleNamespace(data=None)
    namespace['CLOUDINESS_INDEX_TEMP_UNIT_validator'](form, field)
    assert field.data == 'c'



def test_camera_only_form_does_not_require_night_blend_weight():
    from wtforms.validators import StopValidation, ValidationError

    validator = _source_member('flask/forms.py', 'CLOUDINESS_INDEX_STARS_WEIGHT_validator')
    namespace = {'StopValidation': StopValidation, 'ValidationError': ValidationError, 'math': math}
    _exec_source('flask/forms.py', [validator], namespace)
    form = SimpleNamespace(
        TEMP_SENSOR__CLOUDINESS_INDEX_ENABLE=SimpleNamespace(data=True),
        TEMP_SENSOR__CLOUDINESS_INDEX_SENSOR=SimpleNamespace(
            choices={'MLX Cloudiness Sensors': ()}),
    )
    field = SimpleNamespace(data=None)
    namespace['CLOUDINESS_INDEX_STARS_WEIGHT_validator'](form, field)
    assert field.data == 0.5



def test_star_count_reference_form_accepts_per_camera_json_mapping():
    from wtforms.validators import StopValidation, ValidationError

    validator = _source_member(
        'flask/forms.py', 'CLOUDINESS_INDEX_STARS_CLEAR_COUNT_validator')
    namespace = {'json': json, 'StopValidation': StopValidation, 'ValidationError': ValidationError}
    _exec_source('flask/forms.py', [validator], namespace)
    form = SimpleNamespace(
        TEMP_SENSOR__CLOUDINESS_INDEX_ENABLE=SimpleNamespace(data=True),
        TEMP_SENSOR__CLOUDINESS_INDEX_SENSOR=SimpleNamespace(
            choices={'MLX Cloudiness Sensors': ()}),
    )
    field = SimpleNamespace(data='{"17": 100, "18": 200}')
    namespace['CLOUDINESS_INDEX_STARS_CLEAR_COUNT_validator'](form, field)
    assert field.data == {'17': 100, '18': 200}



def test_enabled_star_count_rejects_zero_reference_even_with_mlx():
    from wtforms.validators import ValidationError, StopValidation

    validator = _source_member(
        'flask/forms.py', 'CLOUDINESS_INDEX_STARS_CLEAR_COUNT_validator')
    namespace = {'json': json, 'StopValidation': StopValidation, 'ValidationError': ValidationError,
                 'CLOUDINESS_STAR_MINIMUM_COUNT': cloudiness_constants.CLOUDINESS_STAR_MINIMUM_COUNT}
    _exec_source('flask/forms.py', [validator], namespace)
    form = SimpleNamespace(
        TEMP_SENSOR__CLOUDINESS_INDEX_ENABLE=SimpleNamespace(data=True),
        TEMP_SENSOR__CLOUDINESS_INDEX_STARS_ENABLE=SimpleNamespace(data=True),
        TEMP_SENSOR__CLOUDINESS_INDEX_STARS_MIN_COUNT=SimpleNamespace(data=10),
    )
    field = SimpleNamespace(data='0')
    with pytest.raises(ValidationError, match='non-zero clear-night star count'):
        namespace['CLOUDINESS_INDEX_STARS_CLEAR_COUNT_validator'](form, field)

    field.data = '100'
    namespace['CLOUDINESS_INDEX_STARS_CLEAR_COUNT_validator'](form, field)
    assert field.data == 100


def test_camera_only_star_references_are_selected_by_camera_id():
    config = _config(
        A_CLASSNAME='blinka_temp_sensor_bme280_i2c',
        CLOUDINESS_INDEX_STARS_CLEAR_COUNT={'17': 100, '18': 200},
    )
    tracker = _tracker(config, {})
    assert tracker.calculate(17, star_count=55, is_night=True, sun_altitude=-18.0, moon_altitude=-1.0) == 50.0
    assert tracker.calculate(18, star_count=105, is_night=True, sun_altitude=-18.0, moon_altitude=-1.0) == 50.0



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
    result = cloudiness.apply_cloudiness_smoothing(current, history)
    assert result == pytest.approx(expected) if expected is not None else result is None
    assert history == original


@pytest.mark.parametrize('invalid', [None, '20', True, False, float('nan'), float('inf'), -float('inf')])
def test_cloudiness_smoothing_ignores_invalid_recent_history(invalid):
    history = [90.0, 10, invalid, 30.0]
    assert cloudiness.apply_cloudiness_smoothing(100.0, history) == 84.0
    assert cloudiness.apply_cloudiness_smoothing(100.0, [invalid]) == 100.0
    assert history[2] is invalid


def test_smoothing_history_resets_when_star_calibration_changes():
    config = _config(
        A_CLASSNAME='blinka_temp_sensor_bme280_i2c',
        CLOUDINESS_INDEX_STARS_CLEAR_COUNT=100,
        CLOUDINESS_INDEX_SMOOTHING=True,
    )
    tracker = _tracker(config, {})

    assert tracker.calculate(17, star_count=55, is_night=True, sun_altitude=-18.0, moon_altitude=-1.0) == 50.0
    # A new clear-night reference changes the meaning of the same star count.
    config['TEMP_SENSOR']['CLOUDINESS_INDEX_STARS_CLEAR_COUNT'] = 190
    assert tracker.calculate(17, star_count=55, is_night=True, sun_altitude=-18.0, moon_altitude=-1.0) == 75.0

    # Changing the floor also resets history rather than blending old calibration.
    config['TEMP_SENSOR']['CLOUDINESS_INDEX_STARS_MIN_COUNT'] = 20
    assert tracker.calculate(17, star_count=15, is_night=True, sun_altitude=-18.0, moon_altitude=-1.0) == 100.0


def test_smoothing_history_resets_when_mlx_tuning_or_source_weight_changes():
    config = _config(CLOUDINESS_INDEX_SMOOTHING=True)
    tracker = _tracker(config, {10: 10.0, 11: -5.0})

    assert tracker.calculate(17, is_night=False) == 50.0
    config['TEMP_SENSOR']['CLOUDINESS_INDEX_OFFSET'] = 5.0
    assert tracker.calculate(17, is_night=False) == pytest.approx(66.6666666667)

    # Weight is part of the calibration signature even when both providers
    # are available; the first result after changing it starts with empty history.
    config['TEMP_SENSOR']['CLOUDINESS_INDEX_STARS_CLEAR_COUNT'] = 100
    assert tracker.calculate(17, star_count=10, is_night=True, sun_altitude=-18.0, moon_altitude=-1.0) == pytest.approx(83.3333333333)
    config['TEMP_SENSOR']['CLOUDINESS_INDEX_STARS_WEIGHT'] = 0.9
    assert tracker.calculate(17, star_count=10, is_night=True, sun_altitude=-18.0, moon_altitude=-1.0) == pytest.approx(96.6666666667)


def test_smoothing_history_resets_when_active_sources_change():
    config = _config(
        CLOUDINESS_INDEX_STARS_CLEAR_COUNT=100,
        CLOUDINESS_INDEX_SMOOTHING=True,
    )
    tracker = _tracker(config, {10: 10.0, 11: -5.0})

    assert tracker.calculate(17, star_count=10, is_night=False) == 50.0
    # Night now uses both providers; the first blended sample starts fresh.
    assert tracker.calculate(17, star_count=10, is_night=True, star_detection_success=True, sun_altitude=-18.0, moon_altitude=-1.0) == 75.0
    assert tracker.calculate(17, star_count=10, is_night=True, star_detection_success=True, sun_altitude=-18.0, moon_altitude=-1.0) == 75.0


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
        'CLOUDINESS_INDEX_STARS_ENABLE': True,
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
    namespace = {'self': form, 'math': math, 'sensors_mapping': sensors_mapping, 'cloudiness': cloudiness, 'result': True}
    _exec_source('flask/forms.py', [validate.body[1]], namespace)
    return namespace['result']


def test_disabled_cloudiness_tuning_fields_do_not_reject_out_of_range_values():
    form = SimpleNamespace(
        TEMP_SENSOR__CLOUDINESS_INDEX_ENABLE=SimpleNamespace(data=False),
    )
    field = SimpleNamespace(data=999.0)

    validator_names = (
        'CLOUDINESS_INDEX_TEMP_validator',
        'CLOUDINESS_INDEX_COEFFICIENT_validator',
        'CLOUDINESS_INDEX_OFFSET_validator',
    )
    namespace = {'math': math}
    validators = [_source_member('flask/forms.py', name) for name in validator_names]
    _exec_source('flask/forms.py', validators, namespace)

    for validator_name in validator_names[1:]:
        namespace[validator_name](form, field)


@pytest.mark.parametrize('display_unit', ['c', 'f', 'k'])
def test_unconfigured_cloudiness_reference_unit_defaults_to_display_unit(display_unit):
    helper = _source_member('flask/forms.py', '_cloudiness_reference_unit_default')
    namespace = {}
    _exec_source('flask/forms.py', [helper], namespace)
    data = {
        'TEMP_DISPLAY': display_unit,
        'TEMP_SENSOR__CLOUDINESS_INDEX_TEMP_UNIT': 'c',
        'TEMP_SENSOR__CLOUDINESS_INDEX_CLEAR_TEMP': 0.0,
        'TEMP_SENSOR__CLOUDINESS_INDEX_CLOUDY_TEMP': 0.0,
        'TEMP_SENSOR__CLOUDINESS_INDEX_CLEAR_GROUND_TEMP': 0.0,
        'TEMP_SENSOR__CLOUDINESS_INDEX_CLOUDY_GROUND_TEMP': 0.0,
    }

    namespace['_cloudiness_reference_unit_default'](data)

    assert data['TEMP_SENSOR__CLOUDINESS_INDEX_TEMP_UNIT'] == display_unit


def test_cloudiness_reference_unit_preserves_existing_calibration_unit():
    helper = _source_member('flask/forms.py', '_cloudiness_reference_unit_default')
    namespace = {}
    _exec_source('flask/forms.py', [helper], namespace)
    data = {
        'TEMP_DISPLAY': 'f',
        'TEMP_SENSOR__CLOUDINESS_INDEX_TEMP_UNIT': 'c',
        'TEMP_SENSOR__CLOUDINESS_INDEX_CLEAR_TEMP': -20.0,
        'TEMP_SENSOR__CLOUDINESS_INDEX_CLOUDY_TEMP': 10.0,
        'TEMP_SENSOR__CLOUDINESS_INDEX_CLEAR_GROUND_TEMP': 10.0,
        'TEMP_SENSOR__CLOUDINESS_INDEX_CLOUDY_GROUND_TEMP': 10.0,
    }

    namespace['_cloudiness_reference_unit_default'](data)

    assert data['TEMP_SENSOR__CLOUDINESS_INDEX_TEMP_UNIT'] == 'c'


def _cloudiness_ground_form(config, ground_slot, enabled):
    from wtforms import BooleanField, Form, SelectField
    from wtforms.validators import ValidationError

    form_class = _source_member('flask/forms.py', 'IndiAllskyConfigForm')
    slots_helper = _source_member('flask/forms.py', '_cloudiness_sensor_slots')
    validator = _source_member('flask/forms.py', 'CLOUDINESS_INDEX_GROUND_SENSOR_validator')
    field = _source_assignment(form_class.body, 'TEMP_SENSOR__CLOUDINESS_INDEX_GROUND_SENSOR')
    namespace = {'SelectField': SelectField, 'ValidationError': ValidationError,
                 'constants': constants, 'sensors_mapping': sensors_mapping,
                 'SENSOR_LETTERS': sensor_slots.SENSOR_LETTERS,
                 'app': SimpleNamespace(logger=__import__('logging').getLogger('cloudiness-tests'))}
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
        for letter in sensor_slots.SENSOR_LETTERS
        for key in ('CLASSNAME', 'USER_VAR_SLOT')
    }
    initialize = _source_member('flask/forms.py', 'IndiAllskyConfigForm', '__init__')
    temp_sensors = _source_assignment(initialize.body, 'temp_sensors')
    start = initialize.body.index(_source_assignment(initialize.body, 'ground_sensor_choices'))
    _exec_source('flask/forms.py', [temp_sensors] + initialize.body[start:start + 3], namespace)
    return form


@pytest.mark.parametrize('letter', ['A', 'G', 'Z'])
def test_extended_sensor_slots_resolve_cloudiness_and_default_assignments(letter):
    settings = {'A_CLASSNAME': '', 'B_CLASSNAME': '',
                f'{letter}_CLASSNAME': 'blinka_temp_sensor_mlx90614_i2c'}
    config = _config(**settings)
    base = constants.SENSOR_INDEX_MAP[sensor_slots.SENSOR_DEFAULTS[letter]['USER_VAR_SLOT']]
    assert cloudiness.resolve_cloudiness_sensor_indices(config) == (base + 1, base)
    assert _calculate_cloudiness(config, {base: 10.0, base + 1: -5.0}) == 50.0


def test_extended_sensor_slots_allow_external_cloudiness_ground_sensor():
    config = _config(A_CLASSNAME='', B_CLASSNAME='',
                     G_CLASSNAME='blinka_temp_sensor_mlx90614_i2c', G_USER_VAR_SLOT='sensor_user_35',
                     Z_CLASSNAME='blinka_temp_sensor_dht22', Z_USER_VAR_SLOT='sensor_user_40',
                     CLOUDINESS_INDEX_SENSOR='sensor_user_35', CLOUDINESS_INDEX_USE_GROUND_SENSOR=True,
                     CLOUDINESS_INDEX_GROUND_SENSOR='sensor_user_40')
    assert cloudiness.resolve_cloudiness_sensor_indices(config) == (36, 40)
    assert _calculate_cloudiness(config, {36: -5.0, 40: 10.0}) == 50.0
    form = _cloudiness_ground_form(config, 'sensor_user_40', True)
    assert form.TEMP_SENSOR__CLOUDINESS_INDEX_GROUND_SENSOR.validate(form)


def test_extended_cloud_sensors_publish_values_and_freshness_together():
    config = _config(A_CLASSNAME='', B_CLASSNAME='',
                     G_CLASSNAME='blinka_temp_sensor_mlx90614_i2c', G_USER_VAR_SLOT='sensor_user_35',
                     Z_CLASSNAME='blinka_temp_sensor_dht22', Z_USER_VAR_SLOT='sensor_user_40',
                     CLOUDINESS_INDEX_SENSOR='sensor_user_35', CLOUDINESS_INDEX_USE_GROUND_SENSOR=True,
                     CLOUDINESS_INDEX_GROUND_SENSOR='sensor_user_40')
    sky = SimpleNamespace(name='sky', slot=35, METADATA={'count': 2},
                          update=Mock(return_value={'data': [10.0, -5.0]}))
    ground = SimpleNamespace(name='ground', slot=40, METADATA={'count': 2},
                             update=Mock(return_value={'data': [10.0, 50.0]}))
    values, read_times = Array('d', [0.0] * 110), Array('d', [0.0] * 110)
    worker = SimpleNamespace(config=config, sensors=[sky, ground], sensors_user_av=values,
                             sensors_user_read_time_av=read_times)

    SensorWorker.update_sensors(worker)
    tracker = CloudinessTracker(config, values, read_times)
    assert tracker.calculate(17) == 50.0
    assert read_times[36] > 0 and read_times[40] > 0

    sky.update.return_value = {'data': [10.0, None]}
    SensorWorker.update_sensors(worker)
    assert read_times[35] > 0 and read_times[36] == 0
    assert read_times[40] > 0
    assert tracker.calculate(17) is None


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
    stars_enable_field = 'TEMP_SENSOR__CLOUDINESS_INDEX_STARS_ENABLE'
    mlx_enable_field = 'TEMP_SENSOR__CLOUDINESS_INDEX_MLX_ENABLE'
    form_type = type('CloudinessVisibilityForm', (Form,), {
        name: BooleanField() if name in (enable_field, mlx_enable_field, stars_enable_field, external_field, tuning_field) else StringField()
        for name in field_names
    })
    form = form_type(**{enable_field: enabled, mlx_enable_field: True, stars_enable_field: True, external_field: use_ground_sensor, tuning_field: show_tuning})
    form.cloud_sensor_classnames = constants.CLOUD_SENSOR_CLASSNAMES
    form.cloud_sensor_labels = {name: name for name in constants.CLOUD_SENSOR_CLASSNAMES}
    form.cloud_sensor_requires_external_ground = classname == 'blinka_temp_sensor_mlx90640_i2c'
    has_cloud_sensor = classname in constants.CLOUD_SENSOR_CLASSNAMES
    form.TEMP_SENSOR__CLOUDINESS_INDEX_SENSOR.choices = {
        'MLX Cloudiness Sensors': [('sensor_user_10', classname)] if has_cloud_sensor else [],
    }
    rendered = environment.from_string(card).render(form_config=form)
    panel = rendered.split('<div id="cloudiness-index-panel"', 1)[1]
    # The card must remain available without an MLX sensor so camera-only
    # installations can configure their night-time star-count estimate.
    assert 'style="display: none;"' not in panel.split('>', 1)[0]
    before_settings, settings = rendered.split('<div id="cloudiness-index-settings"', 1)

    assert 'An empirical local indicator, not a percentage of sky covered by clouds.' in before_settings
    assert 'MLX is the sole source during daylight. Star-count estimation is night-time only.' in before_settings
    assert 'id="' + enable_field + '"' in before_settings
    assert ('style="display: none;"' in settings.split('>', 1)[0]) is not enabled
    assert 'id="TEMP_SENSOR__CLOUDINESS_INDEX_STARS_CLEAR_COUNT"' in settings

    mlx_only_fields = field_names - {
        enable_field,
        mlx_enable_field,
        stars_enable_field,
        'TEMP_SENSOR__CLOUDINESS_INDEX_STARS_MIN_COUNT',
        'TEMP_SENSOR__CLOUDINESS_INDEX_STARS_CLEAR_COUNT',
    }
    mlx_settings = settings.split('<div id="cloudiness-index-mlx-settings"', 1)[1]
    mlx_settings_opening_tag = mlx_settings.split('>', 1)[0]
    if not has_cloud_sensor:
        # Keep MLX controls in the form for compatibility, but hide their
        # containing section when no configured MLX sensor is available.
        assert 'style="display: none;"' in mlx_settings_opening_tag
        for name in mlx_only_fields:
            assert 'id="' + name + '"' in mlx_settings
        return

    assert 'style="display: none;"' not in mlx_settings_opening_tag
    for name in mlx_only_fields:
        assert 'id="' + name + '"' in mlx_settings

    ground_sensor = settings.split('<div id="cloudiness-index-ground-sensor"', 1)[1]
    should_show_ground_sensor = use_ground_sensor or classname == 'blinka_temp_sensor_mlx90640_i2c'
    assert ('style="display: none;"' in ground_sensor.split('>', 1)[0]) is not should_show_ground_sensor
    assert 'id="TEMP_SENSOR__CLOUDINESS_INDEX_GROUND_SENSOR"' in ground_sensor

    before_tuning, tuning = settings.split('<div id="cloudiness-index-tuning"', 1)
    toggle = before_tuning.split('id="' + tuning_field + '"', 1)[0].rsplit('<input', 1)[1]
    assert ('checked' in toggle) is show_tuning
    assert 'aria-expanded="' + ('true' if show_tuning else 'false') + '"' in toggle
    assert 'aria-describedby="cloudiness-index-tuning-description"' in before_tuning
    assert 'Optional empirical tuning' in before_tuning
    assert 'both adjustments apply to the live ground-to-sky temperature difference only; calibration references remain unchanged.' in before_tuning
    assert 'Enter raw sensor readings for clear-sky and cloudy-sky calibration; optional tuning adjustments are applied automatically.' in before_tuning
    assert ('style="display: none;"' in tuning.split('>', 1)[0]) is not show_tuning
    for name in ('TEMP_SENSOR__CLOUDINESS_INDEX_COEFFICIENT', 'TEMP_SENSOR__CLOUDINESS_INDEX_OFFSET', 'TEMP_SENSOR__CLOUDINESS_INDEX_SMOOTHING'):
        assert 'id="' + name + '"' not in before_tuning
        assert 'id="' + name + '"' in tuning
    assert 'Temporal smoothing: 80% of the current raw cloudiness index and 20% of the mean of up to three preceding valid raw indices.' in tuning
    assert 'This reduces short-term fluctuations without recursively filtering the result.' in tuning
    coefficient_field = tuning.split('id="TEMP_SENSOR__CLOUDINESS_INDEX_COEFFICIENT"', 1)[1].split('</div>', 1)[0]
    assert 'Scale a known difference in sky-temperature response, identified by comparing local readings with reference observations.' in coefficient_field
    assert 'Calibration references and displayed raw sensor temperatures remain unchanged.' in coefficient_field
    assert 'signal loss (i.e.' not in coefficient_field
    forms_source = (_SOURCE_ROOT / 'flask' / 'forms.py').read_text(encoding='utf-8')
    assert "FloatField('Live Temperature Difference Scaling'" in forms_source
    assert "FloatField('Live Difference Offset (°C)'" in forms_source
    offset_field = tuning.split('id="TEMP_SENSOR__CLOUDINESS_INDEX_OFFSET"', 1)[1].split('</div>', 1)[0]
    assert 'Apply a fixed amount to correct a known bias in the live ground-to-sky temperature difference, identified by comparing local readings with reference observations.' in offset_field
    assert 'Calibration references remain unchanged; enter them as raw sensor readings.' in offset_field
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
    tracker.sensor_indices[17] = cloudiness.resolve_cloudiness_sensor_indices(tracker.config)
    settings = tracker.config['TEMP_SENSOR']
    tracker.calibration_signatures[17] = (
        settings.get('CLOUDINESS_INDEX_CLEAR_TEMP'),
        settings.get('CLOUDINESS_INDEX_CLOUDY_TEMP'),
        settings.get('CLOUDINESS_INDEX_CLEAR_GROUND_TEMP'),
        settings.get('CLOUDINESS_INDEX_CLOUDY_GROUND_TEMP'),
        settings.get('CLOUDINESS_INDEX_TEMP_UNIT', 'c'),
        settings.get('CLOUDINESS_INDEX_COEFFICIENT', 1.0),
        settings.get('CLOUDINESS_INDEX_OFFSET', 0.0),
        bool(settings.get('CLOUDINESS_INDEX_STARS_ENABLE', False)),
        settings.get('CLOUDINESS_INDEX_STARS_CLEAR_COUNT', {}).get('17')
            if isinstance(settings.get('CLOUDINESS_INDEX_STARS_CLEAR_COUNT', {}), dict)
            else settings.get('CLOUDINESS_INDEX_STARS_CLEAR_COUNT', {}),
        settings.get('CLOUDINESS_INDEX_STARS_MIN_COUNT', 10),
        settings.get('CLOUDINESS_INDEX_STARS_WEIGHT', 0.5),
    )
    # Preserve the existing MLX source mode so this test isolates snapshot freshness,
    # rather than exercising the separate source-transition history reset.
    tracker.source_modes[17] = ('mlx',)
    if enabled is None:
        del tracker.config['TEMP_SENSOR']['CLOUDINESS_INDEX_ENABLE']
    if smoothing is None:
        del tracker.config['TEMP_SENSOR']['CLOUDINESS_INDEX_SMOOTHING']
    calculate = cloudiness.calculate_cloudiness_from_temperatures

    def calculate_from_snapshot(config, sky_temp, ground_temp):
        assert enabled
        assert not sensor_lock.locked()
        values[10:12] = [40.0, -20.0]
        read_times[:] = [0.0] * 110
        return calculate(config, sky_temp, ground_temp)

    def snapshot_time():
        assert enabled
        return 101.0

    monkeypatch.setattr(cloudiness, 'calculate_cloudiness_from_temperatures', calculate_from_snapshot)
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

    monkeypatch.setattr(cloudiness, 'resolve_cloudiness_sensor_indices', unexpected_resolution)
    assert cloudiness.calculate_cloudiness_from_temperatures(_config(), -5.0, 10.0) == 50.0
    assert cloudiness.calculate_cloudiness_from_temperatures(_config(), None, 10.0) is None


def test_clamps_values_outside_calibrated_range():
    config = _config()

    assert _calculate_cloudiness(config, {10: 10.0, 11: -25.0}) == 0.0
    assert _calculate_cloudiness(config, {10: 10.0, 11: 15.0}) == 100.0


def test_rejects_equal_calibration_references():
    config = _config(CLOUDINESS_INDEX_CLOUDY_TEMP=-20.0)

    assert _calculate_cloudiness(config, {10: 10.0, 11: -5.0}) is None


@pytest.mark.parametrize('slot', [None, '', 'invalid', 'sensor_user_999', 999])
def test_cloudiness_does_not_read_slot_ten_for_malformed_cloud_sensor_slot(slot):
    config = _config(A_USER_VAR_SLOT=slot)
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

    assert cloudiness.validate_cloudiness_calibration(
        reference(10.0 - span), reference(10.0), reference(10.0), reference(10.0),
        temp_unit=unit) is valid


@pytest.mark.parametrize('position', range(4))
@pytest.mark.parametrize('value', [None, 'invalid', math.nan, math.inf, -math.inf, 10 ** 1000])
def test_shared_cloudiness_calibration_validation_rejects_invalid_references(position, value):
    references = [-20.0, 10.0, 10.0, 10.0]
    references[position] = value
    assert cloudiness.validate_cloudiness_calibration(*references) is False


@pytest.mark.parametrize('span, valid', [
    (math.nextafter(2.0, -math.inf), False),
    (2.0, False),
    (math.nextafter(2.0, math.inf), True),
])
def test_cloudiness_calibration_uses_strict_two_degree_boundary(span, valid):
    assert cloudiness.validate_cloudiness_calibration(-span, 0.0, 0.0, 0.0) is valid


def test_shared_cloudiness_calibration_validation_rejects_overflowing_span():
    assert cloudiness.validate_cloudiness_calibration(-1e308, 0.0, 1e308, 0.0) is False


@pytest.mark.parametrize('unit', ['c', 'f', 'k'])
@pytest.mark.parametrize('clear_delta,cloudy_delta,valid', [
    (4.0, 3.9, False), (1.9, 0.0, False), (2.0, 0.0, False),
    (2.1, 0.0, True), (6.0, 3.9, True), (0.0, 4.0, False),
])
@pytest.mark.parametrize('coefficient', [0.5, 2.0])
@pytest.mark.parametrize('offset', [-10.0, 10.0])
def test_form_validates_raw_calibration_independently_of_live_tuning(clear_delta, cloudy_delta, valid, coefficient, unit, offset):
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
    form.DETECT_STARS = SimpleNamespace(data=True)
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
    # Camera-only mode is valid when star detection is enabled.
    (True, 0, '', None),
    (True, 0, 'sensor_user_10', None),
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
    form.DETECT_STARS = SimpleNamespace(data=True)
    form.cloud_sensor_auto_ground_slots = {slot for slot, label in choices}

    assert _validate_cloudiness_form(form) is (expected_error is None)
    assert form.TEMP_SENSOR__CLOUDINESS_INDEX_SENSOR.errors == (
        [] if expected_error is None else [expected_error])


@pytest.mark.parametrize('coefficient,ground_temp,expected', [
    (0.5, 10.0, 75.0), (0.5, 12.0, 100.0 * (30.0 - 8.5) / 30.0),
    (1.0, 12.0, 100.0 * (30.0 - 17.0) / 30.0), (2.0, 12.0, -100.0 * 4.0 / 30.0),
])
@pytest.mark.parametrize('offset', [-10.0, 0.0, 10.0])
@pytest.mark.parametrize('reference_unit,display_unit', [('c', 'c'), ('f', 'k'), ('k', 'f')])
def test_coefficient_scales_live_temperature_difference_and_offset_shifts_it(coefficient, ground_temp, expected, offset, reference_unit, display_unit):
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

    # Tuning changes only the live delta; the raw calibration span remains 30 C.
    shifted = expected + offset * 100.0 / 30.0
    assert cloudiness_index == pytest.approx(max(0.0, min(100.0, shifted)))


def test_coefficient_scales_temperature_difference_independent_of_celsius_zero():
    config = _config(CLOUDINESS_INDEX_COEFFICIENT=1.5)
    below_zero = _calculate_cloudiness(config, {10: 10.0, 11: 0.0})
    above_zero = _calculate_cloudiness(config, {10: 40.0, 11: 30.0})
    assert below_zero == above_zero == 50.0


@pytest.mark.parametrize('display_unit', ['c', 'f', 'k'])
@pytest.mark.parametrize('offset,expected', [
    (0.0, 50.0), (3.0, 60.0), (-3.0, 40.0), (15.0, 100.0), (-15.0, 0.0), (100.0, 100.0), (-100.0, 0.0),
])
def test_offset_shifts_live_temperature_difference_only(display_unit, offset, expected):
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
    assert cloudiness.get_cloudiness_ground_sensor_offsets(classname) == expected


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
    cloudiness._resolve_cloudiness_sensor_indices.cache_clear()
    try:
        assert cloudiness.resolve_cloudiness_sensor_indices(_config()) == expected
    finally:
        cloudiness._resolve_cloudiness_sensor_indices.cache_clear()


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
    namespace = {'math': math, 'ValidationError': ValueError, 'StopValidation': Exception}
    _exec_source('flask/forms.py', functions, namespace)
    form = SimpleNamespace(
        TEMP_SENSOR__CLOUDINESS_INDEX_ENABLE=SimpleNamespace(data=True),
        TEMP_SENSOR__CLOUDINESS_INDEX_SENSOR=SimpleNamespace(
            choices={'MLX Cloudiness Sensors': [('sensor_user_10', 'MLX')]}
        ),
    )
    with pytest.raises(ValueError):
        namespace[name](form, SimpleNamespace(data=value, raw_data=[str(value)], errors=[]))


_CLOUDINESS_NUMBER_FIELDS = (
    'CLEAR_TEMP', 'CLOUDY_TEMP', 'CLEAR_GROUND_TEMP', 'CLOUDY_GROUND_TEMP',
    'COEFFICIENT', 'OFFSET',
)


def _cloudiness_number_form(enabled, value, formdata):
    from werkzeug.datastructures import MultiDict
    from wtforms import BooleanField, FloatField, Form, IntegerField, TextAreaField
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
        # The save path also reads these fields; keep the focused form fixture
        # aligned with the production form without exercising their validators.
        'TEMP_SENSOR__CLOUDINESS_INDEX_STARS_ENABLE': BooleanField(),
        'TEMP_SENSOR__CLOUDINESS_INDEX_STARS_MIN_COUNT': IntegerField(),
        'TEMP_SENSOR__CLOUDINESS_INDEX_STARS_CLEAR_COUNT': TextAreaField(),
        'TEMP_SENSOR__CLOUDINESS_INDEX_STARS_WEIGHT': FloatField(),
        **{field.targets[0].id: namespace[field.targets[0].id] for field in fields},
    })
    data = {'TEMP_SENSOR__CLOUDINESS_INDEX_' + name: value
            for name in _CLOUDINESS_NUMBER_FIELDS}
    data['TEMP_SENSOR__CLOUDINESS_INDEX_ENABLE'] = enabled
    if formdata:
        data.pop('TEMP_SENSOR__CLOUDINESS_INDEX_ENABLE')
        if enabled:
            data['TEMP_SENSOR__CLOUDINESS_INDEX_ENABLE'] = 'on'
        form = form_type(formdata=MultiDict(data))
    else:
        form = form_type(data=data)
    # These tests exercise the MLX calibration validators; camera-only mode
    # intentionally skips those fields and validates the star-count reference.
    form.TEMP_SENSOR__CLOUDINESS_INDEX_SENSOR = SimpleNamespace(
        choices={'MLX Cloudiness Sensors': [('sensor_user_10', 'MLX')]}
    )
    return form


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
def test_cloudiness_invalid_reference_numbers_are_rejected(enabled, value):
    # Reference calibration values remain validated even while the feature is off.
    assert not _cloudiness_number_form(enabled, value, True).validate()


@pytest.mark.parametrize('field_name', ['COEFFICIENT', 'OFFSET'])
@pytest.mark.parametrize('value', ['invalid', 'nan', 'inf'])
def test_disabled_cloudiness_tuning_ignores_invalid_text(field_name, value):
    form = _cloudiness_number_form(False, 1.0, True)
    field = getattr(form, 'TEMP_SENSOR__CLOUDINESS_INDEX_' + field_name)
    field.raw_data = [value]
    field.data = None

    assert form.validate()
    assert field.data is None


@pytest.mark.parametrize('field_name', ['COEFFICIENT', 'OFFSET'])
@pytest.mark.parametrize('value', ['invalid', 'nan', 'inf'])
def test_enabled_cloudiness_tuning_rejects_invalid_text(field_name, value):
    form = _cloudiness_number_form(True, 1.0, True)
    field = getattr(form, 'TEMP_SENSOR__CLOUDINESS_INDEX_' + field_name)
    field.raw_data = [value]
    field.data = None

    assert not form.validate()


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
    assert cloudiness.get_fresh_sensor_value([0.0], [read_time], 0, now=101.0) is None


@pytest.mark.parametrize('index', [1, -2, None, '0', 0.5])
def test_fresh_sensor_value_rejects_invalid_indices(index):
    assert cloudiness.get_fresh_sensor_value([0.0], [100.0], index, now=101.0) is None


@pytest.mark.parametrize('index', [-1, -110])
@pytest.mark.parametrize('shared', [False, True])
def test_fresh_sensor_value_rejects_negative_indices_in_full_array(index, shared):
    values = [1.0] * 110
    read_times = [100.0] * 110
    if shared:
        values = Array('f', values)
        read_times = Array('d', read_times)

    assert cloudiness.get_fresh_sensor_value(values, read_times, index, now=101.0) is None
    assert cloudiness.get_fresh_sensor_value(values, read_times, 109, now=101.0) == 1.0


@pytest.mark.parametrize('values,read_times', [
    ([], [100.0]), ([0.0], []), (None, [100.0]), ([0.0], 100.0),
])
def test_fresh_sensor_value_rejects_missing_or_mismatched_arrays(values, read_times):
    assert cloudiness.get_fresh_sensor_value(values, read_times, 0, now=101.0) is None


@pytest.mark.parametrize('value', [
    None, '0.0', float('nan'), float('inf'), -float('inf'), 10 ** 400,
])
def test_fresh_sensor_value_rejects_invalid_readings(value):
    assert cloudiness.get_fresh_sensor_value([value], [100.0], 0, now=101.0) is None


def test_fresh_zero_temperature_is_valid():
    assert cloudiness.get_fresh_sensor_value([0.0], [100.0], 0, now=101.0) == 0.0
    assert cloudiness.get_fresh_sensor_value([0.0], None, 0, now=101.0) is None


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
    import indi_allsky.cloudiness_sensor as cloudiness_sensor_module

    sensor = SimpleNamespace(slot=10, METADATA={'count': 2},
                             update=lambda: {'data': readings})
    values = Array('f', [1.0] * 110)
    read_times = Array('d', [50.0] * 110)
    monkeypatch.setattr(cloudiness_sensor_module, 'time', SimpleNamespace(monotonic=lambda: 100.0))
    worker = SimpleNamespace(sensors=[sensor], sensors_user_av=values,
                             sensors_user_read_time_av=read_times)

    SensorWorker.update_sensors(worker)

    assert read_times[10:12] == [100.0] * len(readings) + [0.0] * (2 - len(readings))
    assert read_times[9] == read_times[12] == 50.0
    assert values[10:12] == list(readings) + [1.0] * (2 - len(readings))


@pytest.mark.parametrize('error_type', [TypeError, ValueError, OverflowError])
@pytest.mark.parametrize('during_conversion', [False, True])
@pytest.mark.parametrize('with_timestamps', [False, True])
def test_legacy_conversion_behaviour_preserves_cloudiness_freshness(monkeypatch, error_type, during_conversion, with_timestamps):
    import indi_allsky.cloudiness_sensor as cloudiness_sensor_module

    # The generic mapper retains its legacy conversion behaviour. Freshness
    # tracking must not turn conversion failures into a broader sensor refactor.
    monkeypatch.setattr(cloudiness_sensor_module, 'time', SimpleNamespace(monotonic=lambda: 100.0))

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
    SensorWorker.update_sensors(worker)

    if during_conversion:
        assert worker.sensors_user_av[10] == 7.0
        if error_type is OverflowError:
            # The existing mapper does not catch OverflowError.
            assert worker.sensors_user_av[11] == 0.0
        else:
            assert math.isnan(worker.sensors_user_av[11])
    else:
        assert worker.sensors_user_av[:] == [0.0] * 110
    if with_timestamps:
        if during_conversion and error_type is not OverflowError:
            expected_times = [100.0, 0.0]
        else:
            expected_times = [0.0, 0.0]
        assert read_times[10:12] == expected_times
        assert read_times[12] == 100.0


@pytest.mark.parametrize('outcome', ['success', 'update_fails', 'write_fails'])
def test_sensor_values_and_timestamps_change_in_one_lock_acquisition(monkeypatch, outcome):
    import indi_allsky.cloudiness_sensor as cloudiness_sensor_module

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

    monkeypatch.setattr(cloudiness_sensor_module, 'time', SimpleNamespace(monotonic=lambda: 100.0))
    worker = SimpleNamespace(sensors=[Sensor()], sensors_user_av=LockedValues(),
                             sensors_user_read_time_av=read_times)
    SensorWorker.update_sensors(worker)

    assert len(snapshots) == 1
    for slot_values, slot_times in snapshots:
        for value, original, read_time in zip(slot_values, (1.0, -1.0), slot_times):
            assert value == original or read_time in (0.0, 100.0)
            assert read_time != 50.0
    expected_times = {
        'success': [100.0, 100.0],
        'update_fails': [0.0, 0.0],
        'write_fails': [100.0, 0.0],
    }
    assert snapshots[-1][1] == expected_times[outcome]
    if outcome == 'update_fails':
        assert all(math.isnan(value) for value in values[10:12])
    elif outcome == 'write_fails':
        assert values[10] == 7.0
        assert math.isnan(values[11])
    else:
        assert values[10:12] == [7.0, -9.0]


@pytest.mark.parametrize('with_timestamps', [False, True])
def test_invalid_ancillary_conversion_preserves_legacy_mapping_order(with_timestamps):
    class InvalidReading:
        def __float__(self):
            raise ValueError('bad reading')

    class Sensor:
        slot = 10
        name = 'Test sensor'
        METADATA = {'count': 2}

        def update(self):
            return {'data': (7.0, -9.0), 'dew_point': 3.0, 'rain': InvalidReading()}

    values = Array('f', [1.0] * 110)
    read_times = Array('d', [50.0] * 110) if with_timestamps else None
    worker = SimpleNamespace(sensors=[Sensor()], sensors_user_av=values,
                             sensors_user_read_time_av=read_times)
    SensorWorker.update_sensors(worker)

    # The existing mapper processes ancillary values before primary channels.
    # An invalid ancillary conversion therefore leaves the primary slots alone.
    assert values[10:12] == [1.0, 1.0]
    assert values[constants.SENSOR_USER_DEW_POINT] == 3.0
    assert values[constants.SENSOR_USER_RAIN] == 1.0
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
        raise AssertionError('tracking-only helper used without freshness timestamps')

    monkeypatch.setattr(sensor_module, 'record_sensor_read_times', unexpected)
    values = Array('f', [1.0] * 110)
    worker = SimpleNamespace(sensors=[Sensor()], sensors_user_av=values, sensors_user_read_time_av=None)
    SensorWorker.update_sensors(worker)

    assert values[10:12] == [7.0, -9.0]
    assert values[constants.SENSOR_USER_DEW_POINT] == 3.0


@pytest.mark.parametrize('key, data, expected', [
    ('cloudiness_index', {}, None),
    ('sensor_user_10', {}, None),
    ('cloudiness_index', {'cloudiness_index': 0.0}, 0.0),
    ('cloudiness_index', {'cloudiness_index': 50.0}, 50.0),
    ('sensor_user_10', {'sensor_user_10': None}, None),
])
def test_custom_chart_value_preserves_missing_cloudiness_gaps(key, data, expected):
    from datetime import datetime
    from indi_allsky.charts import build_chart_data, _build_saved_chart_values

    reading = SimpleNamespace(createDate=datetime(2026, 1, 1), data=data)
    definitions = [{'id': 'custom_1', 'source': key}]
    assert build_chart_data([reading], definitions)['custom_1'][0]['y'] == expected
    assert _build_saved_chart_values([reading], definitions)['custom_1'] == [expected]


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
    offsets = Mock(wraps=cloudiness.get_cloudiness_ground_sensor_offsets)
    monkeypatch.setattr(cloudiness, 'get_cloudiness_ground_sensor_offsets', offsets)
    config = _config(CLOUDINESS_INDEX_USE_GROUND_SENSOR=True,
                     CLOUDINESS_INDEX_GROUND_SENSOR='sensor_user_12')
    cloudiness._resolve_cloudiness_sensor_indices.cache_clear()
    try:
        assert cloudiness.resolve_cloudiness_sensor_indices(config) == (11, 12)
        initial_calls = (labels.calls, offsets.call_count)
        assert labels.calls > 0 and offsets.call_count > 0
        tracker = _tracker(config, {11: -5.0, 12: 10.0})
        for _ in range(3):
            assert tracker.calculate(17) == 50.0
        assert (labels.calls, offsets.call_count) == initial_calls
    finally:
        cloudiness._resolve_cloudiness_sensor_indices.cache_clear()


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
    assert cloudiness.resolve_cloudiness_sensor_indices(config) == (11, 10)
    if 'A_USER_VAR_SLOT' in changes:
        changes = {**changes, 'CLOUDINESS_INDEX_SENSOR': changes['A_USER_VAR_SLOT']}
    config['TEMP_SENSOR'].update(changes)
    assert cloudiness.resolve_cloudiness_sensor_indices(config) == expected


def test_reload_loop_stops_workers_before_config_reload_and_restarts_afterward():
    run = _source_member('allsky.py', 'IndiAllSky', 'run')
    loop = next(node for node in run.body if isinstance(node, ast.While))
    reload_branch = next(node for node in loop.body if isinstance(node, ast.If)
                         and ast.unparse(node.test) == 'self._reload')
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

    # Execute the reload branch independently; do not extract the following
    # dark-automation branch, whose continue only makes sense inside the loop.
    _exec_source('allsky.py', [reload_branch], namespace)
    start_calls = [
        node for node in loop.body
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Call)
        and isinstance(node.value.func, ast.Attribute)
        and node.value.func.attr in method_names[-5:]
    ]
    _exec_source('allsky.py', start_calls, namespace)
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
            '_configureSensorReadTimes', '_handleCloudinessConfigTransition',
            '_recordWorkerRestart', '_startImageWorker', '_startSensorWorker', 'reload_handler',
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


@pytest.mark.parametrize('metadata, expected', [
    ({'cloudiness_index': 42.0}, '42'),
    ({}, 'N/A'),
    (None, 'No data'),
])
def test_web_status_renders_cloudiness_index(metadata, expected):
    function = _source_member('flask/base_views.py', 'BaseView', 'get_image_data')
    namespace = {'constants': constants}
    _exec_source('flask/base_views.py', [function], namespace)
    if metadata is None:
        image = None
    else:
        image = SimpleNamespace(
            data=metadata, exposure=0.0, exp_elapsed=0.0, gain=0.0, binmode=1,
            temp=0.0, adu=0.0, sqm=0.0, stars=0, detections=0, process_elapsed=0.0,
        )
    view = SimpleNamespace(latest_image_entry=image, cardinal_directions=['N'] * 9)

    result = namespace['get_image_data'](view)

    assert result['cloudiness_index'] == expected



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


def test_cloudiness_tracker_clears_smoothing_history_when_sensor_selection_changes():
    config = _config(CLOUDINESS_INDEX_SMOOTHING=True)
    tracker = _tracker(config, {10: 10.0, 11: -5.0})

    assert tracker.calculate(17) == 50.0
    assert tracker.calculate(17) == 50.0
    assert tracker.history[17] == [50.0, 50.0]

    config['TEMP_SENSOR'].update({
        'CLOUDINESS_INDEX_USE_GROUND_SENSOR': True,
        'CLOUDINESS_INDEX_GROUND_SENSOR': 'sensor_user_12',
    })
    tracker.sensor_values[12] = 10.0
    tracker.sensor_read_times[12] = time.monotonic()

    # The first result with the new sensor pair must not be blended with the
    # previous pair's history, even when both readings are fresh.
    assert tracker.calculate(17) == 50.0
    assert tracker.history[17] == [50.0]

    # Losing a valid selection and restoring it must also start clean.
    config['TEMP_SENSOR']['CLOUDINESS_INDEX_GROUND_SENSOR'] = 'sensor_user_30'
    assert tracker.calculate(17) is None
    assert tracker.history[17] == []
    config['TEMP_SENSOR']['CLOUDINESS_INDEX_GROUND_SENSOR'] = 'sensor_user_12'
    assert tracker.calculate(17) == 50.0
    assert tracker.history[17] == [50.0]



@pytest.mark.parametrize('config, expected', [
    ({}, False),
    ({'TEMP_SENSOR': {'CLOUDINESS_INDEX_ENABLE': True,
                      'CLOUDINESS_INDEX_STARS_ENABLE': True}}, True),
    ({'TEMP_SENSOR': {'CLOUDINESS_INDEX_ENABLE': True,
                      'CLOUDINESS_INDEX_STARS_ENABLE': False}}, False),
    ({'TEMP_SENSOR': {'CLOUDINESS_INDEX_ENABLE': False,
                      'CLOUDINESS_INDEX_STARS_ENABLE': True}}, False),
    ({'TEMP_SENSOR': {'CLOUDINESS_INDEX_ENABLE': True,
                      'CLOUDINESS_INDEX_STARS_ENABLE': True,
                      'A_CLASSNAME': 'blinka_temp_sensor_mlx90614_i2c'}}, False),
    # A configured MLX sensor that cannot be resolved is a configuration error,
    # not a star-only setup.
    ({'TEMP_SENSOR': {'CLOUDINESS_INDEX_ENABLE': True,
                      'CLOUDINESS_INDEX_STARS_ENABLE': True,
                      'A_CLASSNAME': 'blinka_temp_sensor_mlx90614_i2c',
                      'A_USER_VAR_SLOT': 'invalid_slot'}}, False),
    # Multiple MLX sensors without an explicit selection.
    ({'TEMP_SENSOR': {'CLOUDINESS_INDEX_ENABLE': True,
                      'CLOUDINESS_INDEX_STARS_ENABLE': True,
                      'A_CLASSNAME': 'blinka_temp_sensor_mlx90614_i2c',
                      'B_CLASSNAME': 'blinka_temp_sensor_mlx90615_i2c'}}, False),
    # An MLX90640 without the external ambient sensor it requires.
    ({'TEMP_SENSOR': {'CLOUDINESS_INDEX_ENABLE': True,
                      'CLOUDINESS_INDEX_STARS_ENABLE': True,
                      'A_CLASSNAME': 'blinka_temp_sensor_mlx90640_i2c'}}, False),
    # An explicit valid selection.
    ({'TEMP_SENSOR': {'CLOUDINESS_INDEX_ENABLE': True,
                      'CLOUDINESS_INDEX_STARS_ENABLE': True,
                      'A_CLASSNAME': 'blinka_temp_sensor_mlx90614_i2c',
                      'B_CLASSNAME': 'blinka_temp_sensor_mlx90615_i2c',
                      'CLOUDINESS_INDEX_SENSOR': 'sensor_user_10'}}, False),
    # Switching the MLX source off leaves star count alone despite a detected sensor.
    ({'TEMP_SENSOR': {'CLOUDINESS_INDEX_ENABLE': True,
                      'CLOUDINESS_INDEX_MLX_ENABLE': False,
                      'CLOUDINESS_INDEX_STARS_ENABLE': True,
                      'A_CLASSNAME': 'blinka_temp_sensor_mlx90614_i2c'}}, True),
])
def test_star_only_cloudiness_source_detection(config, expected):
    assert cloudiness.is_star_only_cloudiness(config) is expected


@pytest.mark.parametrize('value, is_night, config, expected', [
    (42.4, True, {}, '42'),
    (0.0, True, {}, '0'),
    (None, True, {}, 'N/A'),
    (float('nan'), True, {}, 'N/A'),
    (True, True, {}, 'N/A'),
    (42.4, False, {}, '42'),
    (None, False, {
        'TEMP_SENSOR': {
            'CLOUDINESS_INDEX_ENABLE': True,
            'CLOUDINESS_INDEX_STARS_ENABLE': True,
        },
    }, 'Night-time only'),
    # An MLX sensor that cannot be resolved must not look like a star-only setup.
    (None, False, {
        'TEMP_SENSOR': {
            'CLOUDINESS_INDEX_ENABLE': True,
            'CLOUDINESS_INDEX_STARS_ENABLE': True,
            'A_CLASSNAME': 'blinka_temp_sensor_mlx90640_i2c',
        },
    }, 'N/A'),
    (42.4, True, {
        'TEMP_SENSOR': {
            'CLOUDINESS_INDEX_ENABLE': True,
            'CLOUDINESS_INDEX_STARS_ENABLE': True,
        },
    }, '42'),
])
def test_cloudiness_image_label_formatting(value, is_night, config, expected):
    from indi_allsky.cloudiness import format_cloudiness_index_label

    assert format_cloudiness_index_label(value, is_night, config) == expected


@pytest.mark.parametrize('invalid', [float('nan'), float('inf'), -float('inf')])
def test_invalid_live_measurement_clears_smoothing_history(invalid):
    config = _config(CLOUDINESS_INDEX_SMOOTHING=True)
    tracker = _tracker(config, {10: 10.0, 11: -5.0})

    assert tracker.calculate(17) == 50.0
    assert tracker.history[17] == [50.0]

    # Keep the timestamp fresh so this exercises numeric validation rather
    # than the stale-reading path.
    tracker.sensor_values[10] = invalid
    tracker.sensor_read_times[10] = time.monotonic()

    assert tracker.calculate(17) is None
    assert tracker.history[17] == []


def test_cloudiness_calibration_dataclass_normalizes_reference_pair():
    calibration = cloudiness.CloudinessCalibration(
        clear_sky_temp=-10.0,
        cloudy_sky_temp=5.0,
        clear_ground_temp=10.0,
        cloudy_ground_temp=10.0,
        temp_unit='c',
    )

    assert calibration.normalized_deltas() == (20.0, 15.0)
    assert cloudiness.validate_cloudiness_calibration(
        calibration.clear_sky_temp, calibration.cloudy_sky_temp,
        calibration.clear_ground_temp, calibration.cloudy_ground_temp,
        calibration.temp_unit,
    )


@pytest.mark.parametrize('value, expected', [
    (1, True), (1000, True), (0, False), (1001, False), (True, False), (1.5, False),
])
def test_cloudiness_domain_validation_helpers(value, expected):
    assert cloudiness.is_valid_cloudiness_star_minimum_count(value) is expected


@pytest.mark.parametrize('reference, minimum, expected', [
    (100, 10, 100),
    ({'17': 100, 18: 200}, 10, {'17': 100, '18': 200}),
])
def test_cloudiness_star_reference_domain_helper(reference, minimum, expected):
    assert cloudiness.normalize_cloudiness_star_reference(reference, minimum) == expected


@pytest.mark.parametrize('reference, minimum', [
    (None, 10), (0, 10), (10, 10), ({}, 10), ({'camera': 100}, 10),
    ({'17': 10}, 10), ({'17': True}, 10),
])
def test_cloudiness_star_reference_domain_helper_rejects_invalid_values(reference, minimum):
    with pytest.raises(ValueError):
        cloudiness.normalize_cloudiness_star_reference(reference, minimum)


@pytest.mark.parametrize('value', [float('nan'), float('inf'), -float('inf'), True, None])
def test_cloudiness_domain_helpers_reject_nonfinite_or_non_numeric_values(value):
    assert not cloudiness.is_valid_cloudiness_temperature(value)
    assert not cloudiness.is_valid_cloudiness_coefficient(value)
    assert not cloudiness.is_valid_cloudiness_offset(value)
    assert not cloudiness.is_valid_cloudiness_star_weight(value)
