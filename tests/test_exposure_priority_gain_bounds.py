from types import SimpleNamespace

import pytest

from indi_allsky.exposure.autogain_exposurepriority_dB import (
    IndiAllSky_Exposure_AutoGain_ExposurePriority_ISO,
    IndiAllSky_Exposure_AutoGain_ExposurePriority_ISO_1_100,
    IndiAllSky_Exposure_AutoGain_ExposurePriority_dB,
    IndiAllSky_Exposure_AutoGain_ExposurePriority_dB_1_10,
)


EXPOSURE_PRIORITY_CLASSES = (
    IndiAllSky_Exposure_AutoGain_ExposurePriority_dB_1_10,
    IndiAllSky_Exposure_AutoGain_ExposurePriority_dB,
    IndiAllSky_Exposure_AutoGain_ExposurePriority_ISO,
    IndiAllSky_Exposure_AutoGain_ExposurePriority_ISO_1_100,
)


@pytest.mark.parametrize("exposure_class", EXPOSURE_PRIORITY_CLASSES)
@pytest.mark.parametrize(
    "night, moonmode, expected_min, expected_max",
    (
        (False, False, 1.0, 2.0),
        (False, True, 1.0, 2.0),
        (True, False, 3.0, 4.0),
        (True, True, 5.0, 6.0),
    ),
)
def test_exposure_priority_gain_bounds_follow_capture_mode(
    exposure_class, night, moonmode, expected_min, expected_max
):
    worker = exposure_class.__new__(exposure_class)
    worker.night_av = [int(night), int(moonmode)]
    worker._expUtils = SimpleNamespace(
        GAIN_MIN_DAY=1.0,
        GAIN_MAX_DAY=2.0,
        GAIN_MIN_NIGHT=3.0,
        GAIN_MAX_NIGHT=4.0,
        GAIN_MIN_MOONMODE=5.0,
        GAIN_MAX_MOONMODE=6.0,
    )

    assert worker.gain_min == expected_min
    assert worker.gain_max == expected_max
