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
    'blinka_rain_sensor_wh_sp_rg',
])
@pytest.mark.parametrize('error_type', [SensorReadException, OSError])
def test_read_failure_only_clears_the_sensors_own_values(classname, error_type):
    def fail():
        raise error_type('read failed')

    metadata = getattr(sensors, classname).METADATA
    sensor = SimpleNamespace(update=fail, slot=10, name=classname, METADATA=metadata)
    worker = SimpleNamespace(sensors=[sensor], sensors_user_av=Array('f', [1.0] * 120))

    SensorWorker.update_sensors(worker)

    cleared = {i for i, v in enumerate(worker.sensors_user_av) if math.isnan(v)}
    expected = set(range(10, 10 + metadata['count'])) | set(metadata.get('alias_slots', ()))
    assert cleared == expected



def test_multiple_rain_gauges_keep_slots_separate_and_disable_global_aliases():
    from indi_allsky import constants

    first = SimpleNamespace(
        name='Gauge A',
        slot=20,
        METADATA={'count': 2, 'alias_slots': (constants.SENSOR_USER_RAIN_RATE, constants.SENSOR_USER_RAIN_24H)},
        update=lambda: {'rain_rate': 0.3, 'rain_24h': 0.6, 'data': (0.3, 0.6)},
    )
    second = SimpleNamespace(
        name='Gauge B',
        slot=30,
        METADATA={'count': 2, 'alias_slots': (constants.SENSOR_USER_RAIN_RATE, constants.SENSOR_USER_RAIN_24H)},
        update=lambda: {'rain_rate': 1.2, 'rain_24h': 2.4, 'data': (1.2, 2.4)},
    )
    worker = SimpleNamespace(sensors=[first, second], sensors_user_av=Array('f', [0.0] * 120))

    SensorWorker.update_sensors(worker)

    assert list(worker.sensors_user_av[20:22]) == pytest.approx([0.3, 0.6])
    assert list(worker.sensors_user_av[30:32]) == pytest.approx([1.2, 2.4])
    assert math.isnan(worker.sensors_user_av[constants.SENSOR_USER_RAIN_RATE])
    assert math.isnan(worker.sensors_user_av[constants.SENSOR_USER_RAIN_24H])
