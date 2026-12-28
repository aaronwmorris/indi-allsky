import math

import pytest

from indi_allsky.temperature import NO_CAMERA_TEMPERATURE
from indi_allsky.temperature import resolve_temperature


def test_camera_temperature_is_used_without_a_script():
    reading = resolve_temperature(12.0)

    assert reading.to_dict() == {
        'value': 12.0,
        'label': 'Camera sensor',
        'category': 'camera',
    }


@pytest.mark.parametrize('camera_temperature', [12.0, NO_CAMERA_TEMPERATURE, None, math.nan])
def test_script_temperature_replaces_the_camera_reading(camera_temperature):
    reading = resolve_temperature(camera_temperature, -5.0)

    assert reading.value == -5.0
    assert reading.category == 'external'


@pytest.mark.parametrize('script_temperature', [None, math.nan, 650.0, NO_CAMERA_TEMPERATURE])
def test_camera_temperature_is_used_if_the_script_has_no_usable_value(script_temperature):
    assert resolve_temperature(12.0, script_temperature).category == 'camera'


def test_sensorless_camera_keeps_the_value_that_images_are_stored_with():
    reading = resolve_temperature(NO_CAMERA_TEMPERATURE)

    assert reading.to_dict() == {
        'value': NO_CAMERA_TEMPERATURE,
        'label': 'No camera temperature sensor found',
        'category': 'unavailable',
    }


@pytest.mark.parametrize('camera_temperature', [None, math.nan])
def test_missing_or_invalid_reading_stays_unknown(camera_temperature):
    assert resolve_temperature(camera_temperature) is None
