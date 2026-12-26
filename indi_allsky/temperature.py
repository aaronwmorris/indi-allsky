import math
import time
from dataclasses import asdict
from dataclasses import dataclass


NO_CAMERA_TEMPERATURE = -273.15
COOLING_TOLERANCE = 0.5
COOLING_SETTLE_SECONDS = 5.0
COOLING_REASSERT_SECONDS = 60.0


class CoolingError(RuntimeError):
    pass


def database_temperature(value, preserve_zero=False):
    """Normalize stored temperatures while retaining the legacy zero rule."""
    if value is None or (not preserve_zero and not value):
        return None
    return float(value)


@dataclass(frozen=True)
class TemperatureReading:
    value: float
    label: str
    category: str

    def to_dict(self):
        return asdict(self)


def resolve_temperature(camera_temperature, script_temperature=None):
    """Return the temperature that images and dark masters are stored with.

    As in normal capture, the value of a configured script replaces the one
    from the camera.
    """
    for value, label, category in (
            (script_temperature, 'External temperature script', 'external'),
            (camera_temperature, 'Camera sensor', 'camera'),
    ):
        temperature = usable_temperature(value)
        if temperature is not None:
            return TemperatureReading(float(round(temperature, 3)), label, category)

    # Normal image processing stores the same value without a sensor, so its
    # nearest-temperature ordering selects the corresponding library layer.
    try:
        unsupported_temperature = float(camera_temperature)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(unsupported_temperature):
        return None
    return TemperatureReading(
        NO_CAMERA_TEMPERATURE,
        'No camera temperature sensor found',
        'unavailable',
    )


def usable_temperature(value):
    try:
        temperature = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(temperature) or temperature < -100.0 or temperature > 100.0:
        return None
    return temperature


def wait_for_cooling(
        read,
        target,
        sleep,
        progress,
        accept_within,
        timeout=1200.0,
        reassert=None,
):
    """Wait until the measured sensor temperature has settled at the target.

    The state of the INDI property is not used. Some drivers keep it Busy for
    as long as the cooler regulates. ``sleep`` must raise to cancel the wait.
    """
    deadline = time.monotonic() + timeout
    settled_since = None
    while True:
        value = usable_temperature(read())
        now = time.monotonic()
        if reassert is not None and value is not None and abs(value - target) >= 0.05:
            reassert()
            reassert = None
            settled_since = None
        if value is not None and abs(value - target) <= COOLING_TOLERANCE:
            if settled_since is None:
                settled_since = now
            settle_seconds = COOLING_SETTLE_SECONDS
            if reassert is not None:
                # A cooler with a wrong target drifts away within this time.
                settle_seconds = COOLING_REASSERT_SECONDS
            if now - settled_since >= settle_seconds:
                return value
        else:
            settled_since = None
        if now >= deadline:
            # Masters are stored with their measured temperature, so a cooler
            # that stops a little short of its target is still useful.
            if value is not None and abs(value - target) <= accept_within:
                return value
            raise CoolingError(
                'The camera cooler did not reach {0:g}°C within {1:g} minutes (sensor: {2:s}).'.format(
                    target,
                    timeout / 60.0,
                    'no reading' if value is None else '{0:0.1f}°C'.format(value),
                )
            )
        progress(value)
        sleep(min(1.0, deadline - now))


def master_capture_temperature(value, preserve_legacy_value=False):
    """Return a master-file temperature without breaking the original CLI.

    The legacy CLI and sensorless-camera matching use a finite unsupported-
    temperature sentinel (usually -273.15) in filenames and metadata. Retain
    that value only when its caller opts in explicitly.
    """
    temperature = usable_temperature(value)
    if temperature is not None:
        return temperature
    if not preserve_legacy_value:
        return None

    try:
        legacy_temperature = float(value)
    except (TypeError, ValueError):
        return None
    return legacy_temperature if math.isfinite(legacy_temperature) else None
