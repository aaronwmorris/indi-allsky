import json
import logging
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))


@pytest.fixture
def caplog(caplog, monkeypatch):
    monkeypatch.setattr(logging.getLogger('indi_allsky'), 'propagate', True)
    return caplog


@pytest.fixture
def flask_app(tmp_path, monkeypatch):
    from cryptography.fernet import Fernet
    from indi_allsky.flask import create_app, db

    image_dir = tmp_path / 'images'
    image_dir.mkdir()
    docroot = tmp_path / 'html'
    docroot.mkdir()
    config = {
        'SQLALCHEMY_DATABASE_URI': 'sqlite:///:memory:',
        'SQLALCHEMY_TRACK_MODIFICATIONS': False,
        'MIGRATION_FOLDER': str(tmp_path / 'migrations'),
        'SECRET_KEY': 'test-secret',
        'PASSWORD_KEY': Fernet.generate_key().decode(),
        'INDI_ALLSKY_DOCROOT': str(docroot),
        'INDI_ALLSKY_IMAGE_FOLDER': str(image_dir),
        'INDI_ALLSKY_AUTH_ALL_VIEWS': False,
        'INDI_ALLSKY_AUTH_MEDIA_VIEWS': False,
        'LOGIN_DISABLED': False,
        'LOCAL_AUTH_ENABLE': True,
        'WTF_CSRF_ENABLED': False,
        'ADMIN_NETWORKS': ['127.0.0.1/32'],
    }
    config_path = tmp_path / 'flask.json'
    config_path.write_text(json.dumps(config), encoding='utf-8')
    monkeypatch.setenv('INDI_ALLSKY_FLASK_CONFIG', str(config_path))

    app = create_app()
    app.config['TESTING'] = True
    with app.app_context():
        db.create_all()
        yield app
        db.session.remove()
        db.drop_all()


@pytest.fixture
def db(flask_app):
    from indi_allsky.flask import db

    return db
