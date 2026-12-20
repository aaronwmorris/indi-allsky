"""addCamera must keep physically different cameras apart.

Matching falls back to the camera name when no serial number matches.  A
camera of the same model with a different serial number (a second unit, or a
database cloned from another node) must get its own entry and UUID instead of
reusing the first unit's entry.  See aaronwmorris/indi-allsky#3108.
"""
import ast
import logging
import uuid
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import flask
import pytest
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import or_
from sqlalchemy.orm.exc import NoResultFound


def load_methods(names, namespace):
    # Run the production methods without importing the camera/D-Bus services.
    path = Path(__file__).resolve().parents[2] / 'indi_allsky/flask/miscDb.py'
    tree = ast.parse(path.read_text(encoding='utf-8'))
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef) and node.name == 'miscDb')
    methods = [node for node in cls.body
               if isinstance(node, ast.FunctionDef) and node.name in names]
    exec(compile(ast.Module(body=methods, type_ignores=[]), str(path), 'exec'), namespace)
    return {name: namespace[name] for name in names}


@pytest.fixture
def misc_db():
    app = flask.Flask(__name__)
    app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///:memory:'
    db = SQLAlchemy(app)

    class Camera(db.Model):
        id = db.Column(db.Integer, primary_key=True)
        uuid = db.Column(db.String(36), unique=True)
        name = db.Column(db.String(100), unique=True, nullable=False)
        name_alt1 = db.Column(db.String(100))
        name_alt2 = db.Column(db.String(100))
        serialNumber = db.Column(db.String(100))
        connectDate = db.Column(db.DateTime)
        local = db.Column(db.Boolean)
        driver = db.Column(db.String(100))
        data = db.Column(db.JSON)

    namespace = dict(datetime=datetime, uuid=uuid, or_=or_, NoResultFound=NoResultFound,
                     logger=logging.getLogger('test'), db=db, IndiAllSkyDbCameraTable=Camera)
    methods = load_methods(['addCamera', '_uniqueCameraName'], namespace)

    misc = SimpleNamespace()
    misc._uniqueCameraName = lambda name, serial: methods['_uniqueCameraName'](misc, name, serial)
    misc.addCamera = lambda metadata: methods['addCamera'](misc, metadata)
    misc.Camera = Camera

    with app.app_context():
        db.create_all()
        yield misc


def connect(misc_db, serial, name='ToupTek AE676M'):
    return misc_db.addCamera({'name': name, 'driver': 'indi_toupcam_ccd', 'serialNumber': serial})


def test_first_camera_creates_entry_with_serial(misc_db):
    camera = connect(misc_db, 'A0D081')
    assert camera.serialNumber == 'A0D081'
    assert camera.name == 'ToupTek AE676M'
    assert camera.uuid
    assert camera.data['LIVE_SERIAL'] == 'A0D081'


def test_same_serial_reuses_entry(misc_db):
    first = connect(misc_db, 'A0D081')
    again = connect(misc_db, 'A0D081')
    assert (again.id, again.uuid) == (first.id, first.uuid)
    assert misc_db.Camera.query.count() == 1


def test_different_serial_same_model_gets_its_own_entry(misc_db):
    first = connect(misc_db, 'A0D081')
    first_id, first_uuid = first.id, first.uuid

    second = connect(misc_db, 'B1C963')
    assert second.id != first_id
    assert second.uuid != first_uuid
    assert second.serialNumber == 'B1C963'
    assert second.name == 'ToupTek AE676M SN B1C963'
    assert second.data['LIVE_SERIAL'] == 'B1C963'

    # the first unit's entry is untouched
    original = misc_db.Camera.query.session.get(misc_db.Camera, first_id)
    assert (original.serialNumber, original.uuid) == ('A0D081', first_uuid)


def test_units_keep_their_entries_when_swapped_back_and_forth(misc_db):
    a = connect(misc_db, 'A0D081')
    b = connect(misc_db, 'B1C963')
    c = connect(misc_db, 'C2E555')
    ids = {a.id, b.id, c.id}
    assert len(ids) == 3

    assert connect(misc_db, 'B1C963').id == b.id
    assert connect(misc_db, 'A0D081').id == a.id
    assert connect(misc_db, 'C2E555').id == c.id
    assert misc_db.Camera.query.count() == 3


def test_cloned_database_does_not_inherit_the_original_unit(misc_db):
    # A node cloned from another node starts with the other unit's entry
    cloned = misc_db.Camera(name='ToupTek AE676M', serialNumber='A0D081',
                            uuid=str(uuid.uuid4()), local=True, data={})
    misc_db.Camera.query.session.add(cloned)
    misc_db.Camera.query.session.commit()

    live = connect(misc_db, 'B1C963')
    assert live.id != cloned.id
    assert live.uuid != cloned.uuid
    assert live.serialNumber == 'B1C963'


def test_legacy_entry_without_serial_is_adopted(misc_db):
    legacy = misc_db.Camera(name='ToupTek AE676M', uuid=str(uuid.uuid4()), local=True, data={})
    misc_db.Camera.query.session.add(legacy)
    misc_db.Camera.query.session.commit()

    camera = connect(misc_db, 'A0D081')
    assert camera.id == legacy.id
    assert camera.serialNumber == 'A0D081'
    assert misc_db.Camera.query.count() == 1


def test_camera_without_serial_support_matches_by_name(misc_db):
    first = connect(misc_db, None, name='Generic CCD')
    again = connect(misc_db, None, name='Generic CCD')
    assert again.id == first.id
    assert again.serialNumber is None
    assert again.data['LIVE_SERIAL'] is None


def test_serial_unreported_this_session_does_not_claim_stored_serial(misc_db):
    first = connect(misc_db, 'A0D081')
    again = connect(misc_db, None)
    assert again.id == first.id
    assert again.serialNumber == 'A0D081'
    # FITS headers use the live serial, which is unknown this session
    assert again.data['LIVE_SERIAL'] is None


def test_unique_name_when_suffixed_name_is_taken(misc_db):
    connect(misc_db, 'A0D081')
    taken = misc_db.Camera(name='ToupTek AE676M SN B1C963', uuid=str(uuid.uuid4()), local=True,
                           serialNumber='OTHER', data={})
    misc_db.Camera.query.session.add(taken)
    misc_db.Camera.query.session.commit()

    camera = connect(misc_db, 'B1C963')
    assert camera.name == 'ToupTek AE676M SN B1C963 2'
    assert camera.serialNumber == 'B1C963'
