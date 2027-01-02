import logging
import math
import sys
import time
from multiprocessing import Array
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock

import pytest

from indi_allsky.sensor import SensorWorker
from indi_allsky import sensors_mapping

from tests.test_cloudiness_index import _allsky_sensor_controller, _config, _exec_source, _source_member


@pytest.mark.parametrize('config, enabled', [
    ({}, False),
    ({'TEMP_SENSOR': {}}, False),
    (_config(CLOUDINESS_INDEX_ENABLE=False), False),
    (_config(CLOUDINESS_INDEX_ENABLE=True), True),
])
def test_sensor_timestamp_allocation_follows_cloudiness_setting(config, enabled):
    controller, _, allocations = _allsky_sensor_controller(config)

    assert allocations == (['f', 'd'] if enabled else ['f'])
    if enabled:
        assert controller.sensors_user_read_time_av[:] == [0.0] * 110
    else:
        assert controller.sensors_user_read_time_av is None


@pytest.mark.parametrize('initial_enabled, reloaded_enabled', [
    (False, False), (False, True), (True, False), (True, True),
])
def test_reload_updates_shared_timestamp_array_before_workers_start(
        monkeypatch, initial_enabled, reloaded_enabled):
    controller, namespace, allocations = _allsky_sensor_controller(
        _config(CLOUDINESS_INDEX_ENABLE=initial_enabled))
    old_config = controller.config
    previous = controller.sensors_user_read_time_av
    if previous is not None:
        previous[10] = 100.0
    config = _config(CLOUDINESS_INDEX_ENABLE=reloaded_enabled)
    namespace['IndiAllSkyConfig'] = lambda: SimpleNamespace(
        config=config, config_level=1, config_id=42)
    clear_cloudiness = Mock()
    namespace['miscUpload'] = lambda *args: SimpleNamespace(mqtt_clear_cloudiness=clear_cloudiness)
    controller.upload_q = controller.night_av = None
    states = []
    controller._miscDb = SimpleNamespace(setState=lambda *args: states.append(args))
    controller.reload_handler()
    clear_cloudiness.assert_called_once_with(old_config)

    timestamps = controller.sensors_user_read_time_av
    assert (timestamps is not None) is reloaded_enabled
    assert allocations.count('d') == int(initial_enabled or reloaded_enabled)
    if initial_enabled and reloaded_enabled:
        assert timestamps is previous
    if not initial_enabled and reloaded_enabled:
        assert timestamps[:] == [0.0] * 110
    assert states == [('CONFIG_ID', 42)]

    class ImageWorker:
        def __init__(self, *args, sensors_user_read_time_av):
            self.sensors_user_read_time_av = sensors_user_read_time_av

        def start(self):
            pass

    image_module = ModuleType('indi_allsky.image')
    image_module.ImageWorker = ImageWorker
    monkeypatch.setitem(sys.modules, 'indi_allsky.image', image_module)
    monkeypatch.setattr(SensorWorker, 'start', lambda self: None)
    controller.image_worker = controller.sensor_worker = None
    controller.image_worker_idx = controller.sensor_worker_idx = 0
    controller.image_error_q = controller.image_q = controller.upload_q = None
    controller.sensor_q = controller.sensor_error_q = None
    controller.position_av = controller.exposure_av = controller.gain_av = controller.binning_av = None
    controller.sensors_temp_av = controller.night_av = controller.astro_av = None
    controller._startImageWorker()
    controller._startSensorWorker()

    assert controller.image_worker.sensors_user_read_time_av is timestamps
    assert controller.sensor_worker.sensors_user_read_time_av is timestamps
    if timestamps is not None:
        assert timestamps[:] == [0.0] * 110


@pytest.mark.parametrize('enabled', [False, True])
def test_sensor_poll_only_locks_and_tracks_freshness_when_enabled(monkeypatch, enabled):
    import indi_allsky.cloudiness_sensor as cloudiness_sensor_module

    class Sensor:
        slot = 10
        METADATA = {'count': 2}

        def update(self):
            return {'data': [10.0, -5.0]}

    class CountingSensorArray:
        def __init__(self):
            self.values = Array('f', [0.0] * 110)
            self.lock_count = 0

        def get_lock(self):
            self.lock_count += 1
            return self.values.get_lock()

        def __setitem__(self, index, value):
            self.values[index] = value

    controller, _, _ = _allsky_sensor_controller(_config(CLOUDINESS_INDEX_ENABLE=enabled))
    controller.sensors_user_av = values = CountingSensorArray()
    controller.sensor_worker = None
    controller.sensor_worker_idx = 0
    controller.sensor_q = controller.sensor_error_q = None
    controller.sensors_temp_av = controller.night_av = controller.astro_av = None
    monkeypatch.setattr(SensorWorker, 'start', lambda self: None)
    controller._startSensorWorker()
    # Exclude the intentional shared-array lock used to reset freshness on worker start.
    values.lock_count = 0
    worker = controller.sensor_worker
    worker.sensors = [Sensor()]
    monotonic = Mock(return_value=100.0)
    monkeypatch.setattr(cloudiness_sensor_module, 'time', SimpleNamespace(monotonic=monotonic))
    SensorWorker.update_sensors(worker)

    assert values.values[10:12] == [10.0, -5.0]
    assert values.lock_count == 1
    assert monotonic.call_count == int(enabled)
    timestamps = controller.sensors_user_read_time_av
    if enabled:
        assert timestamps[10] == 100.0
        assert timestamps[10] == timestamps[11]
        assert sensors_mapping.get_fresh_sensor_value(
            values.values[:], timestamps[:], 11, now=101.0) == -5.0
    else:
        assert timestamps is None



@pytest.mark.parametrize('bad_value', [
    'not-a-number',
    object(),
    float('nan'),
    float('inf'),
    -float('inf'),
])
@pytest.mark.parametrize('freshness_enabled', [False, True])
def test_malformed_sensor_reading_invalidates_values_and_freshness(bad_value, freshness_enabled, caplog):
    class Sensor:
        name = 'Malformed MLX sensor'
        slot = 10
        METADATA = {'count': 2, 'alias_slots': (105,)}

        def update(self):
            return {'data': (20.0, bad_value)}

    class HealthySensor:
        name = 'Healthy sensor'
        slot = 20
        METADATA = {'count': 2}

        def update(self):
            return {'data': (12.0, 13.0)}

    values = Array('f', [42.0] * 110)
    read_times = Array('d', [0.0] * 110) if freshness_enabled else None
    worker = SimpleNamespace(
        config=_config(),
        sensors=[Sensor(), HealthySensor()], sensors_user_av=values,
        sensors_user_read_time_av=read_times,
    )

    SensorWorker.update_sensors(worker)

    # Only the selected cloudiness channel is invalidated; unrelated sensor
    # readings and aliases retain their previous values.
    assert values[10] == 20.0
    if isinstance(bad_value, float) and math.isinf(bad_value):
        assert math.isinf(values[11])
    else:
        assert math.isnan(values[11])
    assert values[105] == 42.0
    if freshness_enabled:
        assert read_times[10] > 0.0
        assert read_times[11] == 0.0
        assert sensors_mapping.get_fresh_sensor_value(
            values[:], read_times[:], 11, now=time.monotonic()) is None

    # A malformed sensor must not prevent subsequent sensors from updating.
    assert values[20:22] == [12.0, 13.0]
    if freshness_enabled:
        assert read_times[20] > 0.0
        assert read_times[21] > 0.0


def test_sensor_restart_clears_read_validity_and_passes_shared_timestamps(monkeypatch):
    methods = [
        _source_member('allsky.py', 'IndiAllSky', '_configureSensorReadTimes'),
        _source_member('allsky.py', 'IndiAllSky', '_startSensorWorker'),
    ]
    namespace = {
        '__package__': 'indi_allsky', 'logger': logging.getLogger('test'), 'Array': Array,
    }
    _exec_source('allsky.py', methods, namespace)
    worker = SimpleNamespace(
        sensor_worker=None, sensor_worker_idx=0, config=_config(), sensor_q=None,
        sensor_error_q=None, sensors_temp_av=Array('f', [0.0] * 60),
        sensors_user_av=Array('f', [0.0] * 110), night_av=[0], astro_av=[],
        sensors_user_read_time_av=Array('d', [100.0] * 110),
        _recordWorkerRestart=lambda *args: None,
    )
    worker._configureSensorReadTimes = lambda reset=False: namespace['_configureSensorReadTimes'](worker, reset=reset)
    monkeypatch.setattr(SensorWorker, 'start', lambda self: None)
    namespace['_startSensorWorker'](worker)
    assert worker.sensors_user_read_time_av[:] == [0.0] * 110
    assert worker.sensor_worker.sensors_user_read_time_av is worker.sensors_user_read_time_av


def test_legacy_sensor_worker_call_does_not_require_timestamps():
    worker = SensorWorker(1, {}, None, None, None, None, None, None)
    assert worker.sensors_user_read_time_av is None



def test_malformed_non_cloudiness_channel_does_not_block_valid_channels():
    class Sensor:
        name = 'Ordinary sensor'
        slot = 20
        METADATA = {'count': 2}

        def update(self):
            return {'data': (12.5, 'not-a-number')}

    values = Array('f', [42.0] * 110)
    read_times = Array('d', [0.0] * 110)
    worker = SimpleNamespace(
        config=_config(CLOUDINESS_INDEX_ENABLE=False),
        sensors=[Sensor()], sensors_user_av=values,
        sensors_user_read_time_av=read_times,
    )

    SensorWorker.update_sensors(worker)

    assert values[20] == pytest.approx(12.5)
    assert values[21] != values[21]  # NaN
    assert read_times[20] > 0.0
    assert read_times[21] == 0.0

def test_sensor_read_time_recording_defaults_missing_channel_count_to_one():
    from indi_allsky.cloudiness_sensor import record_sensor_read_times

    read_times = Array('d', [0.0] * 4)
    sensor = SimpleNamespace(slot=2, METADATA={})

    record_sensor_read_times(read_times, sensor, (0,))

    assert read_times[2] > 0.0
    assert read_times[3] == 0.0
