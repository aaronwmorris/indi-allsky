import hashlib
import hmac
import io
import json
import math
import os
import tempfile
import time
from datetime import datetime
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from passlib.hash import argon2

if 'INDI_ALLSKY_FLASK_CONFIG' not in os.environ:
    _boot_dir = Path(tempfile.mkdtemp(prefix='indi_allsky_syncapi_test_'))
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
from indi_allsky.flask.syncapi_views import _SYNCAPI_REPLAY_CACHE  # noqa: E402
from indi_allsky.flask.models import (  # noqa: E402
    IndiAllSkyDbCameraTable,
    IndiAllSkyDbConfigTable,
    IndiAllSkyDbStateTable,
    IndiAllSkyDbUserTable,
)


def _sign_syncapi(metadata_bytes, apikey):
    time_floor = math.floor(time.time() / 300)
    msg = str(time_floor).encode() + metadata_bytes
    return hmac.new(apikey.encode(), msg=msg, digestmod=hashlib.sha3_512).hexdigest()


@pytest.fixture
def sync_env(tmp_path, monkeypatch):
    image_dir = tmp_path / 'images'
    image_dir.mkdir(parents=True)
    docroot_dir = tmp_path / 'html'
    docroot_dir.mkdir(parents=True)

    password_key = Fernet.generate_key().decode()
    flask_cfg = {
        'SQLALCHEMY_DATABASE_URI': f'sqlite:///{tmp_path / "sync.sqlite"}',
        'SQLALCHEMY_TRACK_MODIFICATIONS': False,
        'MIGRATION_FOLDER': str(tmp_path / 'migrations'),
        'SECRET_KEY': 'sync-test-secret',
        'PASSWORD_KEY': password_key,
        'INDI_ALLSKY_DOCROOT': str(docroot_dir),
        'INDI_ALLSKY_IMAGE_FOLDER': str(image_dir),
        'INDI_ALLSKY_AUTH_ALL_VIEWS': False,
        'INDI_ALLSKY_AUTH_MEDIA_VIEWS': False,
        'LOGIN_DISABLED': False,
        'SYNCAPI_INBOUND_ENABLE': True,
        'ADMIN_NETWORKS': ['127.0.0.1/32'],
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
        cfg_row = IndiAllSkyDbConfigTable(data=cfg, level='1.0', note='sync-test')
        db.session.add(cfg_row)
        db.session.flush()
        db.session.add(IndiAllSkyDbStateTable(key='CONFIG_ID', value=str(cfg_row.id)))

        camera = IndiAllSkyDbCameraTable(
            name='sync_cam',
            uuid='11111111-1111-1111-1111-111111111111',
            driver='indi_simulator_ccd',
            friendlyName='Sync Cam',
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

        sync_user = IndiAllSkyDbUserTable(
            username='syncuser',
            password=argon2.hash('SyncPass123!'),
            email='sync@example.org',
            name='Sync User',
            active=True,
            staff=True,
            admin=True,
        )
        db.session.add(sync_user)
        db.session.commit()
        sync_user.setApiKey('sync-api-key', password_key)
        db.session.commit()

        yield {
            'app': app,
            'tmp_path': tmp_path,
            'image_dir': image_dir,
            'camera_uuid': camera.uuid,
            'camera_id': camera.id,
            'apikey': 'sync-api-key',
        }

        db.session.remove()
        db.drop_all()


def test_thumbnail_rejects_non_uuid_and_traversal(sync_env):
    client = sync_env['app'].test_client()
    escaped_target = sync_env['tmp_path'] / 'escaped_probe.jpg'
    payload = b'FAKEJPEGDATA'
    now_ts = time.time()
    local_offset = datetime.now().astimezone().utcoffset().total_seconds()

    meta = {
        'camera_uuid': sync_env['camera_uuid'],
        'createDate': now_ts,
        'utc_offset': local_offset,
        'dayDate': datetime.now().strftime('%Y%m%d'),
        'night': True,
        'origin': -1,
        'uuid': '../../../../../../../escaped_probe',
        'file_size': len(payload),
        'width': 10,
        'height': 10,
    }
    meta_bytes = json.dumps(meta).encode()
    sig = _sign_syncapi(meta_bytes, sync_env['apikey'])

    resp = client.post(
        '/indi-allsky/sync/v1/thumbnail',
        headers={'Authorization': f'Bearer syncuser:{sig}'},
        data={
            'metadata': (io.BytesIO(meta_bytes), 'metadata.json'),
            'media': (io.BytesIO(payload), 'thumb.jpg'),
        },
        content_type='multipart/form-data',
    )
    assert resp.status_code == 400
    assert not escaped_target.exists()


def test_thumbnail_duplicate_non_overwrite_returns_400(sync_env):
    client = sync_env['app'].test_client()
    payload = b'FAKEJPEGDATA'
    now_ts = time.time()
    local_offset = datetime.now().astimezone().utcoffset().total_seconds()

    meta = {
        'camera_uuid': sync_env['camera_uuid'],
        'createDate': now_ts,
        'utc_offset': local_offset,
        'dayDate': datetime.now().strftime('%Y%m%d'),
        'night': True,
        'origin': -1,
        'uuid': '22222222-2222-2222-2222-222222222222',
        'file_size': len(payload),
        'width': 10,
        'height': 10,
    }
    meta_bytes = json.dumps(meta).encode()
    sig = _sign_syncapi(meta_bytes, sync_env['apikey'])

    resp1 = client.post(
        '/indi-allsky/sync/v1/thumbnail',
        headers={'Authorization': f'Bearer syncuser:{sig}'},
        data={
            'metadata': (io.BytesIO(meta_bytes), 'metadata.json'),
            'media': (io.BytesIO(payload), 'thumb.jpg'),
        },
        content_type='multipart/form-data',
    )
    assert resp1.status_code == 200

    # Clear replay cache to exercise the duplicate file_exists path directly
    _SYNCAPI_REPLAY_CACHE.clear()
    resp2 = client.post(
        '/indi-allsky/sync/v1/thumbnail',
        headers={'Authorization': f'Bearer syncuser:{sig}'},
        data={
            'metadata': (io.BytesIO(meta_bytes), 'metadata.json'),
            'media': (io.BytesIO(payload), 'thumb.jpg'),
        },
        content_type='multipart/form-data',
    )
    assert resp2.status_code == 400
    assert resp2.get_json()['error'] == 'file_exists'


def test_syncapi_rejects_disallowed_extension(sync_env):
    client = sync_env['app'].test_client()
    payload = b'<script>alert(1)</script>'
    meta = {
        'camera_uuid': sync_env['camera_uuid'],
        'createDate': time.time(),
        'utc_offset': 0,
        'dayDate': datetime.now().strftime('%Y%m%d'),
        'night': True,
        'adu_roi': False,
        'moonmode': False,
        'exposure': 1.0,
        'exp_elapsed': 1.0,
        'gain': 10.0,
        'binmode': 1,
        'temp': 20.0,
        'calibrated': False,
        'adu': 100.0,
        'stable': True,
        'moonphase': 0.5,
        'sqm': 20.0,
        'stars': 10,
        'detections': 0,
        'process_elapsed': 0.1,
        'height': 10,
        'width': 10,
        'file_size': len(payload),
    }
    meta_bytes = json.dumps(meta).encode()
    sig = _sign_syncapi(meta_bytes, sync_env['apikey'])

    resp = client.post(
        '/indi-allsky/sync/v1/image',
        headers={'Authorization': f'Bearer syncuser:{sig}'},
        data={
            'metadata': (io.BytesIO(meta_bytes), 'metadata.json'),
            'media': (io.BytesIO(payload), 'payload.html'),
        },
        content_type='multipart/form-data',
    )
    assert resp.status_code == 400
    assert resp.get_json()['error'] == 'invalid_media'


def test_syncapi_blocks_disabled_and_unauthorized_users(sync_env):
    client = sync_env['app'].test_client()
    with sync_env['app'].app_context():
        disabled_u = IndiAllSkyDbUserTable(
            username='disabledsync',
            password=argon2.hash('Pass1234!'),
            email='dis@example.org',
            name='Disabled',
            active=False,
            staff=True,
            admin=False,
        )
        nonadmin_u = IndiAllSkyDbUserTable(
            username='nonadminsync',
            password=argon2.hash('Pass1234!'),
            email='non@example.org',
            name='NonAdmin',
            active=True,
            staff=True,
            admin=False,
        )
        db.session.add_all([disabled_u, nonadmin_u])
        db.session.commit()
        key = sync_env['app'].config['PASSWORD_KEY']
        disabled_u.setApiKey('dis-key', key)
        nonadmin_u.setApiKey('non-key', key)
        db.session.commit()

    payload = b'FAKEJPEGDATA'
    meta = {
        'camera_uuid': sync_env['camera_uuid'],
        'createDate': time.time(),
        'utc_offset': 0,
        'dayDate': datetime.now().strftime('%Y%m%d'),
        'night': True,
        'origin': -1,
        'uuid': '33333333-3333-3333-3333-333333333333',
        'file_size': len(payload),
        'media_sha256': hashlib.sha256(payload).hexdigest(),
        'width': 10,
        'height': 10,
    }
    meta_bytes = json.dumps(meta).encode()

    # Disabled user rejected
    sig_dis = _sign_syncapi(meta_bytes, 'dis-key')
    r1 = client.post(
        '/indi-allsky/sync/v1/thumbnail',
        headers={'Authorization': f'Bearer disabledsync:{sig_dis}'},
        data={'metadata': (io.BytesIO(meta_bytes), 'metadata.json'), 'media': (io.BytesIO(payload), 't.jpg')},
        content_type='multipart/form-data',
    )
    assert r1.status_code == 400

    # Non-admin without sync_camera_uuids rejected
    sig_non = _sign_syncapi(meta_bytes, 'non-key')
    r2 = client.post(
        '/indi-allsky/sync/v1/thumbnail',
        headers={'Authorization': f'Bearer nonadminsync:{sig_non}'},
        data={'metadata': (io.BytesIO(meta_bytes), 'metadata.json'), 'media': (io.BytesIO(payload), 't.jpg')},
        content_type='multipart/form-data',
    )
    assert r2.status_code == 400

    # Tampered media_sha256 rejected
    sig_admin = _sign_syncapi(meta_bytes, sync_env['apikey'])
    r3 = client.post(
        '/indi-allsky/sync/v1/thumbnail',
        headers={'Authorization': f'Bearer syncuser:{sig_admin}'},
        data={'metadata': (io.BytesIO(meta_bytes), 'metadata.json'), 'media': (io.BytesIO(b'TAMPEREDDATA'), 't.jpg')},
        content_type='multipart/form-data',
    )
    assert r3.status_code == 400


def test_remote_url_rejects_unsafe_schemes_and_private_targets(sync_env):
    from unittest.mock import patch
    from indi_allsky.flask.models import IndiAllSkyDbImageTable

    with sync_env['app'].app_context():
        js_entry = IndiAllSkyDbImageTable(
            filename='unused.fit',
            remote_url='javascript:alert(1)',
            camera_id=sync_env['camera_id'],
        )
        assert js_entry.getUrl(local=False) == ''

        ssrf_entry = IndiAllSkyDbImageTable(
            filename='unused2.fit',
            remote_url='http://169.254.169.254/latest/meta-data/',
            camera_id=sync_env['camera_id'],
        )
        with patch('requests.get') as mock_get:
            assert ssrf_entry.getLocalOrCachedPath() is None
            mock_get.assert_not_called()
