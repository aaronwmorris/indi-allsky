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
def writable_archive():
    """Publish a verified, writable test archive before running retention."""
    from indi_allsky.archive_health import ArchiveMonitor, OK
    def verify(worker):
        monitor = ArchiveMonitor(worker.config)
        monitor.device = worker.image_dir.stat().st_dev
        monitor.publish(OK, 'ok', '/')
    return verify


@pytest.fixture
def encoded_movie(monkeypatch):
    """Stand in for FFmpeg and its probe, leaving staging and publication real."""
    from indi_allsky import night_movie

    def encode(output, sources, preserve_order=False):
        assert sources
        output.write_bytes(b'encoded video')

    def validate(output, *args, **kwargs):
        return output.read_bytes() == b'encoded video'

    monkeypatch.setattr(night_movie, 'playable', validate)
    monkeypatch.setattr(night_movie, 'panorama_playable', validate)
    return encode
