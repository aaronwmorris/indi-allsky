import ast
import copy
import itertools
import logging
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from wtforms import Form, SelectField, StringField
from wtforms.validators import DataRequired, ValidationError

from indi_allsky import constants
from indi_allsky import cloudiness_constants
from indi_allsky import sensor_slots
from indi_allsky.devices import sensors
from indi_allsky.devices.exceptions import SensorException


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def capture_sensor_logs(monkeypatch):
    monkeypatch.setattr(logging.getLogger('indi_allsky'), 'propagate', True)


def tree(path):
    return ast.parse((ROOT / path).read_text(encoding='utf-8'))


def owner(path, name):
    return next(node for node in tree(path).body if isinstance(node, ast.ClassDef) and node.name == name)


def method(path, name, class_name):
    return copy.deepcopy(next(node for node in owner(path, class_name).body
                              if isinstance(node, ast.FunctionDef) and node.name == name))


def execute(nodes, namespace):
    module = ast.fix_missing_locations(ast.Module(body=nodes, type_ignores=[]))
    exec(compile(module, 'production-sensor-slots', 'exec'), namespace)
    return namespace


def make_sensor_form():
    source = tree('indi_allsky/flask/forms.py')
    cls = owner('indi_allsky/flask/forms.py', 'IndiAllskyConfigForm')
    validators = {name for node in cls.body if isinstance(node, ast.For)
                  and isinstance(node.iter, ast.Name) and node.iter.id == 'SENSOR_LETTERS'
                  for name in (part.id for part in ast.walk(node) if isinstance(part, ast.Name))
                  if name.endswith('_validator')}
    definitions = [node for node in source.body if isinstance(node, ast.FunctionDef)
                   and node.name in validators | {'I2C_ADDRESS_validator'}]
    choices = {'TEMP_SENSOR__CLASSNAME_choices', 'SENSOR_USER_VAR_SLOT_choices', 'SENSOR_SLOT_choices'}
    attrs = [copy.deepcopy(node) for node in cls.body if (
        isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id in choices for target in node.targets)
    ) or (isinstance(node, ast.For) and isinstance(node.iter, ast.Name) and node.iter.id == 'SENSOR_LETTERS')]
    validate = method('indi_allsky/flask/forms.py', 'validate', 'IndiAllskyConfigForm')
    start = next(index for index, node in enumerate(validate.body) if isinstance(node, ast.For)
                 and isinstance(node.iter, ast.Name) and node.iter.id == 'SENSOR_LETTERS')
    stop = next(index for index, node in enumerate(validate.body) if isinstance(node, ast.If)
                and isinstance(node.test, ast.Attribute) and isinstance(node.test.value, ast.Attribute)
                and node.test.value.attr == 'DEW_HEATER__THOLD_ENABLE')
    validate.name = 'validate_sensors'
    validate.body = ast.parse('result = Form.validate(self)').body + validate.body[start:stop] + ast.parse('return result').body
    cls.bases = [ast.Name(id='Form', ctx=ast.Load())]
    non_i2c_sensors = method('indi_allsky/flask/forms.py', 'non_i2c_sensors', 'IndiAllskyConfigForm')
    cls.body = attrs + [non_i2c_sensors, validate]
    namespace = {'__package__': 'indi_allsky.flask', 'Form': Form, 'SelectField': SelectField,
                 'StringField': StringField, 'DataRequired': DataRequired, 'ValidationError': ValidationError,
                 'constants': constants, 're': re, 'itertools': itertools, 'SENSOR_LETTERS': sensor_slots.SENSOR_LETTERS,
                 '_sensor_reading_count': sensor_slots.sensor_reading_count}
    execute(definitions + [cls], namespace)
    return namespace['IndiAllskyConfigForm']


@pytest.fixture
def sensor_form():
    return make_sensor_form()


def form_data(**settings):
    return sensor_slots.sensor_form_data({'TEMP_SENSOR': settings})


def test_defaults_preserve_legacy_keys_and_extend_alphabetically():
    assert list(sensor_slots.SENSOR_DEFAULTS) == list('ABCDEFGHIJKLMNOPQRSTUVWXYZ')
    legacy = [('D5', 10, '0x77'), ('D6', 20, '0x76'), ('D16', 30, '0x40'),
              ('D26', 40, '0x50'), ('D25', 50, '0x51'), ('D27', 55, '0x52')]
    for letter, (pin, index, address) in zip('ABCDEF', legacy):
        defaults = sensor_slots.SENSOR_DEFAULTS[letter]
        assert (defaults['PIN_1'], defaults['USER_VAR_SLOT'], defaults['I2C_ADDRESS']) == (pin, 'sensor_user_' + str(index), address)
    data = form_data(Z_LABEL='Roof sensor', Z_USER_VAR_SLOT='sensor_user_59')
    assert len(data) == 26 * 7
    assert data['TEMP_SENSOR__G_LABEL'] == 'Sensor G'
    assert data['TEMP_SENSOR__Z_LABEL'] == 'Roof sensor'
    assert data['TEMP_SENSOR__Z_USER_VAR_SLOT'] == 'sensor_user_59'
    cls = owner('indi_allsky/config.py', 'IndiAllSkyConfigBase')
    config_namespace = {name: value for name, value in vars(cloudiness_constants).items() if name.startswith('CLOUDINESS_')}
    config_namespace.update(OrderedDict=dict, SENSOR_DEFAULTS=sensor_slots.SENSOR_DEFAULTS)
    config = execute([cls], config_namespace)['IndiAllSkyConfigBase']()
    assert all(config._base_config['TEMP_SENSOR'][letter + '_LABEL'] == 'Sensor ' + letter for letter in sensor_slots.SENSOR_LETTERS)


@pytest.mark.parametrize('letter', sensor_slots.SENSOR_LETTERS)
def test_each_letter_has_real_fields_and_identical_validation(sensor_form, letter):
    data = form_data(**{letter + '_CLASSNAME': 'kernel_temp_sensor_ds18x20_w1',
                       letter + '_USER_VAR_SLOT': 'sensor_user_10'})
    form = sensor_form(data=data)
    assert len(list(form)) == 26 * 7
    assert form.validate_sensors(), form.errors
    assert form['TEMP_SENSOR__' + letter + '_CLASSNAME'].label.text == 'Sensor ' + letter
    data['TEMP_SENSOR__' + letter + '_I2C_ADDRESS'] = 'not-an-address'
    assert not sensor_form(data=data).validate_sensors()


def test_all_26_devices_fit_existing_reading_slots_by_default(sensor_form):
    settings = {letter + '_CLASSNAME': 'kernel_temp_sensor_ds18x20_w1' for letter in sensor_slots.SENSOR_LETTERS}
    form = sensor_form(data=form_data(**settings))
    assert form.validate_sensors(), form.errors


@pytest.mark.parametrize('override', [None, 'sensor_user_59'])
def test_initialization_without_slots_assigns_distinct_defaults(monkeypatch, override):
    class Probe:
        METADATA = {'name': 'Probe', 'count': 1, 'labels': ('Temperature',),
                    'types': (constants.SENSOR_TEMPERATURE,)}

        def __init__(self, config, label, night, astro, **kwargs):
            pass

    monkeypatch.setattr(sensors, 'kernel_temp_sensor_ds18x20_w1', Probe)
    settings = {letter + '_CLASSNAME': 'kernel_temp_sensor_ds18x20_w1'
                for letter in sensor_slots.SENSOR_LETTERS}
    if override is not None:
        settings['Z_USER_VAR_SLOT'] = override
    devices = sensor_slots.initialize_sensors({'TEMP_SENSOR': settings}, [], [])
    slots = [device.slot for device in devices]
    assert len(slots) == len(set(slots)) == 26
    assert all(10 <= slot <= 59 for slot in slots)
    assert slots[:6] == [10, 20, 30, 40, 50, 55]
    if override is not None:
        assert slots[-1] == 59


@pytest.mark.parametrize('slot, error', [('sensor_user_10', 'Overlapping'), ('sensor_user_55', 'Not enough')])
def test_overlap_and_capacity_checks_include_new_letters(sensor_form, slot, error):
    form = sensor_form(data=form_data(A_CLASSNAME='sensor_data_generator', A_USER_VAR_SLOT='sensor_user_10',
                                    Z_CLASSNAME='sensor_data_generator', Z_USER_VAR_SLOT=slot))
    assert not form.validate_sensors()
    assert any(error in message for message in form.TEMP_SENSOR__Z_USER_VAR_SLOT.errors)


def test_zero_reading_driver_reserves_no_slots_at_capacity_boundary(sensor_form, monkeypatch):
    monkeypatch.setattr(sensors.sensor_data_generator, 'METADATA', sensors.sensor_simulator.METADATA)
    form = sensor_form(data=form_data(
        G_CLASSNAME='kernel_temp_sensor_ds18x20_w1', G_USER_VAR_SLOT='sensor_user_59',
        Z_CLASSNAME='sensor_data_generator', Z_USER_VAR_SLOT='sensor_user_59',
    ))
    assert form.validate_sensors(), form.errors


@pytest.mark.parametrize('field, value', [('CLASSNAME', 'unknown'), ('USER_VAR_SLOT', 'sensor_user_60'),
                                        ('TITLE_TEMPLATE', '{unknown}'), ('LABEL', '')])
def test_invalid_new_fields_report_errors_instead_of_crashing(sensor_form, field, value):
    data = form_data(Z_CLASSNAME='kernel_temp_sensor_ds18x20_w1')
    data['TEMP_SENSOR__Z_' + field] = value
    form = sensor_form(data=data)
    assert not form.validate_sensors()
    assert form['TEMP_SENSOR__Z_' + field].errors


@pytest.mark.parametrize('topics', ['', 'a,a', 'a,b'])
def test_mqtt_hardware_validation_applies_to_z(sensor_form, topics):
    form = sensor_form(data=form_data(Z_CLASSNAME='mqtt_broker_sensor', Z_PIN_1=topics))
    assert form.validate_sensors() is (topics == 'a,b')


@pytest.mark.parametrize('pin, valid', [('D5', True), ('not-a-pin', False), ('', False)])
def test_gpio_hardware_validation_applies_to_z(sensor_form, monkeypatch, pin, valid):
    monkeypatch.setitem(sys.modules, 'board', SimpleNamespace(D5=5))
    form = sensor_form(data=form_data(Z_CLASSNAME='blinka_temp_sensor_dht22', Z_PIN_1=pin))
    assert form.validate_sensors() is valid
    if not valid:
        assert form.TEMP_SENSOR__Z_PIN_1.errors


@pytest.mark.parametrize('letter', sensor_slots.SENSOR_LETTERS)
def test_i2c_pins_are_optional_without_gpio_modules(sensor_form, monkeypatch, letter):
    monkeypatch.setitem(sys.modules, 'board', None)
    form = sensor_form(data=form_data(**{
        letter + '_CLASSNAME': 'blinka_temp_sensor_bme280_i2c',
        letter + '_PIN_1': '', letter + '_PIN_2': '',
    }))
    assert form.validate_sensors(), form.errors


@pytest.mark.parametrize('letter', ['A', 'G', 'Z'])
@pytest.mark.parametrize('driver', [
    'blinka_temp_sensor_bme280_spi', 'blinka_temp_sensor_dht22',
    'blinka_rain_sensor_fc37', 'blinka_rain_sensor_wh_sp_rg',
])
def test_pin_driven_sensors_still_require_primary_pin(sensor_form, monkeypatch, letter, driver):
    monkeypatch.setitem(sys.modules, 'board', SimpleNamespace(D5=5))
    data = form_data(**{letter + '_CLASSNAME': driver, letter + '_PIN_1': ''})
    form = sensor_form(data=data)
    assert not form.validate_sensors()
    assert 'PIN must be defined' in form['TEMP_SENSOR__' + letter + '_PIN_1'].errors
    data['TEMP_SENSOR__' + letter + '_PIN_1'] = 'D5'
    form = sensor_form(data=data)
    assert form.validate_sensors(), form.errors


@pytest.mark.parametrize('letter', ['A', 'G', 'Z'])
@pytest.mark.parametrize('pin_field', ['PIN_1', 'PIN_2'])
def test_optional_i2c_pins_are_checked_when_supplied(sensor_form, monkeypatch, letter, pin_field):
    monkeypatch.setitem(sys.modules, 'board', SimpleNamespace(D5=5))
    data = form_data(**{
        letter + '_CLASSNAME': 'blinka_temp_sensor_bme280_i2c',
        letter + '_PIN_1': '', letter + '_PIN_2': '',
        letter + '_' + pin_field: 'invalid',
    })
    form = sensor_form(data=data)
    assert not form.validate_sensors()
    assert form['TEMP_SENSOR__' + letter + '_' + pin_field].errors
    data['TEMP_SENSOR__' + letter + '_' + pin_field] = 'D5'
    form = sensor_form(data=data)
    assert form.validate_sensors(), form.errors


@pytest.mark.parametrize('letter', ['A', 'G', 'Z'])
@pytest.mark.parametrize('error', [
    FileNotFoundError('GPIO device missing'), OSError('GPIO unavailable'),
    RuntimeError('GPIO initialization failed'),
])
def test_sensor_gpio_hardware_failures_are_field_errors(sensor_form, monkeypatch, letter, error):
    import builtins

    real_import = builtins.__import__

    def gpio_import(name, *args, **kwargs):
        if name == 'board':
            raise error
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, '__import__', gpio_import)
    form = sensor_form(data=form_data(**{
        letter + '_CLASSNAME': 'blinka_temp_sensor_dht22', letter + '_PIN_1': 'D5',
    }))
    assert not form.validate_sensors()
    assert any('GPIO hardware error' in message
               for message in form['TEMP_SENSOR__' + letter + '_CLASSNAME'].errors)


def test_worker_initializes_reads_and_falls_back_for_new_devices(monkeypatch):
    from indi_allsky.sensor import SensorWorker

    class Probe:
        METADATA = {'name': 'Probe', 'count': 1, 'labels': ('Temperature',),
                    'types': (constants.SENSOR_TEMPERATURE,)}

        def __init__(self, config, label, night, astro, **kwargs):
            self.label, self.kwargs = label, kwargs

        def update(self):
            return {'data': (12.5,)}

    monkeypatch.setattr(sensors, 'kernel_temp_sensor_ds18x20_w1', Probe)
    from multiprocessing import Array
    worker = SimpleNamespace(config={'TEMP_SENSOR': {'G_CLASSNAME': 'kernel_temp_sensor_ds18x20_w1',
        'G_LABEL': 'G probe', 'G_PIN_1': 'D12', 'G_I2C_ADDRESS': '0x60', 'G_USER_VAR_SLOT': 'sensor_user_35',
        'Z_CLASSNAME': 'kernel_temp_sensor_ds18x20_w1', 'Z_USER_VAR_SLOT': 'sensor_user_59'}},
        night_av=[], astro_av=[], sensors_user_av=Array('d', [0] * 150))
    SensorWorker.init_sensors(worker)
    assert len(worker.sensors) == 8
    assert [sensor.slot for sensor in worker.sensors] == [10, 20, 30, 40, 50, 55, 35, 59]
    assert worker.sensors[6].label == 'G probe'
    assert worker.sensors[6].kwargs['i2c_address'] == '0x60'
    SensorWorker.update_sensors(worker)
    assert worker.sensors_user_av[35] == worker.sensors_user_av[59] == 12.5
    worker.config = {'TEMP_SENSOR': {
        letter + '_' + field: value
        for index, letter in enumerate(sensor_slots.SENSOR_LETTERS)
        for field, value in {'CLASSNAME': 'kernel_temp_sensor_ds18x20_w1',
                             'USER_VAR_SLOT': 'sensor_user_' + str(index + 10)}.items()
    }}
    SensorWorker.init_sensors(worker)
    assert len(worker.sensors) == 26
    assert [sensor.label for sensor in worker.sensors] == ['Sensor ' + letter for letter in sensor_slots.SENSOR_LETTERS]
    SensorWorker.update_sensors(worker)
    assert list(worker.sensors_user_av[10:36]) == [12.5] * 26
    class Failed(Probe):
        def __init__(self, *args, **kwargs):
            raise SensorException('unavailable')
    monkeypatch.setattr(sensors, 'kernel_temp_sensor_ds18x20_w1', Failed)
    SensorWorker.init_sensors(worker)
    assert isinstance(worker.sensors[-1], sensors.sensor_simulator)


@pytest.mark.parametrize('field, value', [
    ('labels', None), ('labels', 'Temperature'), ('labels', {}), ('labels', ()),
    ('labels', ('Temperature', 'Extra')), ('labels', (123,)),
    ('types', None), ('types', '600'), ('types', {}), ('types', ()),
    ('types', (constants.SENSOR_TEMPERATURE, constants.SENSOR_MISC)),
    ('types', (True,)), ('types', (600.0,)), ('types', ('600',)),
])
def test_reading_count_rejects_inconsistent_metadata(field, value):
    metadata = {'name': 'Probe', 'count': 1, 'labels': ('Temperature',),
                'types': (constants.SENSOR_TEMPERATURE,)}
    metadata[field] = value
    with pytest.raises(ValueError, match='Driver metadata ' + field):
        sensor_slots.sensor_reading_count(SimpleNamespace(METADATA=metadata))


@pytest.mark.parametrize('field', ['labels', 'types'])
def test_reading_count_requires_metadata_sequences(field):
    metadata = {'name': 'Probe', 'count': 0, 'labels': (), 'types': ()}
    del metadata[field]
    with pytest.raises(ValueError, match='Driver metadata ' + field):
        sensor_slots.sensor_reading_count(SimpleNamespace(METADATA=metadata))


def test_reading_count_accepts_shipped_drivers():
    for name in dir(sensors):
        driver = getattr(sensors, name)
        if hasattr(driver, 'METADATA'):
            assert sensor_slots.sensor_reading_count(driver) == driver.METADATA['count']


@pytest.mark.parametrize('metadata', [
    None, [], {}, {'name': 123, 'count': 1}, {'name': 'Probe'},
    *({'name': 'Probe', 'count': count} for count in (True, '1', -1, 51)),
    {'name': 'Probe', 'count': 1, 'labels': (), 'types': (constants.SENSOR_MISC,)},
    {'name': 'Probe', 'count': 1, 'labels': ('Temperature',), 'types': (True,)},
])
def test_invalid_driver_metadata_falls_back_and_other_sensors_initialize(monkeypatch, caplog, metadata):
    class InvalidDriver:
        METADATA = metadata

        def __init__(self, *args, **kwargs):
            pytest.fail('Invalid driver metadata must be rejected before construction')

    class WorkingDriver:
        METADATA = {'name': 'Working probe', 'count': 1, 'labels': ('Temperature',),
                    'types': (constants.SENSOR_TEMPERATURE,)}

        def __init__(self, config, label, night, astro, **kwargs):
            self.name = label

    monkeypatch.setattr(sensors, 'kernel_temp_sensor_ds18x20_w1', InvalidDriver)
    monkeypatch.setattr(sensors, 'sensor_data_generator', WorkingDriver)
    config = {'TEMP_SENSOR': {
        'G_CLASSNAME': 'kernel_temp_sensor_ds18x20_w1', 'G_USER_VAR_SLOT': 'sensor_user_59',
        'Z_CLASSNAME': 'sensor_data_generator', 'Z_USER_VAR_SLOT': 'sensor_user_40',
    }}

    with caplog.at_level(logging.ERROR, logger='indi_allsky'):
        devices = sensor_slots.initialize_sensors(config, [], [])

    assert isinstance(devices[-2], sensors.sensor_simulator)
    assert devices[-2].slot == 59
    assert devices[-2].name == 'Sensor G'
    assert isinstance(devices[-1], WorkingDriver)
    assert devices[-1].slot == 40
    assert 'Error initializing sensor G:' in caplog.text


@pytest.mark.parametrize('letter, configured', [('A', False), ('A', True), ('G', True), ('Z', True)])
@pytest.mark.parametrize('slot_key', ['unknown', 'sensor_user_60', None, [], {}])
def test_invalid_persisted_slot_uses_simulator_and_other_sensors_initialize(monkeypatch, caplog, letter, configured, slot_key):
    initialized = []

    class Probe:
        METADATA = {'name': 'Probe', 'count': 1, 'labels': ('Temperature',),
                    'types': (constants.SENSOR_TEMPERATURE,)}

        def __init__(self, config, label, night, astro, **kwargs):
            initialized.append(label)
            self.name = label

    monkeypatch.setattr(sensors, 'kernel_temp_sensor_ds18x20_w1', Probe)
    config = {'TEMP_SENSOR': {
        letter + '_CLASSNAME': 'kernel_temp_sensor_ds18x20_w1' if configured else '',
        letter + '_USER_VAR_SLOT': slot_key,
        'B_CLASSNAME': 'kernel_temp_sensor_ds18x20_w1', 'B_LABEL': 'Healthy',
        'B_USER_VAR_SLOT': 'sensor_user_59',
    }}
    with caplog.at_level(logging.ERROR, logger='indi_allsky'):
        devices = sensor_slots.initialize_sensors(config, [], [])

    fallback = next(device for device in devices if device.name == 'Sensor ' + letter)
    assert isinstance(fallback, sensors.sensor_simulator)
    assert fallback.slot == constants.SENSOR_INDEX_MAP[sensor_slots.SENSOR_DEFAULTS[letter]['USER_VAR_SLOT']]
    assert initialized == ['Healthy']
    assert next(device for device in devices if isinstance(device, Probe)).slot == 59
    assert 'Invalid slot {0!r} for sensor {1}'.format(slot_key, letter) in caplog.text


def test_configured_zero_reading_simulator_does_not_overwrite_other_sensor(monkeypatch, caplog):
    from multiprocessing import Array
    from indi_allsky.sensor import SensorWorker

    class Probe:
        METADATA = {'name': 'Probe', 'count': 1, 'labels': ('Temperature',),
                    'types': (constants.SENSOR_TEMPERATURE,)}

        def __init__(self, config, label, night, astro, **kwargs):
            pass

        def update(self):
            return {'data': (12.5,)}

    monkeypatch.setattr(sensors, 'kernel_temp_sensor_ds18x20_w1', Probe)
    devices = sensor_slots.initialize_sensors({'TEMP_SENSOR': {
        'G_CLASSNAME': 'kernel_temp_sensor_ds18x20_w1', 'G_USER_VAR_SLOT': 'sensor_user_59',
        'Z_CLASSNAME': 'sensor_simulator', 'Z_USER_VAR_SLOT': 'sensor_user_59',
        'Z_LABEL': 'Configured zero reader',
    }}, [], [])
    assert devices[-1].name == 'Configured zero reader'
    assert devices[-1].slot == 59
    assert isinstance(devices[-1], sensors.sensor_simulator)
    values = Array('d', [7.0] * 110)
    worker = SimpleNamespace(sensors=devices, sensors_user_av=values)

    SensorWorker.update_sensors(worker)

    expected = [7.0] * 110
    expected[59] = 12.5
    assert values[:] == expected
    assert not [record for record in caplog.records if record.levelno >= logging.ERROR]


def test_capture_and_named_labels_include_z(monkeypatch):
    import psutil
    from indi_allsky.charts import chart_editor_context
    from indi_allsky.sensors_mapping import build_slot_label_map

    monkeypatch.setattr(psutil, 'sensors_temperatures', lambda: {}, raising=False)
    config = {'TEMP_SENSOR': {'Z_CLASSNAME': 'kernel_temp_sensor_ds18x20_w1', 'Z_LABEL': 'Roof',
        'Z_PIN_1': 'test', 'Z_USER_VAR_SLOT': 'sensor_user_59', 'Z_TITLE_TEMPLATE': '{label:s}: {probe:s}'}}
    namespace = {'__package__': 'indi_allsky', 'constants': constants, 'logger': logging.getLogger('sensor-test')}
    execute([method('indi_allsky/capture.py', 'update_sensor_slot_labels', 'CaptureWorker')], namespace)
    cls = owner('indi_allsky/capture.py', 'CaptureWorker')
    slots = next(node.value for node in cls.body if isinstance(node, ast.Assign)
                 and any(isinstance(target, ast.Name) and target.id == 'SENSOR_SLOTS' for target in node.targets))
    worker = SimpleNamespace(config=config, SENSOR_SLOTS=ast.literal_eval(slots))
    namespace['update_sensor_slot_labels'](worker)
    label = worker.SENSOR_SLOTS[59][1]
    assert label.startswith('Roof:')
    assert build_slot_label_map(config)[59]['name'] == label
    assert build_slot_label_map(config)[59]['key'].startswith('sensor_z_')
    editor = chart_editor_context(config, dict(worker.SENSOR_SLOTS),
                                  {'User Sensors': [('sensor_user_59', 'User Slot 59')]})
    assert editor['chart_source_choices']['User Sensors'] == [('sensor_user_59', label)]


@pytest.fixture
def capture_labels(monkeypatch):
    import psutil

    monkeypatch.setattr(psutil, 'sensors_temperatures',
                        lambda: {'cpu': [SimpleNamespace(label='CPU')]}, raising=False)
    namespace = {'__package__': 'indi_allsky', 'constants': constants,
                 'logger': logging.getLogger('indi_allsky')}
    execute([method('indi_allsky/capture.py', 'update_sensor_slot_labels', 'CaptureWorker')], namespace)
    cls = owner('indi_allsky/capture.py', 'CaptureWorker')
    slots = next(node.value for node in cls.body if isinstance(node, ast.Assign)
                 and any(isinstance(target, ast.Name) and target.id == 'SENSOR_SLOTS' for target in node.targets))

    def update(settings):
        worker = SimpleNamespace(config={'TEMP_SENSOR': settings}, SENSOR_SLOTS=ast.literal_eval(slots))
        original = copy.deepcopy(worker.SENSOR_SLOTS)
        namespace['update_sensor_slot_labels'](worker)
        return worker.SENSOR_SLOTS, original

    return update


@pytest.mark.parametrize(('slot_key', 'expected'), [
    (25, 25),
    ('25', 25),
    ('sensor_user_25', 25),
    (125, 25),
])
def test_sensor_slot_index_resolves_supported_legacy_keys(slot_key, expected):
    assert sensor_slots.sensor_slot_index(slot_key) == expected


@pytest.mark.parametrize('slot_key', [True, False, 25.0, None, [], {}])
def test_sensor_slot_index_rejects_unsupported_key_types(slot_key):
    with pytest.raises(TypeError, match='must be a string or integer'):
        sensor_slots.sensor_slot_index(slot_key)


@pytest.mark.parametrize('slot_key', ['unknown', 'sensor_user_60', 999])
def test_sensor_slot_index_rejects_unknown_keys(slot_key):
    with pytest.raises(KeyError):
        sensor_slots.sensor_slot_index(slot_key)


@pytest.mark.parametrize('slot', [25, '25', 'sensor_user_25', 125])
def test_sensor_paths_agree_on_legacy_slot_keys(capture_labels, slot):
    from indi_allsky.sensors_mapping import build_slot_label_map

    settings = {'G_CLASSNAME': 'sensor_data_generator', 'G_USER_VAR_SLOT': slot,
                'G_LABEL': 'Legacy', 'G_TITLE_TEMPLATE': '{label:s}: {probe:s}'}
    config = {'TEMP_SENSOR': settings}
    labels, _ = capture_labels(settings)
    assert labels[25][1] == 'Legacy: Add'
    assert sensor_slots.initialize_sensors(config, [], [])[-1].slot == 25
    assert build_slot_label_map(config)[25]['name'] == labels[25][1]


@pytest.mark.parametrize('metadata', [
    'absent', None, [], {}, {'name': 'Probe'}, {'count': 1},
    {'name': None, 'count': 1}, {'name': 'Probe', 'count': None},
    {'name': 'Probe', 'count': '1'}, {'name': 'Probe', 'count': 1.0},
    {'name': 'Probe', 'count': True}, {'name': 'Probe', 'count': -1},
    {'name': 'Probe', 'count': 51}, {'name': 'Probe', 'count': 10**9},
])
def test_capture_logs_bad_metadata_and_continues(capture_labels, monkeypatch, caplog, metadata):
    class Driver:
        METADATA = metadata

        @classmethod
        def get_labels(cls, pin):
            return ('Temperature',)

    if metadata == 'absent':
        monkeypatch.delattr(Driver, 'METADATA')
    monkeypatch.setattr(sensors, 'kernel_temp_sensor_ds18x20_w1', Driver)
    with caplog.at_level(logging.ERROR, logger='indi_allsky'):
        labels, original = capture_labels({
            'G_CLASSNAME': 'kernel_temp_sensor_ds18x20_w1', 'G_USER_VAR_SLOT': 'sensor_user_10',
            'H_CLASSNAME': 'sensor_data_generator', 'H_USER_VAR_SLOT': 'sensor_user_40',
            'H_LABEL': 'Working', 'H_TITLE_TEMPLATE': '{label:s}: {probe:s}',
        })
    assert labels[10:40] == original[10:40]
    assert labels[40][1] == 'Working: Add'
    assert labels[80][1] == 'cpu/CPU'
    assert 'sensor G' in caplog.text
    assert 'kernel_temp_sensor_ds18x20_w1' in caplog.text


@pytest.mark.parametrize('bad_labels', [None, 'Temperature', (), (123,)])
def test_capture_logs_bad_labels(capture_labels, monkeypatch, caplog, bad_labels):
    class Driver:
        METADATA = {'name': 'Probe', 'count': 1, 'labels': ('Temperature',),
                    'types': (constants.SENSOR_TEMPERATURE,)}

        @classmethod
        def get_labels(cls, pin):
            return bad_labels

    monkeypatch.setattr(sensors, 'kernel_temp_sensor_ds18x20_w1', Driver)
    with caplog.at_level(logging.ERROR, logger='indi_allsky'):
        labels, original = capture_labels({'Z_CLASSNAME': 'kernel_temp_sensor_ds18x20_w1',
                                          'Z_USER_VAR_SLOT': 'sensor_user_59'})
    assert labels[59] == original[59]
    assert labels[80][1] == 'cpu/CPU'
    assert 'sensor Z' in caplog.text


@pytest.mark.parametrize('settings', [
    {'Z_CLASSNAME': 'removed_driver'},
    {'Z_USER_VAR_SLOT': 'invalid'},
    {'Z_USER_VAR_SLOT': None},
    {'Z_TITLE_TEMPLATE': '{missing}'},
    {'Z_TITLE_TEMPLATE': '{probe:z}'},
])
def test_capture_logs_invalid_configuration(capture_labels, caplog, settings):
    with caplog.at_level(logging.ERROR, logger='indi_allsky'):
        labels, original = capture_labels({
            'Z_CLASSNAME': 'sensor_data_generator', 'Z_USER_VAR_SLOT': 'sensor_user_10', **settings})
    assert labels[:60] == original[:60]
    assert labels[80][1] == 'cpu/CPU'
    assert 'sensor Z' in caplog.text


def test_capture_zero_reading_simulator_keeps_labels_unchanged(capture_labels):
    labels, original = capture_labels({'Z_CLASSNAME': 'sensor_simulator', 'Z_USER_VAR_SLOT': 'sensor_user_59'})
    assert labels[:80] == original[:80]
    assert labels[80][1] == 'cpu/CPU'


@pytest.mark.parametrize('metadata', [
    {'name': 'Probe'}, {'count': 1},
    *({'name': 'Probe', 'count': count} for count in (True, -1, 51)),
])
def test_named_mapping_logs_invalid_reading_metadata_and_continues(monkeypatch, caplog, metadata):
    from indi_allsky.sensors_mapping import build_slot_label_map

    class Driver:
        METADATA = metadata

        @classmethod
        def get_labels(cls, pin):
            return ('Temperature',)

    monkeypatch.setattr(sensors, 'sensor_data_generator', Driver)
    with caplog.at_level(logging.ERROR, logger='indi_allsky'):
        mapping = build_slot_label_map({'TEMP_SENSOR': {
            'G_CLASSNAME': 'sensor_data_generator', 'G_USER_VAR_SLOT': 'sensor_user_10',
            'Z_CLASSNAME': 'kernel_temp_sensor_ds18x20_w1', 'Z_USER_VAR_SLOT': 'sensor_user_59',
        }})
    assert set(mapping) == set(range(10)) | {59}
    assert mapping[59]['key'].startswith('sensor_z_')
    assert 'Error building slot label for sensor G' in caplog.text
    assert 'Driver ' in caplog.text


@pytest.mark.parametrize('sequence', [tuple, list])
@pytest.mark.parametrize('count', [0, 1, 50])
def test_capture_accepts_valid_reading_count_limits(capture_labels, monkeypatch, count, sequence):
    from indi_allsky.sensors_mapping import build_slot_label_map

    class Driver:
        METADATA = {'name': 'Probe', 'count': count,
                    'labels': sequence('Reading ' + str(index) for index in range(count)),
                    'types': sequence([constants.SENSOR_TEMPERATURE] * count)}

        @classmethod
        def get_labels(cls, pin):
            return tuple('Reading ' + str(index) for index in range(count))

    monkeypatch.setattr(sensors, 'kernel_temp_sensor_ds18x20_w1', Driver)
    labels, original = capture_labels({'G_CLASSNAME': 'kernel_temp_sensor_ds18x20_w1',
                                      'G_USER_VAR_SLOT': 'sensor_user_10', 'G_TITLE_TEMPLATE': '{probe:s}'})
    assert [label for _, label in labels[10:10 + count]] == list(Driver.get_labels(''))
    assert labels[:10] == original[:10]
    assert labels[10 + count:80] == original[10 + count:80]
    mapping = build_slot_label_map({'TEMP_SENSOR': {
        'G_CLASSNAME': 'kernel_temp_sensor_ds18x20_w1',
        'G_USER_VAR_SLOT': 'sensor_user_10', 'G_TITLE_TEMPLATE': '{probe:s}',
    }})
    assert set(mapping) == set(range(10 + count))
    assert [mapping[index]['name'] for index in range(10, 10 + count)] == list(Driver.get_labels(''))


def test_ajax_save_uses_validated_values_and_preserves_omitted_slots(sensor_form):
    cls = owner('indi_allsky/flask/views.py', 'AjaxConfigView')
    loop = next(node for node in ast.walk(cls) if isinstance(node, ast.For)
                and isinstance(node.iter, ast.Name) and node.iter.id == 'SENSOR_LETTERS')
    config = {'TEMP_SENSOR': {'A_LABEL': 'Original', 'Z_LABEL': 'Keep me'}}
    payload = {'TEMP_SENSOR__G_CLASSNAME': 'kernel_temp_sensor_ds18x20_w1', 'TEMP_SENSOR__G_LABEL': 'Roof'}
    form = sensor_form(data=dict(form_data(), **payload))
    namespace = {'self': SimpleNamespace(indi_allsky_config=config), 'request': SimpleNamespace(json=payload),
                 'form_config': form, 'SENSOR_LETTERS': sensor_slots.SENSOR_LETTERS,
                 'SENSOR_FIELDS': sensor_slots.SENSOR_FIELDS}
    execute([copy.deepcopy(loop)], namespace)
    assert config['TEMP_SENSOR'] == {'A_LABEL': 'Original', 'Z_LABEL': 'Keep me',
                                    'G_CLASSNAME': 'kernel_temp_sensor_ds18x20_w1', 'G_LABEL': 'Roof'}


def render_sensor_editor(sensor_form, settings=None, extra=''):
    from jinja2 import Environment

    form = sensor_form(data=form_data(**(settings or {})))
    form.sensor_letters = sensor_slots.SENSOR_LETTERS
    form.sensor_defaults = sensor_slots.SENSOR_DEFAULTS
    form.sensor_counts = {'kernel_temp_sensor_ds18x20_w1': 1, 'sensor_data_generator': 7}
    template = (ROOT / 'indi_allsky/flask/templates/config/sensors.html').read_text(encoding='utf-8')
    template = template.split('        <!-- Online Weather APIs Card -->')[0]
    rendered = Environment(autoescape=True).from_string(template).render(form_config=form)
    script = (ROOT / 'indi_allsky/flask/static/js/sensor-slots.js').read_text(encoding='utf-8')
    return '<html><body>' + rendered + '</div></div>' + extra + '<script>' + script + '</script></body></html>'


def test_editor_renders_only_configured_cards_and_preserves_keys(sensor_form):
    html = render_sensor_editor(sensor_form, {'C_CLASSNAME': 'kernel_temp_sensor_ds18x20_w1'})
    assert html.count('data-sensor-slot=') == 26
    assert html.count('hidden>') == 25
    assert 'TEMP_SENSOR__Z_CLASSNAME' in html
    assert 'value="Sensor Z"' in html


def test_editor_add_remove_and_readd_reset_submitted_values(sensor_form):
    playwright = pytest.importorskip('playwright.sync_api')
    with playwright.sync_playwright() as driver:
        try:
            browser = driver.chromium.launch(channel='msedge', headless=True)
        except playwright.Error:
            pytest.skip('No Microsoft Edge available for sensor editor checks')
        try:
            page = browser.new_page()
            page.set_content(render_sensor_editor(sensor_form, {'C_CLASSNAME': 'kernel_temp_sensor_ds18x20_w1'}))
            card_a = page.locator('[data-sensor-slot="A"]')
            card_b = page.locator('[data-sensor-slot="B"]')
            card_c = page.locator('[data-sensor-slot="C"]')
            card_d = page.locator('[data-sensor-slot="D"]')

            page.locator('#add-sensor-slot').click()
            assert card_a.is_visible() and card_c.is_visible()
            card_a.locator('#TEMP_SENSOR__A_LABEL').fill('Roof')
            card_a.locator('#TEMP_SENSOR__A_PIN_1').fill('D12')
            card_a.locator('#TEMP_SENSOR__A_CLASSNAME').select_option('sensor_data_generator')
            assert card_a.locator('#TEMP_SENSOR__A_USER_VAR_SLOT').input_value() == 'sensor_user_10'

            # B starts inside A's seven readings (10-16), so selecting a driver moves it past them.
            page.locator('#add-sensor-slot').click()
            card_b.locator('#TEMP_SENSOR__B_USER_VAR_SLOT').select_option('sensor_user_10')
            page.evaluate('''() => {
                window.slotChanges = [];
                document.getElementById('TEMP_SENSOR__B_USER_VAR_SLOT')
                    .addEventListener('change', event => window.slotChanges.push(event.target.value));
            }''')
            card_b.locator('#TEMP_SENSOR__B_CLASSNAME').select_option('kernel_temp_sensor_ds18x20_w1')
            assert card_b.locator('#TEMP_SENSOR__B_USER_VAR_SLOT').input_value() == 'sensor_user_17'
            assert page.evaluate('window.slotChanges') == ['sensor_user_17']

            page.evaluate('''() => {
                const error = document.getElementById('TEMP_SENSOR__A_LABEL-error');
                error.textContent = 'Old error';
                error.style.display = '';
                document.getElementById('TEMP_SENSOR__A_LABEL').classList.add('tw:input-error');
            }''')
            card_a.locator('[data-remove-sensor]').click()
            assert not card_a.is_visible()
            assert card_b.is_visible() and card_c.is_visible()
            defaults = sensor_slots.SENSOR_DEFAULTS['A']
            for field, value in defaults.items():
                assert card_a.locator('#TEMP_SENSOR__A_' + field).input_value() == value
            assert page.evaluate("document.getElementById('TEMP_SENSOR__A_LABEL-error').style.display") == 'none'
            assert 'tw:input-error' not in card_a.locator('#TEMP_SENSOR__A_LABEL').get_attribute('class')

            page.locator('#add-sensor-slot').click()
            assert card_a.is_visible()
            assert card_a.locator('#TEMP_SENSOR__A_LABEL').input_value() == 'Sensor A'
            assert card_a.locator('#TEMP_SENSOR__A_PIN_1').input_value() == 'D5'
            card_a.locator('#TEMP_SENSOR__A_CLASSNAME').select_option('sensor_data_generator')
            assert card_a.locator('#TEMP_SENSOR__A_USER_VAR_SLOT').input_value() == 'sensor_user_10'

            # D keeps its default start when its seven readings (40-46) are free.
            page.locator('#add-sensor-slot').click()
            card_d.locator('#TEMP_SENSOR__D_CLASSNAME').select_option('sensor_data_generator')
            assert card_d.locator('#TEMP_SENSOR__D_USER_VAR_SLOT').input_value() == 'sensor_user_40'

            # A driver without a valid reading count leaves the slot for server validation to report.
            unknown = page.evaluate('''() => [...document.getElementById('TEMP_SENSOR__D_CLASSNAME').options]
                .map(option => option.value)
                .find(value => value && !['kernel_temp_sensor_ds18x20_w1', 'sensor_data_generator'].includes(value))''')
            card_d.locator('#TEMP_SENSOR__D_CLASSNAME').select_option(unknown)
            assert card_d.locator('#TEMP_SENSOR__D_USER_VAR_SLOT').input_value() == 'sensor_user_40'
            assert 'Not enough' not in page.locator('#sensor-slot-status').text_content()
            card_d.locator('[data-remove-sensor]').click()

            submitted = page.evaluate('''() => Object.fromEntries([...document.querySelectorAll('[id^="TEMP_SENSOR__"]')]
                .filter(field => field.matches('input:not([type="checkbox"]), select'))
                .map(field => [field.id, field.value]))''')
            assert submitted['TEMP_SENSOR__D_CLASSNAME'] == ''
            assert submitted['TEMP_SENSOR__D_USER_VAR_SLOT'] == 'sensor_user_40'
            form = sensor_form(data={**form_data(), **submitted})
            assert form.validate_sensors(), form.errors
        finally:
            browser.close()


def test_removing_sensor_releases_chart_sources(sensor_form):
    playwright = pytest.importorskip('playwright.sync_api')
    options = ('<option value="kpindex">K-Index</option>'
               '<option value="sensor_user_0">(0) User Slot - Camera Temp</option>'
               '<option value="sensor_user_12">(12) Generator - Roof - Humidity</option>'
               '<option value="sensor_user_17">(17) DS18x20 - Shed - Temp</option>')
    charts = ''.join(
        f'<select id="CHARTS__CUSTOM_SLOT_{chart}">{options}</select>'
        f'<div id="CHARTS__CUSTOM_SLOT_{chart}-error" style="display: none;"></div>'
        for chart in (1, 2, 3))
    html = render_sensor_editor(sensor_form, {'A_CLASSNAME': 'sensor_data_generator', 'A_LABEL': 'Roof',
                                              'B_CLASSNAME': 'kernel_temp_sensor_ds18x20_w1',
                                              'B_USER_VAR_SLOT': 'sensor_user_17'}, charts)
    with playwright.sync_playwright() as driver:
        try:
            browser = driver.chromium.launch(channel='msedge', headless=True)
        except playwright.Error:
            pytest.skip('No Microsoft Edge available for sensor editor checks')
        try:
            page = browser.new_page()
            page.set_content(html)
            page.locator('#CHARTS__CUSTOM_SLOT_1').select_option('sensor_user_12')
            page.locator('#CHARTS__CUSTOM_SLOT_2').select_option('sensor_user_17')
            page.locator('#CHARTS__CUSTOM_SLOT_3').select_option('sensor_user_12')

            # A's seven readings are 10-16, so charts on slot 12 are affected and slot 17 (B) is not.
            page.locator('[data-sensor-slot="A"] [data-remove-sensor]').click()
            status = page.locator('#sensor-slot-status').text_content()
            assert 'Chart slots 1, 3 were using its readings and now use the camera temperature' in status
            assert page.locator('#CHARTS__CUSTOM_SLOT_1-error').is_visible()
            assert 'Sensor A was removed; switched to (0) User Slot - Camera Temp' in \
                page.locator('#CHARTS__CUSTOM_SLOT_1-error').text_content()
            assert not page.locator('#CHARTS__CUSTOM_SLOT_2-error').is_visible()
            assert page.locator('#CHARTS__CUSTOM_SLOT_1 option[value="sensor_user_12"]').text_content() == 'User Slot 12'
            assert 'Shed' in page.locator('#CHARTS__CUSTOM_SLOT_2 option[value="sensor_user_17"]').text_content()
            assert page.locator('#CHARTS__CUSTOM_SLOT_1').input_value() == 'sensor_user_0'
            assert page.locator('#CHARTS__CUSTOM_SLOT_3').input_value() == 'sensor_user_0'
            assert page.locator('#CHARTS__CUSTOM_SLOT_2').input_value() == 'sensor_user_17'

            page.locator('#CHARTS__CUSTOM_SLOT_1').select_option('kpindex')
            assert not page.locator('#CHARTS__CUSTOM_SLOT_1-error').is_visible()

            page.locator('[data-sensor-slot="B"] [data-remove-sensor]').click()
            assert 'Chart slot 2 was using its readings and now uses the camera temperature' in \
                page.locator('#sensor-slot-status').text_content()
            assert page.locator('#CHARTS__CUSTOM_SLOT_2').input_value() == 'sensor_user_0'
            assert page.locator('#CHARTS__CUSTOM_SLOT_1').input_value() == 'kpindex'
        finally:
            browser.close()


def test_remove_buttons_use_destructive_styling(sensor_form):
    html = render_sensor_editor(sensor_form, {'A_CLASSNAME': 'kernel_temp_sensor_ds18x20_w1'})
    buttons = re.findall(r'<button[^>]* data-remove-sensor\b[^>]*>.*?</button>', html, re.DOTALL)
    assert len(buttons) == 26
    for letter, button in zip(sensor_slots.SENSOR_LETTERS, buttons):
        classes = re.search(r'class="([^"]+)"', button)[1].split()
        assert {'tw:btn', 'tw:btn-error', 'tw:btn-outline'} <= set(classes)
        assert 'tw:btn-ghost' not in classes
        assert f'aria-label="Remove Sensor {letter}"' in button
        assert 'tw:icon-[lucide--trash-2]' in button
        assert 'aria-hidden="true"' in button


def test_ui_serializes_all_26_slots_and_keeps_global_sensor_settings():
    from jinja2 import Environment

    current = (ROOT / 'indi_allsky/flask/templates/config.html').read_text(encoding='utf-8')
    block = current.split('const field_names = [', 1)[1].split('];', 1)[0]
    rendered = Environment().from_string(block).render(form_config=SimpleNamespace(sensor_letters=sensor_slots.SENSOR_LETTERS))
    keys = re.findall(r"'([A-Z][A-Z0-9_]+)'", rendered)
    assert set(form_data()) <= set(keys)
    assert 'TEMP_SENSOR__MQTT_HOST' in keys
    assert 'TEMP_SENSOR__OPENWEATHERMAP_APIKEY' in keys
    assert len(keys) == len(set(keys))
