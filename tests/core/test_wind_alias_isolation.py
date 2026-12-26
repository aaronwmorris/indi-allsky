import math
from multiprocessing import Array
from types import SimpleNamespace

import pytest

from indi_allsky.devices import sensors
from indi_allsky.devices.exceptions import SensorReadException
from indi_allsky.sensor import SensorWorker


@pytest.mark.parametrize('classname', [
    'blinka_rain_sensor_fc37',
    'temp_api_openweathermap',
    'temp_api_ecowitt',
    'temp_api_weatherunderground',
    'temp_api_ambientweather',
    'blinka_wind_speed_sensor_wh_sp_ws01',
])
def test_read_failure_only_clears_the_sensors_own_values(classname):
    def fail():
        raise SensorReadException('read failed')

    metadata = getattr(sensors, classname).METADATA
    sensor = SimpleNamespace(update=fail, slot=10, name=classname, METADATA=metadata)
    worker = SimpleNamespace(sensors=[sensor], sensors_user_av=Array('f', [1.0] * 120))

    SensorWorker.update_sensors(worker)

    cleared = {i for i, v in enumerate(worker.sensors_user_av) if math.isnan(v)}
    expected = set(range(10, 10 + metadata['count'])) | set(metadata.get('alias_slots', ()))
    assert cleared == expected
