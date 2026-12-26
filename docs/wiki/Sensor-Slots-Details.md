# Sensor Slots Details

For setup and everyday use, start with [Sensors](Sensors). This page records the
A-Z device slot behavior and implementation details for contributors.

## Defaults and configuration keys
- Devices A-F keep their original keys and defaults (pins `D5`, `D6`, `D16`,
  `D26`, `D25`, `D27`; starting slots 10, 20, 30, 40, 50, 55).
- G-Z use the same `TEMP_SENSOR` key pattern, such as `G_CLASSNAME`, `G_LABEL`
  and `G_USER_VAR_SLOT`. No database migration is required.
- When no starting slot is saved, G-Z default to distinct slots from 11-32,
  skipping 20 and 30. Explicit assignments are never changed.
- Sensor fields omitted from a save request keep their saved values and are
  still included in overlap validation.

## Web editor
- All 26 letter cards are rendered; cards without a driver are hidden.
- **Add sensor** reveals the first hidden letter and suggests a free starting
  slot. Selecting a driver keeps the current start if its consecutive readings
  fit in 10-59 without overlapping another visible device, otherwise it picks
  the first free range.
- **Remove** hides the card and resets every field for that letter to its
  defaults, so the removed device's label, pins, address, slot, and template are
  not submitted or shown again when the letter is re-added.
- Remove also resets the names of the device's reading slots in the
  `CHARTS__CUSTOM_SLOT_*` dropdowns to `User Slot N`. Chart slots cannot be
  empty, so any that use those readings (the device's full consecutive range)
  are switched to `sensor_user_0` (camera temperature), which is always present
  and never an A-Z reading slot, and a note is shown on the chart field. The
  change is saved with the form. Dew heater and fan slot settings are not
  changed.
- Drivers whose metadata has no valid reading count are left for server
  validation, which reports the error on the driver field.
- Overlap and capacity checks run on the server for every letter with a driver.

## Runtime fallback
- Runtime initialization, capture labels and named sensor mapping resolve legacy
  integer and string slot keys through the same lookup.
- A missing driver or a supported initialization failure is logged and replaced
  by a simulator at the configured slot, so other devices still initialize.
- An unknown or malformed slot key is logged and that letter uses a no-op
  simulator at its default slot; the configured hardware is not initialized.
  Named sensor mapping skips the letter for the same reason, so the configured
  driver's name and labels are not advertised while a simulator is substituted.
- Malformed driver metadata is logged, reported as a configuration field error,
  and skipped by capture labeling and named sensor mapping. Zero-reading
  simulators are supported.
- Driver metadata must include `labels` and `types` as lists or tuples with
  exactly `count` entries: text labels and integer type identifiers (not
  booleans). Zero-reading drivers must provide empty sequences.
- Reading and chart labels are built per configuration form, so removed or
  reconfigured sensors do not leave stale labels.

## Maintainer map
- [sensor_slots.py](../../indi_allsky/sensor_slots.py): letters, defaults, slot
  lookup, reading-metadata validation and driver initialization.
- [sensor.py](../../indi_allsky/sensor.py): `SensorWorker` reads drivers into the
  shared slots.
- [sensors_mapping.py](../../indi_allsky/sensors_mapping.py): maps slots to named
  readings.
- [forms.py](../../indi_allsky/flask/forms.py): per-letter fields, slot labels and
  overlap validation.
- [sensor-slots.js](../../indi_allsky/flask/static/js/sensor-slots.js): progressive
  editor. Saved configuration changes only when the form is submitted.
