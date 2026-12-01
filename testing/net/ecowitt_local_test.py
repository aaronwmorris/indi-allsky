import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from indi_allsky.devices.exceptions import SensorReadException
from indi_allsky.devices.sensors import temp_api_ecowitt_local


GW1100_SAMPLE = {
    'common_list': [
        {'id': '0x02', 'val': '32.4', 'unit': 'C'},
        {'id': '0x07', 'val': '24%'},
        {'id': '3', 'val': '32.4', 'unit': 'C'},
        {'id': '0x03', 'val': '9.3', 'unit': 'C'},
        {'id': '0x0B', 'val': '3.60 km/h'},
        {'id': '0x0C', 'val': '5.40 km/h'},
        {'id': '0x19', 'val': '20.16 km/h'},
        {'id': '0x15', 'val': '82.84 Klux'},
        {'id': '0x17', 'val': '6'},
        {'id': '0x0A', 'val': '303'},
    ],
    'rain': [
        {'id': '0x0D', 'val': '0.0 mm'},
        {'id': '0x0E', 'val': '2.5 mm/Hr'},
        {'id': '0x10', 'val': '0.0 mm'},
    ],
    'wh25': [
        {
            'intemp': '41.8',
            'unit': 'C',
            'inhumi': '21%',
            'abs': '756.83 mmHg',
            'rel': '756.83 mmHg',
        }
    ],
}


def _make_sensor(host='192.168.86.64', temp_display='c', wind_display='kph', pressure_display='hpa'):
    config = {
        'TEMP_DISPLAY': temp_display,
        'WINDSPEED_DISPLAY': wind_display,
        'PRESSURE_DISPLAY': pressure_display,
        'TEMP_SENSOR': {
            'ECOWITT_LOCAL_HOST': host,
        },
    }
    return temp_api_ecowitt_local(config, 'TestEcowittLocal', MagicMock(), MagicMock())


def test_gw1100_metric_payload():
    sensor = _make_sensor(host='192.168.86.64', temp_display='c', wind_display='kph', pressure_display='mmHg')
    assert sensor.url == 'http://192.168.86.64/get_livedata_info'

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = GW1100_SAMPLE

    with patch('indi_allsky.devices.sensors.tempApiEcowittLocal.requests.get', return_value=mock_resp):
        result = sensor.update()

    data = result['data']
    assert len(data) == 10
    assert data[0] == pytest.approx(32.4, abs=1e-3)       # Temperature C
    assert data[1] == pytest.approx(32.4, abs=1e-3)       # Feels Like C
    assert data[2] == pytest.approx(24.0, abs=1e-3)       # RH %
    assert data[3] == pytest.approx(756.83, abs=0.05)     # Pressure mmHg
    assert data[4] == pytest.approx(3.60, abs=0.01)       # Wind Speed kph
    assert data[5] == pytest.approx(5.40, abs=0.01)       # Wind Gust kph
    assert data[6] == pytest.approx(2.5, abs=1e-3)        # 1h Rain mm
    assert data[7] == pytest.approx(82.84, abs=1e-3)      # Solar
    assert data[8] == pytest.approx(6.0, abs=1e-3)        # UV
    assert data[9] == pytest.approx(9.3, abs=1e-3)        # Dew Point C
    assert result['wind_degrees'] == pytest.approx(303.0, abs=1e-3)


def test_gw2000_imperial_and_piezo_payload():
    payload = {
        'common_list': [
            {'id': '0x02', 'val': '68.0', 'unit': 'F'},
            {'id': '0x07', 'val': '50', 'unit': '%'},
            {'id': '0x09', 'val': '29.92', 'unit': 'inHg'},
            {'id': '0x0B', 'val': '10.0', 'unit': 'mph'},
            {'id': '0x0C', 'val': '15.0', 'unit': 'mph'},
            {'id': '0x0A', 'val': '180'},
            {'id': '0x15', 'val': '500.0', 'unit': 'W/m2'},
            {'id': '0x17', 'val': '3'},
        ],
        'piezoRain': [
            {'id': '0x0E', 'val': '0.10 in/Hr'},
        ],
    }

    sensor = _make_sensor(host='http://10.0.0.5/', temp_display='f', wind_display='mph', pressure_display='hpa')
    assert sensor.url == 'http://10.0.0.5/get_livedata_info'

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = payload

    with patch('indi_allsky.devices.sensors.tempApiEcowittLocal.requests.get', return_value=mock_resp):
        result = sensor.update()

    data = result['data']
    assert data[0] == pytest.approx(68.0, abs=1e-3)
    assert data[1] == pytest.approx(68.0, abs=1e-3)       # falls back to temp
    assert data[2] == pytest.approx(50.0, abs=1e-3)
    assert data[3] == pytest.approx(1013.20, abs=0.2)     # 29.92 inHg -> hPa
    assert data[4] == pytest.approx(10.0, abs=1e-3)
    assert data[5] == pytest.approx(15.0, abs=1e-3)
    assert data[6] == pytest.approx(0.10, abs=1e-3)
    assert data[7] == pytest.approx(500.0, abs=1e-3)
    assert data[8] == pytest.approx(3.0, abs=1e-3)


def test_http_error_raises_sensor_read_exception():
    sensor = _make_sensor()
    mock_resp = MagicMock()
    mock_resp.status_code = 500

    with patch('indi_allsky.devices.sensors.tempApiEcowittLocal.requests.get', return_value=mock_resp):
        with pytest.raises(SensorReadException):
            sensor.update()


def test_empty_host_raises():
    with pytest.raises(Exception, match='Ecowitt Local Gateway host is empty'):
        _make_sensor(host='   ')
