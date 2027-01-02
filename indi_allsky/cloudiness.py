"""Cloudiness-index calculation, sensor selection and temporal tracking."""

import logging
import math
import time
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Dict

from . import constants
from .sensor_slots import SENSOR_DEFAULTS, sensor_slot_index
from .cloudiness_constants import (
    CLOUDINESS_SENSOR_MAX_AGE_SECONDS, CLOUDINESS_CALIBRATION_MIN_SPAN_C,
    CLOUDINESS_STAR_MINIMUM_COUNT, CLOUDINESS_MAX_STAR_MINIMUM_COUNT,
    CLOUDINESS_SMOOTHING_HISTORY_LENGTH,
    CLOUDINESS_SMOOTHING_CURRENT_WEIGHT, CLOUDINESS_SMOOTHING_HISTORY_WEIGHT,
    CLOUDINESS_DEFAULT_TEMP_UNIT, CLOUDINESS_DEFAULT_COEFFICIENT,
    CLOUDINESS_DEFAULT_OFFSET_C, CLOUDINESS_DEFAULT_STARS_WEIGHT,
    CLOUDINESS_MIN_COEFFICIENT, CLOUDINESS_MAX_COEFFICIENT, CLOUDINESS_MAX_OFFSET_C,
    CLOUDINESS_INDEX_MIN, CLOUDINESS_INDEX_MAX,
    CLOUDINESS_STARS_WEIGHT_MIN, CLOUDINESS_STARS_WEIGHT_MAX,
    CLOUDINESS_STARS_MIN_SUN_ALTITUDE, CLOUDINESS_STARS_MIN_MOON_ALTITUDE,
)

logger = logging.getLogger('indi_allsky')


# labels used by the MLX90614/90615/90640 family to identify sky vs ambient readings
CLOUD_SKY_TEMP_LABEL = 'Sky Temperature'


def _get_cloudiness_temperature_offsets(classname, temperature_label):
    """Find temperature readings by their driver metadata label, not slot number.

    Multi-reading sensors can expose sky and ambient temperatures in different
    positions, so the label is the stable way to identify the intended channel.
    """
    from .devices import sensors as indi_allsky_sensors

    try:
        metadata = getattr(indi_allsky_sensors, classname).METADATA
    except AttributeError:
        return ()

    return tuple(
        offset for offset, (sensor_type, label) in enumerate(zip(
            metadata.get('types', ()), metadata.get('labels', ())))
        if sensor_type == constants.SENSOR_TEMPERATURE and label == temperature_label
    )


def get_cloudiness_ground_sensor_offsets(classname):
    """Return ambient-temperature offsets for supported multi-reading drivers.

    Restricting this lookup to known driver families avoids interpreting unrelated
    sensor labels as the ground reference for the cloudiness calculation.
    """
    if not isinstance(classname, str) or not classname.startswith(('blinka_', 'cpads_', 'kernel_')):
        return ()

    return _get_cloudiness_temperature_offsets(classname, constants.CLOUD_AMBIENT_TEMP_LABEL)


def get_fresh_sensor_value(values, read_times, index, now=None, max_age=CLOUDINESS_SENSOR_MAX_AGE_SECONDS):
    """Return a finite reading only when its recorded update is recent enough.

    Missing timestamps, invalid values and readings older than max_age are treated as
    unavailable; zero remains a valid sensor value when it has a fresh timestamp.
    The default 60-second age limit is a stale-data safeguard, not a polling interval.
    """
    if read_times is None:
        return None

    if now is None:
        now = time.monotonic()

    try:
        if not isinstance(index, int) or index < 0 or index >= len(values):
            return None
        read_time = read_times[index]
        value = values[index]
        if not math.isfinite(read_time) or read_time <= 0.0 or not 0.0 <= now - read_time <= max_age:
            return None
        if not math.isfinite(value):
            return None
    except (IndexError, TypeError, OverflowError):
        return None

    return value


def _display_temperature_to_celsius(value: float, temp_display: str) -> float:
    """Convert a configured reference temperature to Celsius for comparison.

    The calibration equation uses temperature differences, so normalizing all
    references first keeps Celsius, Fahrenheit and Kelvin settings consistent.
    """
    if temp_display == 'f':
        return (value - 32.0) * 5.0 / 9.0

    if temp_display == 'k':
        return value - 273.15

    return value


@dataclass(frozen=True)
class CloudinessCalibration:
    """Raw paired reference temperatures and the unit in which they were recorded.

    These values are installation-specific empirical anchors. They are not
    physical corrections and are never changed by live tuning.
    """
    clear_sky_temp: Any
    cloudy_sky_temp: Any
    clear_ground_temp: Any
    cloudy_ground_temp: Any
    temp_unit: str = CLOUDINESS_DEFAULT_TEMP_UNIT

    def normalized_deltas(self):
        """Return the clear delta and calibration span in Celsius, or None.

        The clear-sky and cloudy-sky ground-to-sky differences must be separated
        by more than 2 C. A smaller span makes the resulting index too sensitive
        to ordinary sensor noise and small temperature variations.
        """
        try:
            references = tuple(_display_temperature_to_celsius(float(value), self.temp_unit)
                               for value in (self.clear_sky_temp, self.cloudy_sky_temp,
                                             self.clear_ground_temp, self.cloudy_ground_temp))
        except (TypeError, ValueError, OverflowError):
            return None

        if not all(math.isfinite(value) for value in references):
            return None

        clear_sky_c, cloudy_sky_c, clear_ground_c, cloudy_ground_c = references
        clear_delta = clear_ground_c - clear_sky_c
        cloudy_delta = cloudy_ground_c - cloudy_sky_c
        span = clear_delta - cloudy_delta
        if not math.isfinite(span) or span <= CLOUDINESS_CALIBRATION_MIN_SPAN_C:
            return None

        return clear_delta, span


def _normalize_cloudiness_calibration(
    clear_sky_temp, cloudy_sky_temp,
    clear_ground_temp, cloudy_ground_temp,
    temp_unit=CLOUDINESS_DEFAULT_TEMP_UNIT,
):
    """Return normalized calibration deltas without applying live tuning."""
    return CloudinessCalibration(
        clear_sky_temp, cloudy_sky_temp, clear_ground_temp, cloudy_ground_temp,
        temp_unit=temp_unit,
    ).normalized_deltas()


def validate_cloudiness_calibration(
    clear_sky_temp, cloudy_sky_temp,
    clear_ground_temp, cloudy_ground_temp,
    temp_unit=CLOUDINESS_DEFAULT_TEMP_UNIT,
):
    """Check that raw references form a usable, finite calibration."""
    return _normalize_cloudiness_calibration(
        clear_sky_temp, cloudy_sky_temp, clear_ground_temp, cloudy_ground_temp,
        temp_unit=temp_unit) is not None



def is_valid_cloudiness_temperature(value):
    """Return whether a form temperature is a finite numeric value."""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value)
    except (TypeError, OverflowError):
        return False


def is_valid_cloudiness_coefficient(value):
    """Validate the empirical live-difference coefficient independently of Flask."""
    return (is_valid_cloudiness_temperature(value)
            and CLOUDINESS_MIN_COEFFICIENT <= value <= CLOUDINESS_MAX_COEFFICIENT)


def is_valid_cloudiness_offset(value):
    """Validate the empirical live-difference offset independently of Flask."""
    return is_valid_cloudiness_temperature(value) and abs(value) <= CLOUDINESS_MAX_OFFSET_C


def is_valid_cloudiness_star_minimum_count(value):
    """Return whether the star-count floor is an integer in its supported range."""
    return (isinstance(value, int) and not isinstance(value, bool)
            and 1 <= value <= CLOUDINESS_MAX_STAR_MINIMUM_COUNT)


def is_valid_cloudiness_star_weight(value):
    """Return whether the night-time star contribution is a finite value in [0, 1]."""
    return (is_valid_cloudiness_temperature(value)
            and CLOUDINESS_STARS_WEIGHT_MIN <= value <= CLOUDINESS_STARS_WEIGHT_MAX)


def normalize_cloudiness_star_reference(reference, minimum_count=CLOUDINESS_STAR_MINIMUM_COUNT):
    """Validate and normalize one or per-camera clear-night reference count.

    Return an integer for a shared reference, or a dictionary with string camera
    IDs for camera-specific references. Raise ValueError for invalid input.
    """
    if not is_valid_cloudiness_star_minimum_count(minimum_count):
        raise ValueError('Minimum star count floor must be between 1 and 1000')

    if isinstance(reference, dict):
        if not reference:
            raise ValueError('Enter at least one camera-specific clear-night reference')
        normalized = {}
        for camera_id, count in reference.items():
            if not str(camera_id).isdigit():
                raise ValueError('Camera-specific reference keys must be numeric camera IDs')
            if (isinstance(count, bool) or not isinstance(count, int)
                    or count <= minimum_count):
                raise ValueError(
                    'Each clear-night reference must be greater than the minimum star count floor'
                )
            normalized[str(camera_id)] = count
        return normalized

    if reference in (None, 0):
        raise ValueError(
            'Enter a non-zero clear-night star count when star-count cloudiness is enabled; '
            'use the MLX source alone by disabling star-count cloudiness'
        )
    if isinstance(reference, bool) or not isinstance(reference, int) or reference <= minimum_count:
        raise ValueError('Clear-night reference count must be greater than the minimum star count floor')
    return reference


def get_enabled_mlx_choices(form):
    """Return the detected MLX sensors, or none when the MLX source is switched off."""
    if not getattr(getattr(form, 'TEMP_SENSOR__CLOUDINESS_INDEX_MLX_ENABLE', None), 'data', True):
        return ()
    cloud_sensor_field = getattr(form, 'TEMP_SENSOR__CLOUDINESS_INDEX_SENSOR', None)
    return getattr(cloud_sensor_field, 'choices', {}).get('MLX Cloudiness Sensors', ())


def is_star_only_cloudiness(config):
    """Return whether cloudiness is configured with stars as its only source."""
    settings = config.get('TEMP_SENSOR', {})
    if not settings.get('CLOUDINESS_INDEX_ENABLE', False):
        return False
    if not settings.get('CLOUDINESS_INDEX_STARS_ENABLE', False):
        return False
    if not settings.get('CLOUDINESS_INDEX_MLX_ENABLE', True):
        return True

    # A configured MLX sensor that cannot be resolved is a configuration error.
    # Do not report it as star-only, which would hide the missing daytime value.
    return not any(
        settings.get('{0:s}_CLASSNAME'.format(letter)) in constants.CLOUD_SENSOR_CLASSNAMES
        for letter in SENSOR_DEFAULTS
    )



def format_cloudiness_index_label(value, is_night, config):
    """Format the cloudiness value for an image label.

    Star-count-only installations cannot produce a daytime estimate. Keep
    that presentation rule here with the cloudiness source-selection logic.
    """
    if not is_night and is_star_only_cloudiness(config):
        return 'Night-time only'

    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 'N/A'

    try:
        if not math.isfinite(value):
            return 'N/A'
    except OverflowError:
        return 'N/A'

    return '{0:0.0f}'.format(value)


def resolve_cloudiness_sensor_indices(config):
    """Resolve sky and ground channel indices, caching by sensor configuration.

    The cache key includes the configured sensor classes and slots, the selected
    MLX sensor, and the ground-reference selection settings. Changes to any of
    these selections therefore produce a separate cached result. The caller is
    responsible for reading the channels and checking freshness.
    """
    settings = config.get('TEMP_SENSOR', {})
    if (not settings.get('CLOUDINESS_INDEX_ENABLE', False)
            or not settings.get('CLOUDINESS_INDEX_MLX_ENABLE', True)):
        return None

    configured_sensors = tuple(
        (str(settings.get('{0:s}_CLASSNAME'.format(letter), defaults['CLASSNAME'])),
         str(settings.get('{0:s}_USER_VAR_SLOT'.format(letter), defaults['USER_VAR_SLOT'])))
        for letter, defaults in SENSOR_DEFAULTS.items()
    )
    return _resolve_cloudiness_sensor_indices(
        configured_sensors, settings.get('CLOUDINESS_INDEX_SENSOR', ''),
        bool(settings.get('CLOUDINESS_INDEX_USE_GROUND_SENSOR', False)),
        str(settings.get('CLOUDINESS_INDEX_GROUND_SENSOR', '')),
    )


@lru_cache(maxsize=32)
def _resolve_cloudiness_sensor_indices(configured_sensors, selected_slot,
                                      use_ground_sensor, selected_ground_slot):
    candidates = []
    for classname, user_var_slot in configured_sensors:
        if classname not in constants.CLOUD_SENSOR_CLASSNAMES:
            continue
        try:
            base_index = sensor_slot_index(user_var_slot)
        except (KeyError, TypeError):
            continue
        sky_offsets = _get_cloudiness_temperature_offsets(classname, CLOUD_SKY_TEMP_LABEL)
        if not sky_offsets:
            continue
        ambient_offsets = get_cloudiness_ground_sensor_offsets(classname)
        candidates.append((
            user_var_slot, base_index + sky_offsets[0],
            base_index + ambient_offsets[0] if ambient_offsets else None,
        ))

    if selected_slot:
        candidates = [candidate for candidate in candidates if candidate[0] == selected_slot]
    if len(candidates) != 1:
        if candidates:
            logger.error('Select one MLX cloud sensor when multiple supported sensors are configured')
        return None

    _, sky_index, ambient_index = candidates[0]
    if use_ground_sensor or ambient_index is None:
        try:
            ground_index = sensor_slot_index(selected_ground_slot)
        except (KeyError, TypeError):
            ground_index = None
    else:
        ground_index = ambient_index
    if ground_index is None:
        logger.error('Select a ground temperature sensor for this cloudiness index')
        return None
    if ground_index == sky_index:
        logger.error('The cloudiness ambient reference cannot be the selected sky-temperature channel')
        return None

    if use_ground_sensor or ambient_index is None:
        ground_indices = set()
        for classname, user_var_slot in configured_sensors:
            try:
                base_index = sensor_slot_index(user_var_slot)
            except (KeyError, TypeError):
                continue
            for offset in get_cloudiness_ground_sensor_offsets(classname):
                ground_indices.add(base_index + offset)
        if ground_index not in ground_indices:
            logger.error('Cloudiness requires a configured hardware ambient temperature sensor; '
                         'cached/API and sky-temperature readings are not supported')
            return None

    return sky_index, ground_index


def calculate_cloudiness_from_temperatures(config: Dict[str, Any], sky_temp, ground_temp) -> Any:
    """
    Derive a 0-100 local cloudiness index from sky and ground temperatures.

    Physical basis
    --------------
    Under a clear sky the 8-14 micron atmospheric window lets
    a zenith-pointed IR sensor see through to the cold effective sky
    temperature, so its reading falls well below the ambient air temperature
    (low atmospheric emissivity - Staley & Jurica, 1972, J. Appl. Meteorol.,
    11(2), 349-356, "Effective atmospheric emissivity under clear skies").
    Cloud closes that window; clouds radiate close to a blackbody near
    ambient temperature (emissivity approaching 1 - Mendoza et al., 2017,
    Atmos. Environ., 155, 174-188), so the sky reading converges toward
    ambient as cloud cover increases. That is why the cloudiness index here is a
    linear scaling between local clear-sky and overcast ground-to-sky
    temperature-difference references. This is an empirical, installation-specific cloudiness index,
    not a measured sky fraction. A narrow-field IR thermometer cannot
    distinguish all cloud types or measure coverage outside its field of view.

    Equation (all temperatures in Celsius)::

        index = clamp(0, 100,
                      (D_clear - D_live) / (D_clear - D_cloudy) * 100)

        D_clear  = T_ground_clear - T_sky_clear
        D_cloudy = T_ground_cloudy - T_sky_cloudy
        D_live   = (T_ground_live - T_sky_live) * coefficient - offset

    Calibration and units
    ---------------------
    The two references contain paired sky and ground readings from this
    installation under known clear and overcast conditions. When no ground
    sensor is selected, the paired ambient output of an MLX90614/90615 is used.
    Their unit is declared explicitly via CLOUDINESS_INDEX_TEMP_UNIT rather
    than assumed to match TEMP_DISPLAY.

    Coefficient
    -----------
    The coefficient scales the live ground-to-sky temperature difference
    (default 1.0). Calibration references remain unchanged.

    Offset
    ------
    The offset applies a fixed adjustment in Celsius to the live
    ground-to-sky temperature difference (default 0.0). Calibration references
    remain unchanged. A positive offset biases the index towards cloudy; a
    negative offset biases it towards clear.

    Invalid or unavailable data
    ---------------------------
    Inputs are sensor readings in the configured display unit; the caller checks
    their freshness. Returns ``None`` when disabled or readings or calibration
    are invalid.
    """
    temp_sensor_cfg = config.get('TEMP_SENSOR', {})

    if not temp_sensor_cfg.get('CLOUDINESS_INDEX_ENABLE', False):
        return None

    if sky_temp is None or ground_temp is None:
        return None

    temp_display = config.get('TEMP_DISPLAY', 'c')
    ref_unit = temp_sensor_cfg.get('CLOUDINESS_INDEX_TEMP_UNIT', CLOUDINESS_DEFAULT_TEMP_UNIT)

    try:
        coefficient = float(temp_sensor_cfg.get('CLOUDINESS_INDEX_COEFFICIENT', CLOUDINESS_DEFAULT_COEFFICIENT))
        offset = float(temp_sensor_cfg.get('CLOUDINESS_INDEX_OFFSET', CLOUDINESS_DEFAULT_OFFSET_C))
    except (TypeError, ValueError, OverflowError):
        logger.error('Live difference scaling or offset is invalid')
        return None

    if (not math.isfinite(coefficient) or not CLOUDINESS_MIN_COEFFICIENT <= coefficient <= CLOUDINESS_MAX_COEFFICIENT
            or not math.isfinite(offset) or abs(offset) > CLOUDINESS_MAX_OFFSET_C):
        return None

    try:
        calibration = CloudinessCalibration(
            temp_sensor_cfg['CLOUDINESS_INDEX_CLEAR_TEMP'],
            temp_sensor_cfg['CLOUDINESS_INDEX_CLOUDY_TEMP'],
            temp_sensor_cfg['CLOUDINESS_INDEX_CLEAR_GROUND_TEMP'],
            temp_sensor_cfg['CLOUDINESS_INDEX_CLOUDY_GROUND_TEMP'],
            temp_unit=ref_unit,
        )
        normalized_calibration = calibration.normalized_deltas()
        sky_temp_c = _display_temperature_to_celsius(float(sky_temp), temp_display)
        ground_temp_c = _display_temperature_to_celsius(float(ground_temp), temp_display)
    except (KeyError, TypeError, ValueError, OverflowError):
        logger.error('Cloud calibration or live sensor readings are invalid')
        return None

    if not all(math.isfinite(value) for value in (sky_temp_c, ground_temp_c)):
        return None

    if normalized_calibration is None:
        logger.error('Calculated delta between cloudy and clear references is insufficient; '
                     'the ground-to-sky temperature difference under clear skies must be more than '
                     '{0:g} C greater than under cloudy skies. '
                     'If these readings are correct, the sensor may be having problems.'.format(CLOUDINESS_CALIBRATION_MIN_SPAN_C))
        return None

    clear_reference_delta, calibration_span = normalized_calibration
    live_delta = (ground_temp_c - sky_temp_c) * coefficient - offset

    cloudiness_index = ((clear_reference_delta - live_delta) / calibration_span) * CLOUDINESS_INDEX_MAX
    if not math.isfinite(cloudiness_index):
        return None
    return max(CLOUDINESS_INDEX_MIN, min(CLOUDINESS_INDEX_MAX, cloudiness_index))



def calculate_cloudiness_from_star_count(
        star_count, clear_count, minimum_count=CLOUDINESS_STAR_MINIMUM_COUNT, detection_success=None):
    """Estimate night-time cloudiness from a calibrated clear-sky star count.

    Successful zero-star detections are valid and map to the overcast floor.
    Failed detections are unavailable because they may indicate an obstructed
    optical path. Positive counts below the configured floor use the floor value.
    The calibrated clear-sky count maps to 0 and the floor maps to 100.
    """
    # Older callers may omit the status flag; the image pipeline always supplies it.
    # An empty result is treated as unreliable by the image detector.
    if detection_success is None:
        detection_success = star_count is not None
    if not detection_success:
        return None
    if isinstance(star_count, bool) or not isinstance(star_count, int):
        return None
    if isinstance(minimum_count, bool) or not isinstance(minimum_count, int):
        return None
    if isinstance(clear_count, bool) or not isinstance(clear_count, int):
        return None
    if minimum_count < 1 or clear_count <= minimum_count or star_count < 0:
        return None
    # Low counts, including a successful zero-star detection, map to the
    # overcast endpoint rather than being treated as missing data.
    star_count = max(star_count, minimum_count)

    index = CLOUDINESS_INDEX_MAX * (clear_count - star_count) / (clear_count - minimum_count)
    if not math.isfinite(index):
        return None
    return max(CLOUDINESS_INDEX_MIN, min(CLOUDINESS_INDEX_MAX, index))


def combine_cloudiness_indices(mlx_index, star_index, is_night, star_weight=CLOUDINESS_DEFAULT_STARS_WEIGHT):
    """Use MLX alone by day; blend valid night sources using configured weight."""
    if not is_night:
        return mlx_index

    available = [
        value for value in (mlx_index, star_index)
        if isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    ]
    if not available:
        return None
    if len(available) == 1:
        return available[0]
    try:
        weight = float(star_weight)
    except (TypeError, ValueError, OverflowError):
        weight = CLOUDINESS_DEFAULT_STARS_WEIGHT
    if not math.isfinite(weight) or not CLOUDINESS_STARS_WEIGHT_MIN <= weight <= CLOUDINESS_STARS_WEIGHT_MAX:
        weight = CLOUDINESS_DEFAULT_STARS_WEIGHT
    return (mlx_index * (1.0 - weight)) + (star_index * weight)


def apply_cloudiness_smoothing(cloudiness_index, history):
    """Apply temporal smoothing to the current raw cloudiness index.

    Weight the current raw index by 80% and the mean of up to three preceding
    valid raw indices by 20%. This keeps the latest measurement dominant while
    damping short-term fluctuations. History contains raw values, never smoothed
    results, so the result is not recursively filtered. Leave None or no-history
    values unchanged.
    Ignore non-numeric, boolean and non-finite values in the three-entry history window.
    """
    if cloudiness_index is None or not history:
        return cloudiness_index
    recent = history[-CLOUDINESS_SMOOTHING_HISTORY_LENGTH:]
    previous = [
        value for value in recent
        if isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    ]
    if len(previous) != len(recent):
        logger.warning('Ignoring invalid cloudiness history values')
    if not previous:
        return cloudiness_index
    return (CLOUDINESS_SMOOTHING_CURRENT_WEIGHT * cloudiness_index
            + CLOUDINESS_SMOOTHING_HISTORY_WEIGHT * (sum(previous) / len(previous)))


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
        self.sensor_indices = {}
        self.source_modes = {}
        self.calibration_signatures = {}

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
            index: get_fresh_sensor_value(values, read_times, offset, now=now)
            for offset, index in enumerate(indices)
        }

    def _resolve_sources(self, camera_id, settings):
        """Resolve sensor channels and reset history when calibration changes."""
        resolved_indices = resolve_cloudiness_sensor_indices(self.config)
        if self.sensor_indices.get(camera_id) != resolved_indices:
            self.history.pop(camera_id, None)
            self.source_modes.pop(camera_id, None)
            self.sensor_indices[camera_id] = resolved_indices

        clear_counts = settings.get('CLOUDINESS_INDEX_STARS_CLEAR_COUNT', {})
        if isinstance(clear_counts, dict):
            clear_star_reference = clear_counts.get(str(camera_id), clear_counts.get(camera_id))
        else:
            clear_star_reference = clear_counts

        calibration_signature = (
            settings.get('CLOUDINESS_INDEX_CLEAR_TEMP'),
            settings.get('CLOUDINESS_INDEX_CLOUDY_TEMP'),
            settings.get('CLOUDINESS_INDEX_CLEAR_GROUND_TEMP'),
            settings.get('CLOUDINESS_INDEX_CLOUDY_GROUND_TEMP'),
            settings.get('CLOUDINESS_INDEX_TEMP_UNIT', CLOUDINESS_DEFAULT_TEMP_UNIT),
            settings.get('CLOUDINESS_INDEX_COEFFICIENT', CLOUDINESS_DEFAULT_COEFFICIENT),
            settings.get('CLOUDINESS_INDEX_OFFSET', CLOUDINESS_DEFAULT_OFFSET_C),
            bool(settings.get('CLOUDINESS_INDEX_STARS_ENABLE', False)),
            clear_star_reference,
            settings.get('CLOUDINESS_INDEX_STARS_MIN_COUNT', CLOUDINESS_STAR_MINIMUM_COUNT),
            settings.get('CLOUDINESS_INDEX_STARS_WEIGHT', CLOUDINESS_DEFAULT_STARS_WEIGHT),
        )
        if self.calibration_signatures.get(camera_id) != calibration_signature:
            self.history.pop(camera_id, None)
            self.source_modes.pop(camera_id, None)
            self.calibration_signatures[camera_id] = calibration_signature

        return resolved_indices, clear_star_reference

    @staticmethod
    def _calculate_star_index(settings, clear_star_reference, star_count, is_night,
                              star_detection_success, sun_altitude, moon_altitude):
        """Calculate the night-only camera source when its observing conditions are valid.

        Star counts are used only when the Sun is at least 12 degrees below
        the horizon (nautical twilight or darker) and the Moon is below the
        horizon. The -12 degree threshold may be tightened to -18 degrees
        (astronomical night) if brighter twilight still affects reliability.
        """
        try:
            stars_are_reliable = (
                all(not isinstance(value, bool) and math.isfinite(value)
                    for value in (sun_altitude, moon_altitude))
                and sun_altitude <= CLOUDINESS_STARS_MIN_SUN_ALTITUDE
                and moon_altitude < CLOUDINESS_STARS_MIN_MOON_ALTITUDE
            )
        except (TypeError, ValueError, OverflowError):
            stars_are_reliable = False
        if (not settings.get('CLOUDINESS_INDEX_STARS_ENABLE', False)
                or not is_night or not stars_are_reliable or star_count is None):
            return None

        return calculate_cloudiness_from_star_count(
            star_count,
            clear_star_reference,
            settings.get('CLOUDINESS_INDEX_STARS_MIN_COUNT', CLOUDINESS_STAR_MINIMUM_COUNT),
            detection_success=star_detection_success,
        )

    def _calculate_mlx_index(self, resolved_indices):
        """Calculate the MLX source from one fresh snapshot of its selected channels."""
        readings_by_index = self._snapshot_fresh_temperatures(resolved_indices or ())
        if resolved_indices is None:
            return None

        sky_index, ground_index = resolved_indices
        return calculate_cloudiness_from_temperatures(
            self.config, readings_by_index.get(sky_index), readings_by_index.get(ground_index))

    def _update_history(self, camera_id, raw_index, mlx_index, star_index, is_night):
        """Apply per-camera smoothing and keep history aligned with active sources."""
        if not self.config.get('TEMP_SENSOR', {}).get('CLOUDINESS_INDEX_SMOOTHING', False):
            self.history.pop(camera_id, None)
            self.source_modes.pop(camera_id, None)
            return raw_index

        history = self.history.setdefault(camera_id, [])
        if raw_index is None:
            history.clear()
            self.source_modes.pop(camera_id, None)
            return None

        valid_mlx = (isinstance(mlx_index, (int, float)) and not isinstance(mlx_index, bool)
                     and math.isfinite(mlx_index))
        valid_stars = (isinstance(star_index, (int, float)) and not isinstance(star_index, bool)
                       and math.isfinite(star_index))
        source_mode = (('mlx',) if valid_mlx else ()) if not is_night else tuple(
            name for name, valid in (('mlx', valid_mlx), ('stars', valid_stars)) if valid
        )
        if self.source_modes.get(camera_id) != source_mode:
            history.clear()
            self.source_modes[camera_id] = source_mode

        result = apply_cloudiness_smoothing(raw_index, history)
        history.append(raw_index)
        history[:] = history[-CLOUDINESS_SMOOTHING_HISTORY_LENGTH:]
        return result

    def calculate(self, camera_id, star_count=None, is_night=False, star_detection_success=None,
                  sun_altitude=None, moon_altitude=None):
        """Calculate one camera's index, or return None when inputs are unavailable.

        Source resolution, provider calculations and per-camera history updates are
        kept separate so each step can be tested without changing the public API.
        """
        settings = self.config.get('TEMP_SENSOR', {})
        if not settings.get('CLOUDINESS_INDEX_ENABLE', False):
            self.history.pop(camera_id, None)
            self.sensor_indices.pop(camera_id, None)
            self.source_modes.pop(camera_id, None)
            self.calibration_signatures.pop(camera_id, None)
            return None

        resolved_indices, clear_star_reference = self._resolve_sources(camera_id, settings)
        star_index = self._calculate_star_index(
            settings, clear_star_reference, star_count, is_night,
            star_detection_success, sun_altitude, moon_altitude,
        )
        mlx_index = self._calculate_mlx_index(resolved_indices)
        raw_index = combine_cloudiness_indices(
            mlx_index, star_index, is_night,
            star_weight=settings.get('CLOUDINESS_INDEX_STARS_WEIGHT', CLOUDINESS_DEFAULT_STARS_WEIGHT),
        )
        return self._update_history(camera_id, raw_index, mlx_index, star_index, is_night)
