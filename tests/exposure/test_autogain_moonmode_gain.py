from types import SimpleNamespace

import pytest

from indi_allsky import constants
from indi_allsky.exposure.autogain_exposurepriority_dB import (
    IndiAllSky_Exposure_AutoGain_ExposurePriority_dB,
    IndiAllSky_Exposure_AutoGain_ExposurePriority_dB_1_10,
    IndiAllSky_Exposure_AutoGain_ExposurePriority_ISO,
    IndiAllSky_Exposure_AutoGain_ExposurePriority_ISO_1_100,
)


EXPOSURE_PRIORITY_CLASSES = (
    IndiAllSky_Exposure_AutoGain_ExposurePriority_dB,
    IndiAllSky_Exposure_AutoGain_ExposurePriority_dB_1_10,
    IndiAllSky_Exposure_AutoGain_ExposurePriority_ISO,
    IndiAllSky_Exposure_AutoGain_ExposurePriority_ISO_1_100,
)


def _exposure(cls, night, moonmode):
    # Bypass __init__: only the gain limit properties are under test
    exp = cls.__new__(cls)
    exp.night_av = [False] * (max(constants.NIGHT_NIGHT, constants.NIGHT_MOONMODE) + 1)
    exp.night_av[constants.NIGHT_NIGHT] = night
    exp.night_av[constants.NIGHT_MOONMODE] = moonmode
    exp._expUtils = SimpleNamespace(
        GAIN_MIN_NIGHT=100.0,
        GAIN_MAX_NIGHT=300.0,
        GAIN_MIN_MOONMODE=50.0,
        GAIN_MAX_MOONMODE=150.0,
    )
    return exp


@pytest.mark.parametrize('cls', EXPOSURE_PRIORITY_CLASSES)
def test_moonmode_night_uses_moonmode_gain_limits(cls):
    exp = _exposure(cls, night=True, moonmode=True)
    assert (exp.gain_min, exp.gain_max) == (50.0, 150.0)


@pytest.mark.parametrize('cls', EXPOSURE_PRIORITY_CLASSES)
@pytest.mark.parametrize('night, moonmode', [(True, False), (False, False), (False, True)])
def test_other_modes_keep_night_gain_limits(cls, night, moonmode):
    exp = _exposure(cls, night=night, moonmode=moonmode)
    assert (exp.gain_min, exp.gain_max) == (100.0, 300.0)


def test_moonmode_transition_updates_gain_limits():
    exp = _exposure(IndiAllSky_Exposure_AutoGain_ExposurePriority_dB, night=True, moonmode=False)
    assert exp.gain_max == 300.0
    exp.night_av[constants.NIGHT_MOONMODE] = True
    assert exp.gain_max == 150.0
    exp.night_av[constants.NIGHT_MOONMODE] = False
    assert exp.gain_max == 300.0
