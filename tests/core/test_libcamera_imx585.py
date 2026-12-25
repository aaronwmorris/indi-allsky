import importlib
import sys
import types
from unittest.mock import MagicMock, patch

import pytest


@pytest.fixture
def libcamera_mod():
    """Import indi_allsky.camera.libcamera without requiring PyIndi or /etc/indi-allsky/flask.json."""
    fake_indi_mod = types.ModuleType('indi_allsky.camera.indi')
    fake_indi_mod.IndiClient = MagicMock

    fake_pkg = types.ModuleType('indi_allsky.camera')
    fake_pkg.__path__ = ['indi_allsky/camera']

    stubs = {
        'PyIndi': MagicMock(),
        'indi_allsky.camera': fake_pkg,
        'indi_allsky.camera.indi': fake_indi_mod,
    }
    with patch.dict(sys.modules, stubs):
        sys.modules.pop('indi_allsky.camera.libcamera', None)
        yield importlib.import_module('indi_allsky.camera.libcamera')


def test_imx585_mono_profile(libcamera_mod):
    """Verify libcamera_imx585 mono sensor profile parameters."""
    cam = libcamera_mod.IndiClientLibCameraImx585()
    assert cam.ccd_device_name == 'libcamera_imx585'
    assert cam.camera_info == {
        'width': 3840,
        'height': 2160,
        'pixel': 2.9,
        'min_gain': 1.0,
        'max_gain': 31.62,
        'min_binning': 1,
        'max_binning': 1,
        'min_exposure': 0.000035,
        'max_exposure': 30.0,
        'cfa': None,
        'bit_depth': 16,
    }
    assert cam._binmode_options == {1: ''}


def test_imx585_color_profile(libcamera_mod):
    """Verify libcamera_imx585_color sensor profile parameters."""
    cam = libcamera_mod.IndiClientLibCameraImx585Color()
    assert cam.ccd_device_name == 'libcamera_imx585_color'
    assert cam.camera_info == {
        'width': 3840,
        'height': 2160,
        'pixel': 2.9,
        'min_gain': 1.0,
        'max_gain': 31.62,
        'min_binning': 1,
        'max_binning': 1,
        'min_exposure': 0.000035,
        'max_exposure': 30.0,
        'cfa': 'RGGB',
        'bit_depth': 16,
    }
    assert cam._binmode_options == {1: ''}
