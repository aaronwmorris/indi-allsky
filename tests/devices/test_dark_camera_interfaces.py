"""Camera interface behaviour that dark capture relies on."""
from multiprocessing import Array, Queue
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from indi_allsky import camera as camera_module
from indi_allsky.camera.fake_indi import FakeIndiCcd
from indi_allsky.camera.indi import IndiClient
from indi_allsky.camera.indi_passive import IndiClientPassive
from indi_allsky.capture_state import restore_camera_geometry
from indi_allsky.capture_state import validate_captured_geometry


# every interface whose camera is not an INDI device
FAKE_DEVICE_INTERFACES = sorted(
    name for name in dir(camera_module)
    if name.startswith(('libcamera_', 'mqtt_', 'test_', 'pycurl_'))
    and isinstance(getattr(camera_module, name), type)
)


def _client(interface, config=None):
    client_class = getattr(camera_module, interface)
    with patch('shutil.which', return_value='/usr/bin/rpicam-still'):
        return client_class(
            config or {'LIBCAMERA': {}, 'MQTT_CAMERA': {}, 'PYCURL_CAMERA': {}},
            Queue(),
            Array('d', [0.0] * 5),
            Array('i', [1000000] * 7),
            Array('i', [100000] * 10),
            Array('i', [1] * 6),
            Array('i', [1, 0]),
        )


def _fake_device():
    device = FakeIndiCcd()
    device.min_binning = 1
    device.max_binning = 4
    return device


def test_every_non_indi_interface_is_covered():
    assert 'libcamera_imx462' in FAKE_DEVICE_INTERFACES
    assert 'mqtt_imx477' in FAKE_DEVICE_INTERFACES
    assert 'pycurl_camera' in FAKE_DEVICE_INTERFACES
    assert 'test_rotating_stars' in FAKE_DEVICE_INTERFACES


@pytest.mark.parametrize('interface', FAKE_DEVICE_INTERFACES)
def test_binning_readback_works_without_an_indi_binning_control(flask_app, interface):
    client_class = getattr(camera_module, interface)
    # the constructors differ (MQTT connects), the binning logic does not
    client = client_class.__new__(client_class)
    client._ccd_device = _fake_device()
    client._binning = -1
    client._expUtils = SimpleNamespace(BINNING_CURRENT=None)

    before_first_exposure = client.getCcdBinning()
    assert before_first_exposure['current'] == 1
    assert (before_first_exposure['min'], before_first_exposure['max']) == (1, 4)

    client.setCcdBinning(2)
    binning = client.getCcdBinning()
    assert (binning['horizontal'], binning['vertical']) == (2, 2)

    # this is the check that follows every web dark capture
    assert validate_captured_geometry(960, 540, 2, {}, binning) == (960, 540)


def test_libcamera_client_reports_binning_after_real_construction(flask_app):
    client = _client('libcamera_imx462')
    client.findCcd()
    assert client.getCcdBinning()['current'] == 1
    client.setCcdBinning(2)
    assert client.getCcdBinning()['current'] == 2


def _binning_control(horizontal, vertical, horizontal_max=4, vertical_max=4):
    def number(name, value, maximum):
        return SimpleNamespace(
            getName=lambda: name, getValue=lambda: value, min=1, max=maximum, step=1, format='%.0f',
        )
    return [number('HOR_BIN', horizontal, horizontal_max), number('VER_BIN', vertical, vertical_max)]


def test_binning_range_uses_the_limits_both_axes_support(flask_app):
    client = IndiClient.__new__(IndiClient)
    client._ccd_device = MagicMock()
    client._ccd_device.getDriverExec.return_value = 'indi_asi_ccd'
    client.get_control = lambda *args, **kwargs: _binning_control(1, 1, 4, 2)
    assert client.getCcdBinning()['max'] == 2


class _PassiveCamera(IndiClientPassive):
    """Passive client with an INDI frame that another program controls."""

    def __init__(self, binning=(1, 1)):
        self._expUtils = SimpleNamespace(BINNING_CURRENT=None)
        self._binning = -1
        self._ccd_device = MagicMock()
        self._ccd_device.getDriverExec.return_value = 'indi_qhy_ccd'
        self.camera_binning = binning

    def getCcdFrame(self):
        return {key: {'current': value} for key, value in dict(X=0, Y=0, WIDTH=1920, HEIGHT=1080).items()}

    def get_control(self, device, name, kind, **kwargs):
        assert name == 'CCD_BINNING'
        return _binning_control(*self.camera_binning)


@pytest.mark.parametrize('binning', [(1, 1), (2, 2), (2, 3)])
def test_passive_camera_geometry_restores_without_commands(flask_app, binning):
    camera = _PassiveCamera(binning)
    restore_camera_geometry(camera, dict(x=0, y=0, width=1920, height=1080, binning=binning))


def test_passive_camera_accepts_a_pair_of_bin_values(flask_app):
    camera = _PassiveCamera()
    camera.setCcdBinning((2, 2))
    assert camera.binning == 2


class _CroppingCamera:
    """Like the QHY driver: changing the bin mode shrinks the unbinned frame."""

    def __init__(self, refuses=False):
        self.frame = dict(X=0, Y=0, WIDTH=964, HEIGHT=545)
        self.binning = (4, 4)
        self.refuses = refuses
        self.commands = []

    def setCcdBinning(self, value):
        self.commands.append(value)
        self.binning = (value, value) if isinstance(value, int) else tuple(value)

    def setCcdFrame(self, x, y, width, height):
        self.commands.append((x, y, width, height))
        if not self.refuses:
            self.frame = dict(X=x, Y=y, WIDTH=width, HEIGHT=height)

    def getCcdFrame(self):
        return {key: {'current': value} for key, value in self.frame.items()}

    def getCcdBinning(self):
        return dict(horizontal=self.binning[0], vertical=self.binning[1])


@pytest.mark.parametrize('binning,sent', [([1, 1], 1), ([2, 2], 2), ([2, 3], (2, 3))])
def test_geometry_restore_returns_the_original_frame_and_binning(binning, sent):
    camera = _CroppingCamera()
    restore_camera_geometry(camera, dict(x=8, y=4, width=3800, height=2100, binning=binning))
    assert camera.frame == dict(X=8, Y=4, WIDTH=3800, HEIGHT=2100)
    assert camera.binning == tuple(binning)
    # symmetric binning stays a plain number, which every interface accepts
    assert camera.commands == [1, (8, 4, 3800, 2100), sent]


def test_failed_geometry_restore_is_an_error():
    with pytest.raises(RuntimeError, match='restoration failed'):
        restore_camera_geometry(
            _CroppingCamera(refuses=True),
            dict(x=0, y=0, width=3856, height=2180, binning=(1, 1)),
        )


def test_unchanged_geometry_sends_no_commands():
    camera = _CroppingCamera()
    restore_camera_geometry(camera, dict(x=0, y=0, width=964, height=545, binning=(4, 4)))
    assert camera.commands == []
