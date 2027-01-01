import pytest
import ast
import json
import logging
from contextlib import contextmanager
from datetime import datetime
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from indi_allsky.charts import BUILTIN_CHARTS, chart_definitions, chart_value, custom_charts, validate_custom_charts
from indi_allsky.charts import chart_configuration, validate_chart_configuration
from indi_allsky.charts import chart_editor_context, chart_overlay_context, chart_page_context
from indi_allsky.charts import migrate_chart_configuration, chart_metadata
from indi_allsky.charts import build_chart_data, capture_chart_metadata, render_saved_charts, _build_saved_chart_values, _CaptureChartHistoryCache


ROOT = Path(__file__).resolve().parents[1]


class ChartRow:
    """Expose the scalar columns selected by the chart-history query."""

    def __init__(self, reading, sources):
        values = vars(reading)
        self.createDate = values.get('createDate')
        self.jsqm = values.get('jsqm')
        self.stars_rolling = values.get('stars_rolling')
        for name in ('temp', 'gain', 'exposure', 'detections'):
            setattr(self, name, values.get(name))
        for index, source in enumerate(sources):
            setattr(self, 'chart_data_{0}'.format(index), (values.get('data') or {}).get(source))


def production_chart_handler(config, readings, args, camera=None, latest_image=None, detection_mask=None):
    from sqlalchemy import and_, column, func

    tree = ast.parse((ROOT / 'indi_allsky/flask/views.py').read_text(encoding='utf-8'))
    owner = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == 'JsonChartView')
    methods = [node for node in owner.body if isinstance(node, ast.FunctionDef) and node.name in ('getChartData', 'get_objects')]
    query = MagicMock()
    for name in ('with_entities', 'join', 'filter', 'order_by'):
        getattr(query, name).return_value = query
    query.__iter__.side_effect = lambda: (ChartRow(reading, query.data_projection.keys) for reading in readings)
    query.first.return_value = latest_image
    query.camera_setup = MagicMock()

    class JsonColumn:
        def __init__(self):
            self.keys = []

        def __getitem__(self, key):
            self.keys.append(key)
            return self

        def as_float(self):
            return self

        def label(self, name):
            return self

    image_columns = {name: column(name) for name in (
        'createDate', 'sqm', 'stars', 'temp', 'gain', 'exposure', 'detections', 'camera')}
    image_columns['data'] = JsonColumn()
    query.data_projection = image_columns['data']
    image = SimpleNamespace(query=query, **image_columns)
    chart_logger = MagicMock()
    namespace = {'request': SimpleNamespace(args=args), 'datetime': datetime, 'timedelta': timedelta,
                 'IndiAllSkyDbImageTable': image, 'IndiAllSkyDbCameraTable': SimpleNamespace(id=column('camera_id')),
                 'and_': and_, 'func': func, 'BUILTIN_CHARTS': BUILTIN_CHARTS,
                 'build_chart_data': build_chart_data, 'chart_definitions': chart_definitions,
                 'chart_configuration': chart_configuration,
                 'app': SimpleNamespace(logger=chart_logger)}
    exec(compile(ast.Module(body=methods, type_ignores=[]), 'production-chart-handler', 'exec'), namespace)
    handler = SimpleNamespace(indi_allsky_config=config, camera=camera or SimpleNamespace(local=True, data={'sensor_user_0': 'Sky temperature'}),
                              chart_history_seconds=900, camera_now=datetime(2026, 10, 4, 20, 45), cameraSetup=query.camera_setup,
                              _load_detection_mask=lambda binmode: detection_mask)
    handler.getChartData = lambda *values: namespace['getChartData'](handler, *values)
    query.test_logger = chart_logger
    return namespace['get_objects'](handler), query


def test_render_capture_charts_queries_only_rows_after_cached_capture(monkeypatch):
    import indi_allsky.charts as charts_module
    from indi_allsky import constants

    class Column:
        def __init__(self, name):
            self.name = name

        def label(self, name):
            return Column(name)

        def as_float(self):
            return self

        def __eq__(self, value):
            return (self.name, 'eq', value)

        def __gt__(self, value):
            return (self.name, 'gt', value)

        def __lt__(self, value):
            return (self.name, 'lt', value)

        def asc(self):
            return self

    class Query:
        def __init__(self, rows):
            self.rows = rows
            self.filters = ()

        def with_entities(self, *columns):
            return self

        def filter(self, *filters):
            self.filters = filters
            return self

        def order_by(self, *columns):
            return self

        def __iter__(self):
            lower = next(value for name, operation, value in self.filters
                         if name == 'createDate' and operation == 'gt')
            upper = next(value for name, operation, value in self.filters
                         if name == 'createDate' and operation == 'lt')
            return iter(row for row in self.rows if lower < row.createDate < upper)

    class DataColumns:
        def __getitem__(self, source):
            return Column(source)

    class ImageModel:
        createDate = Column('createDate')
        camera_id = Column('camera_id')
        sqm = Column('sqm')
        stars = Column('stars')
        temp = Column('temp')
        gain = Column('gain')
        exposure = Column('exposure')
        detections = Column('detections')
        data = DataColumns()

    start = datetime(2026, 12, 28, 0, 0)
    database_rows = [
        SimpleNamespace(createDate=start + timedelta(seconds=50), jsqm=1, stars=10,
                        temp=10, gain=1, exposure=1, detections=0),
        SimpleNamespace(createDate=start + timedelta(seconds=60), jsqm=2, stars=20,
                        temp=11, gain=1, exposure=1, detections=0),
    ]
    rendered = []
    monkeypatch.setattr(charts_module, '_capture_chart_history_cache', _CaptureChartHistoryCache())
    monkeypatch.setattr(charts_module, 'capture_chart_metadata', lambda *args: {})
    monkeypatch.setattr(
        charts_module, 'render_saved_charts',
        lambda image, config, readings, camera_data, label_bounds=(): rendered.append(readings) or image,
    )

    class ImageProcessor:
        image = SimpleNamespace(copy=lambda: 'working-image')
        camera_sqm_raw_mag = 0

    def capture(at, star_count):
        return SimpleNamespace(
            camera_id=7, exp_date=at, stars=[None] * star_count, sqm_value=1,
            gain=1, exposure=1, lines=[],
        )

    config = {'CHARTS': {'SAVED_IMAGE_IDS': ['stars'], 'SAVED_IMAGE_HISTORY_SECONDS': 900}}
    sensors_temp = {constants.SENSOR_TEMP_CCD_TEMP: 10}
    sensors_user = {}
    processor = ImageProcessor()

    ImageModel.query = Query(database_rows)
    first = capture(start + timedelta(seconds=100), 30)
    charts_module.render_capture_charts(
        processor, config, first, {}, sensors_temp, sensors_user, ImageModel,
    )
    first_query_start = next(
        value for name, operation, value in ImageModel.query.filters
        if name == 'createDate' and operation == 'gt'
    )
    assert first_query_start == first.exp_date - timedelta(seconds=900)
    assert [reading.createDate for reading in rendered[-1]] == [
        database_rows[0].createDate, database_rows[1].createDate, first.exp_date,
    ]

    # The first capture's database row is committed after the first chart
    # query. Its timestamp must still be picked up on the next incremental read.
    database_rows.extend([
        SimpleNamespace(createDate=start + timedelta(seconds=100), jsqm=1, stars=30,
                        temp=10, gain=1, exposure=1, detections=0),
        SimpleNamespace(createDate=start + timedelta(seconds=110), jsqm=3, stars=40,
                        temp=12, gain=1, exposure=1, detections=0),
    ])
    ImageModel.query = Query(database_rows)
    second = capture(start + timedelta(seconds=115), 50)
    charts_module.render_capture_charts(
        processor, config, second, {}, sensors_temp, sensors_user, ImageModel,
    )
    second_query_start = next(
        value for name, operation, value in ImageModel.query.filters
        if name == 'createDate' and operation == 'gt'
    )
    assert second_query_start == database_rows[1].createDate
    assert [reading.createDate for reading in rendered[-1]] == [
        database_rows[0].createDate, database_rows[1].createDate,
        first.exp_date, database_rows[-1].createDate, second.exp_date,
    ]
    assert rendered[-1][-2].stars_rolling == 25
    assert rendered[-1][-1].stars_rolling == 30


def test_capture_chart_history_cache_retains_all_points_and_expires_by_time():
    cache = _CaptureChartHistoryCache(max_cameras=2)
    start = datetime(2026, 12, 28, 0, 0)
    signature = (86400, ('sensor_user_1',))
    history = [
        SimpleNamespace(createDate=start + timedelta(seconds=index), stars=index)
        for index in range(1005)
    ]
    current = SimpleNamespace(createDate=start + timedelta(seconds=1005), stars=1005)

    cached = cache.update(
        'camera-1', signature, start - timedelta(seconds=1), history, current,
        last_database_date=history[-1].createDate,
    )
    assert len(cached) == 1006
    assert [reading.createDate for reading in cached] == sorted(
        reading.createDate for reading in cached
    )

    retained = cache.get(
        'camera-1', signature, start + timedelta(seconds=500),
        start + timedelta(seconds=1006),
    )
    assert retained['point_count'] == 505
    assert retained['last_date'] == start + timedelta(seconds=1005)
    assert retained['database_cursor'] == start + timedelta(seconds=1004)
    assert retained['recent_stars'] == [1001, 1002, 1003, 1004, 1005]


def test_capture_chart_history_cache_invalidates_changed_settings_and_clock_reversal():
    cache = _CaptureChartHistoryCache(max_cameras=2)
    start = datetime(2026, 12, 28, 0, 0)
    reading = SimpleNamespace(createDate=start + timedelta(seconds=10), stars=10)
    cache.update('camera-1', (900, ()), start, [], reading)

    assert cache.get('camera-1', (1800, ()), start, start + timedelta(seconds=20)) is None
    assert cache.get('camera-1', (900, ()), start, start + timedelta(seconds=5)) is None


def test_capture_chart_history_cache_evicts_least_recently_used_camera():
    cache = _CaptureChartHistoryCache(max_cameras=2)
    start = datetime(2026, 12, 28, 0, 0)
    signature = (900, ())
    for camera_id in ('camera-1', 'camera-2'):
        reading = SimpleNamespace(createDate=start + timedelta(seconds=10), stars=10)
        cache.update(camera_id, signature, start, [], reading)

    cache.get('camera-1', signature, start, start + timedelta(seconds=20))
    reading = SimpleNamespace(createDate=start + timedelta(seconds=10), stars=10)
    cache.update('camera-3', signature, start, [], reading)

    assert cache.get('camera-1', signature, start, start + timedelta(seconds=20)) is not None
    assert cache.get('camera-2', signature, start, start + timedelta(seconds=20)) is None


def test_chart_opacity_defaults_to_thirty_percent_and_preserves_saved_values():
    assert chart_configuration({})['OVERLAY_OPACITY'] == 30
    assert validate_chart_configuration({})['OVERLAY_OPACITY'] == 30
    assert chart_configuration({'CHARTS': {'OVERLAY_OPACITY': 80}})['OVERLAY_OPACITY'] == 80


def test_legacy_chart_settings_and_remote_labels_are_preserved():
    config = {'CHARTS': {'CUSTOM_SLOT_1': 'sensor_user_25', 'CUSTOM_SLOT_1_MIN': -20}}
    definitions = chart_definitions(config, {'sensor_user_25': 'Sky temperature'})
    assert len(definitions) == 15
    assert definitions[6] == {'id': 'custom_1', 'source': 'sensor_user_25', 'label': 'Sky temperature', 'min': -20}


def test_old_camera_metadata_normalizes_and_builds_all_nine_charts():
    metadata = {}
    for index in range(1, 10):
        source = 'sensor_user_{0}'.format(index + 9)
        metadata['custom_chart_{0}_key'.format(index)] = source
        metadata['custom_chart_{0}_min'.format(index)] = 0.0
        metadata[source] = 'Legacy sensor {0}'.format(index)
    settings = chart_configuration({}, metadata, is_local=False)
    definitions = chart_definitions({'CHARTS': settings}, metadata, is_local=False)
    for index, definition in enumerate(settings['CUSTOM'], start=1):
        assert definition == {'id': 'custom_{0}'.format(index), 'source': 'sensor_user_{0}'.format(index + 9),
                              'label': '', 'min': 0.0}
        assert definitions[index + 5] == dict(definition, label='Legacy sensor {0}'.format(index))
    reading = SimpleNamespace(createDate=datetime(2026, 10, 4, 20, 44), temp=0, stars_rolling=0,
                              jsqm=0, gain=0, exposure=0, detections=0,
                              data={'sensor_user_{0}'.format(index + 9): index for index in range(1, 10)})
    payload, _ = production_chart_handler({'CHARTS': settings}, [reading], {'camera_id': '1'},
                                         camera=SimpleNamespace(local=False, data=metadata))
    assert payload['chart_definitions'] == definitions
    for index in range(1, 10):
        assert payload['chart_data']['custom_{0}'.format(index)] == [
            {'x': reading.createDate.timestamp(), 'y': index}
        ]


@pytest.mark.parametrize('custom', [None, [], [{'id': 'sky', 'source': 'sensor_user_25'}]])
def test_chart_migration_preserves_preferences_and_is_idempotent(custom):
    settings = {'CUSTOM': custom, 'CUSTOM_SLOT_1': 'sensor_user_25', 'CUSTOM_SLOT_1_MIN': -20,
                'VISIBLE_IDS': [], 'OVERLAY_IDS': [], 'SAVED_IMAGE_IDS': [],
                'AXIS_LIMITS': {'temp': {'min': -50, 'max': 10}},
                'OVERLAY_HISTORY_SECONDS': 600, 'SAVED_IMAGE_HISTORY_SECONDS': 3600}
    configuration = {'CHARTS': settings}
    before = json.loads(json.dumps(configuration))
    migrated = migrate_chart_configuration(configuration)
    assert configuration == before
    assert not any(key.startswith('CUSTOM_SLOT_') for key in migrated)
    assert {key: value for key, value in migrated.items() if key != 'CUSTOM'} == {
        key: value for key, value in settings.items() if key != 'CUSTOM' and not key.startswith('CUSTOM_SLOT_')}
    if custom is None:
        assert len(migrated['CUSTOM']) == 9
        assert migrated['CUSTOM'][0] == {'id': 'custom_1', 'source': 'sensor_user_25', 'label': '', 'min': -20.0}
    else:
        expected_custom = custom
        if custom:
            expected_custom = [{'id': 'sky', 'source': 'sensor_user_25', 'label': '', 'min': 0.0}]
        assert migrated['CUSTOM'] == expected_custom
    assert migrate_chart_configuration({'CHARTS': migrated}) == migrated


def test_production_config_load_and_save_migrate_legacy_charts():
    tree = ast.parse((ROOT / 'indi_allsky/config.py').read_text(encoding='utf-8'))
    owner = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == 'IndiAllSkyConfig')
    methods = [node for node in owner.body if isinstance(node, ast.FunctionDef) and node.name in ('__init__', 'save')]
    database = MagicMock()
    namespace = {'__name__': 'indi_allsky.config', 'Path': Path, 'IndiAllSkyDbUserTable': database}
    exec(compile(ast.Module(body=methods, type_ignores=[]), 'production-chart-migration', 'exec'), namespace)
    legacy = {'CHARTS': {'CUSTOM_SLOT_1': 'sensor_user_25', 'VISIBLE_IDS': ['custom_1'],
                         'OVERLAY_IDS': ['custom_1'], 'SAVED_IMAGE_IDS': ['custom_1']}}
    entry = SimpleNamespace(id=1, level=1, createDate=datetime.now(), data=legacy)
    configuration = SimpleNamespace(base_config={}, _getConfigEntry=lambda: entry)
    configuration._decrypt_passwords = lambda: configuration._config
    namespace['__init__'](configuration)
    assert configuration._config['CHARTS'] == migrate_chart_configuration(legacy)
    assert configuration._config['CHARTS']['VISIBLE_IDS'] == ['custom_1']
    configuration.config = legacy
    configuration._validateConfig = lambda: production_config_validation(configuration.config)
    configuration._encryptPasswords = lambda: (configuration.config, False)
    configuration._setConfigEntry = MagicMock(return_value=entry)
    assert namespace['save'](configuration, 'admin', 'Migration') is entry
    saved = configuration._setConfigEntry.call_args.args[0]['CHARTS']
    assert saved == configuration._config['CHARTS']
    assert not any(key.startswith('CUSTOM_SLOT_') for key in saved)
    assert len(migrate_chart_configuration({})['CUSTOM']) == 9


def test_legacy_migration_replaces_only_unusable_slot_values(caplog, monkeypatch):
    import indi_allsky.charts as charts_module

    monkeypatch.setattr(charts_module, '_reported_legacy_problems', set())
    legacy = {'CUSTOM_SLOT_1': 'sensor_user_25', 'CUSTOM_SLOT_1_MIN': -20,
              'CUSTOM_SLOT_2': 'removed_sensor', 'CUSTOM_SLOT_3_MIN': 'cold',
              'CUSTOM_SLOT_4_MIN': '-5', 'CUSTOM_SLOT_5_MIN': float('nan'), 'CUSTOM_SLOT_6_MIN': True,
              'VISIBLE_IDS': ['custom_2', 'stars'], 'SAVED_IMAGE_IDS': ['custom_3']}
    with caplog.at_level(logging.WARNING, logger='indi_allsky'):
        migrated = migrate_chart_configuration({'CHARTS': legacy})
    assert [(definition['source'], definition['min']) for definition in migrated['CUSTOM']] == [
        ('sensor_user_25', -20.0), ('sensor_user_11', 0.0), ('sensor_user_12', 0.0), ('sensor_user_13', -5.0),
        ('sensor_user_14', 0.0), ('sensor_user_15', 0.0), ('sensor_user_16', 0.0), ('sensor_user_17', 0.0),
        ('sensor_user_18', 0.0)]
    warnings = {record.getMessage() for record in caplog.records if 'Legacy chart slot' in record.getMessage()}
    assert len(warnings) == 4
    assert validate_chart_configuration(migrated)['VISIBLE_IDS'] == ['custom_2', 'stars']
    assert validate_chart_configuration(migrated)['SAVED_IMAGE_IDS'] == ['custom_3']
    assert migrate_chart_configuration({'CHARTS': migrated}) == migrated


def test_unsaved_bad_legacy_slot_warns_once_across_config_reloads_until_saved(caplog, monkeypatch):
    import indi_allsky.charts as charts_module

    monkeypatch.setattr(charts_module, '_reported_legacy_problems', set())
    tree = ast.parse((ROOT / 'indi_allsky/config.py').read_text(encoding='utf-8'))
    owner = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == 'IndiAllSkyConfig')
    methods = [node for node in owner.body if isinstance(node, ast.FunctionDef) and node.name in ('__init__', 'save')]
    namespace = {'__name__': 'indi_allsky.config', 'Path': Path, 'IndiAllSkyDbUserTable': MagicMock()}
    exec(compile(ast.Module(body=methods, type_ignores=[]), 'production-chart-reload', 'exec'), namespace)
    stored = [{'CHARTS': {'CUSTOM_SLOT_2': 'removed_sensor', 'CUSTOM_SLOT_3_MIN': 'cold'}}]

    def load():
        # Mirrors BaseView, which builds a fresh configuration object for every web request.
        entry = SimpleNamespace(id=len(stored), level=1, createDate=datetime.now(), data=stored[-1])
        configuration = SimpleNamespace(base_config={}, _getConfigEntry=lambda: entry)
        configuration._decrypt_passwords = lambda: configuration._config
        namespace['__init__'](configuration)
        return configuration

    def legacy_warnings():
        return [record.getMessage() for record in caplog.records if 'Legacy chart slot' in record.getMessage()]

    with caplog.at_level(logging.WARNING, logger='indi_allsky'):
        configurations = [load() for request_index in range(5)]
    assert len(legacy_warnings()) == 2
    assert all('save the configuration' in message for message in legacy_warnings())
    assert all(configuration._config['CHARTS'] == configurations[0]._config['CHARTS']
               for configuration in configurations)

    configuration = configurations[-1]
    configuration.config = configuration._config
    configuration._validateConfig = lambda: None
    configuration._encryptPasswords = lambda: (configuration.config, False)
    configuration._setConfigEntry = lambda config, *args: (
        stored.append(json.loads(json.dumps(config))) or SimpleNamespace(id=len(stored)))
    namespace['save'](configuration, 'admin', 'Store chart migration')
    caplog.clear()
    monkeypatch.setattr(charts_module, '_reported_legacy_problems', set())
    with caplog.at_level(logging.WARNING, logger='indi_allsky'):
        reloaded = load()
    assert legacy_warnings() == []
    assert not any(key.startswith('CUSTOM_SLOT_') for key in stored[-1]['CHARTS'])
    assert [(definition['source'], definition['min']) for definition in reloaded._config['CHARTS']['CUSTOM'][1:3]] == [
        ('sensor_user_11', 0.0), ('sensor_user_12', 0.0)]


def test_custom_chart_count_is_not_fixed_to_ten():
    definitions = [{'id': 'custom_{0}'.format(index), 'source': 'sensor_user_{0}'.format(index), 'min': None}
                   for index in range(12)]
    assert len(custom_charts({'CHARTS': {'CUSTOM': definitions}})) == 12
    assert custom_charts({'CHARTS': {'CUSTOM': []}}) == []


def test_remote_chart_definitions_use_the_camera_configuration():
    metadata = {'chart_definitions': [{'id': 'sky', 'source': 'sensor_user_12', 'label': 'Sky'}]}
    assert custom_charts({'CHARTS': {'CUSTOM': []}}, metadata)[0]['id'] == 'sky'

@pytest.mark.parametrize('published', [
    {'not': 'a list'},
    [{'id': 'sky', 'source': 'removed_sensor', 'min': float('nan')}],
])
def test_invalid_structured_remote_definitions_fall_back_to_legacy_slots(published, caplog, monkeypatch):
    import indi_allsky.charts as charts_module
    monkeypatch.setattr(charts_module, '_reported_legacy_problems', set())
    metadata = {
        'chart_definitions': published,
        'custom_chart_1_key': 'sensor_user_25',
        'custom_chart_1_min': -20,
    }
    with caplog.at_level(logging.WARNING, logger='indi_allsky'):
        definitions = custom_charts({'CHARTS': {'CUSTOM': []}}, metadata)
    assert definitions[0] == {
        'id': 'custom_1', 'source': 'sensor_user_25', 'label': '', 'min': -20.0,
    }
    assert 'chart definitions' in caplog.text.lower()


def test_invalid_local_structured_definitions_fall_back_to_legacy_slots(caplog, monkeypatch):
    import indi_allsky.charts as charts_module
    monkeypatch.setattr(charts_module, '_reported_legacy_problems', set())
    config = {'CHARTS': {
        'CUSTOM': {'not': 'a list'},
        'CUSTOM_SLOT_1': 'sensor_user_25',
        'CUSTOM_SLOT_1_MIN': -20,
    }}
    with caplog.at_level(logging.WARNING, logger='indi_allsky'):
        definitions = custom_charts(config)
    assert definitions[0] == {
        'id': 'custom_1', 'source': 'sensor_user_25', 'label': '', 'min': -20.0,
    }
    assert 'not a list' in caplog.text


def test_structured_remote_definitions_repair_legacy_compatible_fields(caplog, monkeypatch):
    import indi_allsky.charts as charts_module
    monkeypatch.setattr(charts_module, '_reported_legacy_problems', set())
    metadata = {'chart_definitions': [
        {'id': '../invalid', 'source': 'removed_sensor', 'min': 'not-a-number'},
        'not-an-object',
    ]}
    with caplog.at_level(logging.WARNING, logger='indi_allsky'):
        definitions = custom_charts({}, metadata)
    assert definitions == [{
        'id': 'custom_1', 'source': 'sensor_user_10', 'label': '', 'min': 0.0,
    }]
    assert 'Replacing invalid camera chart id' in caplog.text
    assert 'Legacy chart slot 1' in caplog.text


def test_migration_normalizes_null_saved_image_history_to_overlay_history():
    migrated = migrate_chart_configuration({'CHARTS': {
        'CUSTOM': [], 'OVERLAY_HISTORY_SECONDS': 1800, 'SAVED_IMAGE_HISTORY_SECONDS': None,
    }})
    assert migrated['SAVED_IMAGE_HISTORY_SECONDS'] == 1800


def test_migration_replaces_invalid_stored_custom_definitions():
    migrated = migrate_chart_configuration({'CHARTS': {
        'CUSTOM': {'invalid': 'shape'},
        'CUSTOM_SLOT_1': 'sensor_user_25',
        'CUSTOM_SLOT_1_MIN': -20,
    }})
    assert migrated['CUSTOM'][0] == {
        'id': 'custom_1', 'source': 'sensor_user_25', 'label': '', 'min': -20.0,
    }



def test_remote_legacy_metadata_overrides_migrated_local_definitions():
    config = {'CHARTS': {'CUSTOM': [{'id': 'sky', 'source': 'sensor_user_25'}],
                         'VISIBLE_IDS': ['sky'], 'OVERLAY_IDS': ['sky'], 'SAVED_IMAGE_IDS': ['sky']}}
    metadata = {'custom_chart_1_key': 'sensor_user_25', 'custom_chart_1_min': -20,
                'sensor_user_25': 'Remote sky temperature'}
    definitions = chart_definitions(config, metadata)
    assert definitions[6] == {'id': 'custom_1', 'source': 'sensor_user_25', 'label': 'Remote sky temperature', 'min': -20}
    settings = chart_configuration(config, metadata, is_local=False)
    for destination in ('VISIBLE_IDS', 'OVERLAY_IDS', 'SAVED_IMAGE_IDS'):
        assert settings[destination] == ['custom_1']
    assert custom_charts(config, dict(metadata, chart_definitions=[])) == []
    assert chart_definitions(config, metadata, is_local=True)[6]['id'] == 'sky'

@pytest.mark.parametrize('source, minimum, expected_source, expected_minimum', [
    ('unknown_sensor', -20, 'sensor_user_10', -20.0),
    ('sensor_user_25', 'not-a-number', 'sensor_user_25', 0.0),
    ('sensor_user_25', 'nan', 'sensor_user_25', 0.0),
    ('sensor_user_25', float('inf'), 'sensor_user_25', 0.0),
])
def test_remote_legacy_chart_metadata_normalizes_unusable_values(
        source, minimum, expected_source, expected_minimum, caplog):
    metadata = {
        'custom_chart_1_key': source,
        'custom_chart_1_min': minimum,
    }

    with caplog.at_level(logging.WARNING, logger='indi_allsky'):
        definitions = custom_charts({'CHARTS': {'CUSTOM': []}}, metadata)

    assert definitions[0]['source'] == expected_source
    assert definitions[0]['min'] == expected_minimum
    assert 'Legacy chart slot 1' in caplog.text



def test_local_definitions_override_stale_published_metadata():
    config = {'CHARTS': {'CUSTOM': [{'id': 'sky', 'source': 'sensor_user_12'}]}}
    metadata = {'chart_definitions': [], 'sensor_user_12': 'Sky temperature'}
    assert chart_definitions(config, metadata, is_local=True)[6]['label'] == 'Sky temperature'


def test_remote_visibility_is_mapped_by_source():
    config = {'CHARTS': {'CUSTOM': [{'id': 'local_sky', 'source': 'sensor_user_12'}],
                         'OVERLAY_IDS': ['local_sky'], 'VISIBLE_IDS': ['temp', 'local_sky'], 'SAVED_IMAGE_IDS': ['local_sky'],
                         'AXIS_LIMITS': {'local_sky': {'min': -50, 'max': 10}}}}
    metadata = {'chart_definitions': [{'id': 'remote_sky', 'source': 'sensor_user_12'}]}
    settings = chart_configuration(config, metadata, is_local=False)
    assert settings['OVERLAY_IDS'] == ['remote_sky']
    assert settings['SAVED_IMAGE_IDS'] == ['remote_sky']
    assert settings['VISIBLE_IDS'] == ['temp', 'remote_sky']
    assert settings['AXIS_LIMITS'] == {'remote_sky': {'min': -50.0, 'max': 10.0}}


@pytest.mark.parametrize('definition', [
    {'id': 'stars', 'source': 'sensor_user_10'},
    {'id': '../chart', 'source': 'sensor_user_10'},
    {'id': 'sky', 'source': 'unknown'},
    {'id': 'sky', 'source': 'sensor_user_10', 'min': float('nan')},
    {'id': 'sky', 'source': 'sensor_user_10', 'min': True},
])
def test_invalid_chart_definitions_are_rejected(definition):
    with pytest.raises(ValueError):
        validate_custom_charts([definition])


def test_unusable_published_camera_charts_are_skipped():
    good = {'id': 'sky', 'source': 'sensor_user_12'}
    metadata = {'chart_definitions': [{'id': 'new', 'source': 'sensor_user_999'}, good, good, None]}
    assert [item['id'] for item in custom_charts({}, metadata)] == ['sky']
    assert chart_configuration({}, metadata, is_local=False)['CUSTOM'][0]['id'] == 'sky'
    assert custom_charts({}, {'chart_definitions': 'bad'}) == []


def test_duplicate_chart_identifiers_are_rejected():
    with pytest.raises(ValueError):
        validate_custom_charts([{'id': 'sky', 'source': 'sensor_user_10'}] * 2)


@pytest.mark.parametrize('value', [None, 'missing', float('nan'), float('inf'), True])
def test_missing_or_nonfinite_readings_are_gaps_not_zero(value):
    assert chart_value(value) is None


def test_valid_zero_and_negative_readings_are_preserved():
    assert chart_value(0) == 0
    assert chart_value(-27.3) == -27.3


@pytest.mark.parametrize('include_timestamp', [False, True])
def test_chart_timestamps_are_absolute_across_midnight(include_timestamp):
    dates = [
        datetime(2026, 10, 4, 23, 59, 10),
        datetime(2026, 10, 5, 0, 0, 5),
        datetime(2026, 10, 6, 0, 0, 5),
    ]
    values = [20.4, None, 20.47]
    readings = [
        SimpleNamespace(createDate=date, temp=0, stars_rolling=0, jsqm=0, gain=0, exposure=0,
                        detections=0, data={'sensor_user_0': value})
        for date, value in zip(dates, values)
    ]
    points = build_chart_data(
        readings, [{'id': 'sky', 'source': 'sensor_user_0'}],
        include_timestamp=include_timestamp,
    )['sky']
    expected_timestamps = [date.timestamp() for date in dates]
    assert [point['y'] for point in points] == values
    assert [point['x'] for point in points] == expected_timestamps
    assert points[1]['x'] - points[0]['x'] == 55
    assert points[2]['x'] - points[1]['x'] == 86400
    if include_timestamp:
        assert [point['timestamp'] for point in points] == expected_timestamps
    else:
        assert all(set(point) == {'x', 'y'} for point in points)



@pytest.mark.parametrize('temperature_display', ['c', 'f', 'k'])
def test_saved_chart_values_match_shared_chart_data_without_point_overhead(temperature_display):
    readings = [
        SimpleNamespace(
            createDate=datetime(2026, 10, 4, 23, 59, 10), jsqm=19.2, stars_rolling=4.9,
            temp=20.5, exposure=2.5, gain=100, detections=2,
            data={'sensor_user_0': 12.3, 'kpindex': 3.5},
        ),
        SimpleNamespace(
            createDate=datetime(2026, 10, 5, 0, 0, 5), jsqm=float('nan'), stars_rolling=None,
            temp=None, exposure=1.0, gain=50, detections=None,
            data={'sensor_user_0': None, 'kpindex': float('inf')},
        ),
    ]
    definitions = [
        {'id': 'jsqm', 'source': 'jsqm'},
        {'id': 'stars', 'source': 'stars'},
        {'id': 'temp', 'source': 'temp'},
        {'id': 'exp', 'source': 'exp'},
        {'id': 'gain', 'source': 'gain'},
        {'id': 'detection', 'source': 'detection'},
        {'id': 'sky', 'source': 'sensor_user_0'},
        {'id': 'kp', 'source': 'kpindex'},
    ]
    expected = build_chart_data(readings, definitions, temperature_display)
    actual = _build_saved_chart_values(readings, definitions, temperature_display)
    assert actual == {identifier: [point['y'] for point in points]
                      for identifier, points in expected.items()}

def test_legacy_aurora_sources_are_preserved():
    assert validate_custom_charts([{'id': 'aurora', 'source': 'kpindex'}])[0]['source'] == 'kpindex'


def test_default_preferences_preserve_existing_charts_and_disable_overlays():
    settings = chart_configuration({})
    assert len(settings['VISIBLE_IDS']) == 16
    assert settings['OVERLAY_IDS'] == []
    assert settings['SAVED_IMAGE_IDS'] == []


@pytest.mark.parametrize('key, destination', [('OVERLAY_IDS', 'Browser'), ('SAVED_IMAGE_IDS', 'Saved image')])
@pytest.mark.parametrize('count', [4, 5])
def test_image_chart_selection_limit_is_four(key, destination, count):
    selected = ['jsqm', 'stars', 'temp', 'exp', 'gain'][:count]
    config = {'CUSTOM': [], key: selected}
    if count == 5:
        with pytest.raises(ValueError, match='Only 4 charts are allowed for ' + destination):
            validate_chart_configuration(config)
    else:
        assert validate_chart_configuration(config)[key] == selected


def test_image_chart_limits_are_independent_and_history_is_unrestricted():
    selected = ['jsqm', 'stars', 'temp', 'exp', 'gain', 'detection']
    settings = validate_chart_configuration({'CUSTOM': [], 'VISIBLE_IDS': selected,
                                            'OVERLAY_IDS': selected[:4], 'SAVED_IMAGE_IDS': selected[-4:]})
    assert settings['VISIBLE_IDS'] == selected
    assert settings['OVERLAY_IDS'] == selected[:4]
    assert settings['SAVED_IMAGE_IDS'] == selected[-4:]


@pytest.mark.parametrize('key', ['OVERLAY_IDS', 'SAVED_IMAGE_IDS'])
@pytest.mark.parametrize('count', [4, 5])
def test_chart_save_enforces_image_chart_limits_without_overwriting_settings(key, count):
    application = create_chart_preview()
    configuration = application.extensions['chart_preview_config']
    previous = json.loads(json.dumps(configuration))
    settings = chart_configuration(configuration)
    settings[key] = ['jsqm', 'stars', 'temp', 'exp', 'gain'][:count]
    response = application.test_client().post('/ajax/charts', json={'CHARTS__CONFIG': json.dumps(settings)})
    assert response.status_code == (200 if count == 4 else 400)
    if count == 5:
        assert 'Only 4 charts are allowed' in response.json['CHARTS__CONFIG'][0]
        assert configuration == previous
        application.extensions['chart_preview_save'].assert_not_called()
    else:
        assert configuration['CHARTS'][key] == settings[key]


def test_saved_charts_follow_configured_selection_order(monkeypatch):
    import numpy
    from matplotlib.backends.backend_agg import FigureCanvasAgg

    colors = iter([10, 20])
    monkeypatch.setattr(
        FigureCanvasAgg, 'buffer_rgba',
        lambda canvas: numpy.full((336, 585, 4), [next(colors), 0, 0, 255], dtype=numpy.uint8),
    )
    image = numpy.full((1000, 1280, 3), 120, dtype=numpy.uint8)
    render_saved_charts(
        image, {'CHARTS': {'CUSTOM': [], 'SAVED_IMAGE_IDS': ['temp', 'jsqm']}},
        [],
    )
    assert numpy.all(image[120:456, 16:601, 2] == 10)
    assert numpy.all(image[120:456, 601:1186, 2] == 20)


def test_saved_charts_disabled_leave_pixels_and_readings_untouched():
    import numpy

    image = numpy.full((480, 640, 3), 120, dtype=numpy.uint8)
    readings = MagicMock()
    assert render_saved_charts(image, {'CHARTS': {'OVERLAY_IDS': ['temp']}}, readings) is image
    readings.__iter__.assert_not_called()
    assert numpy.all(image == 120)


@pytest.mark.parametrize('selected', [['temp'], ['detection'], ['temp', 'detection'], ['jsqm', 'stars', 'temp', 'detection']])
def test_saved_charts_change_real_raster_pixels_only_in_the_selected_regions(selected):
    import numpy
    import cv2

    readings = [SimpleNamespace(createDate=datetime(2026, 10, 4, 20, 30) + timedelta(seconds=index),
                temp=-27 + index, stars_rolling=0, jsqm=None, exposure=15, gain=50,
                detections=index % 2, data={}) for index in range(8)]
    config = {'CHARTS': {'CUSTOM': [], 'SAVED_IMAGE_IDS': selected}}
    image = numpy.full((1000, 1280, 3), 120, dtype=numpy.uint8)
    original = image.copy()
    result = render_saved_charts(image, config, readings, label_bounds=[(10, 10, 300, 190)])
    width = 585
    height = 336
    right = 16 + width * (1 if len(selected) == 1 else 2)
    first_end = 198 + height
    assert result is image
    assert numpy.array_equal(image[:198], original[:198])
    assert numpy.array_equal(image[:, :16], original[:, :16])
    assert numpy.array_equal(image[:, right:], original[:, right:])
    assert numpy.any(image[198:first_end, 16:right] != 120)
    assert numpy.any(image[198:first_end, 16:right, 0] > image[198:first_end, 16:right, 2])
    end = 198 + height * (1 if len(selected) <= 2 else 2)
    assert numpy.array_equal(image[end:], original[end:])
    success, encoded = cv2.imencode('.png', result)
    assert success
    assert numpy.array_equal(cv2.imdecode(encoded, cv2.IMREAD_COLOR), result)


@pytest.mark.parametrize('selected, image_width, base_width, expected', [
    (['temp'], 640, 260, (585, 336)),
    (['temp'], 960, 300, (675, 336)),
    (['temp'], 320, 260, (288, 336)),
    (['temp', 'gain'], 640, 260, (585, 336)),
    (['temp', 'gain', 'stars'], 1280, 260, (585, 336)),
    (['jsqm', 'stars', 'temp', 'exp'], 1280, 260, (585, 336)),
])
def test_saved_charts_keep_enlarged_dimensions_for_every_selection(monkeypatch, selected, image_width, base_width, expected):
    import numpy
    from matplotlib.backends.backend_agg import FigureCanvasAgg

    draw = FigureCanvasAgg.draw
    sizes = []
    def record_draw(canvas):
        sizes.append(canvas.get_width_height())
        draw(canvas)
    monkeypatch.setattr(FigureCanvasAgg, 'draw', record_draw)
    config = {'CHARTS': {'CUSTOM': [], 'SAVED_IMAGE_IDS': selected, 'OVERLAY_WIDTH': base_width}}
    render_saved_charts(numpy.zeros((1600, image_width, 3), dtype=numpy.uint8), config, [])
    assert sizes == [expected] * len(selected)
    assert chart_configuration(config)['OVERLAY_WIDTH'] == base_width


def test_four_saved_charts_fill_two_rows_without_gaps_in_row_major_order(monkeypatch):
    import numpy
    from matplotlib.backends.backend_agg import FigureCanvasAgg

    colors = iter([10, 20, 30, 40])
    monkeypatch.setattr(FigureCanvasAgg, 'buffer_rgba',
                        lambda canvas: numpy.full((336, 585, 4), [next(colors), 0, 0, 255], dtype=numpy.uint8))
    image = numpy.full((1000, 1280, 3), 120, dtype=numpy.uint8)
    render_saved_charts(image, {'CHARTS': {'CUSTOM': [], 'SAVED_IMAGE_IDS': ['jsqm', 'stars', 'temp', 'exp']}}, [])
    for index, color in enumerate([10, 20, 30, 40]):
        top = 120 + (index // 2) * 336
        left = 16 + (index % 2) * 585
        assert numpy.all(image[top:top + 336, left:left + 585, 2] == color)
    assert numpy.all(image[792:] == 120)
    assert numpy.all(image[:, 1186:] == 120)


@pytest.mark.parametrize('limits', [{}, {'min': 0, 'max': 100}])
def test_saved_humidity_chart_autoscales_despite_legacy_zero_minimum(monkeypatch, limits):
    import numpy
    from matplotlib.backends.backend_agg import FigureCanvasAgg

    drawn = []
    draw = FigureCanvasAgg.draw
    def record_draw(canvas):
        axes = canvas.figure.axes[0]
        drawn.append((axes.get_ylim(), axes.lines[0].get_ydata().tolist()))
        draw(canvas)
    monkeypatch.setattr(FigureCanvasAgg, 'draw', record_draw)
    config = {'CHARTS': {'CUSTOM': [{'id': 'humidity', 'source': 'sensor_user_0', 'min': 0}],
                        'SAVED_IMAGE_IDS': ['humidity'], 'AXIS_LIMITS': {'humidity': limits}}}
    values = [86.0, 86.1, 86.05]
    readings = [SimpleNamespace(createDate=datetime(2026, 10, 4, 23, 20) + timedelta(seconds=index * 30),
                temp=None, stars_rolling=None, jsqm=None, exposure=None, gain=None, detections=None,
                data={'sensor_user_0': value}) for index, value in enumerate(values)]
    render_saved_charts(numpy.zeros((480, 960, 3), dtype=numpy.uint8), config, readings)
    (lower, upper), plotted = drawn[0]
    assert plotted == values
    if limits:
        assert (lower, upper) == (0, 100)
    else:
        assert 85 < lower < 86
        assert 86.1 < upper < 87
        assert upper - lower < 1


def test_saved_charts_honor_axis_limits_and_preserve_gaps_and_negative_values(monkeypatch):
    import numpy
    from matplotlib.backends.backend_agg import FigureCanvasAgg

    draws = []
    draw = FigureCanvasAgg.draw
    def record_draw(canvas):
        axes = canvas.figure.axes[0]
        draws.append((axes.get_ylim(), axes.lines[0].get_ydata().copy()))
        draw(canvas)
    monkeypatch.setattr(FigureCanvasAgg, 'draw', record_draw)
    config = {'CHARTS': {'CUSTOM': [{'id': 'sky', 'source': 'sensor_user_10', 'min': 0}],
                        'SAVED_IMAGE_IDS': ['sky'], 'AXIS_LIMITS': {'sky': {'min': -40, 'max': 10}}}}
    readings = [SimpleNamespace(createDate=datetime(2026, 10, 4, 20, 30), temp=None, stars_rolling=None,
                jsqm=None, exposure=None, gain=None, detections=None, data={'sensor_user_10': value})
                for value in (-27, None, 0)]
    render_saved_charts(numpy.zeros((480, 640, 3), dtype=numpy.uint8), config, readings)
    assert draws[0][0] == (-40, 10)
    assert draws[0][1][0] == -27
    assert numpy.isnan(draws[0][1][1])
    assert draws[0][1][2] == 0


@pytest.mark.parametrize('image_width', [320, 960])
@pytest.mark.parametrize('point_count', [1, 2, 5, 60])
def test_saved_chart_names_are_literal_and_timestamp_labels_stay_inside_panel(monkeypatch, image_width, point_count):
    import numpy
    from matplotlib.backends.backend_agg import FigureCanvasAgg

    draw = FigureCanvasAgg.draw
    text_bounds = []
    def record_draw(canvas):
        draw(canvas)
        renderer = canvas.get_renderer()
        axes = canvas.figure.axes[0]
        labels = axes.get_xticklabels()
        assert all(text.get_rotation() == 0 and text.get_fontsize() == 11 for text in labels)
        end = datetime(2026, 10, 4, 20, 30) + timedelta(minutes=point_count - 1)
        assert labels[0].get_text() == (end - timedelta(seconds=900)).strftime('%H:%M')
        assert labels[-1].get_text() == (datetime(2026, 10, 4, 20, 30) + timedelta(minutes=point_count - 1)).strftime('%H:%M')
        text_bounds.extend(text.get_window_extent(renderer) for text in labels)
    monkeypatch.setattr(FigureCanvasAgg, 'draw', record_draw)
    config = {'CHARTS': {'CUSTOM': [{'id': 'sky', 'source': 'sensor_user_0', 'label': r'Sky $\bad$'}],
                        'SAVED_IMAGE_IDS': ['sky']}}
    readings = [SimpleNamespace(createDate=datetime(2026, 10, 4, 20, 30) + timedelta(minutes=index),
                temp=None, stars_rolling=None, jsqm=None, exposure=None, gain=None, detections=None,
                data={'sensor_user_0': -27}) for index in range(point_count)]
    render_saved_charts(numpy.zeros((480, image_width, 3), dtype=numpy.uint8), config, readings)
    width = min(585, image_width - 32)
    assert len(text_bounds) == (6 if image_width == 960 else 2)
    assert all(0 <= bounds.x0 < bounds.x1 <= width and 0 <= bounds.y0 < bounds.y1 <= 336 for bounds in text_bounds)
    assert all(first.x1 < second.x0 for first, second in zip(text_bounds, text_bounds[1:]))


def test_detection_bars_use_typical_frame_interval_not_single_outlier(monkeypatch):
    import numpy
    from matplotlib.axes import Axes

    widths = []
    original_add_collection = Axes.add_collection

    def record_collection(axes, collection, *args, **kwargs):
        for path in collection.get_paths():
            widths.append(round(float(numpy.ptp(path.vertices[:, 0])), 6))
        return original_add_collection(axes, collection, *args, **kwargs)

    monkeypatch.setattr(Axes, 'add_collection', record_collection)
    start = datetime(2026, 10, 4, 20, 30)
    offsets = (0, 60, 120, 121, 181)
    readings = [
        SimpleNamespace(createDate=start + timedelta(seconds=offset), temp=None,
                        stars_rolling=None, jsqm=None, exposure=None, gain=None,
                        detections=1, data={})
        for offset in offsets
    ]

    render_saved_charts(
        numpy.zeros((480, 960, 3), dtype=numpy.uint8),
        {'CHARTS': {'CUSTOM': [], 'SAVED_IMAGE_IDS': ['detection']}},
        readings,
    )

    assert widths == [48.0] * len(offsets)


def test_saved_charts_that_cannot_fit_do_not_overwrite_labels_or_resize_image():
    import numpy

    image = numpy.full((150, 240, 3), 120, dtype=numpy.uint8)
    result = render_saved_charts(image, {'CHARTS': {'CUSTOM': [], 'SAVED_IMAGE_IDS': ['temp']}}, [],
                                label_bounds=[(0, 0, 240, 130)])
    assert result.shape == (150, 240, 3)
    assert numpy.all(result == 120)


@pytest.mark.parametrize('image_width, label, value', [
    (960, 'SHT31 (i2c) - SHT31D - Temperature', 20.49),
    (320, 'MMMMMMMMMMMMMMMMMMMMMMMMMMMMMMMM', -123456),
    (960, 'Temperature', None),
    (960, 'Temperature', -27),
    (320, 'SHT31 (i2c) - SHT31D - Temperature', 20.43),
])
def test_saved_chart_text_is_large_and_fits_the_expanded_plot(monkeypatch, image_width, label, value):
    import numpy
    from matplotlib.backends.backend_agg import FigureCanvasAgg

    draw = FigureCanvasAgg.draw
    def record_draw(canvas):
        draw(canvas)
        renderer = canvas.get_renderer()
        value_text, title_text = canvas.figure.texts
        assert title_text.get_fontsize() == 14
        assert value_text.get_fontsize() == 16
        title_bounds = title_text.get_window_extent(renderer)
        value_bounds = value_text.get_window_extent(renderer)
        assert title_bounds.x1 <= value_bounds.x0 - 12
        axes = canvas.figure.axes[0]
        assert axes.bbox.width >= canvas.get_width_height()[0] * .65
        assert axes.get_position().height >= .45
        lower, upper = axes.get_ylim()
        assert axes.get_yticks() == pytest.approx([lower + (upper - lower) * index / 4 for index in range(5)])
        assert axes.get_yticks()[0] == pytest.approx(lower)
        assert axes.get_yticks()[-1] == pytest.approx(upper)
        top_label = axes.get_yticklabels()[-1]
        assert top_label.get_visible() and top_label.get_text()
        top_bounds = top_label.get_window_extent(renderer)
        assert top_bounds.y1 < min(title_bounds.y0, value_bounds.y0)
        if value is not None:
            assert upper > value
        y_labels = [text for tick, text in zip(axes.get_yticks(), axes.get_yticklabels()) if lower <= tick <= upper]
        texts = [title_text, value_text, *axes.get_xticklabels(), *y_labels,
                 axes.yaxis.get_offset_text(), *axes.texts]
        for text in texts:
            if not text.get_text() or not text.get_visible():
                continue
            bounds = text.get_window_extent(renderer)
            assert 0 <= bounds.x0 < bounds.x1 <= canvas.get_width_height()[0]
            assert 0 <= bounds.y0 < bounds.y1 <= 336
        assert all(text.get_fontsize() == 11 for text in axes.get_xticklabels() + axes.get_yticklabels())
        offset_bounds = axes.yaxis.get_offset_text().get_window_extent(renderer)
        if axes.yaxis.get_offset_text().get_text():
            assert not title_bounds.overlaps(offset_bounds)
    monkeypatch.setattr(FigureCanvasAgg, 'draw', record_draw)
    config = {'CHARTS': {'CUSTOM': [{'id': 'sky', 'source': 'sensor_user_0', 'label': label}],
                        'SAVED_IMAGE_IDS': ['sky']}}
    readings = [SimpleNamespace(createDate=datetime(2026, 10, 4, 20, 30) + timedelta(seconds=index),
                temp=None, stars_rolling=None, jsqm=None, exposure=None, gain=None, detections=None,
                data={'sensor_user_0': value}) for index in range(2)]
    render_saved_charts(numpy.zeros((480, image_width, 3), dtype=numpy.uint8), config, readings)


@pytest.fixture
def saved_chart_worker():
    import cv2
    import errno
    import fcntl
    import numpy
    import tempfile
    import shutil
    from collections import deque
    from PIL import Image
    from indi_allsky.charts import _CaptureChartHistoryCache
    from sqlalchemy import create_engine, Table, MetaData, Column, DateTime, Float, Integer, JSON, func
    from sqlalchemy.orm import Session
    from indi_allsky import constants

    engine = create_engine('sqlite://')
    table = Table('images', MetaData(), Column('camera_id', Integer), Column('createDate', DateTime),
                  Column('sqm', Float), Column('stars', Integer), Column('temp', Float), Column('gain', Float),
                  Column('exposure', Float), Column('detections', Integer), Column('data', JSON))
    table.metadata.create_all(engine)
    session = Session(engine)
    image_table = SimpleNamespace(query=session.query(table), **{column.name: column for column in table.columns})
    renderer = MagicMock(wraps=render_saved_charts)
    namespace = {'IndiAllSkyDbImageTable': image_table, 'func': func, 'timedelta': timedelta,
                 '__package__': 'indi_allsky', 'capture_chart_metadata': capture_chart_metadata,
                 'constants': constants, 'logger': MagicMock(),
                 'deque': deque, '_capture_chart_history_cache': _CaptureChartHistoryCache(),
                 'chart_configuration': chart_configuration, 'chart_definitions': chart_definitions,
                 'BUILTIN_CHARTS': BUILTIN_CHARTS,
                 'render_saved_charts': renderer,
                 'cv2': cv2, 'errno': errno, 'fcntl': fcntl, 'tempfile': tempfile, 'shutil': shutil,
                 'os': __import__('os'), 'Path': Path, 'Image': Image}
    tree = ast.parse((ROOT / 'indi_allsky/image.py').read_text(encoding='utf-8'))
    owner = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == 'ImageWorker')
    methods = [node for node in owner.body if isinstance(node, ast.FunctionDef)
               and node.name == 'write_img']
    charts = ast.parse((ROOT / 'indi_allsky/charts.py').read_text(encoding='utf-8'))
    methods += [node for node in charts.body if isinstance(node, ast.FunctionDef) and node.name == 'render_capture_charts']
    exec(compile(ast.Module(body=methods, type_ignores=[]), 'production-saved-chart-worker', 'exec'), namespace)
    process_image = next(node for node in owner.body if isinstance(node, ast.FunctionDef) and node.name == 'processImage')
    calls = {(node.func.id if isinstance(node.func, ast.Name) else node.func.attr): node.lineno
             for node in ast.walk(process_image) if isinstance(node, ast.Call) and (
                 isinstance(node.func, ast.Name) and node.func.id == 'render_capture_charts' or
                 isinstance(node.func, ast.Attribute) and node.func.attr in ('label_image', 'write_img', 'save_longterm_keogram_data'))}
    assert calls['save_longterm_keogram_data'] < calls['label_image'] < calls['render_capture_charts'] < calls['write_img']
    statements = next(node.body for node in ast.walk(process_image) if isinstance(node, ast.If)
                      and isinstance(node.test, ast.Name) and node.test.id == 'new_filename')
    metadata_statements = [node for node in statements if isinstance(node, ast.For) or (
        isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == 'image_add_data' for target in node.targets)
    ) or (isinstance(node, ast.If) and isinstance(node.test, ast.Attribute) and node.test.attr == 'chart_label_bounds')
        or (isinstance(node, ast.If) and isinstance(node.test, ast.Call)
            and ast.unparse(node.test) == 'isinstance(i_ref.cloudiness_index, (int, float))')]
    metadata_code = compile(ast.Module(body=metadata_statements, type_ignores=[]), 'production-capture-metadata', 'exec')
    ref = SimpleNamespace(exp_date=datetime(2026, 10, 4, 20, 30), camera_id=1, sqm_value=100,
                          stars=list(range(10)), lines=[], gain=50, exposure=15, cloudiness_index=None,
                          **{key: 0 for key in ('uptime', 'kpindex', 'ovation_max', 'aurora_mag_bt',
                            'aurora_mag_gsm_bz', 'aurora_plasma_density', 'aurora_plasma_speed',
                            'aurora_plasma_temp', 'aurora_n_hemi_gw', 'aurora_s_hemi_gw')})
    worker = SimpleNamespace(config={}, sensors_temp_av=[10.0] * 60, sensors_user_av=list(range(110)),
                             image_processor=SimpleNamespace(image=numpy.full((480, 640, 3), 120, dtype=numpy.uint8),
                                                             camera_sqm_raw_mag=21.3),
                             label_bounds=[],
                             ref=ref, image_table=image_table, table=table, session=session, renderer=renderer,
                             logger=namespace['logger'])
    def capture_metadata(ref):
        worker.image_processor.chart_label_bounds = worker.label_bounds
        values = {'self': worker, 'i_ref': ref, 'label_bounds': worker.label_bounds}
        exec(metadata_code, values)
        return values['image_add_data']
    worker.get_image_metadata = capture_metadata
    def apply_saved_charts():
        worker.image_processor.image = namespace['render_capture_charts'](
            worker.image_processor, worker.config, ref, {}, worker.sensors_temp_av,
            worker.sensors_user_av, image_table, worker.label_bounds)
    worker.apply_saved_charts = apply_saved_charts
    worker.write_img = lambda: namespace['write_img'](worker, worker.image_processor.image, ref,
                                                    SimpleNamespace(data={}), jpeg_exif=b'')
    yield worker
    session.close()
    engine.dispose()


@pytest.mark.parametrize('configuration', [{}, {'CHARTS': {'OVERLAY_IDS': ['temp']}},
    {'CHARTS': {'SAVED_IMAGE_IDS': ['temp']}, 'FOCUS_MODE': True}])
def test_capture_skips_chart_queries_and_rendering_when_not_requested(saved_chart_worker, configuration):
    worker = saved_chart_worker
    worker.config = configuration
    worker.image_table.query = MagicMock()
    image = worker.image_processor.image
    worker.apply_saved_charts()
    assert worker.image_processor.image is image
    worker.image_table.query.with_entities.assert_not_called()
    worker.renderer.assert_not_called()


def test_capture_without_saved_charts_never_loads_matplotlib_or_queries_history():
    import subprocess
    import sys
    import os

    script = '\n'.join([
        'import sys',
        'from unittest.mock import MagicMock',
        'from indi_allsky.charts import render_capture_charts',
        'processor = MagicMock()',
        'model = MagicMock()',
        "for config in ({}, {'CHARTS': {'OVERLAY_IDS': ['temp'], 'SAVED_IMAGE_IDS': []}}):",
        '    assert render_capture_charts(processor, config, None, {}, [], [], model) is processor.image',
        'model.query.with_entities.assert_not_called()',
        "print(sorted(name for name in sys.modules if name.split('.')[0] == 'matplotlib'))",
    ])
    result = subprocess.run([sys.executable, '-c', script], cwd=ROOT, capture_output=True, text=True, timeout=120,
                            env={**os.environ, 'PYTHONPATH': str(ROOT)})
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == '[]'


def test_capture_saved_charts_query_only_camera_history_and_include_current_frame(saved_chart_worker):
    import numpy

    worker = saved_chart_worker
    worker.config = {'TEMP_DISPLAY': 'f', 'CHARTS': {
        'CUSTOM': [{'id': 'sky', 'source': 'sensor_temp_0'}], 'SAVED_IMAGE_IDS': ['sky', 'stars']}}
    records = [{'camera_id': 1, 'createDate': worker.ref.exp_date - timedelta(minutes=6 - index),
                'sqm': 90, 'stars': index + 1, 'temp': -10, 'gain': 50, 'exposure': 15, 'detections': 0,
                'data': {'sensor_temp_0': 14.0, 'sensor_user_99': 999.0}} for index in range(5)]
    records.extend([dict(records[0], camera_id=2),
                    dict(records[0], createDate=worker.ref.exp_date - timedelta(seconds=900)),
                    dict(records[0], createDate=worker.ref.exp_date),
                    dict(records[0], createDate=worker.ref.exp_date + timedelta(seconds=1))])
    worker.session.execute(worker.table.insert(), records)
    worker.apply_saved_charts()
    worker.renderer.assert_called_once()
    readings = worker.renderer.call_args.args[2]
    assert len(readings) == 6
    assert readings[0].stars_rolling == 1
    assert readings[4].stars_rolling == 3
    assert set(readings[0].data) == {'sensor_temp_0'}
    assert readings[-1].createDate == worker.ref.exp_date
    assert readings[-1].stars_rolling == pytest.approx(25 / 6)
    assert readings[-1].temp == 10
    assert readings[-1].data['sensor_temp_0'] == 50
    assert readings[-1].data['sensor_user_109'] == 109
    worker.logger.exception.assert_not_called()
    assert numpy.any(worker.image_processor.image != 120)


@pytest.mark.parametrize('history', [900, 3600])
def test_saved_chart_sparse_history_uses_selected_time_window(monkeypatch, history):
    import numpy
    from matplotlib.backends.backend_agg import FigureCanvasAgg

    end = datetime(2026, 10, 4, 22, 56)
    readings = [SimpleNamespace(createDate=end - timedelta(seconds=age), temp=None, stars_rolling=None,
                jsqm=None, exposure=None, gain=None, detections=None, data={'sensor_user_0': value})
                for age, value in [(120, 20.4), (60, 20.6), (0, 20.47)]]
    draw = FigureCanvasAgg.draw
    plotted = []
    def record_draw(canvas):
        axes = canvas.figure.axes[0]
        plotted.append((axes.get_xlim(), axes.lines[0].get_xdata().tolist(), axes.lines[0].get_ydata().tolist()))
        draw(canvas)
    monkeypatch.setattr(FigureCanvasAgg, 'draw', record_draw)
    render_saved_charts(numpy.zeros((480, 960, 3), dtype=numpy.uint8), {'CHARTS': {
        'CUSTOM': [{'id': 'ambient', 'source': 'sensor_user_0', 'min': None}],
        'SAVED_IMAGE_IDS': ['ambient'], 'SAVED_IMAGE_HISTORY_SECONDS': history}}, readings)
    assert plotted == [((0, history), [history - 120, history - 60, history], [20.4, 20.6, 20.47])]


def test_capture_saved_sensor_chart_plots_distinct_historical_values(saved_chart_worker, monkeypatch):
    from matplotlib.backends.backend_agg import FigureCanvasAgg

    worker = saved_chart_worker
    worker.config = {'CHARTS': {'CUSTOM': [{'id': 'ambient', 'source': 'sensor_user_0', 'min': None}],
                               'SAVED_IMAGE_IDS': ['ambient']}}
    worker.sensors_user_av[0] = 22.2
    records = [{'camera_id': 1, 'createDate': worker.ref.exp_date - timedelta(minutes=3 - index),
                'sqm': 90, 'stars': 10, 'temp': 40, 'gain': 50, 'exposure': 15, 'detections': 0,
                'data': {'sensor_user_0': value}} for index, value in enumerate([20.0, 21.0, 19.5])]
    worker.session.execute(worker.table.insert(), records)
    draw = FigureCanvasAgg.draw
    plotted = []
    def record_draw(canvas):
        plotted.append(canvas.figure.axes[0].lines[0].get_ydata().tolist())
        draw(canvas)
    monkeypatch.setattr(FigureCanvasAgg, 'draw', record_draw)
    worker.apply_saved_charts()
    assert plotted == [[20.0, 21.0, 19.5, 22.2]]
    worker.logger.exception.assert_not_called()


def test_capture_saved_cloudiness_chart_uses_history_and_live_reading(saved_chart_worker):
    worker = saved_chart_worker
    worker.config = {'CHARTS': {'CUSTOM': [{'id': 'cloud', 'source': 'cloudiness_index'}],
                               'SAVED_IMAGE_IDS': ['cloud']}}
    worker.ref.cloudiness_index = 42.5
    records = [{'camera_id': 1, 'createDate': worker.ref.exp_date - timedelta(minutes=3 - index),
                'sqm': 90, 'stars': 10, 'temp': 40, 'gain': 50, 'exposure': 15, 'detections': 0,
                'data': data} for index, data in enumerate(({}, {'cloudiness_index': 0.0},
                                                           {'cloudiness_index': 30.0}))]
    worker.session.execute(worker.table.insert(), records)
    worker.apply_saved_charts()
    readings = worker.renderer.call_args.args[2]
    assert _build_saved_chart_values(readings, [{'id': 'cloud', 'source': 'cloudiness_index'}])['cloud'] == [
        None, 0.0, 30.0, 42.5,
    ]
    worker.logger.exception.assert_not_called()


@pytest.mark.parametrize('history', [60, 900, 3600, 86400])
def test_capture_saved_history_selection_controls_database_window(saved_chart_worker, history):
    worker = saved_chart_worker
    worker.config = {'CHARTS': {'CUSTOM': [{'id': 'ambient', 'source': 'sensor_user_0'}],
                               'SAVED_IMAGE_IDS': ['ambient'], 'OVERLAY_HISTORY_SECONDS': 60,
                               'SAVED_IMAGE_HISTORY_SECONDS': history}}
    ages = [7200, 1800, 600, 30]
    records = [{'camera_id': 1, 'createDate': worker.ref.exp_date - timedelta(seconds=age),
                'sqm': 90, 'stars': 10, 'temp': 40, 'gain': 50, 'exposure': 15, 'detections': 0,
                'data': {'sensor_user_0': 20 + age / 3600}} for age in ages]
    worker.session.execute(worker.table.insert(), records)
    worker.apply_saved_charts()
    readings = worker.renderer.call_args.args[2]
    assert [reading.createDate for reading in readings] == [
        worker.ref.exp_date - timedelta(seconds=age) for age in ages if age < history] + [worker.ref.exp_date]
    assert [reading.data['sensor_user_0'] for reading in readings[:-1]] == [
        20 + age / 3600 for age in ages if age < history]
    worker.logger.exception.assert_not_called()


def test_capture_discards_partial_chart_composition_when_later_chart_fails(saved_chart_worker):
    import numpy

    worker = saved_chart_worker
    worker.config = {'CHARTS': {'CUSTOM': [], 'SAVED_IMAGE_IDS': ['temp']}}
    original = worker.image_processor.image.copy()

    def partially_render_then_fail(image, *args, **kwargs):
        image[200:220, 20:40] = 0
        raise RuntimeError('second chart failed')

    worker.renderer.side_effect = partially_render_then_fail
    worker.apply_saved_charts()

    assert numpy.array_equal(worker.image_processor.image, original)
    assert worker.logger.exception.call_count == 1


def test_capture_keeps_saving_when_optional_raster_renderer_is_unavailable(saved_chart_worker):
    import numpy

    worker = saved_chart_worker
    worker.config = {'CHARTS': {'CUSTOM': [], 'SAVED_IMAGE_IDS': ['temp']}}
    worker.renderer.side_effect = ImportError('matplotlib is not installed')
    worker.apply_saved_charts()
    worker.apply_saved_charts()
    worker.logger.exception.assert_called_once()
    assert worker.renderer.call_count == 2
    assert numpy.all(worker.image_processor.image == 120)


def test_capture_logs_a_new_failure_after_rendering_recovers(saved_chart_worker):
    worker = saved_chart_worker
    worker.config = {'CHARTS': {'CUSTOM': [], 'SAVED_IMAGE_IDS': ['temp']}}
    worker.renderer.side_effect = [
        RuntimeError('render failed'), worker.image_processor.image,
        RuntimeError('render failed again'), RuntimeError('still failing'),
    ]
    for _ in range(4):
        worker.apply_saved_charts()
    assert worker.renderer.call_count == 4
    assert worker.logger.exception.call_count == 2


@pytest.mark.parametrize('file_type', ['png', 'jpg'])
def test_capture_writer_saves_identical_composited_latest_and_archive_images(saved_chart_worker, tmp_path, file_type):
    import cv2
    import numpy
    from indi_allsky import constants

    worker = saved_chart_worker
    worker.config = {'CHARTS': {'CUSTOM': [], 'SAVED_IMAGE_IDS': ['temp']},
                     'IMAGE_FILE_TYPE': file_type, 'IMAGE_FILE_COMPRESSION': {'png': 3, 'jpg': 95}}
    worker.image_dir = tmp_path
    worker.filename_t = 'image_{0}_{1}.{2}'
    worker.ref.day_date = worker.ref.exp_date.date()
    worker.night_av = {constants.NIGHT_NIGHT: True}
    folder = tmp_path / 'exposures'
    folder.mkdir()
    worker._getImageFolder = lambda *args: folder
    worker.apply_saved_charts()
    latest, saved = worker.write_img()
    assert saved is not None
    assert latest.read_bytes() == saved.read_bytes()
    decoded = cv2.imread(str(saved))
    assert decoded.shape == worker.image_processor.image.shape
    assert numpy.mean(decoded[120:456, 16:601]) < 100
    if file_type == 'png':
        assert numpy.array_equal(decoded, worker.image_processor.image)


@pytest.mark.parametrize('display, expected', [('c', 10), ('f', 50), ('k', 283.15)])
def test_shared_image_metadata_preserves_capture_sensor_values_and_units(saved_chart_worker, display, expected):
    from indi_allsky.charts import SENSOR_SOURCES

    worker = saved_chart_worker
    worker.config = {'TEMP_DISPLAY': display}
    worker.label_bounds = [(10, 10, 300, 188)]
    metadata = worker.get_image_metadata(worker.ref)
    bounds = metadata.pop('chart_label_bounds')
    worker.label_bounds.clear()
    assert bounds == [[10, 10, 300, 188]]
    assert 'chart_label_bounds' not in worker.get_image_metadata(worker.ref)
    assert set(SENSOR_SOURCES) == {key for key in metadata if key.startswith(('sensor_user_', 'sensor_temp_'))}
    for source in SENSOR_SOURCES:
        assert validate_custom_charts([{'id': 'sensor', 'source': source}])[0]['source'] == source
    for index in range(60, 100):
        with pytest.raises(ValueError, match='available sensor source'):
            validate_chart_configuration({'CUSTOM': [{'id': 'sensor', 'source': 'sensor_user_{0}'.format(index)}]})
    for index in range(60):
        assert metadata['sensor_temp_{0}'.format(index)] == expected
        assert metadata['sensor_user_{0}'.format(index)] == index
    for index in range(100, 110):
        assert metadata['sensor_user_{0}'.format(index)] == index
    assert 'sensor_user_60' not in metadata
    assert metadata['camera_sqm_raw_mag'] == 21.3
    assert capture_chart_metadata(worker.config, worker.ref, worker.image_processor.camera_sqm_raw_mag,
                                  worker.sensors_temp_av, worker.sensors_user_av) == metadata
    worker.sensors_user_av[0] = 20.47
    assert metadata['sensor_user_0'] == 0
    assert worker.get_image_metadata(worker.ref)['sensor_user_0'] == 20.47


@pytest.mark.parametrize('cloudiness', [None, 0.0, 42.5])
def test_cloudiness_and_chart_bounds_share_capture_metadata(saved_chart_worker, cloudiness):
    worker = saved_chart_worker
    worker.ref.cloudiness_index = cloudiness
    worker.label_bounds = [(10, 10, 300, 188)]
    metadata = worker.get_image_metadata(worker.ref)
    assert metadata.pop('chart_label_bounds') == [[10, 10, 300, 188]]
    if cloudiness is None:
        assert 'cloudiness_index' not in metadata
    else:
        assert metadata['cloudiness_index'] == cloudiness
    assert capture_chart_metadata(worker.config, worker.ref, worker.image_processor.camera_sqm_raw_mag,
                                  worker.sensors_temp_av, worker.sensors_user_av) == metadata


@pytest.mark.parametrize('backend', ['opencv', 'pillow'])
@pytest.mark.parametrize('selected', [[], ['temp']])
def test_real_image_label_bounds_keep_saved_charts_below_text(backend, selected):
    import cv2
    import numpy
    from PIL import Image, ImageDraw, ImageFont
    from matplotlib import get_data_path

    tree = ast.parse((ROOT / 'indi_allsky/processing.py').read_text(encoding='utf-8'))
    method = next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == 'drawText_' + backend)
    namespace = {'cv2': cv2, 'ImageFont': ImageFont}
    exec(compile(ast.Module(body=[method], type_ignores=[]), 'production-image-label-bounds', 'exec'), namespace)
    config = {'CHARTS': {'CUSTOM': [], 'SAVED_IMAGE_IDS': selected}, 'TEXT_PROPERTIES': {
        'FONT_FACE': 'FONT_HERSHEY_SIMPLEX', 'FONT_AA': 'LINE_AA', 'FONT_SCALE': .5,
        'FONT_THICKNESS': 1, 'FONT_OUTLINE': True}}
    processor = SimpleNamespace(config=config, chart_label_bounds=[])
    image = numpy.zeros((640, 640, 3), dtype=numpy.uint8)
    if backend == 'opencv':
        namespace[method.name](processor, image, 'Exposure 15s', (10, 160), (255, 255, 255))
    else:
        pillow_image = Image.fromarray(image)
        font = Path(get_data_path()) / 'fonts/ttf/DejaVuSans.ttf'
        namespace[method.name](processor, ImageDraw.Draw(pillow_image), 'Exposure 15s', font, 16,
                               (10, 160), (255, 255, 255))
        image = numpy.array(pillow_image)
    assert len(processor.chart_label_bounds) == 1
    bottom = processor.chart_label_bounds[0][3]
    assert bottom >= 160
    original = image.copy()
    render_saved_charts(image, config, [], label_bounds=processor.chart_label_bounds)
    assert numpy.array_equal(image[:bottom + 8], original[:bottom + 8])
    assert (not numpy.array_equal(image, original)) is bool(selected)


@pytest.mark.parametrize('bounds', [None, [[10, 10, 300, 188]]])
def test_latest_image_response_exposes_recorded_label_bounds_without_changing_legacy_payload(bounds):
    from sqlalchemy import and_, column

    tree = ast.parse((ROOT / 'indi_allsky/flask/views.py').read_text(encoding='utf-8'))
    owner = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == 'JsonLatestImageView')
    methods = [node for node in owner.body if isinstance(node, ast.FunctionDef) and node.name in ('getLatestImage', 'get_objects')]
    namespace = {'timedelta': timedelta, 'and_': and_, 'request': SimpleNamespace(args={'camera_id': '1'}),
                 'IndiAllSkyDbCameraTable': SimpleNamespace(id=column('id'))}
    exec(compile(ast.Module(body=methods, type_ignores=[]), 'production-latest-image-bounds', 'exec'), namespace)
    query = MagicMock()
    image = SimpleNamespace(width=640, height=480, createDate=datetime(2026, 10, 4),
                             data={'chart_label_bounds': bounds}, getUrl=lambda **kwargs: '/image.jpg')
    # Keep every chained SQLAlchemy filter on the same query mock. The latest-image
    # lookup now applies camera, time-window, and not-after filters before ordering.
    query.join.return_value = query
    query.filter.return_value = query
    query.order_by.return_value.first.return_value = image
    view = SimpleNamespace(camera_now=datetime(2026, 10, 4), web_nonlocal_images=False, local_images_allowed=True, s3_prefix=None,
                           model=SimpleNamespace(query=query, camera=object(), createDate=column('createDate'), id=column('id')),
                           history_seconds=900, cameraSetup=MagicMock(), indi_allsky_config={}, capture_pause=False)
    view.getLatestImage = lambda camera_id, history, **kwargs: namespace['getLatestImage'](view, camera_id, history, **kwargs)
    result = namespace['get_objects'](view)['latest_image']
    expected = {'url': '/image.jpg', 'width': 640, 'height': 480, 'message': ''}
    if bounds:
        expected['label_bounds'] = bounds
    assert result == expected


def test_chart_and_image_visibility_are_independent():
    settings = validate_chart_configuration({'CUSTOM': [], 'VISIBLE_IDS': [], 'OVERLAY_IDS': ['stars', 'temp'],
                                            'SAVED_IMAGE_IDS': ['gain', 'temp']})
    assert settings['VISIBLE_IDS'] == []
    assert settings['OVERLAY_IDS'] == ['stars', 'temp']
    assert settings['SAVED_IMAGE_IDS'] == ['gain', 'temp']


@pytest.mark.parametrize('browser_overlays', [True, False])
def test_overlay_context_uses_remote_definitions_and_disables_only_browser_overlays(browser_overlays):
    config = {'CHARTS': {'CUSTOM': [{'id': 'local', 'source': 'sensor_user_5'}],
                         'OVERLAY_IDS': ['local', 'temp'], 'SAVED_IMAGE_IDS': ['local']}}
    remote = {'chart_definitions': [{'id': 'remote', 'source': 'sensor_user_5', 'label': '', 'min': None}],
              'sensor_user_5': 'Sky temperature'}
    overlays = chart_overlay_context(config, remote, is_local=False, browser_overlays=browser_overlays)
    assert overlays['OVERLAY_IDS'] == (['remote', 'temp'] if browser_overlays else [])
    assert overlays['SAVED_IMAGE_IDS'] == ['remote']
    assert overlays['definitions'][-1] == {'id': 'remote', 'source': 'sensor_user_5', 'label': 'Sky temperature', 'min': None}
    assert config['CHARTS']['OVERLAY_IDS'] == ['local', 'temp']


def test_y_axis_defaults_preserve_suggested_legacy_scaling():
    settings = chart_configuration({})
    assert settings['AXIS_LIMITS'] == {}
    assert settings['CUSTOM'][0]['min'] == 0


def test_optional_axis_limits_apply_to_custom_and_standard_charts():
    settings = validate_chart_configuration({'CUSTOM': [{'id': 'sky', 'source': 'sensor_user_0'}],
        'AXIS_LIMITS': {'sky': {'min': -50, 'max': 10}, 'stars': {'max': 100}, 'temp': {'min': None, 'max': None}}})
    assert settings['AXIS_LIMITS'] == {'sky': {'min': -50.0, 'max': 10.0}, 'stars': {'min': None, 'max': 100.0}}


@pytest.mark.parametrize('limits', [None, {'unknown': {}}, {'histogram': {}}, {'stars': []},
    {'stars': {'min': 10, 'max': 5}}, {'stars': {'min': 5, 'max': 5}}, {'stars': {'max': float('nan')}},
    {'stars': {'max': True}}, {'stars': {'min': 10 ** 1000}}])
def test_invalid_axis_limits_are_rejected(limits):
    with pytest.raises(ValueError):
        validate_chart_configuration({'AXIS_LIMITS': limits})


@pytest.mark.parametrize('settings', [
    {'OVERLAY_IDS': ['histogram']}, {'OVERLAY_IDS': ['stars', 'stars']},
    {'SAVED_IMAGE_IDS': ['histogram']}, {'SAVED_IMAGE_IDS': ['unknown']},
    {'VISIBLE_IDS': ['unknown']}, {'OVERLAY_WIDTH': 999}, {'OVERLAY_TOP': -1},
    {'OVERLAY_HISTORY_SECONDS': 86401}, {'OVERLAY_OPACITY': True},
    {'SAVED_IMAGE_HISTORY_SECONDS': 59}, {'SAVED_IMAGE_HISTORY_SECONDS': 86401},
    {'SAVED_IMAGE_HISTORY_SECONDS': True}, {'SAVED_IMAGE_HISTORY_SECONDS': '3600'},
])
def test_invalid_preferences_are_rejected(settings):
    with pytest.raises(ValueError):
        validate_chart_configuration(settings)


@pytest.mark.parametrize('saved_history', [None, 60, 3600, 86400])
def test_saved_history_is_independent_and_defaults_to_existing_browser_history(saved_history):
    settings = validate_chart_configuration({'OVERLAY_HISTORY_SECONDS': 1800,
                                             'SAVED_IMAGE_HISTORY_SECONDS': saved_history})
    assert settings['OVERLAY_HISTORY_SECONDS'] == 1800
    assert settings['SAVED_IMAGE_HISTORY_SECONDS'] == (1800 if saved_history is None else saved_history)
    assert validate_chart_configuration({'OVERLAY_HISTORY_SECONDS': 3600})['SAVED_IMAGE_HISTORY_SECONDS'] == 3600


def test_series_builder_supports_more_than_ten_charts_and_missing_values():
    custom = [{'id': 'custom_{0}'.format(index), 'source': 'sensor_user_{0}'.format(index)} for index in range(12)]
    definitions = chart_definitions({'CHARTS': {'CUSTOM': custom}})
    reading = SimpleNamespace(createDate=datetime(2026, 10, 4, 20, 30), temp=10.0, stars_rolling=None,
                              jsqm=100, exposure=15.0, gain=50, detections=1,
                              data={'sensor_user_0': -27.3, 'sensor_user_1': 0})
    result = build_chart_data([reading], definitions, 'f')
    assert len(result) == 18
    assert result['temp'][0]['y'] == 50
    assert result['stars'][0]['y'] is None
    assert result['custom_0'][0]['y'] == -27.3
    assert result['custom_1'][0]['y'] == 0
    assert result['custom_11'][0]['y'] is None
    assert list(build_chart_data([reading], definitions, selected_ids=['custom_11'])) == ['custom_11']


@pytest.mark.parametrize('histogram', ['0', '1'])
def test_production_endpoint_handles_dynamic_series_and_optional_histogram(histogram):
    custom = [{'id': 'custom_{0}'.format(index), 'source': 'sensor_user_{0}'.format(index)} for index in range(12)]
    reading = SimpleNamespace(createDate=datetime(2026, 10, 4, 20, 30), temp=10, stars_rolling=20,
                              jsqm=100, exposure=15, gain=50, detections=0, data={'sensor_user_0': -27.3})
    response, query = production_chart_handler({'CHARTS': {'CUSTOM': custom}}, [reading],
                                               {'camera_id': '1', 'histogram': histogram, 'series': 'custom_0,custom_11'})
    assert len(response['chart_definitions']) == 18
    assert response['chart_data']['custom_0'][0]['y'] == -27.3
    assert response['chart_data']['custom_11'][0]['y'] is None
    assert 'stars' not in response['chart_data']
    assert response['message'] == ''
    assert query.first.call_count == int(histogram)
    assert query.with_entities.called  # Only the scalar chart columns are loaded.
    assert query.data_projection.keys == ['sensor_user_0', 'sensor_user_11']


def test_cloudiness_chart_survives_legacy_migration_and_projects_history():
    settings = {'CUSTOM_SLOT_1': 'cloudiness_index'}
    assert validate_custom_charts([{'id': 'cloud', 'source': 'cloudiness_index'}])[0]['source'] == 'cloudiness_index'
    assert chart_configuration({'CHARTS': settings})['CUSTOM'][0]['source'] == 'cloudiness_index'
    readings = [
        SimpleNamespace(createDate=datetime(2026, 10, 4, 20, 30 + index), temp=10, stars_rolling=20,
                        jsqm=100, exposure=15, gain=50, detections=0, data=data)
        for index, data in enumerate(({}, {'cloudiness_index': 0.0}, {'cloudiness_index': 42.5}))
    ]
    response, query = production_chart_handler({'CHARTS': settings}, readings,
                                               {'camera_id': '1', 'histogram': '0', 'series': 'custom_1'})
    assert query.data_projection.keys == ['cloudiness_index']
    assert [point['y'] for point in response['chart_data']['custom_1']] == [None, 0.0, 42.5]


def test_production_endpoint_preserves_legacy_series_and_empty_history():
    response, query = production_chart_handler({}, [], {'camera_id': '1', 'histogram': '0', 'limit_s': '-1'})
    assert set(response['chart_data']) == {'jsqm', 'jsqm_d', 'stars', 'temp', 'gain', 'exp', 'detection',
                                         'custom_1', 'custom_2', 'custom_3', 'custom_4', 'custom_5',
                                         'custom_6', 'custom_7', 'custom_8', 'custom_9', 'histogram'}
    assert response['chart_data']['jsqm_d'] == []
    assert response['message'] == 'No chart data in history range'
    query.first.assert_not_called()


@pytest.mark.parametrize('requested, expected', [(None, 900), ('5', 5), ('0', 0), ('-1', -1), ('100000', 86400)])
def test_production_endpoint_preserves_history_parameters_and_timestamp_jitter(requested, expected):
    timestamp = int(datetime(2026, 10, 4, 20, 30).timestamp())
    arguments = {'camera_id': '7', 'histogram': '0', 'timestamp': str(timestamp)}
    if requested is not None:
        arguments['limit_s'] = requested
    response, query = production_chart_handler({}, [], arguments)
    parameters = query.filter.call_args.args[0].compile().params
    assert parameters['camera_id_1'] == 7
    assert parameters['createDate_2'] == datetime.fromtimestamp(timestamp + 3)
    assert parameters['createDate_1'] == datetime.fromtimestamp(timestamp + 3) - timedelta(seconds=expected)
    assert response['message'] == 'No chart data in history range'
    query.camera_setup.assert_called_once_with(camera_id=7)


@pytest.mark.parametrize('display, expected', [('c', 10), ('f', 50), ('k', 283.15)])
def test_legacy_endpoint_builtin_values_units_and_camera_relative_default_time(display, expected):
    reading = SimpleNamespace(createDate=datetime(2026, 10, 4, 20, 30), temp=10, stars_rolling=20.9,
                              jsqm=100, exposure=15, gain=50, detections=2,
                              data={'sensor_user_10': 3, 'sensor_user_11': -2})
    response, query = production_chart_handler({'TEMP_DISPLAY': display}, [reading], {'camera_id': '3', 'histogram': '0'})
    values = {identifier: points[0]['y'] for identifier, points in response['chart_data'].items()
              if identifier not in ('histogram', 'jsqm_d')}
    assert values['temp'] == pytest.approx(expected)
    assert {identifier: values[identifier] for identifier in ('jsqm', 'stars', 'exp', 'gain', 'detection')} == {
        'jsqm': 100, 'stars': 20, 'exp': 15, 'gain': 50, 'detection': 1}
    assert values['custom_1'] == 3
    assert values['custom_2'] == -2
    assert response['chart_data']['stars'][0]['x'] == reading.createDate.timestamp()
    assert query.filter.call_args.args[0].compile().params['createDate_2'] == datetime(2026, 10, 4, 20, 45, 3)
    query.camera_setup.assert_called_once_with(camera_id=3)


def test_production_endpoint_uses_selected_remote_camera_metadata():
    reading = SimpleNamespace(createDate=datetime(2026, 10, 4, 20, 30), temp=10, stars_rolling=20,
                              jsqm=100, exposure=15, gain=50, detections=0, data={'sensor_user_42': -17.5})
    camera = SimpleNamespace(local=False, data={'custom_chart_1_key': 'sensor_user_42',
                                               'custom_chart_1_min': -40, 'sensor_user_42': 'Remote sky'})
    response, query = production_chart_handler({}, [reading], {'camera_id': '9', 'histogram': '0'}, camera=camera)
    assert response['chart_data']['custom_1'][0]['y'] == -17.5
    assert response['chart_definitions'][6]['label'] == 'Remote sky'
    assert response['chart_definitions'][6]['min'] == -40
    query.camera_setup.assert_called_once_with(camera_id=9)
    assert query.filter.call_args.args[0].compile().params['camera_id_1'] == 9


@pytest.mark.parametrize('mode', ['L', 'RGB'])
@pytest.mark.parametrize('use_mask', [False, True])
def test_production_histogram_calculates_real_image_channels_and_roi(mode, use_mask):
    import tempfile
    import cv2
    import numpy
    from PIL import Image

    # Keep the source image outside pytest's managed temporary tree. The
    # production handler reads it after building its independent query mocks.
    with tempfile.NamedTemporaryFile(suffix='.png', delete=False) as temp_image:
        path = Path(temp_image.name)
    if mode == 'L':
        # Match the OpenCV PNG writer used by production image capture.
        image = numpy.full((8, 8), 37, dtype=numpy.uint8)
    else:
        # OpenCV writes colour images in BGR order and reads them back in BGR.
        image = numpy.full((8, 8, 3), (33, 22, 11), dtype=numpy.uint8)
    assert cv2.imwrite(str(path), image)
    assert path.is_file()
    latest = SimpleNamespace(binmode=2, getFilesystemPath=lambda: path)
    mask = numpy.zeros((8, 8), dtype=numpy.uint8) if use_mask else None
    if use_mask:
        mask[0:2, 0:3] = 255
    config = {'SQM_ROI': [0, 0, 8, 8]}
    # Keep a real chart sample inside the helper's 15-minute history window.
    reading = SimpleNamespace(createDate=datetime(2026, 10, 4, 20, 44), temp=10, stars_rolling=20,
                              jsqm=100, exposure=15, gain=50, detections=0, data={})
    response, query = production_chart_handler(config, [reading], {'camera_id': '4', 'series': 'temp'},
                                               latest_image=latest, detection_mask=mask)
    assert response['message'] == ''
    assert not query.test_logger.error.call_args_list, (
        'Histogram generation returned early: {0}'.format(query.test_logger.error.call_args_list)
    )
    histogram = response['chart_data']['histogram']
    expected_count = 6 if use_mask else 16
    channels = {'gray': 37} if mode == 'L' else {'red': 11, 'green': 22, 'blue': 33}
    for channel, intensity in channels.items():
        assert len(histogram[channel]) == 256
        assert histogram[channel][intensity] == {'x': str(intensity), 'y': expected_count}
        assert sum(point['y'] for point in histogram[channel]) == expected_count
    for channel in set(histogram) - set(channels):
        assert histogram[channel] == []
    assert len(query.filter.call_args_list) == 2
    assert all(call.args[0].compile().params['camera_id_1'] == 4 for call in query.filter.call_args_list)
    path.unlink()


def test_overlay_request_skips_real_image_histogram_work(tmp_path):
    latest = SimpleNamespace(binmode=1, getFilesystemPath=MagicMock(return_value=tmp_path / 'absent.png'))
    response, query = production_chart_handler({}, [], {'camera_id': '1', 'histogram': '0'}, latest_image=latest)
    assert response['chart_data']['histogram'] == {'red': [], 'green': [], 'blue': [], 'gray': []}
    query.first.assert_not_called()
    latest.getFilesystemPath.assert_not_called()


def test_production_config_field_validates_and_persists_the_normalized_settings():
    from wtforms import Form, HiddenField
    from wtforms.validators import ValidationError

    tree = ast.parse((ROOT / 'indi_allsky/flask/forms.py').read_text(encoding='utf-8'))
    validator = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == 'CHARTS__CONFIG_validator')
    namespace = {'json': json, 'ValidationError': ValidationError, '__package__': 'indi_allsky.flask'}
    exec(compile(ast.Module(body=[validator], type_ignores=[]), 'production-chart-validator', 'exec'), namespace)
    form_type = type('ChartConfigForm', (Form,), {'CHARTS__CONFIG': HiddenField(validators=[namespace['CHARTS__CONFIG_validator']])})
    settings = chart_configuration({'CHARTS': {'CUSTOM': [{'id': 'sky', 'source': 'sensor_user_0'}], 'OVERLAY_IDS': ['sky']}})
    form = form_type(data={'CHARTS__CONFIG': json.dumps(settings)})
    assert form.validate()
    assert not form_type(data={'CHARTS__CONFIG': '{broken'}).validate()
    assert not form_type(data={'CHARTS__CONFIG': json.dumps({'OVERLAY_IDS': ['histogram']})}).validate()
    views = ast.parse((ROOT / 'indi_allsky/flask/views.py').read_text(encoding='utf-8'))
    owner = next(node for node in views.body if isinstance(node, ast.ClassDef) and node.name == 'AjaxConfigView')
    assert 'CHARTS__CONFIG' not in ast.unparse(owner)
    assert "self.indi_allsky_config['CHARTS']" not in ast.unparse(owner)
    global_form = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == 'IndiAllskyConfigForm')
    assert 'CHARTS__CONFIG' not in ast.unparse(global_form)
    assert 'CHARTS__CUSTOM_SLOT' not in ast.unparse(global_form)
    for template in ('config.html', 'config/admin.html'):
        source = (ROOT / 'indi_allsky/flask/templates' / template).read_text(encoding='utf-8')
        assert 'CHARTS__CONFIG' not in source
        assert 'CHARTS__CUSTOM_SLOT' not in source
    application = create_chart_preview()
    config = application.extensions['chart_preview_config']
    response = application.test_client().post('/ajax/charts', json={'CHARTS__CONFIG': form.CHARTS__CONFIG.data})
    assert response.status_code == 200
    assert config['CHARTS']['CUSTOM'] == settings['CUSTOM']
    assert config['CHARTS']['OVERLAY_IDS'] == ['sky']


@pytest.mark.parametrize('count', [0, 1, 9, 12])
def test_capture_publishes_dynamic_definitions_for_remote_cameras(count):
    tree = ast.parse((ROOT / 'indi_allsky/capture.py').read_text(encoding='utf-8'))
    statement = next(node for node in ast.walk(tree) if isinstance(node, ast.Expr)
                     and ast.unparse(node) == "camera_metadata['data'].update(chart_metadata(self.config))")
    custom = [{'id': 'sky_{0}'.format(index), 'source': 'sensor_user_{0}'.format(index),
               'min': -20 if index == 0 else None} for index in range(count)]
    metadata = {'data': {}}
    exec(compile(ast.Module(body=[statement], type_ignores=[]), 'production-camera-metadata', 'exec'),
         {'self': SimpleNamespace(config={'CHARTS': {'CUSTOM': custom, 'CUSTOM_SLOT_1': 'sensor_user_109'}}),
          'camera_metadata': metadata, 'chart_metadata': chart_metadata})
    definitions = custom_charts({}, metadata['data'])
    assert definitions == validate_custom_charts(custom)
    for index in range(1, 10):
        source = definitions[index - 1]['source'] if index <= count else None
        assert metadata['data']['custom_chart_{0}_key'.format(index)] == source
        assert metadata['data']['custom_chart_{0}_min'.format(index)] == (-20 if index == 1 and count else 0.0)


def production_config_validation(configuration):
    from indi_allsky.exceptions import ConfigSaveException

    tree = ast.parse((ROOT / 'indi_allsky/config.py').read_text(encoding='utf-8'))
    defaults = next(node for node in ast.walk(tree) if isinstance(node, ast.Assign)
                    and any(isinstance(target, ast.Name) and target.id == '_base_config' for target in node.targets))
    chart_defaults = next(value for key, value in zip(defaults.value.args[0].keys, defaults.value.args[0].values)
                          if isinstance(key, ast.Constant) and key.value == 'CHARTS')
    validator = next(node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == '_validateConfig')
    namespace = {'app': SimpleNamespace(logger=MagicMock()), 'ConfigSaveException': ConfigSaveException}
    exec(compile(ast.Module(body=[validator], type_ignores=[]), 'production-config-validation', 'exec'), namespace)
    namespace['_validateConfig'](SimpleNamespace(config=configuration, base_config={'CHARTS': ast.literal_eval(chart_defaults)}))


@pytest.mark.parametrize('value', [None, []])
def test_persistence_accepts_legacy_and_empty_chart_selections(value):
    production_config_validation({'CHARTS': {'CUSTOM': value, 'VISIBLE_IDS': value}})


@pytest.mark.parametrize('key', ['CUSTOM', 'VISIBLE_IDS', 'SAVED_IMAGE_IDS'])
@pytest.mark.parametrize('value', ['invalid', {}, 1, True])
def test_persistence_rejects_incorrect_chart_collection_types(key, value):
    from indi_allsky.exceptions import ConfigSaveException

    with pytest.raises(ConfigSaveException):
        production_config_validation({'CHARTS': {key: value}})


def test_saved_image_selection_requires_a_list_in_persistence():
    from indi_allsky.exceptions import ConfigSaveException

    production_config_validation({'CHARTS': {'SAVED_IMAGE_IDS': []}})
    with pytest.raises(ConfigSaveException):
        production_config_validation({'CHARTS': {'SAVED_IMAGE_IDS': None}})


def production_chart_settings_view(application, configuration, save):
    from indi_allsky.exceptions import ConfigSaveException
    from flask import request, jsonify
    from flask.views import View
    from flask_login import LoginManager, UserMixin, current_user, login_required
    from flask_wtf import FlaskForm
    from wtforms import HiddenField, BooleanField
    from wtforms.validators import DataRequired, ValidationError

    login = LoginManager(application)

    class PreviewUser(UserMixin):
        def __init__(self, identifier):
            self.id = identifier
            self.username = identifier
            self.is_admin = identifier == 'admin'

    @login.user_loader
    def load_user(identifier):
        return PreviewUser(identifier) if identifier in ('admin', 'reader') else None

    class PreviewBaseView(View):
        def __init__(self, **kwargs):
            self.indi_allsky_config = configuration
            self._indi_allsky_config_obj = SimpleNamespace(save=save)
            self._miscDb = application.extensions['chart_preview_state']

    session = MagicMock()
    task_factory = MagicMock(side_effect=lambda **values: SimpleNamespace(**values))
    application.extensions['chart_preview_db_session'] = session
    application.extensions['chart_preview_tasks'] = task_factory
    application.extensions['chart_preview_state'] = SimpleNamespace(setState=MagicMock())
    forms = ast.parse((ROOT / 'indi_allsky/flask/forms.py').read_text(encoding='utf-8'))
    validator = next(node for node in forms.body if isinstance(node, ast.FunctionDef) and node.name == 'CHARTS__CONFIG_validator')
    form = next(node for node in forms.body if isinstance(node, ast.ClassDef) and node.name == 'IndiAllskyChartConfigForm')
    namespace = {'json': json, 'FlaskForm': FlaskForm, 'HiddenField': HiddenField, 'BooleanField': BooleanField, 'DataRequired': DataRequired,
                 'ValidationError': ValidationError, '__package__': 'indi_allsky.flask', 'app': application,
                 'request': request, 'jsonify': jsonify, 'current_user': current_user, 'login_required': login_required,
                 'BaseView': PreviewBaseView, 'validate_chart_configuration': validate_chart_configuration,
                 'ConfigSaveException': ConfigSaveException, 'db': SimpleNamespace(session=session),
                 'IndiAllSkyDbTaskQueueTable': task_factory, 'TaskQueueQueue': SimpleNamespace(MAIN='main'),
                 'TaskQueueState': SimpleNamespace(MANUAL='manual'), 'constants': SimpleNamespace(STATUS_RELOADING='reloading')}
    exec(compile(ast.Module(body=[validator, form], type_ignores=[]), 'production-chart-settings-form', 'exec'), namespace)
    views = ast.parse((ROOT / 'indi_allsky/flask/views.py').read_text(encoding='utf-8'))
    owner = next(node for node in views.body if isinstance(node, ast.ClassDef) and node.name == 'AjaxChartConfigView')
    exec(compile(ast.Module(body=[owner], type_ignores=[]), 'production-chart-settings-view', 'exec'), namespace)
    return namespace['IndiAllskyChartConfigForm'], namespace['AjaxChartConfigView']


def create_chart_preview(login_disabled=True, save_error=None, csrf_enabled=False):
    from flask import Blueprint, Flask, jsonify, render_template, render_template_string, request, send_file
    from jinja2 import DictLoader
    from wtforms import Form, SelectField

    templates = ROOT / 'indi_allsky/flask/templates'
    static = ROOT / 'indi_allsky/flask/static'
    application = Flask('chart-preview', template_folder=str(templates), static_folder=None)
    application.config.update(SECRET_KEY='chart-preview-tests', LOGIN_DISABLED=login_disabled, WTF_CSRF_ENABLED=csrf_enabled)
    if csrf_enabled:
        from flask_wtf.csrf import CSRFProtect
        CSRFProtect(application)
    blueprint = Blueprint('indi_allsky', __name__, static_folder=str(static), static_url_path='/assets')
    base = '''<!doctype html><html data-theme="dark"><head><meta name="viewport" content="width=device-width,initial-scale=1">
        <title>{% block title %}Chart preview{% endblock %}</title><link rel="stylesheet" href="/assets/css/dist.css">
        <script src="/assets/js/jquery-3.7.1.min.js"></script>
        <style>body{padding:16px}main{max-width:1200px;margin:auto}nav{display:flex;gap:20px;margin-bottom:20px}</style>
        {% block head %}{% endblock %}</head><body><main><nav><a href="/settings">Settings</a><a href="/charts">Charts</a>
        <a href="/latest">Latest image</a><a href="/canvas">Latest canvas</a></nav>{% block content %}{% endblock %}</main></body></html>'''
    application.jinja_loader = DictLoader({
        'base.html': base,
        # Render the real production templates so this preview catches template regressions.
        'charts.html': (ROOT / 'indi_allsky/flask/templates/charts.html').read_text(encoding='utf-8'),
        'config/charts.html': (ROOT / 'indi_allsky/flask/templates/config/charts.html').read_text(encoding='utf-8'),
        'index_img.html': (ROOT / 'indi_allsky/flask/templates/index_img.html').read_text(encoding='utf-8'),
        'index_canvas.html': (ROOT / 'indi_allsky/flask/templates/index_canvas.html').read_text(encoding='utf-8'),
        'chart_overlay_head.html': (ROOT / 'indi_allsky/flask/templates/chart_overlay_head.html').read_text(encoding='utf-8'),
        'chart_overlay.html': (ROOT / 'indi_allsky/flask/templates/chart_overlay.html').read_text(encoding='utf-8'),
    })
    custom = [{'id': 'custom_{0}'.format(index), 'source': 'sensor_user_{0}'.format(index),
               'label': 'Sky temperature' if index == 0 else 'Sensor {0}'.format(index), 'min': None} for index in range(12)]
    configuration = {'CHARTS': chart_configuration({'CHARTS': {'CUSTOM': custom, 'OVERLAY_IDS': ['custom_0', 'stars']}})}
    choices = {'Sensors': [('sensor_user_{0}'.format(index), 'Sensor {0}'.format(index)) for index in range(110)]}
    save = MagicMock(side_effect=save_error)
    if save_error is None:
        save.side_effect = lambda username, note: production_config_validation(configuration)
    application.extensions['chart_preview_config'] = configuration
    application.extensions['chart_preview_save'] = save
    EditorForm, save_view = production_chart_settings_view(application, configuration, save)
    blueprint.add_url_rule('/ajax/charts', view_func=save_view.as_view('ajax_chart_config_view'))

    class HistoryForm(Form):
        HISTORY_SELECT = SelectField('History', choices=[('900', '15 Minutes'), ('1800', '30 Minutes'), ('3600', '1 Hour'), ('86400', '24 Hours')], default='900')

    def context():
        settings, definitions = chart_page_context(configuration)
        editor = chart_editor_context(configuration, {}, choices)
        return {'website_title': 'Chart preview', 'page_title': 'Charts', 'camera_id': 1, 'timestamp': 0,
                'refreshInterval': 15000, 'night': 1, 'latest_image_view': 'indi_allsky.js_latest_image_view',
                'chart_settings': settings, 'chart_definitions': definitions,
                'chart_overlays': chart_overlay_context(configuration), 'form_history': HistoryForm(),
                'form_config': EditorForm(data={'CHARTS__CONFIG': json.dumps(editor.pop('chart_editor_settings'))}),
                'can_manage_charts': True, **editor}

    @blueprint.route('/settings', endpoint='config_view', methods=['GET', 'POST'])
    def settings_page():
        if request.method == 'POST':
            return jsonify(saved=True)
        return render_template_string('''{% extends 'base.html' %}{% block content %}
            <a href="{{ url_for('indi_allsky.chart_view') }}#chart-settings">Manage Charts</a>
            {% endblock %}''', **context())

    @blueprint.route('/charts', endpoint='chart_view')
    def charts_page():
        return render_template('charts.html', **context())

    @blueprint.route('/latest')
    def latest_page():
        return render_template('index_img.html', **context())

    @blueprint.route('/canvas')
    def canvas_page():
        return render_template('index_canvas.html', **context())

    def preview_readings():
        start = application.extensions.get('chart_preview_reading_start', datetime(2026, 10, 4, 20, 0))
        return [SimpleNamespace(createDate=start + timedelta(seconds=index * 25),
                    temp=12 + index / 50, stars_rolling=40 + index % 12, jsqm=100 + index % 7, gain=50,
                    exposure=15, detections=index % 6 == 0,
                    data={'sensor_user_{0}'.format(source): application.extensions.get('chart_preview_sensor_user_0_values', {}).get(index, -27 + index / 20) if source == 0 else source * 2 + index % 7 for source in range(11)})
                    for index in range(36)]

    @blueprint.route('/js/charts', endpoint='js_chart_view')
    def chart_response():
        readings = preview_readings()
        response, query = production_chart_handler(configuration, readings, dict(request.args))
        if request.args.get('histogram', '1') == '1':
            response['chart_data']['histogram']['gray'] = [{'x': str(index), 'y': 100 - abs(index - 70)} for index in range(100)]
        return jsonify(response)

    @blueprint.route('/js/latest', endpoint='js_latest_image_view')
    def latest_response():
        return jsonify(latest_image={'url': application.extensions.get('chart_preview_image_url', '/image.jpg'),
                                     'message': '2026-10-04 20:45 | Exposure 15s | Gain 50',
                                     'label_bounds': [[10, 10, 360, 128]]})

    @blueprint.route('/image.jpg')
    def image_response():
        if configuration['CHARTS']['SAVED_IMAGE_IDS']:
            import cv2
            from io import BytesIO

            image = cv2.imread(str(ROOT / 'content/20210421_043940.jpg'))
            image = render_saved_charts(image, configuration, preview_readings(), label_bounds=[(10, 10, 360, 128)])
            success, encoded = cv2.imencode('.jpg', image)
            assert success
            return send_file(BytesIO(encoded.tobytes()), mimetype='image/jpeg')
        return send_file(ROOT / 'content/20210421_043940.jpg')

    application.register_blueprint(blueprint)
    return application


def test_manage_charts_targets_settings_below_the_charts_without_a_configuration_tab():
    page = create_chart_preview().test_client().get('/charts').get_data(as_text=True)
    assert 'data-chart-manage aria-controls="chart-settings" aria-expanded="false"' in page
    assert 'autocomplete="off" hidden' in page
    assert page.index('data-chart-grid') < page.index('id="chart-settings"')
    assert 'data-chart-editor' in page
    assert page.index('Save Configuration') < page.index('data-chart-editor')
    assert page.index('name="RELOAD_ON_SAVE"') < page.index('data-chart-editor')
    assert 'Save charts' not in page
    assert 'nav-charts-tab' not in (ROOT / 'indi_allsky/flask/templates/config.html').read_text(encoding='utf-8')


@pytest.mark.parametrize('saved_enabled', [False, True])
@pytest.mark.parametrize('viewport', [(1440, 1000), (390, 844)])
def test_editor_preserves_manual_reload_choice_for_chart_edits(saved_enabled, viewport):
    from urllib.parse import urlsplit

    playwright = pytest.importorskip('playwright.sync_api')
    application = create_chart_preview(csrf_enabled=True)
    application.extensions['chart_preview_config']['CHARTS']['SAVED_IMAGE_IDS'] = ['custom_0'] if saved_enabled else []
    client = application.test_client()
    with playwright.sync_playwright() as driver:
        try:
            browser = driver.chromium.launch(headless=True)
        except playwright.Error:
            try:
                browser = driver.chromium.launch(channel='msedge', headless=True)
            except playwright.Error:
                pytest.skip('No Chromium or Edge available for chart editor browser checks')
        try:
            page = browser.new_page(viewport={'width': viewport[0], 'height': viewport[1]})
            def serve_preview(route):
                request = route.request
                url = urlsplit(request.url)
                response = client.open(url.path + ('?' + url.query if url.query else ''), method=request.method,
                                       data=request.post_data, headers=dict(request.headers))
                route.fulfill(status=response.status_code, headers=dict(response.headers), body=response.data)
            page.route('**/*', serve_preview)
            page.goto('http://chart.test/charts', wait_until='networkidle')
            settings = page.locator('#chart-settings')
            manage = page.get_by_role('button', name='Manage charts', exact=True)
            assert not settings.is_visible()
            manage.click()
            assert settings.is_visible()
            assert manage.get_attribute('aria-expanded') == 'true'
            page.goto('http://chart.test/latest', wait_until='networkidle')
            page.go_back(wait_until='networkidle')
            assert not settings.is_visible()
            assert manage.get_attribute('aria-expanded') == 'false'
            manage.click()
            page.evaluate("window.dispatchEvent(new PageTransitionEvent('pageshow', {persisted:true}))")
            assert not settings.is_visible()
            assert manage.get_attribute('aria-expanded') == 'false'
            manage.click()
            reload = page.locator('#RELOAD_ON_SAVE')
            assert not reload.is_checked()
            row = page.locator('.chart-editor-row[data-chart-id=custom_0]')
            row.locator('input[type=text]').fill('Renamed saved chart')
            assert not reload.is_checked()
            reload.check()
            source = row.locator('select')
            alternative = source.evaluate('(select) => [...select.options].find(option => option.value !== select.value).value')
            source.select_option(alternative)
            assert reload.is_checked()
            reload.uncheck()
            row.locator('summary').click()
            row.locator('[data-axis-limit=min]').fill('-40')
            assert not reload.is_checked()
            row.locator('summary').click()
            row.get_by_role('button', name='Move chart down', exact=True).click()
            assert not reload.is_checked()
            for destination in ('Browser', 'History'):
                row.locator('label').filter(has_text=destination).locator('input').click()
                assert not reload.is_checked()
            preference = page.locator('[data-chart-preference=OVERLAY_WIDTH]')
            preference.fill('300')
            preference.press('Tab')
            assert not reload.is_checked()
            browser_history = page.locator('[data-chart-preference=OVERLAY_HISTORY_SECONDS]')
            saved_history = page.locator('[data-chart-preference=SAVED_IMAGE_HISTORY_SECONDS]')
            assert browser_history.input_value() == '900'
            saved_history.select_option('3600')
            assert browser_history.input_value() == '900'
            assert not reload.is_checked()
            opacity = page.locator('[data-chart-preference=OVERLAY_OPACITY]')
            opacity_value = page.locator('[data-chart-opacity-value]')
            assert opacity_value.inner_text() == '30%'
            opacity.focus()
            opacity.press('ArrowRight')
            assert opacity.input_value() == '31'
            assert opacity_value.inner_text() == '31%'
            assert opacity.get_attribute('title') == '31%'
            assert opacity.get_attribute('aria-valuetext') == '31%'
            assert not reload.is_checked()
            with page.expect_navigation(wait_until='networkidle'):
                page.get_by_role('button', name='Save Configuration', exact=True).click()
            application.extensions['chart_preview_tasks'].assert_not_called()
            assert application.extensions['chart_preview_config']['CHARTS']['OVERLAY_WIDTH'] == 300
            assert application.extensions['chart_preview_config']['CHARTS']['SAVED_IMAGE_HISTORY_SECONDS'] == 3600
            page.wait_for_function("document.querySelector('[data-chart-preference=SAVED_IMAGE_HISTORY_SECONDS]').value === '3600'")
            assert saved_history.input_value() == '3600'
            assert application.extensions['chart_preview_config']['CHARTS']['OVERLAY_OPACITY'] == 31
            assert opacity_value.inner_text() == '31%'
            assert not reload.is_checked()
            assert not settings.is_visible()
            assert manage.get_attribute('aria-expanded') == 'false'
            manage.click()
            saved = page.locator('.chart-editor-row[data-chart-id=custom_0] label').filter(has_text='Saved image').locator('input')
            saved.click()
            assert not reload.is_checked()
            reload.check()
            saved.click()
            assert reload.is_checked()
        finally:
            browser.close()


def test_refreshed_chart_uses_updated_definition_for_title_and_tooltip():
    from urllib.parse import urlsplit

    playwright = pytest.importorskip('playwright.sync_api')
    application = create_chart_preview()
    client = application.test_client()
    with playwright.sync_playwright() as driver:
        try:
            browser = driver.chromium.launch(headless=True)
        except playwright.Error:
            try:
                browser = driver.chromium.launch(channel='msedge', headless=True)
            except playwright.Error:
                pytest.skip('No Chromium or Edge available for chart refresh checks')
        try:
            page = browser.new_page()
            def serve_preview(route):
                url = urlsplit(route.request.url)
                response = client.get(url.path + ('?' + url.query if url.query else ''))
                route.fulfill(status=response.status_code, headers=dict(response.headers), body=response.data)
            page.route('**/*', serve_preview)
            page.goto('http://chart.test/charts', wait_until='networkidle')
            panel = page.locator('[data-chart-id="custom_0"]')
            page.wait_for_function("Chart.getChart(document.querySelector('[data-chart-id=custom_0] canvas'))?.data.datasets[0].data.length > 0")

            application.extensions['chart_preview_config']['CHARTS']['CUSTOM'][0]['label'] = 'Updated sky'
            page.locator('#HISTORY_SELECT').select_option('1800')
            panel.locator('h2').get_by_text('Updated sky', exact=True).wait_for()
            tooltip = panel.locator('canvas').evaluate('''canvas => {
                const chart = Chart.getChart(canvas);
                const point = chart.getDatasetMeta(0).data[0];
                chart.tooltip.setActiveElements([{datasetIndex: 0, index: 0}], {x: point.x, y: point.y});
                chart.update('none');
                return chart.tooltip.body.flatMap(item => item.lines);
            }''')
            assert any(line.startswith('Updated sky:') for line in tooltip)
        finally:
            browser.close()


def test_editor_and_server_enforce_the_same_image_chart_limit():
    from urllib.parse import urlsplit

    playwright = pytest.importorskip('playwright.sync_api')
    application = create_chart_preview()
    client = application.test_client()
    with playwright.sync_playwright() as driver:
        try:
            browser = driver.chromium.launch(headless=True)
        except playwright.Error:
            try:
                browser = driver.chromium.launch(channel='msedge', headless=True)
            except playwright.Error:
                pytest.skip('No Chromium or Edge available for chart editor checks')
        try:
            page = browser.new_page()
            def serve_preview(route):
                request = route.request
                url = urlsplit(request.url)
                response = client.open(url.path + ('?' + url.query if url.query else ''),
                                       method=request.method, data=request.post_data, headers=dict(request.headers))
                route.fulfill(status=response.status_code, headers=dict(response.headers), body=response.data)
            page.route('**/*', serve_preview)
            page.goto('http://chart.test/charts', wait_until='networkidle')
            page.get_by_role('button', name='Manage charts', exact=True).click()
            for index in range(5):
                row = page.locator('[data-chart-id="custom_{0}"]'.format(index))
                checkbox = row.locator('label').filter(has_text='Saved image').locator('input')
                checkbox.click()
            assert not checkbox.is_checked()
            error = page.locator('#CHARTS__CONFIG-error').inner_text()
            assert error == 'Only 4 charts are allowed for Saved image.'

            settings = json.loads(page.locator('#CHARTS__CONFIG').input_value())
            assert settings['SAVED_IMAGE_IDS'] == ['custom_0', 'custom_1', 'custom_2', 'custom_3']
            settings['SAVED_IMAGE_IDS'].append('custom_4')
            rejected = client.post('/ajax/charts', json={'CHARTS__CONFIG': json.dumps(settings)})
            assert rejected.status_code == 400
            assert error in rejected.json['CHARTS__CONFIG']

            with page.expect_navigation(wait_until='networkidle'):
                page.get_by_role('button', name='Save Configuration', exact=True).click()
            assert application.extensions['chart_preview_config']['CHARTS']['SAVED_IMAGE_IDS'] == [
                'custom_0', 'custom_1', 'custom_2', 'custom_3']
        finally:
            browser.close()


@contextmanager
def chart_preview_page(application):
    from urllib.parse import urlsplit

    playwright = pytest.importorskip('playwright.sync_api')
    client = application.test_client()
    with playwright.sync_playwright() as driver:
        try:
            browser = driver.chromium.launch(headless=True)
        except playwright.Error:
            try:
                browser = driver.chromium.launch(channel='msedge', headless=True)
            except playwright.Error:
                pytest.skip('No Chromium or Edge available for chart browser checks')
        try:
            page = browser.new_page()
            page.set_default_timeout(20000)
            page.errors = []
            page.on('pageerror', lambda error: page.errors.append(str(error)))
            def serve_preview(route):
                request = route.request
                url = urlsplit(request.url)
                response = client.open(url.path + ('?' + url.query if url.query else ''), method=request.method,
                                       data=request.post_data, headers=dict(request.headers))
                route.fulfill(status=response.status_code, headers=dict(response.headers), body=response.data)
            page.route('**/*', serve_preview)
            yield page
        finally:
            browser.close()


def save_chart_editor(page):
    with page.expect_navigation(wait_until='networkidle'):
        page.get_by_role('button', name='Save Configuration', exact=True).click()
    page.get_by_role('button', name='Manage charts', exact=True).click()


def chart_destination(page, name, destination):
    row = page.locator('.chart-builtin-row').filter(has_text=name) if name in ('Stars', 'Camera temperature') \
        else page.locator('.chart-editor-row[data-chart-id="{0}"]'.format(name))
    return row.locator('label').filter(has_text=destination).locator('input')


def test_removing_every_migrated_custom_chart_prunes_references_and_survives_reload():
    application = create_chart_preview()
    configuration = application.extensions['chart_preview_config']
    settings = migrate_chart_configuration({'CHARTS': {'CUSTOM_SLOT_1': 'sensor_user_0', 'CUSTOM_SLOT_2_MIN': -20}})
    settings.update(VISIBLE_IDS=['stars', 'custom_1', 'custom_9'], OVERLAY_IDS=['custom_1', 'temp'],
                    SAVED_IMAGE_IDS=['custom_2', 'gain'],
                    AXIS_LIMITS={'custom_1': {'min': -40, 'max': 10}, 'stars': {'min': 0, 'max': None}})
    configuration['CHARTS'] = validate_chart_configuration(settings)
    with chart_preview_page(application) as page:
        page.goto('http://chart.test/charts', wait_until='networkidle')
        page.get_by_role('button', name='Manage charts', exact=True).click()
        rows = page.locator('.chart-editor-row')
        assert rows.count() == 9
        while rows.count():
            rows.first.get_by_role('button', name='Remove chart', exact=True).click()
        assert page.locator('[data-chart-count]').inner_text() == '0 custom charts'
        save_chart_editor(page)
        assert rows.count() == 0
        assert page.locator('[data-chart-count]').inner_text() == '0 custom charts'
        page.wait_for_function("[...document.querySelectorAll('.chart-panel')].map(panel => panel.dataset.chartId).join() === 'stars'")
        assert not page.errors
    saved = configuration['CHARTS']
    assert saved['CUSTOM'] == []
    assert (saved['VISIBLE_IDS'], saved['OVERLAY_IDS'], saved['SAVED_IMAGE_IDS']) == (['stars'], ['temp'], ['gain'])
    assert saved['AXIS_LIMITS'] == {'stars': {'min': 0.0, 'max': None}}
    assert migrate_chart_configuration(configuration) == saved
    assert [definition['id'] for definition in chart_definitions(configuration)] == [
        definition['id'] for definition in BUILTIN_CHARTS]


def test_chart_destinations_are_saved_and_reloaded_independently():
    application = create_chart_preview()
    configuration = application.extensions['chart_preview_config']
    wanted = {
        'custom_0': {'History': False, 'Browser': True, 'Saved image': False},
        'custom_1': {'History': False, 'Browser': False, 'Saved image': True},
        'custom_2': {'History': True, 'Browser': False, 'Saved image': False},
        'Stars': {'History': True, 'Browser': False, 'Saved image': False},
        'Camera temperature': {'History': False, 'Browser': True, 'Saved image': True},
    }
    with chart_preview_page(application) as page:
        page.goto('http://chart.test/charts', wait_until='networkidle')
        page.get_by_role('button', name='Manage charts', exact=True).click()
        for name, destinations in wanted.items():
            for destination, checked in destinations.items():
                chart_destination(page, name, destination).set_checked(checked)
        save_chart_editor(page)
        for name, destinations in wanted.items():
            for destination, checked in destinations.items():
                assert chart_destination(page, name, destination).is_checked() is checked, (name, destination)
        assert not page.errors
    saved = configuration['CHARTS']
    assert not {'custom_0', 'custom_1', 'temp'} & set(saved['VISIBLE_IDS'])
    assert {'custom_2', 'stars'} <= set(saved['VISIBLE_IDS'])
    assert saved['OVERLAY_IDS'] == ['custom_0', 'temp']
    assert saved['SAVED_IMAGE_IDS'] == ['custom_1', 'temp']


@pytest.mark.parametrize('limits', [{'min': 10}, {'max': -40}, {'min': -50, 'max': 10}])
def test_missing_history_with_explicit_limits_matches_the_saved_renderer(monkeypatch, limits):
    import numpy
    from matplotlib.backends.backend_agg import FigureCanvasAgg

    application = create_chart_preview()
    configuration = application.extensions['chart_preview_config']
    configuration['CHARTS'].update(VISIBLE_IDS=['custom_0'], SAVED_IMAGE_IDS=['custom_0'],
                                   AXIS_LIMITS={'custom_0': limits})
    application.extensions['chart_preview_sensor_user_0_values'] = dict.fromkeys(range(36))
    drawn = []
    draw = FigureCanvasAgg.draw
    def record_draw(canvas):
        drawn.append(tuple(float(value) for value in canvas.figure.axes[0].get_ylim()))
        draw(canvas)
    monkeypatch.setattr(FigureCanvasAgg, 'draw', record_draw)
    readings = [SimpleNamespace(createDate=datetime(2026, 10, 4, 20, 30) + timedelta(seconds=index * 30),
                temp=None, stars_rolling=None, jsqm=None, exposure=None, gain=None, detections=None,
                data={'sensor_user_0': None}) for index in range(3)]
    render_saved_charts(numpy.zeros((480, 960, 3), dtype=numpy.uint8), configuration, readings)
    with chart_preview_page(application) as page:
        page.goto('http://chart.test/charts', wait_until='networkidle')
        canvas = "document.querySelector('.chart-panel[data-chart-id=custom_0] canvas')"
        page.wait_for_function("Chart.getChart({0})?.data.datasets[0].data.length === 36".format(canvas))
        browser_range = page.evaluate("() => {{ const y = Chart.getChart({0}).scales.y; return [y.min, y.max]; }}".format(canvas))
        assert page.locator('.chart-panel[data-chart-id=custom_0] .chart-no-data').is_visible()
        assert not page.errors
    assert tuple(browser_range) == drawn[0]
    for key, value in limits.items():
        assert browser_range[key == 'max'] == value


@pytest.mark.parametrize('viewport', [(1440, 1000), (390, 844)])
@pytest.mark.parametrize('fixed_limits', [False, True])
def test_history_page_autoscales_all_series_and_uses_capture_time_labels(viewport, fixed_limits):
    import re
    from urllib.parse import urlsplit

    playwright = pytest.importorskip('playwright.sync_api')
    application = create_chart_preview()
    config = application.extensions['chart_preview_config']
    definitions = custom_charts(config)
    next(definition for definition in definitions if definition['id'] == 'custom_0')['min'] = 0
    config['CHARTS']['CUSTOM'] = definitions
    config['CHARTS']['VISIBLE_IDS'] = ['jsqm', 'stars', 'temp', 'exp', 'gain', 'detection', 'custom_0', 'histogram']
    config['CHARTS']['AXIS_LIMITS'] = {'custom_0': {'min': 0, 'max': 100}} if fixed_limits else {}
    application.extensions['chart_preview_sensor_user_0_values'] = {index: 86.0 + (index % 3) * .05 for index in range(36)}
    client = application.test_client()
    with playwright.sync_playwright() as driver:
        try:
            browser = driver.chromium.launch(headless=True)
        except playwright.Error:
            try:
                browser = driver.chromium.launch(channel='msedge', headless=True)
            except playwright.Error:
                pytest.skip('No Chromium or Edge available for history chart browser checks')
        try:
            page = browser.new_page(viewport={'width': viewport[0], 'height': viewport[1]})
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            def serve_preview(route):
                url = urlsplit(route.request.url)
                response = client.get(url.path + ('?' + url.query if url.query else ''))
                route.fulfill(status=response.status_code, headers=dict(response.headers), body=response.data)
            page.route('**/*', serve_preview)
            page.goto('http://chart.test/charts', wait_until='networkidle')
            page.wait_for_function("Chart.getChart(document.querySelector('[data-chart-id=custom_0] canvas'))?.data.datasets[0].data.length === 36")
            charts = page.evaluate('''() => Object.fromEntries([...document.querySelectorAll('.chart-panel')].map(panel => {
                const chart = Chart.getChart(panel.querySelector('canvas'));
                if (chart.data.datasets[0].data.length > 1) {
                    const point = chart.getDatasetMeta(0).data[1];
                    chart.tooltip.setActiveElements([{datasetIndex:0,index:1}], {x:point.x,y:point.y});
                    chart.update('none');
                }
                return [panel.dataset.chartId, {min:chart.scales.y.min, max:chart.scales.y.max,
                    values:chart.data.datasets[0].data.map(point=>point.y), labels:chart.scales.x.ticks.map(tick=>tick.label),
                    tooltipTitle:chart.tooltip.title,
                    expectedTooltip:new Date(chart.data.datasets[0].data[1]?.x * 1000).toLocaleTimeString([], {
                        hour:'2-digit', minute:'2-digit', second:'2-digit', hourCycle:'h23',
                    })}];
            }))''')
            for identifier in ('jsqm', 'stars', 'temp', 'exp', 'gain', 'custom_0'):
                chart = charts[identifier]
                assert chart['labels'] and all(re.fullmatch(r'\d{2}:\d{2}', str(label)) for label in chart['labels'])
                assert chart['tooltipTitle'] == [chart['expectedTooltip']]
                assert re.fullmatch(r'\d{2}:\d{2}:\d{2}', chart['tooltipTitle'][0])
                assert chart['min'] <= min(chart['values']) <= max(chart['values']) <= chart['max']
                if identifier == 'custom_0' and fixed_limits:
                    assert (chart['min'], chart['max']) == (0, 100)
                else:
                    assert chart['min'] > 0
            if not fixed_limits:
                assert charts['custom_0']['max'] - charts['custom_0']['min'] < 1
            assert charts['detection']['min'] == 0
            assert charts['detection']['max'] >= 1
            assert charts['histogram']['min'] == 0
            assert charts['histogram']['labels'] and all(re.fullmatch(r'\d+', str(label)) for label in charts['histogram']['labels'])
            assert not errors
        finally:
            browser.close()


@pytest.mark.parametrize('view', ['latest', 'canvas'])
@pytest.mark.parametrize('viewport', [(1440, 1000), (390, 844)])
@pytest.mark.parametrize('chart_count', [1, 2, 3, 4])
def test_browser_image_charts_show_larger_horizontal_minute_labels(view, viewport, chart_count):
    from urllib.parse import urlsplit
    from matplotlib.figure import Figure

    playwright = pytest.importorskip('playwright.sync_api')
    application = create_chart_preview()
    application.extensions['chart_preview_config']['CHARTS']['OVERLAY_IDS'] = ['custom_0', 'stars', 'temp', 'exp'][:chart_count]
    browser_history = 3600 if chart_count == 3 else 900
    application.extensions['chart_preview_config']['CHARTS']['OVERLAY_HISTORY_SECONDS'] = browser_history
    if chart_count == 3:
        from datetime import datetime
        application.extensions['chart_preview_reading_start'] = datetime(2026, 10, 4, 23, 50)
        definitions = custom_charts(application.extensions['chart_preview_config'])
        next(definition for definition in definitions if definition['id'] == 'custom_0')['min'] = 0
        application.extensions['chart_preview_config']['CHARTS']['CUSTOM'] = definitions
        application.extensions['chart_preview_sensor_user_0_values'] = {index: 86.0 + (index % 3) * .05 for index in range(36)}
    client = application.test_client()
    with playwright.sync_playwright() as driver:
        try:
            browser = driver.chromium.launch(headless=True)
        except playwright.Error:
            try:
                browser = driver.chromium.launch(channel='msedge', headless=True)
            except playwright.Error:
                pytest.skip('No Chromium or Edge available for chart overlay browser checks')
        try:
            page = browser.new_page(viewport={'width': viewport[0], 'height': viewport[1]})
            page.add_init_script('''{
                window.observerRecords = [];
                for (const name of ['ResizeObserver', 'MutationObserver']) {
                    const NativeObserver = window[name];
                    window[name] = class extends NativeObserver {
                        constructor(callback) {
                            super(callback);
                            this.record = {targets: [], disconnected: false};
                            window.observerRecords.push(this.record);
                        }
                        observe(target, ...options) { this.record.targets.push(target); return super.observe(target, ...options); }
                        disconnect() { this.record.disconnected = true; return super.disconnect(); }
                    };
                }
            }''')
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            def serve_preview(route):
                url = urlsplit(route.request.url)
                response = client.get(url.path + ('?' + url.query if url.query else ''))
                route.fulfill(status=response.status_code, headers=dict(response.headers), body=response.data)
            page.route('**/*', serve_preview)
            page.goto('http://chart.test/' + view, wait_until='networkidle')
            page.wait_for_function("Chart.getChart(document.querySelector('.latest-chart-overlays canvas'))?.data.datasets[0].data.length > 0")
            page.wait_for_function("document.querySelector('.latest-chart-overlays').style.getPropertyValue('--chart-overlay-scale')")
            charts = page.evaluate('''() => [...document.querySelectorAll('.latest-chart-overlays canvas')].map(canvas => {
                const chart = Chart.getChart(canvas);
                return {identifier:canvas.closest('.chart-panel').dataset.chartId, rotation: chart.scales.x.labelRotation, labels: chart.scales.x.ticks.map(tick => tick.label), font:chart.options.scales.x.ticks.font.size,
                    scale: parseFloat(canvas.closest('.latest-chart-overlays').style.getPropertyValue('--chart-overlay-scale')) || 1,
                        xMin:chart.scales.x.min, xMax:chart.scales.x.max, positions:chart.data.datasets[0].data.map(point=>point.x),
                    yTicks: chart.scales.y.ticks.map(tick => tick.value), yMin: chart.scales.y.min, yMax: chart.scales.y.max,
                        values: chart.data.datasets[0].data.map(point => point.y), suggestedMin: chart.options.scales.y.suggestedMin ?? null,
                    yFont: chart.options.scales.y.ticks.font.size, lineWidth: chart.data.datasets[0].borderWidth, radius: chart.data.datasets[0].pointRadius,
                        points: chart.data.datasets[0].data.length,
                        painted: [...canvas.getContext('2d').getImageData(0, 0, canvas.width, canvas.height).data].some(value => value !== 0)};
            })''')
            assert len(charts) == chart_count
            for chart in charts:
                assert chart['rotation'] == 0
                assert chart['scale'] > 0
                assert chart['font'] == chart['yFont'] == pytest.approx(11 * 100 / 72 * chart['scale'])
                assert 2 <= len(chart['labels']) <= 7
                assert chart['yTicks'] == pytest.approx([chart['yMin'] + (chart['yMax'] - chart['yMin']) * index / 4 for index in range(5)])
                reference = Figure()
                axes = reference.add_subplot()
                axes.plot(chart['values'])
                lower, upper = axes.get_ylim()
                if chart['suggestedMin'] is not None:
                    lower = min(lower, chart['suggestedMin'])
                assert [chart['yMin'], chart['yMax']] == pytest.approx([lower, upper])
                if chart_count == 3 and chart['identifier'] == 'custom_0':
                    assert chart['suggestedMin'] is None
                    assert 85 < chart['yMin'] < 86
                    assert 86.1 < chart['yMax'] < 87
                    assert chart['yMax'] - chart['yMin'] < 1
                reference.clear()
                assert chart['yFont'] == pytest.approx(11 * 100 / 72 * chart['scale'])
                assert chart['lineWidth'] == pytest.approx(1.8 * 100 / 72 * chart['scale'])
                assert chart['radius'] == pytest.approx(2.7 * 100 / 72 / 2 * chart['scale'])
                assert len(set(chart['labels'])) == len(chart['labels'])
                assert chart['xMin'] == 0
                assert chart['xMax'] == browser_history
                assert chart['positions'][0] == browser_history - 875
                assert chart['positions'][-1] == browser_history
                assert chart['labels'][0] == ('23:04' if browser_history == 3600 else '19:59')
                assert chart['labels'][-1] == ('00:04' if browser_history == 3600 else '20:14')
                assert chart['points'] == 36
                assert chart['painted']
            assert not page.evaluate('document.documentElement.scrollWidth > document.documentElement.clientWidth')
            root = page.locator('.latest-chart-overlays')
            assert root.locator('[data-chart-status]').inner_text() == ''
            assert not root.locator('[data-chart-status]').is_visible()
            original_settings = json.loads(json.dumps(application.extensions['chart_preview_config']['CHARTS']))
            positions = root.locator('.chart-panel').evaluate_all('panels => panels.map(panel => {const rect=panel.getBoundingClientRect(); return {x:rect.x,y:rect.y,width:rect.width,height:rect.height};})')
            scale = charts[0]['scale']
            if view == 'latest':
                displayed_scale = page.locator('#latest-image').evaluate('media => Math.min(media.getBoundingClientRect().width / media.naturalWidth, media.getBoundingClientRect().height / media.naturalHeight)')
                assert scale == pytest.approx(displayed_scale)
                if viewport == (1440, 1000) and chart_count == 1:
                    page.evaluate("window.originalChartImage = document.getElementById('latest-image')")
                    application.extensions['chart_preview_image_url'] = '/image.jpg?v=2'
                    page.wait_for_function("document.getElementById('latest-image') !== window.originalChartImage")
                    assert page.evaluate('''() => window.observerRecords.some(record =>
                        record.targets.includes(document.getElementById('latest-image')))''')
                    assert page.locator('#latest-image').evaluate('image => image.naturalWidth') > 0
                    del application.extensions['chart_preview_image_url']
            assert all(panel['width'] == pytest.approx(585 * scale, abs=.02) and panel['height'] == pytest.approx(336 * scale, abs=.02) for panel in positions)
            if chart_count > 1:
                assert positions[1]['x'] == pytest.approx(positions[0]['x'] + 585 * scale, abs=.02)
                assert positions[1]['y'] == positions[0]['y']
            if chart_count > 2:
                assert positions[2]['x'] == positions[0]['x']
                assert positions[2]['y'] == positions[0]['y'] + positions[0]['height']
            if chart_count > 3:
                assert positions[3]['x'] == positions[1]['x']
                assert positions[3]['y'] == positions[2]['y']
            chart_ids = root.locator('canvas').evaluate_all('canvases => canvases.map(canvas => Chart.getChart(canvas).id)')
            close = root.locator('.chart-overlay-close')
            assert close.count() == 1
            assert root.locator('.chart-panel .chart-overlay-close').count() == 0
            assert close.get_attribute('aria-label') == 'Dismiss browser chart block'
            assert close.get_attribute('title') == 'Dismiss charts'
            button_bounds = close.bounding_box()
            root_bounds = root.bounding_box()
            assert root_bounds['x'] <= button_bounds['x'] and button_bounds['x'] + button_bounds['width'] <= root_bounds['x'] + root_bounds['width']
            assert 0 <= button_bounds['y'] - root_bounds['y'] <= 8
            assert root.evaluate('''root => {
                const button = root.querySelector('.chart-overlay-close').getBoundingClientRect();
                return [...root.querySelectorAll('.chart-panel-header h2, .chart-value')].every(element => {
                    const text = element.getBoundingClientRect();
                    return text.right <= button.left || text.left >= button.right || text.bottom <= button.top || text.top >= button.bottom;
                });
            }''')
            page.evaluate('''() => {
                const stage = document.getElementById('latest-image-stage');
                const media = stage.querySelector('#latest-image, #canvas');
                const message = document.getElementById('status-overlay');
                window.overlayObserverRecords = window.observerRecords.filter(record =>
                    record.targets.some(target => target === stage || target === media || target === message));
            }''')
            assert page.evaluate('window.overlayObserverRecords.length') == 3
            assert page.evaluate('window.overlayObserverRecords.every(record => !record.disconnected)')
            if view == 'latest':
                close.click()
            else:
                close.press('Enter')
            assert not root.is_visible()
            assert root.locator('.chart-panel').count() == 0
            assert page.evaluate('window.overlayObserverRecords.every(record => record.disconnected)')
            assert page.evaluate('(identifiers) => identifiers.every(identifier => !Chart.instances[identifier])', chart_ids)
            assert not root.evaluate("root => root.classList.contains('is-dragging')")
            assert page.evaluate("localStorage.getItem('chart-overlay-position:1')") is None
            page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
            assert not root.is_visible()
            assert root.locator('.chart-panel').count() == 0
            assert application.extensions['chart_preview_config']['CHARTS'] == original_settings
            page.reload(wait_until='networkidle')
            page.wait_for_function("Chart.getChart(document.querySelector('.latest-chart-overlays canvas'))?.data.datasets[0].data.length > 0")
            assert root.locator('.chart-panel').count() == chart_count
            assert root.locator('.chart-overlay-close').count() == 1
            page.goto('http://chart.test/charts', wait_until='networkidle')
            assert page.locator('.chart-overlay-close').count() == 0
            assert not errors
        finally:
            browser.close()


@pytest.mark.parametrize('authenticated, admin, disabled, expected', [
    (False, False, False, False), (True, False, False, False),
    (True, True, False, True), (False, False, True, True)])
def test_production_chart_page_exposes_editor_only_to_configuration_administrators(authenticated, admin, disabled, expected):
    import math
    from flask import request

    application = create_chart_preview(login_disabled=disabled)
    save_view = application.view_functions['indi_allsky.ajax_chart_config_view'].view_class
    form_type = save_view.dispatch_request.__globals__['IndiAllskyChartConfigForm']
    template_view = type('PreviewTemplateView', (), {'get_context': lambda self: {'camera_id': 9}})
    choices = {'Sensors': [('sensor_user_0', 'User slot 0')]}
    namespace = {'TemplateView': template_view, 'request': request, 'math': math, 'json': json, 'app': application,
                 'current_user': SimpleNamespace(is_authenticated=authenticated, is_admin=admin),
                 'chart_page_context': chart_page_context, 'chart_editor_context': chart_editor_context,
                 'IndiAllskyChartHistoryForm': lambda: None, 'IndiAllskyChartConfigForm': form_type,
                 'IndiAllskyConfigForm': SimpleNamespace(CUSTOM_CHART_choices={}, SENSOR_SLOT_choices=choices)}
    tree = ast.parse((ROOT / 'indi_allsky/flask/views.py').read_text(encoding='utf-8'))
    owner = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == 'ChartView')
    exec(compile(ast.Module(body=[owner], type_ignores=[]), 'production-chart-page-context', 'exec'), namespace)
    view = namespace['ChartView']()
    view.indi_allsky_config = application.extensions['chart_preview_config']
    view.camera = SimpleNamespace(local=True, data={'sensor_user_0': 'Sky temperature'})
    with application.test_request_context('/charts?timestamp=123'):
        context = view.get_context()
        assert context['can_manage_charts'] is expected
        assert context['timestamp'] == 123
        assert ('form_config' in context) is expected
        if expected:
            assert context['chart_source_choices']['Sensors'] == [('sensor_user_0', 'Sky temperature')]
            assert json.loads(context['form_config'].CHARTS__CONFIG.data)['CUSTOM'] == view.indi_allsky_config['CHARTS']['CUSTOM']
            assert context['chart_image_maximum'] == 4
            assert 'chart_editor_settings' not in context
    assert choices == {'Sensors': [('sensor_user_0', 'User slot 0')]}


@pytest.mark.parametrize('user, expected', [(None, 401), ('reader', 403), ('admin', 200)])
def test_chart_only_save_preserves_configuration_and_requires_admin(user, expected):
    application = create_chart_preview(login_disabled=False)
    configuration = application.extensions['chart_preview_config']
    configuration['CCD_EXPOSURE_MAX'] = 42
    configuration['CHARTS']['CUSTOM_SLOT_1'] = 'sensor_user_10'
    previous = json.loads(json.dumps(configuration))
    client = application.test_client()
    if user:
        with client.session_transaction() as session:
            session['_user_id'] = user
            session['_fresh'] = True
    settings = chart_configuration({'CHARTS': {'CUSTOM': [], 'OVERLAY_IDS': ['temp']}})
    response = client.post('/ajax/charts', json={'CHARTS__CONFIG': json.dumps(settings)})
    assert response.status_code == expected
    save = application.extensions['chart_preview_save']
    if user == 'admin':
        assert configuration['CHARTS']['CUSTOM'] == []
        assert configuration['CHARTS']['OVERLAY_IDS'] == ['temp']
        assert configuration['CHARTS'] == settings
        assert configuration['CCD_EXPOSURE_MAX'] == 42
        save.assert_called_once_with('admin', 'Updated chart settings')
    else:
        assert configuration == previous
        save.assert_not_called()


@pytest.mark.parametrize('payload', [None, [], {}, {'CHARTS__CONFIG': '{broken'},
    {'CHARTS__CONFIG': json.dumps({'OVERLAY_IDS': ['histogram']})}])
def test_chart_only_save_rejects_invalid_payloads_without_mutating_configuration(payload):
    application = create_chart_preview()
    previous = json.loads(json.dumps(application.extensions['chart_preview_config']))
    response = application.test_client().post('/ajax/charts', json=payload)
    assert response.status_code == 400
    assert application.extensions['chart_preview_config'] == previous
    application.extensions['chart_preview_save'].assert_not_called()


def test_chart_only_save_keeps_csrf_protection_and_supports_login_disabled_installations():
    from itsdangerous import URLSafeTimedSerializer

    application = create_chart_preview(csrf_enabled=True)
    client = application.test_client()
    settings = json.dumps(chart_configuration({'CHARTS': {'CUSTOM': []}}))
    assert client.post('/ajax/charts', json={'CHARTS__CONFIG': settings}).status_code == 400
    application.extensions['chart_preview_save'].assert_not_called()
    with client.session_transaction() as session:
        session['csrf_token'] = 'chart-session-token'
    token = URLSafeTimedSerializer(application.secret_key, salt='wtf-csrf-token').dumps('chart-session-token')
    assert client.post('/ajax/charts', json={'CHARTS__CONFIG': settings, 'csrf_token': token}).status_code == 400
    assert client.post('/ajax/charts', json={'CHARTS__CONFIG': settings, 'csrf_token': token},
                       headers={'X-CSRFToken': token}).status_code == 200
    application.extensions['chart_preview_save'].assert_called_once_with('system', 'Updated chart settings')


def test_chart_only_save_restores_previous_settings_when_persistence_fails():
    from indi_allsky.exceptions import ConfigSaveException

    application = create_chart_preview(save_error=ConfigSaveException('Save failed'))
    previous = json.loads(json.dumps(application.extensions['chart_preview_config']))
    settings = json.dumps(chart_configuration({'CHARTS': {'CUSTOM': []}}))
    response = application.test_client().post('/ajax/charts', json={'CHARTS__CONFIG': settings})
    assert response.status_code == 400
    assert response.json == {'form_global': ['Save failed']}
    assert application.extensions['chart_preview_config'] == previous


@pytest.mark.parametrize('browser, saved', [(True, False), (False, True), (True, True), (False, False)])
def test_on_image_chart_save_passes_actual_persistence_validation(browser, saved):
    application = create_chart_preview()
    configuration = application.extensions['chart_preview_config']
    save = application.extensions['chart_preview_save']
    settings = chart_configuration({'CHARTS': {'CUSTOM': [{'id': 'sky', 'source': 'sensor_user_0'}],
                                               'VISIBLE_IDS': ['sky'], 'OVERLAY_IDS': ['sky'] if browser else [],
                                               'SAVED_IMAGE_IDS': ['sky'] if saved else []}})
    response = application.test_client().post('/ajax/charts', json={'CHARTS__CONFIG': json.dumps(settings)})
    assert response.status_code == 200, response.get_data(as_text=True)
    assert configuration['CHARTS']['CUSTOM'] == settings['CUSTOM']
    assert configuration['CHARTS']['VISIBLE_IDS'] == ['sky']
    assert configuration['CHARTS']['OVERLAY_IDS'] == (['sky'] if browser else [])
    assert configuration['CHARTS']['SAVED_IMAGE_IDS'] == (['sky'] if saved else [])
    save.assert_called_once_with('system', 'Updated chart settings')
    latest = application.test_client().get('/latest').get_data(as_text=True)
    assert ('data-chart-options="chart-overlay-options"' in latest) is browser
    if browser:
        assert 'data-saved-charts="{0}"'.format('true' if saved else 'false') in latest
    image = application.test_client().get('/image.jpg')
    assert image.status_code == 200
    assert (image.data != (ROOT / 'content/20210421_043940.jpg').read_bytes()) is saved


@pytest.mark.parametrize('reload', [None, False, True])
def test_chart_save_reloads_capture_only_when_requested(reload):
    application = create_chart_preview()
    payload = {'CHARTS__CONFIG': json.dumps(chart_configuration({'CHARTS': {'CUSTOM': []}}))}
    if reload is not None:
        payload['RELOAD_ON_SAVE'] = reload
    response = application.test_client().post('/ajax/charts', json=payload)
    assert response.status_code == 200
    session = application.extensions['chart_preview_db_session']
    tasks = application.extensions['chart_preview_tasks']
    state = application.extensions['chart_preview_state']
    if reload:
        state.setState.assert_called_once_with('STATUS', 'reloading')
        tasks.assert_called_once_with(queue='main', state='manual', priority=100, data={'action': 'reload'})
        session.add.assert_called_once()
        assert session.add.call_args.args[0].data == {'action': 'reload'}
        session.commit.assert_called_once()
        assert 'Reloading indi-allsky service' in response.json['success-message']
    else:
        state.setState.assert_not_called()
        tasks.assert_not_called()
        session.commit.assert_not_called()


@pytest.mark.parametrize('reload', ['false', 1, None, {}])
def test_chart_save_rejects_non_boolean_reload_values(reload):
    application = create_chart_preview()
    response = application.test_client().post('/ajax/charts', json={
        'CHARTS__CONFIG': json.dumps(chart_configuration({})), 'RELOAD_ON_SAVE': reload})
    assert response.status_code == 400
    assert 'RELOAD_ON_SAVE' in response.json
    application.extensions['chart_preview_save'].assert_not_called()
    application.extensions['chart_preview_tasks'].assert_not_called()


def test_disabling_saved_charts_reloads_capture_and_keeps_browser_chart():
    application = create_chart_preview()
    client = application.test_client()
    settings = chart_configuration(application.extensions['chart_preview_config'])
    settings['OVERLAY_IDS'] = ['custom_0']
    settings['SAVED_IMAGE_IDS'] = ['custom_0']
    response = client.post('/ajax/charts', json={'CHARTS__CONFIG': json.dumps(settings)})
    assert response.status_code == 200
    original = (ROOT / 'content/20210421_043940.jpg').read_bytes()
    assert client.get('/image.jpg').data != original

    settings['SAVED_IMAGE_IDS'] = []
    response = client.post('/ajax/charts', json={
        'CHARTS__CONFIG': json.dumps(settings), 'RELOAD_ON_SAVE': True})
    assert response.status_code == 200
    application.extensions['chart_preview_tasks'].assert_called_once_with(
        queue='main', state='manual', priority=100, data={'action': 'reload'})
    assert client.get('/image.jpg').data == original
    latest = client.get('/latest').get_data(as_text=True)
    assert 'data-saved-charts="false"' in latest
    assert 'data-chart-options="chart-overlay-options"' in latest


def test_failed_chart_save_does_not_reload_capture():
    from indi_allsky.exceptions import ConfigSaveException

    application = create_chart_preview(save_error=ConfigSaveException('Save failed'))
    response = application.test_client().post('/ajax/charts', json={
        'CHARTS__CONFIG': json.dumps(chart_configuration({})), 'RELOAD_ON_SAVE': True})
    assert response.status_code == 400
    application.extensions['chart_preview_tasks'].assert_not_called()
    application.extensions['chart_preview_state'].setState.assert_not_called()


def test_real_chart_templates_render_and_dedicated_settings_round_trip():
    application = create_chart_preview()
    client = application.test_client()
    for path in ('/settings', '/charts', '/latest', '/canvas'):
        response = client.get(path)
        assert response.status_code == 200, response.data
        assert b'CHARTS__CONFIG' not in response.data if path == '/settings' else b'data-chart-stream' in response.data
        if path == '/latest':
            assert b'latest_view.js' in response.data
            assert b'id="latest-image-loader"' in response.data
            assert b'data-live-screen' in response.data
            assert b'document.getElementById(\'latest-image\').onload' not in response.data
    settings = chart_configuration({'CHARTS': {'CUSTOM': [], 'OVERLAY_IDS': ['temp'], 'VISIBLE_IDS': []}})
    assert client.post('/ajax/charts', json={'CHARTS__CONFIG': json.dumps(settings)}).status_code == 200
    assert b'"OVERLAY_IDS": ["temp"]' in client.get('/charts').data.replace(b'&#34;', b'"')
    assert client.post('/settings', json={'CHARTS__CONFIG': '{broken'}).status_code == 200
    assert application.extensions['chart_preview_config']['CHARTS'] == settings
    assert client.post('/ajax/charts', json={'CHARTS__CONFIG': '{broken'}).status_code == 400

def test_repaired_chart_ids_keep_their_selections_and_axis_limits():
    config = {'CHARTS': {
        'CUSTOM': [{'id': 'Sky', 'source': 'sensor_user_25'}],
        'VISIBLE_IDS': ['Sky'], 'SAVED_IMAGE_IDS': ['Sky'], 'AXIS_LIMITS': {'Sky': {'min': 1}},
    }}
    for settings in (chart_configuration(config), migrate_chart_configuration(config)):
        assert settings['VISIBLE_IDS'] == settings['SAVED_IMAGE_IDS'] == ['custom_1']
        assert list(settings['AXIS_LIMITS']) == ['custom_1']


def test_one_bad_chart_name_does_not_replace_the_other_charts():
    config = {'CHARTS': {'CUSTOM': [
        {'id': 'long', 'source': 'sensor_user_25', 'label': 'x' * 81},
        {'id': 'bad', 'source': 'sensor_user_26', 'label': 5},
        {'id': 'ok', 'source': 'sensor_user_27'},
    ]}}
    definitions = custom_charts(config)
    assert [item['id'] for item in definitions] == ['long', 'ok']
    assert definitions[0]['label'] == 'x' * 80
