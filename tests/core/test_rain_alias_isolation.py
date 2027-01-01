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


@pytest.mark.parametrize('error_type', [SensorReadException, OSError])
def test_gauge_failure_does_not_invalidate_fresh_cloud_sensor(error_type):
    def fail():
        raise error_type('gauge disconnected')

    cloud = SimpleNamespace(
        name='MLX', slot=10, METADATA={'count': 2},
        update=lambda: {'data': (20.0, -5.0)},
    )
    gauge = SimpleNamespace(
        name='Gauge', slot=20, METADATA=sensors.blinka_rain_sensor_wh_sp_rg.METADATA,
        update=fail,
    )
    worker = SimpleNamespace(
        sensors=[cloud, gauge], sensors_user_av=Array('f', [1.0] * 110),
        sensors_user_read_time_av=Array('d', [50.0] * 110),
    )

    SensorWorker.update_sensors(worker)

    assert list(worker.sensors_user_av[10:12]) == [20.0, -5.0]
    assert all(value > 0.0 for value in worker.sensors_user_read_time_av[10:12])
    assert all(math.isnan(value) for value in worker.sensors_user_av[20:22])
    assert list(worker.sensors_user_read_time_av[20:22]) == [0.0, 0.0]
    assert all(math.isnan(worker.sensors_user_av[index]) for index in gauge.METADATA['alias_slots'])


@pytest.mark.parametrize('failed', ['wind', 'gauge'])
@pytest.mark.parametrize('error_type', [SensorReadException, OSError])
def test_rain_wind_and_wet_detection_keep_independent_aliases(failed, error_type):
    from indi_allsky import constants

    def update(name, data):
        def read():
            if name == failed:
                raise error_type('read failed')
            return data
        return read

    devices = [
        SimpleNamespace(name='wet', slot=10, METADATA=sensors.blinka_rain_sensor_fc37.METADATA,
                        update=update('wet', {'rain': 1, 'data': (1,)})),
        SimpleNamespace(name='wind', slot=20, METADATA=sensors.blinka_wind_speed_sensor_wh_sp_ws01.METADATA,
                        update=update('wind', {'wind_speed': 2.5, 'data': (2.5,)})),
        SimpleNamespace(name='gauge', slot=30, METADATA=sensors.blinka_rain_sensor_wh_sp_rg.METADATA,
                        update=update('gauge', {'rain_rate': 0.3, 'rain_24h': 0.6, 'data': (0.3, 0.6)})),
    ]
    worker = SimpleNamespace(sensors=devices, sensors_user_av=Array('f', [0.0] * 120))

    SensorWorker.update_sensors(worker)

    assert worker.sensors_user_av[constants.SENSOR_USER_RAIN] == 1
    wind = worker.sensors_user_av[constants.SENSOR_USER_WIND_SPEED]
    rate = worker.sensors_user_av[constants.SENSOR_USER_RAIN_RATE]
    total = worker.sensors_user_av[constants.SENSOR_USER_RAIN_24H]
    if failed == 'wind':
        assert math.isnan(wind)
        assert (rate, total) == pytest.approx((0.3, 0.6))
    else:
        assert wind == pytest.approx(2.5)
        assert math.isnan(rate) and math.isnan(total)
