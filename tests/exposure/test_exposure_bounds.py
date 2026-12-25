from types import SimpleNamespace

from indi_allsky import constants
from indi_allsky.exposure.basic import IndiAllSky_Exposure_Basic


def _make_basic_exposure(*, night: bool, min_night: float = 2.0, min_day: float = 0.01, max_exp: float = 15.0):
    exp = IndiAllSky_Exposure_Basic.__new__(IndiAllSky_Exposure_Basic)
    exp.night_av = [False] * (max(constants.NIGHT_NIGHT, constants.NIGHT_MOONMODE) + 1)
    exp.night_av[constants.NIGHT_NIGHT] = night
    exp._expUtils = SimpleNamespace(
        EXPOSURE_MIN_NIGHT=min_night,
        EXPOSURE_MIN_DAY=min_day,
        EXPOSURE_MAX=max_exp,
        EXPOSURE_NEXT=0.0,
        EXPOSURE_DELTA=0.0,
        GAIN_MIN_NIGHT=100.0,
        GAIN_MAX_NIGHT=180.0,
        GAIN_MIN_MOONMODE=100.0,
        GAIN_MAX_MOONMODE=180.0,
        GAIN_MIN_DAY=0.0,
        GAIN_MAX_DAY=0.0,
        GAIN_NEXT=180.0 if night else 0.0,
        GAIN_DELTA=0.0,
        BINNING_NIGHT=1,
        BINNING_MOONMODE=1,
        BINNING_DAY=1,
        BINNING_NEXT=1,
    )
    exp.target_adu_found = False
    exp._current_adu_target = 65.0
    exp.hist_adu = []
    return exp


def test_recalculate_exposure_clamps_below_min_even_when_adu_in_target():
    exp = _make_basic_exposure(night=True, min_night=2.0, max_exp=15.0)
    exp.recalculate_exposure(0.97633, 180.0, 65.0, 65.0, 55.0, 75.0, 1.0)
    assert exp.target_adu_found is False
    assert exp._expUtils.EXPOSURE_NEXT == 2.0


def test_recalculate_exposure_clamps_above_max_even_when_adu_in_target():
    exp = _make_basic_exposure(night=True, min_night=0.5, max_exp=10.0)
    exp.recalculate_exposure(15.0, 180.0, 65.0, 65.0, 55.0, 75.0, 1.0)
    assert exp.target_adu_found is False
    assert exp._expUtils.EXPOSURE_NEXT == 10.0


def test_recalculate_exposure_clamps_day_below_min_day():
    exp = _make_basic_exposure(night=False, min_day=0.05, max_exp=10.0)
    exp.recalculate_exposure(0.01, 0.0, 75.0, 75.0, 55.0, 95.0, 0.5)
    assert exp.target_adu_found is False
    assert exp._expUtils.EXPOSURE_NEXT == 0.05


def test_recalculate_exposure_accepts_target_when_in_bounds():
    exp = _make_basic_exposure(night=True, min_night=2.0, max_exp=15.0)
    exp.recalculate_exposure(3.5, 180.0, 65.0, 65.0, 55.0, 75.0, 1.0)
    assert exp.target_adu_found is True
