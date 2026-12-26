import time

from . import sensors_mapping


class CloudinessTracker:
    """Track sensor freshness and smoothing for each camera's cloudiness index."""

    def __init__(self, config, sensor_values, sensor_read_times):
        """Keep shared sensor buffers and per-camera smoothing history together.

        Sensor values are read from the worker's shared arrays; timestamps let the
        calculation reject readings that stopped updating while a device was offline.
        """
        self.config = config
        self.sensor_values = sensor_values
        self.sensor_read_times = sensor_read_times
        self.history = {}

    def _snapshot_fresh_temperatures(self, indices):
        """Snapshot readings and read times together, marking stale values unavailable."""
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
        """Calculate one camera's index, or return None when inputs are unavailable.

        Smoothing is kept per camera so one camera's readings cannot influence
        another's result. Missing channels clear that camera's history rather than
        allowing old values to make a stale result look current.
        """
        settings = self.config.get('TEMP_SENSOR', {})
        if not settings.get('CLOUDINESS_INDEX_ENABLE', False):
            return None

        resolved_indices = sensors_mapping.resolve_cloudiness_sensor_indices(self.config)
        # With no resolved channels, take an empty snapshot and clear smoothing history below.
        readings_by_index = self._snapshot_fresh_temperatures(resolved_indices or ())
        if resolved_indices is None:
            raw_index = None
        else:
            sky_index, ground_index = resolved_indices
            raw_index = sensors_mapping.calculate_cloudiness_from_temperatures(
                self.config, readings_by_index.get(sky_index), readings_by_index.get(ground_index))

        if not settings.get('CLOUDINESS_INDEX_SMOOTHING', False):
            self.history.pop(camera_id, None)
            return raw_index

        history = self.history.setdefault(camera_id, [])
        if raw_index is None:
            history.clear()
            return None

        result = sensors_mapping.apply_cloudiness_smoothing(raw_index, history)
        history.append(raw_index)
        history[:] = history[-3:]
        return result
