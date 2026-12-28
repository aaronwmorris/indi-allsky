import math
from multiprocessing import Array
from types import SimpleNamespace

import pytest

from indi_allsky.devices import sensors
from indi_allsky.devices.exceptions import SensorReadException
from indi_allsky.sensor import SensorWorker
from indi_allsky import constants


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


@pytest.mark.parametrize('error_type', [None, SensorReadException, OSError])
def test_multiple_anemometers_keep_slots_separate_and_disable_global_alias(error_type):
    def first_update():
        if error_type is not None:
            raise error_type('read failed')
        return {'wind_speed': 2.0, 'data': (2.0,)}

    metadata = sensors.blinka_wind_speed_sensor_wh_sp_ws01.METADATA
    first = SimpleNamespace(name='Wind A', slot=20, METADATA=metadata, update=first_update)
    second = SimpleNamespace(name='Wind B', slot=30, METADATA=metadata,
                             update=lambda: {'wind_speed': 5.0, 'data': (5.0,)})
    worker = SimpleNamespace(sensors=[first, second], sensors_user_av=Array('f', [0.0] * 120))

    SensorWorker.update_sensors(worker)

    if error_type is None:
        assert worker.sensors_user_av[20] == pytest.approx(2.0)
    else:
        assert math.isnan(worker.sensors_user_av[20])
    assert worker.sensors_user_av[30] == pytest.approx(5.0)
    assert math.isnan(worker.sensors_user_av[constants.SENSOR_USER_WIND_SPEED])
