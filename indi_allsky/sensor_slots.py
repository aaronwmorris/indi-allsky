"""Alphabetical device slots using the existing TEMP_SENSOR configuration keys."""

import logging

from . import constants


logger = logging.getLogger('indi_allsky')

SENSOR_LETTERS = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ'
SENSOR_FIELDS = ('CLASSNAME', 'LABEL', 'PIN_1', 'PIN_2', 'USER_VAR_SLOT', 'I2C_ADDRESS', 'TITLE_TEMPLATE')

# Keep the original A-F pin and slot assignments unchanged for existing installs.
# Later letters receive distinct default slots while avoiding those reserved ranges.
SENSOR_DEFAULTS = {
    letter: {
        'CLASSNAME': '',
        'LABEL': 'Sensor {0}'.format(letter),
        'PIN_1': pin,
        'PIN_2': '',
        'USER_VAR_SLOT': 'sensor_user_{0}'.format(slot),
        'I2C_ADDRESS': address,
        'TITLE_TEMPLATE': '{name:s} - {label:s} - {probe:s}',
    }
    for letter, (pin, slot, address) in zip(SENSOR_LETTERS, (
        ('D5', 10, '0x77'), ('D6', 20, '0x76'), ('D16', 30, '0x40'),
        ('D26', 40, '0x50'), ('D25', 50, '0x51'), ('D27', 55, '0x52'),
    ) + tuple(('', slot, '0x40') for slot in range(11, 33) if slot not in (20, 30)))
}


def sensor_slot_index(slot_key: object) -> int:
    """Resolve named slots and existing legacy keys without coercing their type."""
    if isinstance(slot_key, bool) or not isinstance(slot_key, (str, int)):
        raise TypeError('Sensor slot key must be a string or integer')
    return constants.SENSOR_INDEX_MAP[slot_key]


def sensor_reading_count(sensor_class):
    """Validate reading metadata, allowing zero for drivers such as simulators."""
    metadata = getattr(sensor_class, 'METADATA', None)
    if not isinstance(metadata, dict) or not isinstance(metadata.get('name'), str):
        raise ValueError('Driver metadata must include a text name')
    count = metadata.get('count')
    if isinstance(count, bool) or not isinstance(count, int) or not 0 <= count <= 50:
        raise ValueError('Driver reading count must be an integer between 0 and 50')
    labels = metadata.get('labels')
    if not isinstance(labels, (tuple, list)) or len(labels) != count or not all(
        isinstance(label, str) for label in labels
    ):
        raise ValueError('Driver metadata labels must contain one text label per reading')
    types = metadata.get('types')
    if not isinstance(types, (tuple, list)) or len(types) != count or not all(
        isinstance(sensor_type, int) and not isinstance(sensor_type, bool) for sensor_type in types
    ):
        raise ValueError('Driver metadata types must contain one integer type per reading')
    return count


def sensor_form_data(config):
    """Expand compact A–Z settings into the field names expected by the form.

    Defaults are supplied for older configurations that predate the additional
    slots, so opening and saving the editor does not require a database migration.
    The form uses ``TEMP_SENSOR__...`` names, while persisted settings omit that
    prefix; keeping this translation here avoids duplicating it in the view layer.
    """
    settings = config.get('TEMP_SENSOR', {})
    return {
        'TEMP_SENSOR__{0}_{1}'.format(letter, field): settings.get('{0}_{1}'.format(letter, field), default)
        for letter, defaults in SENSOR_DEFAULTS.items() for field, default in defaults.items()
    }


def _resolve_sensor_assignment(letter, defaults, settings, classname):
    """Resolve a configured reading slot without silently moving valid assignments.

    An invalid key falls back to that letter's default slot and returns no driver
    name, which makes initialization choose a simulator instead of attaching real
    hardware to an unintended slot.
    """
    slot_key = settings.get(letter + '_USER_VAR_SLOT', defaults['USER_VAR_SLOT'])
    try:
        return sensor_slot_index(slot_key), classname
    except (KeyError, TypeError):
        logger.error(
            'Invalid slot %r for sensor %s; using simulator at %s',
            slot_key, letter, defaults['USER_VAR_SLOT'],
        )
        return sensor_slot_index(defaults['USER_VAR_SLOT']), None


def initialize_sensor_slots(config, night_av, astro_av):
    """Yield the letter, validated driver arguments and opened device together.

    Keep the real driver available for a retry if opening hardware fails. A
    removed driver or invalid assignment has no safe target to retry.
    """
    from .devices import sensors

    settings = config.get('TEMP_SENSOR', {})
    for letter, defaults in SENSOR_DEFAULTS.items():
        classname = settings.get(letter + '_CLASSNAME')
        if not classname and letter > 'F':
            continue
        slot, classname = _resolve_sensor_assignment(letter, defaults, settings, classname)
        spec = (sensors.sensor_simulator, defaults['LABEL'], slot, {})
        failed = False
        if classname:
            try:
                factory = getattr(sensors, classname)
                sensor_reading_count(factory)
            except (TypeError, AttributeError, ValueError) as exc:
                logger.error('Error initializing sensor %s: %s', letter, exc)
            else:
                spec = (factory, settings.get(letter + '_LABEL', defaults['LABEL']), slot, dict(
                    pin_1_name=settings.get(letter + '_PIN_1', 'notdefined'),
                    pin_2_name=settings.get(letter + '_PIN_2', 'notdefined'),
                    i2c_address=settings.get(letter + '_I2C_ADDRESS', defaults['I2C_ADDRESS']),
                ))

        factory, label, slot, options = spec
        try:
            sensor = factory(config, label, night_av, astro_av, **options)
        except Exception as exc:
            logger.error('Error initializing sensor %s: %s', letter, exc)
            sensor = sensors.sensor_simulator(config, defaults['LABEL'], night_av, astro_av)
            failed = True
        sensor.slot = slot
        yield letter, spec, sensor, failed


def initialize_sensors(config, night_av, astro_av):
    """Keep A-F placeholders and include only configured G-Z devices."""
    return [device for _, _, device, _ in initialize_sensor_slots(config, night_av, astro_av)]
