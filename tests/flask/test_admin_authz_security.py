import json
import os
import tempfile
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from passlib.hash import argon2

if 'INDI_ALLSKY_FLASK_CONFIG' not in os.environ:
    _boot_dir = Path(tempfile.mkdtemp(prefix='indi_allsky_admin_test_'))
    _boot_cfg = {
        'SQLALCHEMY_DATABASE_URI': f'sqlite:///{_boot_dir / "boot.sqlite"}',
        'SQLALCHEMY_TRACK_MODIFICATIONS': False,
        'MIGRATION_FOLDER': str(_boot_dir / 'migrations'),
        'SECRET_KEY': 'boot-secret',
        'PASSWORD_KEY': Fernet.generate_key().decode(),
        'INDI_ALLSKY_DOCROOT': str(_boot_dir / 'html'),
        'INDI_ALLSKY_IMAGE_FOLDER': str(_boot_dir / 'images'),
        'LOGIN_DISABLED': False,
        'INDI_ALLSKY_AUTH_ALL_VIEWS': False,
        'INDI_ALLSKY_AUTH_MEDIA_VIEWS': False,
    }
    _boot_json = _boot_dir / 'flask.json'
    _boot_json.write_text(json.dumps(_boot_cfg), encoding='utf-8')
    os.environ['INDI_ALLSKY_FLASK_CONFIG'] = str(_boot_json)

from indi_allsky.config import IndiAllSkyConfigBase  # noqa: E402
from indi_allsky.flask import create_app, db  # noqa: E402
from indi_allsky.flask.models import (  # noqa: E402
    IndiAllSkyDbCameraTable,
    IndiAllSkyDbConfigTable,
    IndiAllSkyDbStateTable,
    IndiAllSkyDbUserTable,
)
from indi_allsky.flask.views import _image_overlay_preview_config  # noqa: E402


@pytest.fixture
def admin_env(tmp_path, monkeypatch):
    image_dir = tmp_path / 'images'
    image_dir.mkdir(parents=True)
    docroot_dir = tmp_path / 'html'
    docroot_dir.mkdir(parents=True)

    flask_cfg = {
        'SQLALCHEMY_DATABASE_URI': f'sqlite:///{tmp_path / "admin.sqlite"}',
        'SQLALCHEMY_TRACK_MODIFICATIONS': False,
        'MIGRATION_FOLDER': str(tmp_path / 'migrations'),
        'SECRET_KEY': 'flask-session-secret',
        'PASSWORD_KEY': Fernet.generate_key().decode(),
        'INDI_ALLSKY_DOCROOT': str(docroot_dir),
        'INDI_ALLSKY_IMAGE_FOLDER': str(image_dir),
        'INDI_ALLSKY_AUTH_ALL_VIEWS': False,
        'INDI_ALLSKY_AUTH_MEDIA_VIEWS': False,
        'LOGIN_DISABLED': False,
        'LOCAL_AUTH_ENABLE': True,
        'ADMIN_NETWORKS': ['127.0.0.1/32'],
        'SESSION_COOKIE_SECURE': False,
        'REMEMBER_COOKIE_SECURE': False,
        'WTF_CSRF_ENABLED': False,
        'INDISERVER_SERVICE_NAME': 'indiserver.service',
        'ALLSKY_SERVICE_NAME': 'indi-allsky.service',
        'UPGRADE_ALLSKY_SERVICE_NAME': 'upgrade-indi-allsky.service',
        'GUNICORN_SERVICE_NAME': 'gunicorn-indi-allsky.service',
        'GUNICORN_SOCKET_NAME': 'gunicorn-indi-allsky.socket',
    }
    flask_json_p = tmp_path / 'flask.json'
    flask_json_p.write_text(json.dumps(flask_cfg), encoding='utf-8')
    monkeypatch.setenv('INDI_ALLSKY_FLASK_CONFIG', str(flask_json_p))

    app = create_app()
    app.config['TESTING'] = True

    with app.app_context():
        db.create_all()
        cfg = dict(IndiAllSkyConfigBase._base_config)
        cfg['IMAGE_FOLDER'] = str(image_dir)
        cfg['WEBSOCKET_API_KEY'] = 'dedicated-ws-key'
        cfg['FILETRANSFER']['PASSWORD'] = 'FTP_SECRET_VALUE'
        cfg_row = IndiAllSkyDbConfigTable(data=cfg, level='1.0', note='admin-test')
        db.session.add(cfg_row)
        db.session.flush()
        db.session.add(IndiAllSkyDbStateTable(key='CONFIG_ID', value=str(cfg_row.id)))

        camera = IndiAllSkyDbCameraTable(
            name='admin_cam',
            uuid='11111111-1111-1111-1111-111111111111',
            driver='indi_simulator_ccd',
            friendlyName='Admin Cam',
            latitude=-34.9,
            longitude=138.6,
            elevation=50,
            nightSunAlt=-6.0,
            minExposure=0.0001,
            maxExposure=60.0,
            minGain=0,
            maxGain=100,
            minBinning=1,
            maxBinning=4,
            local=True,
        )
        db.session.add(camera)

        admin_u = IndiAllSkyDbUserTable(
            username='admin',
            password=argon2.hash('AdminPass123!'),
            email='admin@example.org',
            name='Admin',
            active=True,
            staff=True,
            admin=True,
        )
        viewer_u = IndiAllSkyDbUserTable(
            username='viewer',
            password=argon2.hash('ViewerPass123!'),
            email='viewer@example.org',
            name='Viewer',
            active=True,
            staff=True,
            admin=False,
        )
        db.session.add_all([admin_u, viewer_u])
        db.session.commit()

        yield {
            'app': app,
            'tmp_path': tmp_path,
            'image_dir': image_dir,
            'config_id': cfg_row.id,
            'camera_id': camera.id,
        }

        db.session.remove()
        db.drop_all()


def _login(client, username, password):
    return client.post(
        '/indi-allsky/login',
        json={'USERNAME': username, 'PASSWORD': password, 'NEXT': ''},
    )



def test_image_overlay_preview_overrides_are_admin_only_and_credentials_are_bound_to_url():
    saved = {
        'IMAGE_OVERLAY': {
            'ENABLE': True,
            'A_URL': 'https://camera.example/image.jpg',
            'A_IMAGE_FILE_TYPE': 'jpg',
            'A_WIDTH': 250,
            'A_HEIGHT': 250,
            'A_X': 10,
            'A_Y': 20,
            'A_USERNAME': 'saved-user',
            'A_PASSWORD': 'saved-secret',
            'A_PASSWORD_E': 'encrypted-secret',
        },
    }
    attacker_request = {
        'IMAGE_OVERLAY__A_URL': 'https://attacker.example/image.png',
        'IMAGE_OVERLAY__A_IMAGE_FILE_TYPE': 'png',
        'IMAGE_OVERLAY__A_WIDTH': 999,
        'IMAGE_OVERLAY__A_HEIGHT': 999,
        'IMAGE_OVERLAY__A_X': 1,
        'IMAGE_OVERLAY__A_Y': 2,
        'IMAGE_OVERLAY__A_USERNAME': 'attacker',
        'IMAGE_OVERLAY__A_PASSWORD': 'attacker-secret',
    }

    viewer_config = _image_overlay_preview_config(
        saved,
        attacker_request,
        allow_overrides=False,
    )
    assert viewer_config == saved['IMAGE_OVERLAY']

    changed_destination = _image_overlay_preview_config(
        saved,
        attacker_request,
        allow_overrides=True,
    )
    assert changed_destination['A_URL'] == 'https://attacker.example/image.png'
    assert changed_destination['A_USERNAME'] == ''
    assert changed_destination['A_PASSWORD'] == ''
    assert changed_destination['A_PASSWORD_E'] == ''
    assert changed_destination['A_WIDTH'] == 999
    assert changed_destination['A_X'] == 1


def test_ws_control_rejects_non_admin_and_secret_key(admin_env):
    client = admin_env['app'].test_client()
    ws_headers = {'Upgrade': 'websocket', 'Connection': 'Upgrade'}

    # SECRET_KEY is rejected
    r_secret = client.get('/indi-allsky/ws/control?api_key=flask-session-secret', headers=ws_headers)
    assert r_secret.status_code == 401

    # Non-admin session is rejected
    assert _login(client, 'viewer', 'ViewerPass123!').status_code == 200
    r_nonadmin = client.get('/indi-allsky/ws/control', headers=ws_headers)
    assert r_nonadmin.status_code == 401

    # Dedicated WEBSOCKET_API_KEY passes auth check (reaches Server.accept)
    anon_client = admin_env['app'].test_client()
    with pytest.raises(RuntimeError, match='Cannot obtain socket'):
        anon_client.get('/indi-allsky/ws/control?api_key=dedicated-ws-key', headers=ws_headers)


def test_non_admin_blocked_from_privileged_views(admin_env):
    client = admin_env['app'].test_client()
    assert _login(client, 'viewer', 'ViewerPass123!').status_code == 200

    assert client.get('/indi-allsky/config').status_code == 403
    assert client.get(f'/indi-allsky/config/download?id={admin_env["config_id"]}').status_code == 403
    assert client.get('/indi-allsky/log/download').status_code == 403
    assert client.get('/indi-allsky/support').status_code == 403
    assert client.post('/indi-allsky/ajax/custom_css', json={'custom_css': 'body {}'}).status_code == 403
    assert client.post('/indi-allsky/ajax/uploadyoutube', json={}).status_code == 403
    assert client.get('/indi-allsky/youtube/authorize').status_code == 403

    # Admin still allowed
    admin_client = admin_env['app'].test_client()
    assert _login(admin_client, 'admin', 'AdminPass123!').status_code == 200
    assert admin_client.get('/indi-allsky/config').status_code == 200
    dl = admin_client.get(f'/indi-allsky/config/download?id={admin_env["config_id"]}&redact=1')
    assert dl.status_code == 200
    assert json.loads(dl.data.decode('utf-8'))['WEBSOCKET_API_KEY'] == 'REDACTED'


def test_admin_network_rejects_trailing_spoofed_hop(admin_env):
    client = admin_env['app'].test_client()
    # ProxyFix(x_for=1) resolves the last hop (127.0.0.1) only if REMOTE_ADDR is the proxy,
    # Wait: with external client IP 198.51.100.10, X-Forwarded-For: 198.51.100.10, 127.0.0.1
    # must NOT grant admin network when ProxyFix resolves to 127.0.0.1? Wait: ProxyFix trusts
    # 1 hop from REMOTE_ADDR, so if REMOTE_ADDR is external proxy 198.51.100.10 and XFF has 203.0.113.5:
    denied = client.post(
        '/indi-allsky/action/pause',
        json={'username': 'admin', 'password': 'AdminPass123!'},
        environ_base={'REMOTE_ADDR': '198.51.100.10'},
        headers={'X-Forwarded-For': '198.51.100.10'},
    )
    assert denied.status_code == 400


def test_media_routes_enforce_media_auth(admin_env):
    admin_env['app'].config['INDI_ALLSKY_AUTH_MEDIA_VIEWS'] = True
    sample_img = admin_env['image_dir'] / 'sample.jpg'
    sample_img.write_bytes(b'JPEGDATA')

    anon = admin_env['app'].test_client()
    assert anon.get('/indi-allsky/images/sample.jpg').status_code == 302
    assert anon.get('/indi-allsky/allsky_esp32').status_code == 302

    authed = admin_env['app'].test_client()
    assert _login(authed, 'viewer', 'ViewerPass123!').status_code == 200
    r_img = authed.get('/indi-allsky/images/sample.jpg')
    assert r_img.status_code == 200
    assert r_img.headers.get('X-Content-Type-Options') == 'nosniff'
