"""
Sensor Mapping Helper for indi-allsky.
Dynamically resolves configured sensor slots into named dictionary entries based on system configuration and sensor metadata.
"""
import logging
import math
import time
from typing import Dict, Any, List
from datetime import datetime
from functools import lru_cache
from . import constants

logger = logging.getLogger('indi_allsky')


# Default fixed slot definitions for slots 0-9
DEFAULT_FIXED_SLOTS: List[Dict[str, Any]] = [
    {"key": "camera_temp", "slot": 0, "name": "Camera Temperature", "unit": "°C", "device_class": "temperature"},
    {"key": "dew_heater_level", "slot": 1, "name": "Dew Heater Output", "unit": "%", "device_class": "power_factor"},
    {"key": "dew_point", "slot": 2, "name": "Dew Point", "unit": "°C", "device_class": "temperature"},
    {"key": "frost_point", "slot": 3, "name": "Frost Point", "unit": "°C", "device_class": "temperature"},
    {"key": "fan_level", "slot": 4, "name": "Fan Speed Level", "unit": "%", "device_class": "power_factor"},
    {"key": "heat_index", "slot": 5, "name": "Heat Index", "unit": "°C", "device_class": "temperature"},
    {"key": "wind_direction", "slot": 6, "name": "Wind Direction", "unit": "°", "device_class": "wind_direction"},
    {"key": "device_sqm", "slot": 7, "name": "Device SQM Magnitude", "unit": "mag/arcsec²", "device_class": None},
    {"key": "camera_sqm", "slot": 8, "name": "Camera SQM Magnitude", "unit": "mag/arcsec²", "device_class": None},
    {"key": "camera_sqm_adu", "slot": 9, "name": "Camera SQM ADU", "unit": "ADU", "device_class": None},
]


# Default units mapping for sensor types
TYPE_UNIT_MAP = {
    constants.SENSOR_TEMPERATURE: "°C",
    constants.SENSOR_RELATIVE_HUMIDITY: "%",
    constants.SENSOR_ATMOSPHERIC_PRESSURE: "hPa",
    constants.SENSOR_WIND_SPEED: "m/s",
    constants.SENSOR_PRECIPITATION: "mm",
    constants.SENSOR_LIGHT_LUX: "lx",
    constants.SENSOR_FAN_SPEED: "rpm",
    constants.SENSOR_PERCENTAGE: "%",
}

TEMP_DISPLAY_UNIT_MAP: Dict[str, str] = {
    "c": "°C",
    "f": "°F",
    "k": "K",
}

PRESSURE_DISPLAY_UNIT_MAP: Dict[str, str] = {
    "hpa": "hPa",
    "psi": "psi",
    "inhg": "inHg",
    "mmhg": "mmHg",
}

WINDSPEED_DISPLAY_UNIT_MAP: Dict[str, str] = {
    "ms": "m/s",
    "mph": "mph",
    "knots": "kn",
    "kph": "km/h",
}

# Device class mapping for HA
TYPE_DEVICE_CLASS_MAP = {
    constants.SENSOR_TEMPERATURE: "temperature",
    constants.SENSOR_RELATIVE_HUMIDITY: "humidity",
    constants.SENSOR_ATMOSPHERIC_PRESSURE: "pressure",
    constants.SENSOR_WIND_SPEED: "wind_speed",
    constants.SENSOR_PRECIPITATION: "precipitation",
    constants.SENSOR_LIGHT_LUX: "illuminance",
}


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


def get_fresh_sensor_value(values, read_times, index, now=None, max_age=60.0):
    """Return a finite reading only when its recorded update is recent enough.

    Missing timestamps, invalid values and readings older than max_age are treated as
    unavailable; zero remains a valid sensor value when it has a fresh timestamp.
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


def _normalize_cloudiness_calibration(
    clear_sky_temp, cloudy_sky_temp,
    clear_ground_temp, cloudy_ground_temp,
    temp_unit='c', coefficient=1.0,
):
    """Return clear-reference delta and clear-to-cloudy span in Celsius, or None.

    Normalizing the four reference temperatures before comparing them allows the
    configured display unit to vary without changing the calibration's meaning.
    The coefficient applies to sky readings only, matching the sensor calibration
    model; a span of 2 C or less is too small for a useful separation.
    """
    try:
        coefficient = float(coefficient)
        references = tuple(_display_temperature_to_celsius(float(value), temp_unit)
                           for value in (clear_sky_temp, cloudy_sky_temp,
                                         clear_ground_temp, cloudy_ground_temp))
    except (TypeError, ValueError, OverflowError):
        return None

    if (not all(math.isfinite(value) for value in references)
            or not 0.0 < coefficient <= 10.0):
        return None

    clear_sky_c, cloudy_sky_c, clear_ground_c, cloudy_ground_c = references
    clear_sky_c = clear_sky_c * coefficient
    cloudy_sky_c = cloudy_sky_c * coefficient
    clear_delta = clear_ground_c - clear_sky_c
    span = clear_delta - (cloudy_ground_c - cloudy_sky_c)
    if not math.isfinite(span) or span <= 2.0:
        return None

    return clear_delta, span


def validate_cloudiness_calibration(
    clear_sky_temp, cloudy_sky_temp,
    clear_ground_temp, cloudy_ground_temp,
    temp_unit='c', coefficient=1.0,
):
    """Check that the supplied references form a usable, finite calibration.

    This lightweight validator shares the normalization rules used by the runtime
    calculation, so form validation cannot accept a calibration the worker rejects.
    """
    return _normalize_cloudiness_calibration(
        clear_sky_temp, cloudy_sky_temp, clear_ground_temp, cloudy_ground_temp,
        temp_unit=temp_unit, coefficient=coefficient) is not None


def resolve_cloudiness_sensor_indices(config):
    """Resolve sky and ground channel indices, caching by sensor configuration.

    The caller is responsible for reading the channels and checking freshness.
    In-place configuration edits produce a new cache key.
    """
    settings = config.get('TEMP_SENSOR', {})
    if not settings.get('CLOUDINESS_INDEX_ENABLE', False):
        return None

    configured_sensors = tuple(
        (str(settings.get('{0:s}_CLASSNAME'.format(letter))),
         str(settings.get('{0:s}_USER_VAR_SLOT'.format(letter))))
        for letter in ('A', 'B', 'C', 'D', 'E', 'F')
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
        base_index = constants.SENSOR_INDEX_MAP.get(user_var_slot)
        if base_index is None:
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
        ground_index = constants.SENSOR_INDEX_MAP.get(selected_ground_slot)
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
            base_index = constants.SENSOR_INDEX_MAP.get(user_var_slot)
            if base_index is None:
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

        D_clear  = T_ground_clear  - T_sky_clear  * coefficient
        D_cloudy = T_ground_cloudy - T_sky_cloudy * coefficient
        D_live   = T_ground_live   - (T_sky_live * coefficient + offset)

    Calibration and units
    ---------------------
    The two references contain paired sky and ground readings from this
    installation under known clear and overcast conditions. When no ground
    sensor is selected, the paired ambient output of an MLX90614/90615 is used.
    Their unit is declared explicitly via CLOUDINESS_INDEX_TEMP_UNIT rather
    than assumed to match TEMP_DISPLAY.

    Coefficient
    -----------
    The coefficient scales sky readings in both references and live data in
    Celsius; ambient readings are unchanged.
    It is an arbitrary empirical scaling parameter (default 1.0), not a model
    of IR attenuation: scaling Celsius values changes direction either side of
    0 C, whereas a cover's effect depends on radiance, transmission and the
    cover's own emission.

    Offset
    ------
    The offset is an index bias adjustment (default 0.0), not a sensor
    calibration correction. It is added in Celsius to the live sky reading only,
    so the calibration references stay as entered. A positive offset narrows
    the live ground-to-sky difference and biases the index towards cloudy; a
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
    ref_unit = temp_sensor_cfg.get('CLOUDINESS_INDEX_TEMP_UNIT', 'c')

    try:
        coefficient = float(temp_sensor_cfg.get('CLOUDINESS_INDEX_COEFFICIENT', 1.0))
        offset = float(temp_sensor_cfg.get('CLOUDINESS_INDEX_OFFSET', 0.0))
    except (TypeError, ValueError, OverflowError):
        logger.error('Sky temperature scaling or index bias offset is invalid')
        return None

    if (not math.isfinite(coefficient) or not 0.0 < coefficient <= 10.0
            or not math.isfinite(offset) or abs(offset) > 100.0):
        return None

    try:
        normalized_calibration = _normalize_cloudiness_calibration(
            temp_sensor_cfg['CLOUDINESS_INDEX_CLEAR_TEMP'],
            temp_sensor_cfg['CLOUDINESS_INDEX_CLOUDY_TEMP'],
            temp_sensor_cfg['CLOUDINESS_INDEX_CLEAR_GROUND_TEMP'],
            temp_sensor_cfg['CLOUDINESS_INDEX_CLOUDY_GROUND_TEMP'],
            temp_unit=ref_unit, coefficient=coefficient)
        sky_temp_c = (
            _display_temperature_to_celsius(float(sky_temp), temp_display)
            * coefficient
            + offset
        )
        ground_temp_c = _display_temperature_to_celsius(
            float(ground_temp), temp_display
        )
    except (KeyError, TypeError, ValueError, OverflowError):
        logger.error('Cloud calibration or live sensor readings are invalid')
        return None

    if not all(math.isfinite(value) for value in (sky_temp_c, ground_temp_c)):
        return None

    if normalized_calibration is None:
        logger.error('Calculated delta between cloudy and clear references is insufficient; '
                     'the ground-to-sky temperature difference under clear skies must be more than '
                     '2.0 C greater than under cloudy skies. '
                     'If these readings are correct, the sensor may be having problems.')
        return None

    clear_reference_delta, calibration_span = normalized_calibration
    live_delta = ground_temp_c - sky_temp_c

    cloudiness_index = ((clear_reference_delta - live_delta) / calibration_span) * 100.0
    if not math.isfinite(cloudiness_index):
        return None
    return max(0.0, min(100.0, cloudiness_index))


def apply_cloudiness_smoothing(cloudiness_index, history):
    """Apply temporal smoothing to the current raw cloudiness index.

    Weight the current raw index by 80% and the mean of up to three preceding
    valid raw indices by 20%. History contains raw values, never smoothed results,
    so the result is not recursively filtered. Leave None or no-history values unchanged.
    Ignore non-numeric, boolean and non-finite values in the three-entry history window.
    """
    if cloudiness_index is None or not history:
        return cloudiness_index
    recent = history[-3:]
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
    return 0.8 * cloudiness_index + 0.2 * (sum(previous) / len(previous))


def resolve_temp_unit(config: Dict[str, Any] = None) -> str:
    """Resolve temperature unit string from configuration."""
    cfg = config or {}
    temp_display = str(cfg.get("TEMP_DISPLAY", "c") or "c").lower()
    return TEMP_DISPLAY_UNIT_MAP.get(temp_display, "°C")


def resolve_type_unit_map(config: Dict[str, Any] = None) -> Dict[str, str]:
    """Resolve sensor type to unit mapping based on display configuration."""
    cfg = config or {}
    temp_display = str(cfg.get("TEMP_DISPLAY", "c") or "c").lower()
    pressure_display = str(cfg.get("PRESSURE_DISPLAY", "hPa") or "hPa").lower()
    windspeed_display = str(cfg.get("WINDSPEED_DISPLAY", "ms") or "ms").lower()

    return {
        constants.SENSOR_TEMPERATURE: TEMP_DISPLAY_UNIT_MAP.get(temp_display, "°C"),
        constants.SENSOR_RELATIVE_HUMIDITY: "%",
        constants.SENSOR_ATMOSPHERIC_PRESSURE: PRESSURE_DISPLAY_UNIT_MAP.get(pressure_display, "hPa"),
        constants.SENSOR_WIND_SPEED: WINDSPEED_DISPLAY_UNIT_MAP.get(windspeed_display, "m/s"),
        constants.SENSOR_PRECIPITATION: "in" if temp_display == "f" else "mm",
        constants.SENSOR_LIGHT_LUX: "lx",
        constants.SENSOR_FAN_SPEED: "rpm",
        constants.SENSOR_PERCENTAGE: "%",
    }


def build_slot_label_map(config: Dict[str, Any]) -> Dict[int, Dict[str, Any]]:
    """
    Builds a map of slot_index -> {name, unit, device_class, key} by inspecting TEMP_SENSOR configuration.
    """
    slot_map: Dict[int, Dict[str, Any]] = {}
    temp_unit = resolve_temp_unit(config)
    type_unit_map = resolve_type_unit_map(config)

    # Initialize fixed slots 0-9
    for fixed in DEFAULT_FIXED_SLOTS:
        slot_entry = dict(fixed)
        if slot_entry.get("device_class") == "temperature":
            slot_entry["unit"] = temp_unit
        slot_map[slot_entry["slot"]] = slot_entry

    from .devices import sensors as indi_allsky_sensors

    sensor_letters = ['A', 'B', 'C', 'D', 'E', 'F']
    temp_sensor_cfg = config.get('TEMP_SENSOR', {})

    for letter in sensor_letters:
        classname = temp_sensor_cfg.get(f'{letter}_CLASSNAME')
        if not classname:
            continue

        label = temp_sensor_cfg.get(f'{letter}_LABEL', f'Sensor {letter}')
        user_var_slot = temp_sensor_cfg.get(f'{letter}_USER_VAR_SLOT', f'sensor_user_{10 if letter=="A" else 20}')
        title_template = temp_sensor_cfg.get(f'{letter}_TITLE_TEMPLATE', '{label:s} ({probe:s})')
        pin_1_name = temp_sensor_cfg.get(f'{letter}_PIN_1', '')

        try:
            sensor_cls = getattr(indi_allsky_sensors, classname)
            base_index = constants.SENSOR_INDEX_MAP.get(str(user_var_slot), 10)
            labels = sensor_cls.get_labels(pin_1_name)
            count = sensor_cls.METADATA.get('count', 1)
            types = sensor_cls.METADATA.get('types', [constants.SENSOR_TEMPERATURE] * count)

            for x in range(count):
                slot_idx = base_index + x
                probe_label = labels[x] if x < len(labels) else f"Probe {x+1}"
                stype = types[x] if x < len(types) else None

                sensor_label_data = {
                    'name': sensor_cls.METADATA.get('name', classname),
                    'label': label,
                    'probe': probe_label,
                }
                display_name = title_template.format(**sensor_label_data) if '{' in title_template else f"{label} {probe_label}"
                sensor_key = f"sensor_{letter.lower()}_{probe_label.lower().replace(' ', '_')}"

                slot_map[slot_idx] = {
                    "key": sensor_key,
                    "slot": slot_idx,
                    "name": display_name,
                    "unit": type_unit_map.get(stype, ""),
                    "device_class": TYPE_DEVICE_CLASS_MAP.get(stype),
                }
        except Exception as e:
            logger.error("Error building slot label for sensor %s (%s): %s", letter, classname, e)

    return slot_map


def format_named_sensors(sensor_temp: List[float], sensor_user: List[float], config: Dict[str, Any] = None) -> Dict[str, Any]:
    """
    Formats raw sensor arrays into a dictionary of named sensor objects.
    """
    config = config or {}
    slot_map = build_slot_label_map(config)
    named_sensors: Dict[str, Any] = {}

    for idx, val in enumerate(sensor_user):
        if idx in slot_map:
            meta = slot_map[idx]
            # Configured user sensor slots (>= 10) are only added to slot_map when
            # explicitly configured, so always expose them even when their value is 0.0
            # (e.g. idle AS3935 lightning counts, 0 wind/rain/lux, or 0.0 C readings).
            if val != 0.0 or idx in (0, 1, 4) or idx >= 10:
                named_sensors[meta["key"]] = {
                    "name": meta["name"],
                    "value": round(val, 2) if isinstance(val, float) else val,
                    "unit": meta["unit"],
                    "device_class": meta["device_class"],
                    "slot": idx,
                }

    return named_sensors


def get_latest_sensors_payload(config: Dict[str, Any] = None) -> Dict[str, Any]:
    """
    Queries the latest sensor data from the database and returns a formatted payload.
    """
    from .flask.models import IndiAllSkyDbImageTable

    effective_config = dict(config or {})
    sensor_user = [0.0] * 60
    sensor_temp = [0.0] * 60
    last_update = None
    last_update_age_s = None

    try:
        latest_img = IndiAllSkyDbImageTable.query.order_by(IndiAllSkyDbImageTable.createDate.desc()).first()

        if latest_img:
            last_update = str(latest_img.createDate)
            last_update_age_s = int((datetime.now() - latest_img.createDate).total_seconds())

            data = dict(latest_img.data) if hasattr(latest_img, 'data') and latest_img.data else {}

            if 'temp_display' in data:
                effective_config['TEMP_DISPLAY'] = data['temp_display']
            if 'pressure_display' in data:
                effective_config['PRESSURE_DISPLAY'] = data['pressure_display']
            if 'windspeed_display' in data:
                effective_config['WINDSPEED_DISPLAY'] = data['windspeed_display']

            sensor_user = [float(data.get(f'sensor_user_{i}', 0.0)) for i in range(60)]
            sensor_temp = [float(data.get(f'sensor_temp_{i}', 0.0)) for i in range(60)]
    except Exception as e:
        logger.error("Error querying latest sensor image data: %s", e)

    named_sensors = format_named_sensors(sensor_temp, sensor_user, effective_config)

    return {
        'last_update': last_update,
        'last_update_age_s': last_update_age_s,
        'temp_unit': resolve_temp_unit(effective_config),
        'sensor_user': sensor_user,
        'sensor_temp': sensor_temp,
        'sensors': named_sensors,
    }
