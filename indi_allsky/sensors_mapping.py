"""
Sensor Mapping Helper for indi-allsky.
Dynamically resolves configured sensor slots into named dictionary entries based on system configuration and sensor metadata.
"""
import logging
from typing import Dict, Any, List
from datetime import datetime
from . import constants
from .sensor_slots import SENSOR_DEFAULTS, sensor_reading_count, sensor_slot_index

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
    constants.SENSOR_PRECIPITATION_RATE: "mm/h",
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
    constants.SENSOR_PRECIPITATION_RATE: "precipitation_intensity",
    constants.SENSOR_LIGHT_LUX: "illuminance",
}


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
        constants.SENSOR_PRECIPITATION_RATE: "mm/h",
        constants.SENSOR_LIGHT_LUX: "lx",
        constants.SENSOR_FAN_SPEED: "rpm",
        constants.SENSOR_PERCENTAGE: "%",
    }


def get_cloudiness_ground_sensor_offsets(classname):
    """Preserve the existing import path while delegating cloudiness lookup.

    The implementation lives in cloudiness.py so sensor-slot discovery and
    cloudiness calculations share one source of truth.
    """
    from .cloudiness import get_cloudiness_ground_sensor_offsets as _get_offsets
    return _get_offsets(classname)


def get_fresh_sensor_value(values, read_times, index, now=None, max_age=60.0):
    """Preserve the existing import path for freshness-aware sensor reads.

    The implementation lives with the cloudiness feature; this lazy import also
    avoids loading cloudiness code for callers that only need sensor mapping.
    """
    from .cloudiness import get_fresh_sensor_value as _get_value
    return _get_value(values, read_times, index, now=now, max_age=max_age)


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

    temp_sensor_cfg = config.get('TEMP_SENSOR', {})

    for letter, defaults in SENSOR_DEFAULTS.items():
        classname = temp_sensor_cfg.get(f'{letter}_CLASSNAME')
        if not classname:
            continue

        label = temp_sensor_cfg.get(f'{letter}_LABEL', defaults['LABEL'])
        user_var_slot = temp_sensor_cfg.get(f'{letter}_USER_VAR_SLOT', defaults['USER_VAR_SLOT'])
        title_template = temp_sensor_cfg.get(f'{letter}_TITLE_TEMPLATE', defaults['TITLE_TEMPLATE'])
        pin_1_name = temp_sensor_cfg.get(f'{letter}_PIN_1', '')

        try:
            try:
                base_index = sensor_slot_index(user_var_slot)
            except (KeyError, TypeError):
                # Runtime replaces this driver with a zero-reading simulator,
                # so do not advertise the configured driver's readings.
                logger.error('Invalid slot %r for sensor %s; using simulator at %s',
                             user_var_slot, letter, defaults['USER_VAR_SLOT'])
                continue
            sensor_cls = getattr(indi_allsky_sensors, classname)
            count = sensor_reading_count(sensor_cls)
            labels = sensor_cls.get_labels(pin_1_name)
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
                if classname == 'blinka_rain_sensor_wh_sp_rg':
                    slot_map[slot_idx]["include_zero"] = True
                    if stype == constants.SENSOR_PRECIPITATION:
                        # The gauge always reports millimeters, even when temperature is in Fahrenheit.
                        slot_map[slot_idx]["unit"] = "mm"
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
            if val != 0.0 or idx in (0, 1, 4) or idx >= 10 or meta.get("include_zero"):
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
