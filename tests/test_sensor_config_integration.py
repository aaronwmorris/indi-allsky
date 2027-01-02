import ast
import copy
import ipaddress
import json
import logging
import socket
import sys
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import flask
from cryptography.fernet import Fernet
from flask_sqlalchemy import SQLAlchemy
import psutil
import pytest

from indi_allsky import asi676mc, constants, sensor_slots
from indi_allsky import cloudiness_constants
from indi_allsky.devices import sensors
from indi_allsky.devices.exceptions import DeviceControlException, SensorException
from indi_allsky.exceptions import ConfigSaveException
from indi_allsky.sensors_mapping import build_slot_label_map
from indi_allsky.version import __config_level__
from tests.test_sensor_slots import execute, method, owner, tree


@pytest.fixture(autouse=True)
def capture_sensor_logs(monkeypatch):
    monkeypatch.setattr(logging.getLogger('indi_allsky'), 'propagate', True)


@pytest.fixture
def config_endpoint(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    app = flask.Flask(__name__)
    app.config.update(TESTING=True, LOGIN_DISABLED=True, WTF_CSRF_ENABLED=False,
                      SECRET_KEY='sensor-tests', SQLALCHEMY_DATABASE_URI='sqlite://',
                      PASSWORD_KEY=Fernet.generate_key().decode())
    db = SQLAlchemy(app)

    # Use the production schema, form, views and persistence classes, isolating
    # only application bootstrap and unrelated Linux/camera services.
    models = tree('indi_allsky/flask/models.py')
    models.body = [node for node in models.body if not (
        isinstance(node, ast.ImportFrom) and node.level == 1 and node.module is None)]
    namespace = execute(models.body, {'__name__': 'sensor_test_models', 'db': db})
    forms = tree('indi_allsky/flask/forms.py')
    forms.body = [node for node in forms.body if not (
        isinstance(node, ast.Import) and any(name.name == 'dbus' for name in node.names)
    ) and not (
        isinstance(node, ast.ImportFrom) and node.level == 1 and node.module in (None, 'models')
    )]
    namespace.update(__package__='indi_allsky.flask')
    namespace.update({name: value for name, value in vars(cloudiness_constants).items()
                      if name.startswith('CLOUDINESS_')})
    execute(forms.body, namespace)
    namespace.update(
        SENSOR_DEFAULTS=sensor_slots.SENSOR_DEFAULTS, SENSOR_LETTERS=sensor_slots.SENSOR_LETTERS,
        SENSOR_FIELDS=sensor_slots.SENSOR_FIELDS, sensor_form_data=sensor_slots.sensor_form_data,
        OrderedDict=OrderedDict,
        Path=Path, datetime=datetime, timezone=timezone, Fernet=Fernet,
        ConfigSaveException=ConfigSaveException, app=flask.current_app,
        logger=logging.getLogger('sensor-tests'), __config_level__=__config_level__,
    )
    config = tree('indi_allsky/config.py')
    config_namespace = dict(namespace, __package__='indi_allsky')
    execute([node for node in config.body if isinstance(node, ast.ClassDef)
             and node.name in ('IndiAllSkyConfigBase', 'IndiAllSkyConfig')],
            config_namespace)
    namespace.update({name: config_namespace[name] for name in ('IndiAllSkyConfigBase', 'IndiAllSkyConfig')})

    class FormView:
        def get_context(self):
            return {}

    namespace.update(
        FormView=FormView, BaseView=object, login_required=lambda func: func,
        admin_required=lambda func: func,
        request=flask.request, jsonify=flask.jsonify, asi676mc=asi676mc,
        socket=socket, ipaddress=ipaddress, json=json,
        _visible_asi676mc_cameras=lambda: [],
    )
    execute([owner('indi_allsky/flask/views.py', name)
             for name in ('ConfigView', 'AjaxConfigView')], namespace)
    monkeypatch.setattr(psutil, 'sensors_temperatures', lambda: {}, raising=False)
    monkeypatch.setattr(psutil, 'net_if_addrs', lambda: {})
    app.add_url_rule('/youtube-callback', 'indi_allsky.youtube_oauth2callback_view',
                     lambda: '')

    with app.app_context():
        db.create_all()
        User = namespace['IndiAllSkyDbUserTable']
        db.session.add(User(username='system', password='unused', name='System',
                            email='system@example.org', active=True, admin=True))
        Config = namespace['IndiAllSkyConfig']
        defaults = copy.deepcopy(Config._base_config)
        defaults.update(IMAGE_FOLDER='.', VARLIB_FOLDER='.', IMAGE_EXPORT_FOLDER='.')
        for letter in sensor_slots.SENSOR_LETTERS[6:]:
            for field in sensor_slots.SENSOR_FIELDS:
                del defaults['TEMP_SENSOR'][letter + '_' + field]
        db.session.add(namespace['IndiAllSkyDbConfigTable'](
            data=defaults, level='test', note='initial'))
        db.session.commit()

        def context():
            view = namespace['ConfigView']()
            view.indi_allsky_config = Config().config
            view.indi_allsky_config_id = 1
            view.camera = SimpleNamespace(minGain=0, maxGain=100, minBinning=1,
                                          maxBinning=4, minExposure=0.001, maxExposure=120)
            view.latest_image_entry = None
            view.validate_longitude_timezone = lambda: True
            view._miscDb = SimpleNamespace(getState=lambda name: None)
            return view.get_context()

        @app.get('/config')
        def get_config():
            form = context()['form_config']
            return flask.jsonify({field.name: field.data for field in form})

        @app.post('/config')
        def save_config():
            view = namespace['AjaxConfigView']()
            view._indi_allsky_config_obj = Config()
            view.indi_allsky_config = view._indi_allsky_config_obj.config
            return view.dispatch_request()

        yield app.test_client(), Config, namespace, context
        db.session.remove()
        db.drop_all()


@pytest.mark.parametrize('encrypted', [False, True])
def test_all_letters_survive_production_save_reload_and_remove(config_endpoint, encrypted):
    from indi_allsky.charts import chart_configuration

    client, Config, _, _ = config_endpoint
    charts = chart_configuration({'CHARTS': {
        'CUSTOM': [{'id': 'roof', 'source': 'sensor_user_35', 'label': 'Roof'}],
        'SAVED_IMAGE_IDS': ['roof'],
    }})
    initial = Config()
    initial.config['CHARTS'] = charts
    initial.save('system', 'chart settings')
    payload = client.get('/config').get_json()
    payload['ENCRYPT_PASSWORDS'] = encrypted
    for index, letter in enumerate(sensor_slots.SENSOR_LETTERS):
        payload.update({
            'TEMP_SENSOR__' + letter + '_CLASSNAME': 'kernel_temp_sensor_ds18x20_w1',
            'TEMP_SENSOR__' + letter + '_LABEL': 'Roof ' + letter,
            'TEMP_SENSOR__' + letter + '_USER_VAR_SLOT': 'sensor_user_' + str(10 + index),
        })
    response = client.post('/config', json=payload)
    assert response.status_code == 200, response.get_json()
    config = Config().config
    assert config['ENCRYPT_PASSWORDS'] is encrypted
    assert config['CHARTS'] == charts
    saved = config['TEMP_SENSOR']
    assert all(saved[letter + '_LABEL'] == 'Roof ' + letter for letter in sensor_slots.SENSOR_LETTERS)
    reloaded = client.get('/config').get_json()
    assert all(reloaded[key] == value for key, value in payload.items() if key.startswith('TEMP_SENSOR__'))
    reloaded['TEMP_SENSOR__G_CLASSNAME'] = ''
    response = client.post('/config', json=reloaded)
    assert response.status_code == 200, response.get_json()
    assert Config().config['TEMP_SENSOR']['G_CLASSNAME'] == ''
    assert Config().config['CHARTS'] == charts
    assert client.get('/config').get_json()['TEMP_SENSOR__G_CLASSNAME'] == ''


@pytest.mark.parametrize('letter', ['G', 'Z'])
def test_extended_cloud_sensor_configuration_survives_save_reload(config_endpoint, letter):
    client, Config, _, context = config_endpoint
    payload = client.get('/config').get_json()
    payload.update({
        f'TEMP_SENSOR__{letter}_CLASSNAME': 'blinka_temp_sensor_mlx90614_i2c',
        f'TEMP_SENSOR__{letter}_USER_VAR_SLOT': 'sensor_user_35',
        'TEMP_SENSOR__CLOUDINESS_INDEX_ENABLE': True,
        'TEMP_SENSOR__CLOUDINESS_INDEX_SENSOR': 'sensor_user_35',
        'TEMP_SENSOR__CLOUDINESS_INDEX_CLEAR_TEMP': -20.0,
        'TEMP_SENSOR__CLOUDINESS_INDEX_CLOUDY_TEMP': 10.0,
        'TEMP_SENSOR__CLOUDINESS_INDEX_CLEAR_GROUND_TEMP': 10.0,
        'TEMP_SENSOR__CLOUDINESS_INDEX_CLOUDY_GROUND_TEMP': 10.0,
    })
    response = client.post('/config', json=payload)
    assert response.status_code == 200, response.get_json()
    assert Config().config['TEMP_SENSOR']['CLOUDINESS_INDEX_SENSOR'] == 'sensor_user_35'
    reloaded = client.get('/config').get_json()
    assert reloaded['TEMP_SENSOR__CLOUDINESS_INDEX_ENABLE'] is True
    assert reloaded[f'TEMP_SENSOR__{letter}_CLASSNAME'] == 'blinka_temp_sensor_mlx90614_i2c'
    with flask.current_app.test_request_context():
        form = context()['form_config']
        choices = form.TEMP_SENSOR__CLOUDINESS_INDEX_SENSOR.choices
        assert 'sensor_user_35' in dict(choices['MLX Cloudiness Sensors'])
        assert form.cloud_sensor_labels['blinka_temp_sensor_mlx90614_i2c']


def test_star_count_alone_can_be_saved_with_an_mlx_sensor_detected(config_endpoint):
    client, Config, _, _ = config_endpoint
    payload = client.get('/config').get_json()
    assert payload['TEMP_SENSOR__CLOUDINESS_INDEX_MLX_ENABLE'] is True
    payload.update({
        'DETECT_STARS': True,
        'TEMP_SENSOR__G_CLASSNAME': 'blinka_temp_sensor_mlx90614_i2c',
        'TEMP_SENSOR__G_USER_VAR_SLOT': 'sensor_user_35',
        'TEMP_SENSOR__CLOUDINESS_INDEX_ENABLE': True,
        'TEMP_SENSOR__CLOUDINESS_INDEX_MLX_ENABLE': False,
        'TEMP_SENSOR__CLOUDINESS_INDEX_STARS_ENABLE': True,
        'TEMP_SENSOR__CLOUDINESS_INDEX_STARS_CLEAR_COUNT': '115',
    })

    # The untouched (all zero) MLX calibration must not block a star-only save.
    response = client.post('/config', json=payload)
    assert response.status_code == 200, response.get_json()
    assert Config().config['TEMP_SENSOR']['CLOUDINESS_INDEX_MLX_ENABLE'] is False
    assert client.get('/config').get_json()['TEMP_SENSOR__CLOUDINESS_INDEX_MLX_ENABLE'] is False


def test_star_only_cloudiness_settings_survive_save_reload_and_remain_usable(config_endpoint):
    from indi_allsky.cloudiness import calculate_cloudiness_from_star_count

    client, Config, _, _ = config_endpoint
    payload = client.get('/config').get_json()
    payload.update({
        'DETECT_STARS': True,
        'TEMP_SENSOR__CLOUDINESS_INDEX_ENABLE': True,
        'TEMP_SENSOR__CLOUDINESS_INDEX_STARS_ENABLE': True,
        'TEMP_SENSOR__CLOUDINESS_INDEX_STARS_MIN_COUNT': 15,
        'TEMP_SENSOR__CLOUDINESS_INDEX_STARS_CLEAR_COUNT': json.dumps({'17': 115}),
        'TEMP_SENSOR__CLOUDINESS_INDEX_STARS_WEIGHT': 0.35,
    })

    response = client.post('/config', json=payload)
    assert response.status_code == 200, response.get_json()

    saved = Config().config['TEMP_SENSOR']
    assert saved['CLOUDINESS_INDEX_STARS_ENABLE'] is True
    assert saved['CLOUDINESS_INDEX_STARS_MIN_COUNT'] == 15
    assert saved['CLOUDINESS_INDEX_STARS_CLEAR_COUNT'] == {'17': 115}

    reloaded = client.get('/config').get_json()
    assert reloaded['TEMP_SENSOR__CLOUDINESS_INDEX_STARS_ENABLE'] is True
    assert reloaded['TEMP_SENSOR__CLOUDINESS_INDEX_STARS_MIN_COUNT'] == 15
    assert json.loads(reloaded['TEMP_SENSOR__CLOUDINESS_INDEX_STARS_CLEAR_COUNT']) == {'17': 115}

    # The persisted star-only calibration still produces a usable index.
    assert calculate_cloudiness_from_star_count(
        65,
        saved['CLOUDINESS_INDEX_STARS_CLEAR_COUNT']['17'],
        saved['CLOUDINESS_INDEX_STARS_MIN_COUNT'],
    ) == 50.0

    # Older clients may omit the newly added field; retain the saved floor.
    legacy_payload = dict(reloaded)
    legacy_payload.pop('TEMP_SENSOR__CLOUDINESS_INDEX_STARS_MIN_COUNT')
    response = client.post('/config', json=legacy_payload)
    assert response.status_code == 200, response.get_json()
    assert Config().config['TEMP_SENSOR']['CLOUDINESS_INDEX_STARS_MIN_COUNT'] == 15


@pytest.mark.parametrize('blank', [None, ''])
@pytest.mark.parametrize('disabled', [
    {'TEMP_SENSOR__CLOUDINESS_INDEX_ENABLE': False},
    {
        'TEMP_SENSOR__CLOUDINESS_INDEX_ENABLE': True,
        'TEMP_SENSOR__CLOUDINESS_INDEX_STARS_ENABLE': False,
        'TEMP_SENSOR__G_CLASSNAME': 'blinka_temp_sensor_mlx90614_i2c',
        'TEMP_SENSOR__G_USER_VAR_SLOT': 'sensor_user_35',
        'TEMP_SENSOR__CLOUDINESS_INDEX_CLEAR_TEMP': -10.0,
        'TEMP_SENSOR__CLOUDINESS_INDEX_CLOUDY_TEMP': 5.0,
        'TEMP_SENSOR__CLOUDINESS_INDEX_CLEAR_GROUND_TEMP': 10.0,
        'TEMP_SENSOR__CLOUDINESS_INDEX_CLOUDY_GROUND_TEMP': 10.0,
    },
])
def test_blank_star_floor_is_ignored_while_star_count_is_disabled(config_endpoint, disabled, blank):
    client, Config, _, _ = config_endpoint
    payload = client.get('/config').get_json()
    payload['TEMP_SENSOR__CLOUDINESS_INDEX_STARS_MIN_COUNT'] = 15
    assert client.post('/config', json=payload).status_code == 200

    payload.update(disabled, TEMP_SENSOR__CLOUDINESS_INDEX_STARS_MIN_COUNT=blank)
    response = client.post('/config', json=payload)

    assert response.status_code == 200, response.get_json()
    assert Config().config['TEMP_SENSOR']['CLOUDINESS_INDEX_STARS_MIN_COUNT'] == 15


def test_omitted_configured_sensor_is_still_validated(config_endpoint):
    client, Config, _, _ = config_endpoint
    payload = client.get('/config').get_json()
    payload.update(TEMP_SENSOR__Z_CLASSNAME='kernel_temp_sensor_ds18x20_w1',
                   TEMP_SENSOR__Z_USER_VAR_SLOT='sensor_user_10')
    response = client.post('/config', json=payload)
    assert response.status_code == 200, response.get_json()
    legacy_payload = {key: value for key, value in payload.items()
                      if not key.startswith('TEMP_SENSOR__Z_')}
    legacy_payload.update(TEMP_SENSOR__A_CLASSNAME='kernel_temp_sensor_ds18x20_w1',
                          TEMP_SENSOR__A_USER_VAR_SLOT='sensor_user_10')
    previous_id = Config().config_id
    response = client.post('/config', json=legacy_payload)
    assert response.status_code == 400, response.get_json()
    assert any('Overlapping' in error for error in response.get_json()['TEMP_SENSOR__Z_USER_VAR_SLOT'])
    assert Config().config_id == previous_id


@pytest.mark.parametrize('letter', ['A', 'F', 'G', 'Z'])
def test_i2c_sensor_without_pins_survives_save_reload(config_endpoint, monkeypatch, letter):
    client, Config, _, _ = config_endpoint
    monkeypatch.setitem(sys.modules, 'board', None)
    payload = client.get('/config').get_json()
    payload.update({
        'TEMP_SENSOR__' + letter + '_CLASSNAME': 'blinka_temp_sensor_bme280_i2c',
        'TEMP_SENSOR__' + letter + '_PIN_1': '',
        'TEMP_SENSOR__' + letter + '_PIN_2': '',
        'TEMP_SENSOR__' + letter + '_USER_VAR_SLOT': 'sensor_user_10',
    })
    response = client.post('/config', json=payload)
    assert response.status_code == 200, response.get_json()
    saved = Config().config['TEMP_SENSOR']
    assert saved[letter + '_CLASSNAME'] == 'blinka_temp_sensor_bme280_i2c'
    assert saved[letter + '_PIN_1'] == saved[letter + '_PIN_2'] == ''
    reloaded = client.get('/config').get_json()
    assert all(reloaded[key] == value for key, value in payload.items()
               if key.startswith('TEMP_SENSOR__' + letter + '_'))


@pytest.mark.parametrize('letter', ['A', 'G', 'Z'])
@pytest.mark.parametrize('classname', ['blinka_rain_sensor_fc37', 'blinka_rain_sensor_wh_sp_rg'])
def test_gpio_rain_sensor_save_reload_requires_pin_not_i2c_address(config_endpoint, monkeypatch, letter, classname):
    client, Config, _, _ = config_endpoint
    monkeypatch.setitem(sys.modules, 'board', SimpleNamespace(D5=5))
    payload = client.get('/config').get_json()
    prefix = 'TEMP_SENSOR__' + letter + '_'
    payload.update({
        prefix + 'CLASSNAME': classname,
        prefix + 'PIN_1': '',
        prefix + 'PIN_2': '',
        prefix + 'I2C_ADDRESS': '',
        prefix + 'USER_VAR_SLOT': 'sensor_user_10',
    })
    response = client.post('/config', json=payload)
    assert response.status_code == 400
    assert 'PIN must be defined' in response.get_json()[prefix + 'PIN_1']
    payload[prefix + 'PIN_1'] = 'D5'
    response = client.post('/config', json=payload)
    assert response.status_code == 200, response.get_json()
    settings = Config().config['TEMP_SENSOR']
    assert settings[letter + '_CLASSNAME'] == classname
    assert settings[letter + '_I2C_ADDRESS'] == ''
    assert client.get('/config').get_json()[prefix + 'PIN_1'] == 'D5'


def test_legacy_save_payload_preserves_new_sensor_fields(config_endpoint):
    client, Config, _, _ = config_endpoint
    payload = client.get('/config').get_json()
    payload.update(TEMP_SENSOR__Z_CLASSNAME='kernel_temp_sensor_ds18x20_w1',
                   TEMP_SENSOR__Z_USER_VAR_SLOT='sensor_user_59',
                   TEMP_SENSOR__Z_LABEL='Roof probe', TEMP_SENSOR__Z_PIN_1='28-0123456789ab',
                   TEMP_SENSOR__Z_TITLE_TEMPLATE='{label:s}: {probe:s}')
    response = client.post('/config', json=payload)
    assert response.status_code == 200, response.get_json()
    saved = copy.deepcopy(Config().config['TEMP_SENSOR'])
    omitted = {f'TEMP_SENSOR__{letter}_{field}' for letter in sensor_slots.SENSOR_LETTERS[6:]
               for field in sensor_slots.SENSOR_FIELDS}
    legacy_payload = {key: value for key, value in payload.items() if key not in omitted}
    response = client.post('/config', json=legacy_payload)
    assert response.status_code == 200, response.get_json()
    assert Config().config['TEMP_SENSOR'] == saved
    assert client.get('/config').get_json()['TEMP_SENSOR__Z_LABEL'] == 'Roof probe'


def test_invalid_new_driver_does_not_create_saved_configuration(config_endpoint):
    client, Config, _, _ = config_endpoint
    payload = client.get('/config').get_json()
    payload['TEMP_SENSOR__Z_CLASSNAME'] = 'unknown'
    previous_id = Config().config_id
    response = client.post('/config', json=payload)
    assert response.status_code == 400, response.get_json()
    assert response.get_json()['TEMP_SENSOR__Z_CLASSNAME']
    assert Config().config_id == previous_id


@pytest.mark.parametrize('metadata', [
    'absent', None, [], {}, {'name': 'Probe'},
    {'name': 'Probe', 'count': None}, {'name': 'Probe', 'count': '1'},
    {'name': 'Probe', 'count': 1.0}, {'name': 'Probe', 'count': True},
    {'name': 'Probe', 'count': -1}, {'name': 'Probe', 'count': 10**9},
    {'count': 1}, {'name': None, 'count': 1},
    {'name': 'Probe', 'count': 1, 'labels': (), 'types': (constants.SENSOR_MISC,)},
    {'name': 'Probe', 'count': 1, 'labels': ('Temperature',), 'types': (True,)},
])
def test_malformed_driver_metadata_is_a_form_error_not_a_crash(config_endpoint, monkeypatch, metadata):
    client, Config, _, _ = config_endpoint
    payload = client.get('/config').get_json()

    class Driver:
        METADATA = metadata

        @classmethod
        def get_labels(cls, pin):
            return ('Temperature',)

    if metadata == 'absent':
        monkeypatch.delattr(Driver, 'METADATA')
    monkeypatch.setattr(sensors, 'kernel_temp_sensor_ds18x20_w1', Driver)
    assert client.get('/config').status_code == 200
    payload['TEMP_SENSOR__Z_CLASSNAME'] = 'kernel_temp_sensor_ds18x20_w1'
    previous_id = Config().config_id
    response = client.post('/config', json=payload)
    assert response.status_code == 400, response.get_json()
    assert any('metadata' in error.lower() for error in response.get_json()['TEMP_SENSOR__Z_CLASSNAME'])
    assert Config().config_id == previous_id


@pytest.mark.parametrize('count, slot, valid', [
    (0, 59, True), (1, 59, True), (7, 53, True),
    (7, 54, False), (50, 10, True), (50, 11, False),
])
def test_valid_metadata_counts_preserve_existing_reading_capacity(config_endpoint, monkeypatch, count, slot, valid):
    client, Config, _, _ = config_endpoint
    payload = client.get('/config').get_json()

    class Driver:
        METADATA = {'name': 'Probe', 'count': count,
                    'labels': tuple('Reading ' + str(index) for index in range(count)),
                    'types': (constants.SENSOR_TEMPERATURE,) * count}

        @classmethod
        def get_labels(cls, pin):
            return tuple('Reading ' + str(index) for index in range(count))

    monkeypatch.setattr(sensors, 'kernel_temp_sensor_ds18x20_w1', Driver)
    payload.update(TEMP_SENSOR__Z_CLASSNAME='kernel_temp_sensor_ds18x20_w1',
                   TEMP_SENSOR__Z_USER_VAR_SLOT='sensor_user_' + str(slot))
    response = client.post('/config', json=payload)
    assert response.status_code == (200 if valid else 400), response.get_json()
    if valid:
        assert Config().config['TEMP_SENSOR']['Z_CLASSNAME'] == 'kernel_temp_sensor_ds18x20_w1'
    else:
        assert any('Not enough' in error for error in response.get_json()['TEMP_SENSOR__Z_USER_VAR_SLOT'])


def test_invalid_slot_is_rejected_before_malformed_metadata(config_endpoint, monkeypatch):
    client, Config, _, _ = config_endpoint
    payload = client.get('/config').get_json()
    monkeypatch.setattr(sensors, 'kernel_temp_sensor_ds18x20_w1', SimpleNamespace(METADATA=None))
    payload.update(TEMP_SENSOR__Z_CLASSNAME='kernel_temp_sensor_ds18x20_w1',
                   TEMP_SENSOR__Z_USER_VAR_SLOT='sensor_user_60')
    previous_id = Config().config_id
    response = client.post('/config', json=payload)
    assert response.status_code == 400, response.get_json()
    assert response.get_json()['TEMP_SENSOR__Z_USER_VAR_SLOT']
    assert Config().config_id == previous_id


def test_metadata_error_is_not_obscured_by_gpio_setup(config_endpoint, monkeypatch):
    client, _, _, _ = config_endpoint
    payload = client.get('/config').get_json()
    monkeypatch.setattr(sensors, 'blinka_temp_sensor_dht22', SimpleNamespace(METADATA=None))
    monkeypatch.setitem(sys.modules, 'board', SimpleNamespace())
    payload.update(TEMP_SENSOR__Z_CLASSNAME='blinka_temp_sensor_dht22', TEMP_SENSOR__Z_PIN_1='D5')
    response = client.post('/config', json=payload)
    assert response.status_code == 400, response.get_json()
    assert any('metadata' in error.lower() for error in response.get_json()['TEMP_SENSOR__Z_CLASSNAME'])
    assert 'TEMP_SENSOR__Z_PIN_1' not in response.get_json()


@pytest.mark.parametrize('labels', [None, 'Temperature', (), (123,)])
def test_bad_labels_in_saved_driver_configuration_leave_editor_accessible(config_endpoint, monkeypatch, labels):
    client, Config, _, _ = config_endpoint

    class Driver:
        METADATA = {'name': 'Probe', 'count': 1, 'labels': ('Temperature',),
                    'types': (constants.SENSOR_TEMPERATURE,)}

        @classmethod
        def get_labels(cls, pin):
            return labels

    config = Config()
    config.config['TEMP_SENSOR']['Z_CLASSNAME'] = 'kernel_temp_sensor_ds18x20_w1'
    config.save('system', 'legacy sensor configuration')
    monkeypatch.setattr(sensors, 'kernel_temp_sensor_ds18x20_w1', Driver)
    response = client.get('/config')
    assert response.status_code == 200
    previous_id = Config().config_id
    response = client.post('/config', json=response.get_json())
    assert response.status_code == 400, response.get_json()
    assert response.get_json()['TEMP_SENSOR__Z_CLASSNAME']
    assert Config().config_id == previous_id


def test_removed_sensor_does_not_leak_labels_into_next_form(config_endpoint):
    client, _, _, context = config_endpoint
    payload = client.get('/config').get_json()
    payload.update(TEMP_SENSOR__Z_CLASSNAME='kernel_temp_sensor_ds18x20_w1',
                   TEMP_SENSOR__Z_LABEL='Roof probe', TEMP_SENSOR__Z_USER_VAR_SLOT='sensor_user_59')
    response = client.post('/config', json=payload)
    assert response.status_code == 200, response.get_json()
    with flask.current_app.test_request_context():
        configured_form = context()['form_config']
        assert 'Roof probe' in configured_form.SENSOR_SLOT_choices['User Sensors'][59][1]
    payload['TEMP_SENSOR__Z_CLASSNAME'] = ''
    response = client.post('/config', json=payload)
    assert response.status_code == 200, response.get_json()
    with flask.current_app.test_request_context():
        removed_form = context()['form_config']
        assert 'Roof probe' not in removed_form.SENSOR_SLOT_choices['User Sensors'][59][1]
        assert 'Roof probe' in configured_form.SENSOR_SLOT_choices['User Sensors'][59][1]
        assert 'Roof probe' not in removed_form.FAN__TEMP_USER_VAR_SLOT.choices['User Sensors'][59][1]
        assert 'Roof probe' in configured_form.FAN__TEMP_USER_VAR_SLOT.choices['User Sensors'][59][1]


@pytest.mark.parametrize('letter', sensor_slots.SENSOR_LETTERS)
def test_incomplete_sensor_defaults_match_runtime_capture_and_named_data(letter, monkeypatch):
    monkeypatch.setattr(psutil, 'sensors_temperatures', lambda: {}, raising=False)
    config = {'TEMP_SENSOR': {letter + '_CLASSNAME': 'kernel_temp_sensor_ds18x20_w1'}}
    class Probe(sensors.kernel_temp_sensor_ds18x20_w1):
        def __init__(self, config, label, night, astro, **kwargs):
            self.name = label
            self.kwargs = kwargs

    monkeypatch.setattr(sensors, 'kernel_temp_sensor_ds18x20_w1', Probe)
    devices = sensor_slots.initialize_sensors(config, [], [])
    capture = owner('indi_allsky/capture.py', 'CaptureWorker')
    slots = next(node.value for node in capture.body if isinstance(node, ast.Assign)
                 and any(isinstance(target, ast.Name) and target.id == 'SENSOR_SLOTS'
                         for target in node.targets))
    worker = SimpleNamespace(config=config, SENSOR_SLOTS=ast.literal_eval(slots))
    namespace = {'__package__': 'indi_allsky', 'constants': constants,
                 'logger': logging.getLogger('sensor-tests')}
    execute([method('indi_allsky/capture.py', 'update_sensor_slot_labels', 'CaptureWorker')], namespace)
    namespace['update_sensor_slot_labels'](worker)
    index = constants.SENSOR_INDEX_MAP[sensor_slots.SENSOR_DEFAULTS[letter]['USER_VAR_SLOT']]
    device = next(device for device in devices if isinstance(device, Probe))
    assert device.slot == index
    assert device.kwargs == {'pin_1_name': 'notdefined', 'pin_2_name': 'notdefined',
                             'i2c_address': sensor_slots.SENSOR_DEFAULTS[letter]['I2C_ADDRESS']}
    named = build_slot_label_map(config)
    assert index in named
    assert named[index]['name'] == worker.SENSOR_SLOTS[index][1]


@pytest.mark.parametrize('letter, slot_key, invalid', [
    ('G', 'unknown', True), ('Z', None, True), ('C', [], True), ('F', {}, True),
    ('G', 25.0, True), ('G', True, True),
    ('G', 'sensor_user_35', False), ('G', 25, False),
])
def test_named_sensor_slot_matches_runtime_resolution(monkeypatch, caplog, letter, slot_key, invalid):
    class Probe(sensors.kernel_temp_sensor_ds18x20_w1):
        def __init__(self, config, label, night, astro, **kwargs):
            self.name = label

    monkeypatch.setattr(sensors, 'kernel_temp_sensor_ds18x20_w1', Probe)
    config = {'TEMP_SENSOR': {
        'A_CLASSNAME': 'kernel_temp_sensor_ds18x20_w1',
        letter + '_CLASSNAME': 'kernel_temp_sensor_ds18x20_w1',
        letter + '_USER_VAR_SLOT': slot_key,
    }}
    devices = sensor_slots.initialize_sensors(config, [], [])
    device = next(device for device in devices if device.name == 'Sensor ' + letter)
    caplog.clear()
    with caplog.at_level(logging.ERROR, logger='indi_allsky'):
        named = build_slot_label_map(config)

    assert named[10]['key'].startswith('sensor_a_')
    if invalid:
        assert isinstance(device, sensors.sensor_simulator)
        # Runtime substituted a zero-reading simulator, so the configured
        # driver must not be advertised as a named sensor.
        assert device.slot not in named
        assert not any(entry['key'].startswith('sensor_' + letter.lower() + '_')
                       for entry in named.values())
        assert 'Invalid slot {0!r} for sensor {1}'.format(slot_key, letter) in caplog.text
    else:
        assert named[device.slot]['key'].startswith('sensor_' + letter.lower() + '_')
        assert not caplog.records


@pytest.mark.parametrize('exception', [AttributeError, DeviceControlException, SensorException])
def test_initialization_failure_keeps_configured_slot_and_reports_error(monkeypatch, caplog, exception):
    def fail(*args, **kwargs):
        raise exception('disconnected')

    fail.METADATA = sensors.kernel_temp_sensor_ds18x20_w1.METADATA
    monkeypatch.setattr(sensors, 'kernel_temp_sensor_ds18x20_w1', fail)
    with caplog.at_level(logging.ERROR, logger='indi_allsky'):
        devices = sensor_slots.initialize_sensors({'TEMP_SENSOR': {
            'Z_CLASSNAME': 'kernel_temp_sensor_ds18x20_w1', 'Z_LABEL': 'Roof',
            'Z_USER_VAR_SLOT': 'sensor_user_59'}}, [], [])
    assert isinstance(devices[-1], sensors.sensor_simulator)
    assert devices[-1].slot == 59
    assert devices[-1].name == 'Sensor Z'
    assert 'Error initializing sensor Z: disconnected' in caplog.text


@pytest.mark.parametrize('letter', ['A', 'G', 'Z'])
def test_worker_falls_back_for_missing_driver_without_stopping_other_devices(monkeypatch, caplog, letter):
    monkeypatch.setattr(sensors.kernel_temp_sensor_ds18x20_w1, '__init__',
                        lambda self, config, label, night, astro, **kwargs: setattr(self, 'name', label))
    namespace = {'__package__': 'indi_allsky'}
    execute([method('indi_allsky/sensor.py', 'init_sensors', 'SensorWorker')], namespace)
    worker = SimpleNamespace(config={'TEMP_SENSOR': {
        letter + '_CLASSNAME': 'driver_removed_after_upgrade',
        letter + '_USER_VAR_SLOT': 'sensor_user_59',
        'H_CLASSNAME': 'kernel_temp_sensor_ds18x20_w1', 'H_LABEL': 'Working probe',
        'H_USER_VAR_SLOT': 'sensor_user_40'}}, sensors=[None] * 6, night_av=[], astro_av=[])
    with caplog.at_level(logging.ERROR, logger='indi_allsky'):
        namespace['init_sensors'](worker)
    fallback = next(device for device in worker.sensors if device.slot == 59)
    assert isinstance(fallback, sensors.sensor_simulator)
    assert fallback.name == 'Sensor ' + letter
    assert any(device.name == 'Working probe' and device.slot == 40 for device in worker.sensors)
    assert 'Error initializing sensor ' + letter in caplog.text
    assert 'driver_removed_after_upgrade' in caplog.text


def test_inactive_legacy_simulators_keep_original_constructor_arguments(monkeypatch):
    calls = []

    def simulator(config, name, night, astro, **kwargs):
        calls.append((name, kwargs))
        return SimpleNamespace()

    monkeypatch.setattr(sensors, 'sensor_simulator', simulator)
    devices = sensor_slots.initialize_sensors({'TEMP_SENSOR': {'A_LABEL': 'Unused label'}}, [], [])
    assert calls == [('Sensor ' + letter, {}) for letter in 'ABCDEF']
    assert [device.slot for device in devices] == [10, 20, 30, 40, 50, 55]


def test_sensor_test_utility_keeps_legacy_warnings_and_initializes_z(monkeypatch, caplog):
    monkeypatch.setattr(sensors.kernel_temp_sensor_ds18x20_w1, '__init__',
                        lambda self, config, label, night, astro, **kwargs: setattr(self, 'name', label))
    namespace = {'logger': logging.getLogger('sensor-utility-tests')}
    execute([method('misc/sensor_test.py', 'init_sensors', 'TestSensors')], namespace)
    worker = SimpleNamespace(config={'TEMP_SENSOR': {
        'Z_CLASSNAME': 'kernel_temp_sensor_ds18x20_w1', 'Z_USER_VAR_SLOT': 'sensor_user_59'}},
        night_av=[], astro_av=[])
    with caplog.at_level(logging.WARNING, logger='sensor-utility-tests'):
        namespace['init_sensors'](worker)
    assert len(worker.sensors) == 7
    assert worker.sensors[-1].name == 'Sensor Z'
    assert worker.sensors[-1].slot == 59
    assert [record.getMessage() for record in caplog.records] == [
        'No sensor ' + letter + ' - Initializing sensor simulator' for letter in 'ABCDEF']
