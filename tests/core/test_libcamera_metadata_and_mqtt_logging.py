import importlib
import json
import logging
import sys
import types
from unittest.mock import MagicMock, patch

import pytest

from indi_allsky import constants
from indi_allsky.filetransfer.paho_mqtt import paho_mqtt


@pytest.fixture
def libcamera_cls():
    """Import IndiClientLibCameraGeneric without requiring PyIndi or /etc/indi-allsky/flask.json."""
    fake_indi_mod = types.ModuleType('indi_allsky.camera.indi')
    fake_indi_mod.IndiClient = object

    fake_pkg = types.ModuleType('indi_allsky.camera')
    fake_pkg.__path__ = ['indi_allsky/camera']

    stubs = {
        'PyIndi': MagicMock(),
        'indi_allsky.camera': fake_pkg,
        'indi_allsky.camera.indi': fake_indi_mod,
    }
    with patch.dict(sys.modules, stubs):
        mod = importlib.import_module('indi_allsky.camera.libcamera')
        yield mod.IndiClientLibCameraGeneric


def _make_libcamera_client(
    libcamera_cls, tmp_path, cfa, metadata, night=1, awb_enable=True, awb_enable_day=True
):
    """Build a minimal IndiClientLibCameraGeneric instance without hardware or DB."""
    client = libcamera_cls.__new__(libcamera_cls)
    client.config = {
        'LIBCAMERA': {
            'AWB_ENABLE': awb_enable,
            'AWB_ENABLE_DAY': awb_enable_day,
        }
    }
    client.camera_info = {'cfa': cfa}
    client.night_av = {constants.NIGHT_NIGHT: night}
    client._awb_gains = None
    client._ccm = None
    client._black_level = 0
    client.ccd_temp = 0.0

    metadata_file = tmp_path / 'metadata.json'
    metadata_file.write_text(json.dumps(metadata), encoding='utf-8')
    client.current_metadata_file_p = metadata_file
    return client


def test_mono_sensor_skips_awb_and_logs_missing_temp_at_debug(libcamera_cls, tmp_path, caplog):
    """Mono sensor (cfa=None) skips AWB check and logs missing temperature at DEBUG."""
    client = _make_libcamera_client(
        libcamera_cls,
        tmp_path,
        cfa=None,
        metadata={
            'AnalogueGain': 2.0,
            'DigitalGain': 1.0,
            'SensorBlackLevels': [4096, 4096, 4096, 4096],
        },
        night=1,
        awb_enable=True,
    )

    with caplog.at_level(logging.DEBUG, logger='indi_allsky'):
        client._processMetadata()

    assert client._awb_gains is None
    errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert errors == []
    assert any(
        r.levelno == logging.DEBUG and 'temperature key not found' in r.message
        for r in caplog.records
    )
    assert not any('AWB key not found' in r.message for r in caplog.records)


def test_color_sensor_missing_awb_logs_at_debug(libcamera_cls, tmp_path, caplog):
    """Color sensor with missing ColourGains logs at DEBUG instead of ERROR."""
    client = _make_libcamera_client(
        libcamera_cls,
        tmp_path,
        cfa='RGGB',
        metadata={
            'AnalogueGain': 1.0,
            'DigitalGain': 1.0,
            'SensorTemperature': 22.5,
            'SensorBlackLevels': [4096, 4096, 4096, 4096],
        },
        night=0,
        awb_enable_day=True,
    )

    with caplog.at_level(logging.DEBUG, logger='indi_allsky'):
        client._processMetadata()

    assert client.ccd_temp == pytest.approx(22.5)
    assert client._awb_gains is None
    errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert errors == []
    assert any(
        r.levelno == logging.DEBUG and 'AWB key not found' in r.message
        for r in caplog.records
    )


def test_color_sensor_valid_awb_sets_gains(libcamera_cls, tmp_path):
    """Color sensor with ColourGains populates _awb_gains."""
    client = _make_libcamera_client(
        libcamera_cls,
        tmp_path,
        cfa='RGGB',
        metadata={
            'AnalogueGain': 1.0,
            'DigitalGain': 1.0,
            'SensorTemperature': 18.0,
            'ColourGains': [1.5, 2.0],
            'SensorBlackLevels': [4096, 4096, 4096, 4096],
        },
        night=1,
        awb_enable=True,
    )

    client._processMetadata()

    assert client._awb_gains == [1.5, 2.0]


def test_paho_mqtt_suppresses_paho_logger_below_critical(caplog):
    """paho_mqtt sets the paho logger level to CRITICAL to silence paho-mqtt 2.2.0 loop noise."""
    paho_logger = logging.getLogger('paho')
    original_level = paho_logger.level
    try:
        paho_logger.setLevel(logging.NOTSET)
        paho_mqtt(MagicMock(), MagicMock())
        assert paho_logger.level == logging.CRITICAL

        client_logger = logging.getLogger('paho.mqtt.client')
        assert not client_logger.isEnabledFor(logging.ERROR)
        client_logger.error(
            'Client is not connected. Socket: None). Last known Connection State: MQTT_CS_DISCONNECTED'
        )
        assert caplog.records == []
    finally:
        paho_logger.setLevel(original_level)
