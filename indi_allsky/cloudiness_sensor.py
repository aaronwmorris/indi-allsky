"""Adapter between the generic sensor worker and cloudiness freshness tracking.

This module contains the cloudiness-specific freshness bookkeeping required by
sensor acquisition. Generic sensor value mapping remains in sensor.py.
"""


import time


def record_sensor_read_times(read_times, sensor, valid_offsets):
    """Mark only successfully converted sensor channels as fresh.

    The caller must hold the sensor values lock. A zero timestamp invalidates
    malformed, unused or missing readings.
    """
    if read_times is None:
        return

    if isinstance(valid_offsets, int):
        valid_offsets = range(valid_offsets)
    valid_offsets = set(valid_offsets)
    read_time = time.monotonic()
    for offset in range(sensor.METADATA.get('count', 1)):
        index = sensor.slot + offset
        if 0 <= index < len(read_times):
            read_times[index] = read_time if offset in valid_offsets else 0.0


