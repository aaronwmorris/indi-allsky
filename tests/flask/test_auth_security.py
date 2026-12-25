import json
import os
import tempfile
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from cryptography.fernet import Fernet
from passlib.hash import argon2

if 'INDI_ALLSKY_FLASK_CONFIG' not in os.environ:
    _boot_dir = Path(tempfile.mkdtemp(prefix='indi_allsky_auth_test_'))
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


@pytest.fixture
def auth_env(tmp_path, monkeypatch):
    image_dir = tmp_path / 'images'
    image_dir.mkdir(parents=True)
    docroot_dir = tmp_path / 'html'
    docroot_dir.mkdir(parents=True)

    flask_cfg = {
        'SQLALCHEMY_DATABASE_URI': f'sqlite:///{tmp_path / "auth.sqlite"}',
        'SQLALCHEMY_TRACK_MODIFICATIONS': False,
        'MIGRATION_FOLDER': str(tmp_path / 'migrations'),
        'SECRET_KEY': 'auth-test-secret',
        'PASSWORD_KEY': Fernet.generate_key().decode(),
        'INDI_ALLSKY_DOCROOT': str(docroot_dir),
        'INDI_ALLSKY_IMAGE_FOLDER': str(image_dir),
        'INDI_ALLSKY_AUTH_ALL_VIEWS': False,
        'INDI_ALLSKY_AUTH_MEDIA_VIEWS': False,
        'LOGIN_DISABLED': False,
        'LOCAL_AUTH_ENABLE': True,
        'OIDC_ENABLE': True,
        'OIDC_CLIENT_ID': 'test-client',
        'OIDC_CLIENT_SECRET': 'test-secret',
        'OIDC_DISCOVERY_ENDPOINT': 'https://idp.example.invalid/.well-known/openid-configuration',
        'OIDC_USERNAME_CLAIM': 'preferred_username',
        'OIDC_ALLOWED_GROUPS': [],
        'OIDC_ALLOWED_USERS': [],
        'OIDC_ADMIN_GROUPS': ['admins'],
        'OIDC_ADMIN_USERS': ['alice'],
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
        cfg_row = IndiAllSkyDbConfigTable(data=cfg, level='1.0', note='auth-test')
        db.session.add(cfg_row)
        db.session.flush()
        db.session.add(IndiAllSkyDbStateTable(key='CONFIG_ID', value=str(cfg_row.id)))

        camera = IndiAllSkyDbCameraTable(
            name='auth_cam',
            uuid='11111111-1111-1111-1111-111111111111',
            driver='indi_simulator_ccd',
            friendlyName='Auth Cam',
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

        local_admin = IndiAllSkyDbUserTable(
            username='admin',
            password=argon2.hash('AdminPass123!'),
            email='admin@example.org',
            name='Local Admin',
            active=True,
            staff=True,
            admin=True,
            data={'idp': 'local'},
        )
        legacy_oidc = IndiAllSkyDbUserTable(
            username='legacyoidc',
            password=argon2.hash('RandomPass123!'),
            email='legacy@example.org',
            name='Legacy OIDC',
            active=True,
            staff=True,
            admin=False,
            data={'idp': 'oidc'},
        )
        db.session.add_all([local_admin, legacy_oidc])
        db.session.commit()

        yield {'app': app}

        db.session.remove()
        db.drop_all()


def test_local_auth_disabled_blocks_post_login(auth_env):
    client = auth_env['app'].test_client()
    auth_env['app'].config['LOCAL_AUTH_ENABLE'] = False
    resp = client.post(
        '/indi-allsky/login',
        json={'USERNAME': 'admin', 'PASSWORD': 'AdminPass123!', 'NEXT': ''},
    )
    assert resp.status_code == 403


def test_oidc_fails_closed_when_allow_lists_empty(auth_env):
    client = auth_env['app'].test_client()
    mock_oidc = MagicMock()
    mock_oidc.authorize_access_token.return_value = {
        'access_token': 't',
        'expires_at': time.time() + 3600,
        'userinfo': {'sub': 'sub-1', 'iss': 'https://idp.example.invalid', 'preferred_username': 'stranger'},
    }
    with patch('indi_allsky.flask.auth_views.oauth.oidc', mock_oidc, create=True):
        resp = client.get('/indi-allsky/oidc/callback?code=c')
        assert resp.status_code == 302
        assert '/login' in resp.headers['Location']
    with auth_env['app'].app_context():
        assert IndiAllSkyDbUserTable.query.filter_by(username='stranger').first() is None


def test_oidc_blocks_local_account_takeover_and_backfills_legacy_oidc(auth_env):
    auth_env['app'].config['OIDC_ALLOWED_USERS'] = ['admin', 'legacyoidc', 'groupadmin']
    client = auth_env['app'].test_client()

    # Attempted takeover of local 'admin' rejected
    mock_oidc = MagicMock()
    mock_oidc.authorize_access_token.return_value = {
        'access_token': 't1',
        'expires_at': time.time() + 3600,
        'userinfo': {'sub': 'attacker-sub', 'iss': 'https://idp.example.invalid', 'preferred_username': 'admin'},
    }
    with patch('indi_allsky.flask.auth_views.oauth.oidc', mock_oidc, create=True):
        resp = client.get('/indi-allsky/oidc/callback?code=c')
        assert resp.status_code == 302
        assert '/login' in resp.headers['Location']

    # Legacy OIDC user without sub gets backfilled on login
    mock_oidc.authorize_access_token.return_value = {
        'access_token': 't2',
        'expires_at': time.time() + 3600,
        'userinfo': {'sub': 'legacy-sub', 'iss': 'https://idp.example.invalid', 'preferred_username': 'legacyoidc'},
    }
    with patch('indi_allsky.flask.auth_views.oauth.oidc', mock_oidc, create=True):
        resp2 = client.get('/indi-allsky/oidc/callback?code=c')
        assert resp2.status_code == 302
        assert '/login' not in resp2.headers['Location']

    with auth_env['app'].app_context():
        u = IndiAllSkyDbUserTable.query.filter_by(username='legacyoidc').first()
        assert u.data['oidc_sub'] == 'legacy-sub'

    # OIDC_ADMIN_GROUPS not overwritten by OIDC_ADMIN_USERS
    client3 = auth_env['app'].test_client()
    mock_oidc.authorize_access_token.return_value = {
        'access_token': 't3',
        'expires_at': time.time() + 3600,
        'userinfo': {
            'sub': 'grp-sub',
            'iss': 'https://idp.example.invalid',
            'preferred_username': 'groupadmin',
            'groups': ['admins'],
        },
    }
    with patch('indi_allsky.flask.auth_views.oauth.oidc', mock_oidc, create=True):
        client3.get('/indi-allsky/oidc/callback?code=c')
    with auth_env['app'].app_context():
        ga = IndiAllSkyDbUserTable.query.filter_by(username='groupadmin').first()
        assert ga is not None and ga.is_admin is True


def test_login_and_actionapi_rate_limiting(auth_env):
    from indi_allsky.flask.misc import reset_rate_limits

    reset_rate_limits()
    client = auth_env['app'].test_client()
    for _ in range(10):
        r = client.post('/indi-allsky/login', json={'USERNAME': 'admin', 'PASSWORD': 'WrongPassword!', 'NEXT': ''})
        assert r.status_code == 400

    throttled = client.post('/indi-allsky/login', json={'USERNAME': 'admin', 'PASSWORD': 'WrongPassword!', 'NEXT': ''})
    assert throttled.status_code == 429

    reset_rate_limits()
    for _ in range(10):
        r2 = client.post('/indi-allsky/action/pause', json={'username': 'admin', 'password': 'WrongPassword!'})
        assert r2.status_code == 400

    r3 = client.post('/indi-allsky/action/pause', json={'username': 'admin', 'password': 'WrongPassword!'})
    assert r3.status_code == 400
    assert r3.get_json()['error'] == 'authentication failed'
    reset_rate_limits()
