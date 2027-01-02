import os
import sys
import tempfile
import json
from pathlib import Path
from unittest.mock import MagicMock
import pytest

# Global mocks for environments without native/optional libraries (e.g. CI)
if 'PyIndi' not in sys.modules:
    try:
        import PyIndi  # noqa: F401
    except ImportError:
        mock_pyindi = MagicMock()
        class MockBaseClient:
            def disconnectServer(self, *args, **kwargs):
                pass
            def connectServer(self, *args, **kwargs):
                return True
            def getHost(self, *args, **kwargs):
                return 'localhost'
            def getPort(self, *args, **kwargs):
                return 7624
            def sendNewNumber(self, *args, **kwargs):
                pass
            def sendNewSwitch(self, *args, **kwargs):
                pass
            def sendNewText(self, *args, **kwargs):
                pass
            def setBLOBMode(self, *args, **kwargs):
                pass
            def getDevices(self, *args, **kwargs):
                return []

        class MockBaseDevice:
            GENERAL_INTERFACE = 0
            TELESCOPE_INTERFACE = 1
            CCD_INTERFACE = 2
            GUIDER_INTERFACE = 4
            FOCUSER_INTERFACE = 8
            FILTER_INTERFACE = 16
            DOME_INTERFACE = 32
            GPS_INTERFACE = 64
            WEATHER_INTERFACE = 128
            AO_INTERFACE = 256
            DUSTCAP_INTERFACE = 512
            LIGHTBOX_INTERFACE = 1024
            DETECTOR_INTERFACE = 2048
            ROTATOR_INTERFACE = 4096
            SPECTROGRAPH_INTERFACE = 8192
            CORRELATOR_INTERFACE = 16384
            SENSOR_INTERFACE = 26624
            AUX_INTERFACE = 32768
            OUTPUT_INTERFACE = 65536
            INPUT_INTERFACE = 131072
            POWER_INTERFACE = 262144

        mock_pyindi.BaseDevice = MockBaseDevice
        mock_pyindi.BaseClient = MockBaseClient
        mock_pyindi.IPS_IDLE = 0
        mock_pyindi.IPS_OK = 1
        mock_pyindi.IPS_BUSY = 2
        mock_pyindi.IPS_ALERT = 3
        mock_pyindi.ISS_OFF = 0
        mock_pyindi.ISS_ON = 1
        mock_pyindi.ISR_1OFMANY = 0
        mock_pyindi.ISR_ATMOST1 = 1
        mock_pyindi.ISR_NOFMANY = 2
        mock_pyindi.IP_RO = 0
        mock_pyindi.IP_WO = 1
        mock_pyindi.IP_RW = 2
        mock_pyindi.INDI_NUMBER = 0
        mock_pyindi.INDI_SWITCH = 1
        mock_pyindi.INDI_TEXT = 2
        mock_pyindi.INDI_LIGHT = 3
        mock_pyindi.INDI_BLOB = 4
        mock_pyindi.INDI_UNKNOWN = 5
        mock_pyindi.B_NEVER = 0
        mock_pyindi.B_ALSO = 1
        mock_pyindi.B_ONLY = 2
        sys.modules['PyIndi'] = mock_pyindi

if 'gunicorn' not in sys.modules:
    try:
        import gunicorn  # noqa: F401
    except ImportError:
        mock_gunicorn = MagicMock()
        mock_gunicorn.__version__ = '21.2.0'
        sys.modules['gunicorn'] = mock_gunicorn

if 'serial' not in sys.modules:
    try:
        import serial  # noqa: F401
    except ImportError:
        mock_serial = MagicMock()
        mock_serial.SerialException = type('SerialException', (Exception,), {})
        mock_serial.Serial = MagicMock()
        sys.modules['serial'] = mock_serial

REPO_ROOT = Path(__file__).parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

# Prepare test configuration before any indi_allsky modules are imported
template_path = REPO_ROOT / "flask.json_template"
with open(template_path, "r", encoding="utf-8") as f:
    _test_config = json.load(f)

_tmp_db = tempfile.NamedTemporaryFile(suffix=".sqlite", delete=False)
_tmp_db.close()

_test_config["SQLALCHEMY_DATABASE_URI"] = f"sqlite:///{_tmp_db.name}"
_test_config["SQLALCHEMY_ENGINE_OPTIONS"] = {}
_test_config["WTF_CSRF_ENABLED"] = False
_test_config["TESTING"] = True
_test_config["SECRET_KEY"] = "dGVzdC1zZWNyZXQta2V5LTEyMzQ1Nzg5MDEyMzQ1Njc="
_test_config["PASSWORD_KEY"] = "k8Z_5n6f7q-q4M2_GjT5vB3-m9yW7xP2e1rL6sT0uV4="

_tmp_config = tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False)
json.dump(_test_config, _tmp_config)
_tmp_config.close()
os.environ["INDI_ALLSKY_FLASK_CONFIG"] = _tmp_config.name

from indi_allsky.config import IndiAllSkyConfigBase as _IndiAllSkyConfigBase
from indi_allsky.flask import create_app, db as _db
from indi_allsky.flask.models import *  # noqa: F401, F403


@pytest.fixture(scope="session")
def flask_app():
    """Create a test Flask application configured with SQLite database."""
    app = create_app()

    with app.app_context():
        _db.create_all()
        yield app
        _db.session.remove()
        _db.drop_all()
        _db.engine.dispose()

    try:
        os.remove(_tmp_config.name)
        os.remove(_tmp_db.name)
    except OSError:
        pass


@pytest.fixture
def app(flask_app):
    """Alias for pytest-flask plugin compatibility."""
    return flask_app


@pytest.fixture
def db(flask_app):
    """Provide a clean database session for each test."""
    with flask_app.app_context():
        yield _db
        _db.session.rollback()
        _db.session.remove()


@pytest.fixture(autouse=True)
def reset_rate_limiter():
    """Clear in-memory rate limit buckets between tests."""
    from indi_allsky.flask.misc import _RATE_LIMIT_BUCKETS, _RATE_LIMIT_LOCK

    with _RATE_LIMIT_LOCK:
        _RATE_LIMIT_BUCKETS.clear()
    yield
    with _RATE_LIMIT_LOCK:
        _RATE_LIMIT_BUCKETS.clear()


@pytest.fixture(autouse=True)
def restore_default_config():
    """Undo changes to the shared default configuration between tests.

    IndiAllSkyConfig copies the defaults only one level deep, so a view test
    that edits a nested setting would change it for all later tests.
    """
    import copy

    defaults = _IndiAllSkyConfigBase._base_config
    original = copy.deepcopy(defaults)
    yield
    if defaults != original:
        defaults.clear()
        defaults.update(original)


@pytest.fixture(autouse=True)
def clean_database_tables(flask_app):
    """Ensure a clean, isolated database state across tests."""
    if 'sqlalchemy' not in flask_app.extensions:
        yield
        return

    with flask_app.app_context():
        yield
        _db.session.rollback()
        for table in reversed(_db.metadata.sorted_tables):
            _db.session.execute(table.delete())
        _db.session.commit()
        _db.session.remove()


@pytest.fixture(autouse=True)
def restore_default_config():
    """Undo changes to the shared default configuration, which later tests read."""
    import copy
    from indi_allsky.config import IndiAllSkyConfigBase

    defaults = IndiAllSkyConfigBase._base_config
    original = copy.deepcopy(defaults)
    yield
    if defaults != original:
        defaults.clear()
        defaults.update(original)


@pytest.fixture
def base_config(tmp_path):
    """Return a standard full configuration dictionary for workers and processors."""
    import copy
    from indi_allsky.config import IndiAllSkyConfigBase

    cfg = copy.deepcopy(dict(IndiAllSkyConfigBase._base_config))
    cfg['IMAGE_FOLDER'] = str(tmp_path)
    cfg['VARLIB_FOLDER'] = str(tmp_path)
    cfg['LOCATION_LATITUDE'] = -34.9285
    cfg['LOCATION_LONGITUDE'] = 138.6007
    cfg['LOCATION_ELEVATION'] = 50
    cfg['NIGHT_SUN_ALT_DEG'] = -6.0
    cfg['CAMERA_INTERFACE'] = 'indi_simulator_ccd'
    if isinstance(cfg.get('TEXT_PROPERTIES'), dict):
        cfg['TEXT_PROPERTIES'].setdefault('PIL_FONT_FILE', 'fonts-freefont-ttf/FreeMonoBold.ttf')
        if not cfg['TEXT_PROPERTIES']['PIL_FONT_FILE']:
            cfg['TEXT_PROPERTIES']['PIL_FONT_FILE'] = 'fonts-freefont-ttf/FreeMonoBold.ttf'
    return cfg


@pytest.fixture
def sync_env(tmp_path, monkeypatch, request):
    """Real models, SQLite and SyncAPI views without camera/D-Bus services."""
    import importlib.util
    import json
    import tempfile
    import types
    import uuid
    from copy import deepcopy
    from datetime import datetime, timedelta
    from urllib.parse import urlsplit

    from cryptography.fernet import Fernet
    from flask import Flask, current_app
    from flask.views import View
    from flask_sqlalchemy import SQLAlchemy
    import sqlalchemy as sa

    root = Path(__file__).resolve().parents[1]
    database = SQLAlchemy()

    def package(name, path):
        module = types.ModuleType(name)
        module.__path__ = [str(path)]
        monkeypatch.setitem(sys.modules, name, module)
        return module

    def load(name, path):
        spec = importlib.util.spec_from_file_location(name, root / path)
        module = importlib.util.module_from_spec(spec)
        monkeypatch.setitem(sys.modules, name, module)
        spec.loader.exec_module(module)
        return module

    flask_package = package('indi_allsky.flask', root / 'indi_allsky/flask')
    flask_package.db = database
    models = load('indi_allsky.flask.models', 'indi_allsky/flask/models.py')
    flask_package.models = models
    misc_db = load('indi_allsky.flask.miscDb', 'indi_allsky/flask/miscDb.py')
    config = {'SYNCAPI': {'ENABLE': True, 'MODE': 'archive', 'BASEURL': 'https://nas/indi-allsky',
                         'USERNAME': 'tester', 'APIKEY': 'test-api-key', 'CERT_BYPASS': False}, 'IMAGE_FOLDER': str(tmp_path / 'source')}
    config_module = types.ModuleType('indi_allsky.config')
    config_module.IndiAllSkyConfig = lambda: types.SimpleNamespace(config=deepcopy(models.IndiAllSkyDbConfigTable.query.order_by(models.IndiAllSkyDbConfigTable.id.desc()).first().data))
    monkeypatch.setitem(sys.modules, 'indi_allsky.config', config_module)
    transfers = package('indi_allsky.filetransfer', root / 'indi_allsky/filetransfer')
    exceptions = load('indi_allsky.filetransfer.exceptions', 'indi_allsky/filetransfer/exceptions.py')
    transfers.exceptions = exceptions
    for name in ('ConnectionFailure', 'TransferFailure', 'AuthenticationFailure', 'CertificateValidationFailure', 'PermissionFailure'):
        setattr(transfers, name, getattr(exceptions, name))
    load('indi_allsky.filetransfer.generic', 'indi_allsky/filetransfer/generic.py')
    transport = load('indi_allsky.filetransfer.requests_syncapi_v1', 'indi_allsky/filetransfer/requests_syncapi_v1.py')
    transfers.requests_syncapi_v1 = transport.requests_syncapi_v1
    worker_module = load('indi_allsky.syncapi_sync', 'indi_allsky/syncapi_sync.py')
    import indi_allsky
    monkeypatch.setattr(indi_allsky, 'syncapi_sync', worker_module, raising=False)
    load('indi_allsky.syncapi_schedule', 'indi_allsky/syncapi_schedule.py')

    def make_app(name):
        image_path = tmp_path / name
        image_path.mkdir()
        app = Flask(name)
        app.config.update(TESTING=True, SECRET_KEY='test-secret', PASSWORD_KEY=Fernet.generate_key().decode(),
                          SQLALCHEMY_DATABASE_URI='sqlite:///' + (tmp_path / (name + '.sqlite')).as_posix(),
                          INDI_ALLSKY_IMAGE_FOLDER=str(image_path), LOGIN_DISABLED=False)
        database.init_app(app)

        def close_database():
            with app.app_context():
                database.session.remove()
                database.engine.dispose()

        # Each app owns a connection pool; close both even if fixture setup fails.
        request.addfinalizer(close_database)
        with app.app_context():
            database.create_all()
        return app

    source_app, receiver_app = make_app('source'), make_app('receiver')
    flask_package.create_app = lambda: source_app
    base_package = types.ModuleType('indi_allsky.flask.base_views')

    class BaseView(View):
        def __init__(self, **kwargs):
            self.indi_allsky_config = {'IMAGE_FOLDER': current_app.config['INDI_ALLSKY_IMAGE_FOLDER']}
            self._miscDb = misc_db.miscDb(self.indi_allsky_config)

    base_package.BaseView = BaseView
    monkeypatch.setitem(sys.modules, base_package.__name__, base_package)
    receiver = load('indi_allsky.flask.syncapi_views', 'indi_allsky/flask/syncapi_views.py')
    # Archive runs may exceed the request limit; its own test enables it.
    receiver_app.config.update(SYNCAPI_INBOUND_ENABLE=True, SYNCAPI_RATE_LIMIT_REQUESTS=0)
    receiver_app.register_blueprint(receiver.bp_syncapi_allsky)
    monkeypatch.setattr(tempfile, 'tempdir', str(tmp_path))
    events = types.ModuleType('indi_allsky.events')
    events.event_manager = types.SimpleNamespace(broadcast=lambda *a, **k: None)
    events.broadcast_media_complete = events.event_manager.broadcast
    monkeypatch.setitem(sys.modules, events.__name__, events)
    sensors = types.ModuleType('indi_allsky.sensors_mapping')
    sensors.get_latest_sensors_payload = lambda *a, **k: {}
    monkeypatch.setitem(sys.modules, sensors.__name__, sensors)
    with receiver_app.app_context():
        user = models.IndiAllSkyDbUserTable(username='tester', password='unused', email='test@example.invalid', admin=True)
        user.setApiKey('test-api-key', receiver_app.config['PASSWORD_KEY'])
        database.session.add(user)
        database.session.commit()

    calls = []
    receiver_client = receiver_app.test_client()

    def send(method, url, **kwargs):
        stream = kwargs['data']
        encoder = getattr(stream, 'encoder', stream)
        metadata = json.loads(encoder.fields['metadata'][1].getvalue())
        calls.append((method, urlsplit(url).path, metadata))
        body = b''.join(iter(lambda: stream.read(8192), b''))
        response = receiver_client.open(urlsplit(url).path, method=method, headers=kwargs['headers'], data=body)
        return types.SimpleNamespace(status_code=response.status_code, text=response.get_data(as_text=True), json=response.get_json)

    monkeypatch.setattr(transport.requests, 'put', lambda url, **kwargs: send('PUT', url, **kwargs))
    monkeypatch.setattr(transport.requests, 'get', lambda url, **kwargs: send('GET', url, **kwargs))
    monkeypatch.setattr(transport.requests, 'post', lambda url, **kwargs: send('POST', url, **kwargs))
    with source_app.app_context():
        camera = models.IndiAllSkyDbCameraTable(name='Local camera', uuid=str(uuid.uuid4()), local=True, hidden=False)
        database.session.add(camera)
        database.session.add(models.IndiAllSkyDbConfigTable(level='test', note='test', data=deepcopy(config)))
        database.session.commit()
        worker_module.set_state('CONFIG_ID', 1)

        def asset(kind='image', age=2, camera_id=None, **overrides):
            model = worker_module.MEDIA[kind][0]
            created = (datetime.now() - timedelta(days=age)).replace(microsecond=0)
            suffix = {'rawimage': '.raw', 'fitsimage': '.fits'}.get(kind, '.mp4' if kind.endswith('video') else '.jpg')
            filename = tmp_path / 'source' / (str(uuid.uuid4()) + suffix)
            filename.write_bytes(uuid.uuid4().bytes)
            values = {'camera_id': camera.id if camera_id is None else camera_id, 'filename': str(filename),
                      'createDate': created, 'dayDate': created.date(), 'thumbnail_uuid': None,
                      'data': {'custom_feature': 'preserved'}, 'fileSize': filename.stat().st_size}
            for column in model.__table__.columns:
                if column.name in values or column.primary_key or column.nullable or column.default or column.server_default:
                    continue
                if isinstance(column.type, sa.DateTime):
                    value = created
                elif isinstance(column.type, sa.Date):
                    value = created.date()
                elif isinstance(column.type, sa.String):
                    value = 'test'
                else:
                    value = 1
                values[column.name] = value
            if hasattr(model, 'success'):
                values['success'] = True
            values.update(overrides)
            entry = model(**values)
            database.session.add(entry)
            database.session.commit()
            return entry

        def thumbnail(entry, sync_id=None):
            path = tmp_path / 'source' / (str(uuid.uuid4()) + '.jpg')
            path.write_bytes(b'thumbnail')
            thumb = models.IndiAllSkyDbThumbnailTable(uuid=str(uuid.uuid4()), filename=str(path), camera_id=entry.camera_id,
                                                   createDate=entry.createDate, sync_id=sync_id, fileSize=9)
            database.session.add(thumb)
            entry.thumbnail_uuid = thumb.uuid
            database.session.commit()
            return thumb

        def run(types=None):
            task = worker_module.request_sync(config, types or ['image'])
            worker = worker_module.SyncApiSyncWorker(source_app, task.id)
            worker.execute()
            return worker_module.status()

        def save_schedule(payload, apply=True):
            from indi_allsky.syncapi_schedule import save_settings
            save_settings(config, payload)
            row = models.IndiAllSkyDbConfigTable(level='test', note='schedule', data=deepcopy(config))
            database.session.add(row)
            database.session.commit()
            if apply:
                worker_module.set_state('CONFIG_ID', row.id)
            return row.id

        yield types.SimpleNamespace(app=source_app, nas=receiver_app, db=database, models=models, sync=worker_module,
                                    config=config, camera=camera, asset=asset, thumbnail=thumbnail, run=run,
                                    transport=transport, errors=exceptions, calls=calls, send=send, load=load, receiver=receiver,
                                    save_schedule=save_schedule)
