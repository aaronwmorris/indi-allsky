import time

from . import sensors_mapping


class CloudinessTracker:
    """Calculate per-camera cloudiness from a consistent, fresh sensor snapshot."""

    def __init__(self, config, sensor_values, sensor_read_times):
        self.config = config
        self.sensor_values = sensor_values
        self.sensor_read_times = sensor_read_times
        self.history = {}

    def _fresh_temperatures(self, indices):
        with self.sensor_values.get_lock():
            indices = tuple(
                index for index in indices
                if 0 <= index < len(self.sensor_values)
                and (self.sensor_read_times is None or index < len(self.sensor_read_times))
            )
            values = tuple(self.sensor_values[index] for index in indices)
            read_times = (
                tuple(self.sensor_read_times[index] for index in indices)
                if self.sensor_read_times is not None else None
            )

        now = time.monotonic()
        return {
            index: sensors_mapping.get_fresh_sensor_value(values, read_times, offset, now=now)
            for offset, index in enumerate(indices)
        }

    def calculate(self, camera_id):
        settings = self.config.get('TEMP_SENSOR', {})
        if not settings.get('CLOUDINESS_INDEX_ENABLE', False):
            return None

        indices = sensors_mapping.resolve_cloudiness_sensor_indices(self.config)
        # With no resolved channels, take an empty snapshot and clear smoothing history below.
        readings = self._fresh_temperatures(indices or ())
        if indices is None:
            raw_index = None
        else:
            sky_index, ground_index = indices
            raw_index = sensors_mapping.calculate_cloudiness_from_temperatures(
                self.config, readings.get(sky_index), readings.get(ground_index))

        if not settings.get('CLOUDINESS_INDEX_SMOOTHING', False):
            self.history.pop(camera_id, None)
            return raw_index

        history = self.history.setdefault(camera_id, [])
        if raw_index is None:
            history.clear()
            return None

        result = sensors_mapping.apply_cloudiness_smoothing(raw_index, history)
        history.append(raw_index)
        del history[:-3]
        return result
