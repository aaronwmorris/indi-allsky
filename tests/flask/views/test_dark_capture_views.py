"""Dark capture requests as the page sends them."""

import copy
import re
from datetime import datetime, timedelta

import pytest
from passlib.hash import argon2

from indi_allsky import dark_automation
from indi_allsky.capture_state import CameraCapabilities
from indi_allsky.config import IndiAllSkyConfigBase
from indi_allsky.flask import db, views
from indi_allsky.flask.models import (
    IndiAllSkyDbBadPixelMapTable,
    IndiAllSkyDbCameraTable,
    IndiAllSkyDbConfigTable,
    IndiAllSkyDbDarkFrameTable,
    IndiAllSkyDbImageTable,
    IndiAllSkyDbStateTable,
    IndiAllSkyDbTaskQueueTable,
    IndiAllSkyDbUserTable,
    TaskQueueState,
)


URL = '/indi-allsky/ajax/darks/'


@pytest.fixture
def dark_page(flask_app, tmp_path, monkeypatch):
    # The real function would start the capture service of this computer.
    monkeypatch.setattr(views, '_prepare_dark_capture_service', lambda view, operation='capture': None)
    monkeypatch.setitem(flask_app.config, 'INDI_ALLSKY_IMAGE_FOLDER', str(tmp_path))
    config = copy.deepcopy(dict(IndiAllSkyConfigBase._base_config))
    config.update(
        IMAGE_FOLDER=str(tmp_path), CCD_EXPOSURE_MAX=15.0, CCD_EXPOSURE_MIN=0.0, CCD_EXPOSURE_MIN_DAY=0.0,
    )
    for period in ('NIGHT', 'MOONMODE', 'DAY'):
        config['CCD_CONFIG'][period].update(GAIN=100, BINNING=1)
    capabilities = CameraCapabilities(
        gain_min=0, gain_max=300, gain_step=1, binning_min=1, binning_max=2,
        exposure_min=0.001, exposure_max=60, width=64, height=48, bit_depth=16,
    )
    with flask_app.app_context():
        for table in (IndiAllSkyDbCameraTable, IndiAllSkyDbConfigTable, IndiAllSkyDbUserTable):
            table.query.delete()
        camera = IndiAllSkyDbCameraTable(
            name='camera', uuid='dark-views', driver='indi_simulator_ccd', friendlyName='Camera',
            latitude=1, longitude=1, elevation=1, nightSunAlt=-6, local=True, width=64, height=48, bits=16,
            minGain=0, maxGain=300, minExposure=0.001, maxExposure=60, minBinning=1, maxBinning=2,
            data={'camera_capabilities': capabilities.to_dict()},
        )
        entry = IndiAllSkyDbConfigTable(data=config, level='1', note='dark views')
        db.session.add_all([camera, entry, IndiAllSkyDbUserTable(
            username='admin', password=argon2.hash('AdminPassword123!'), email='admin@example.org',
            name='Admin', active=True, admin=True, staff=True,
        )])
        db.session.commit()
        db.session.add(IndiAllSkyDbStateTable(key='CONFIG_ID', value=str(entry.id), createDate=datetime.now()))
        db.session.commit()

        client = flask_app.test_client()
        client.post('/indi-allsky/login', json={
            'USERNAME': 'admin', 'PASSWORD': 'AdminPassword123!', 'NEXT': '',
        })
        yield DarkPage(client, camera.id, entry)


class DarkPage:
    def __init__(self, client, camera_id, entry):
        self.client = client
        self.camera_id = camera_id
        self.entry = entry

    def configure(self, **changes):
        config = copy.deepcopy(self.entry.data)
        for key, value in changes.items():
            if isinstance(value, dict):
                config[key].update(value)
            else:
                config[key] = value
        self.entry.data = config
        db.session.commit()

    def add_image(self, age, temp):
        date = datetime.now() - age
        db.session.add(IndiAllSkyDbImageTable(
            camera_id=self.camera_id, filename=f'{temp}.jpg', createDate=date, dayDate=date.date(),
            createDate_year=date.year, createDate_month=date.month, createDate_day=date.day,
            createDate_hour=date.hour, exposure=1, exp_elapsed=1, gain=0, binmode=1, temp=temp, night=True,
            adu=1, stable=True, moonmode=False, moonphase=1, sqm=1, stars=0, process_elapsed=1, data={},
        ))
        db.session.commit()

    def post(self, action, **data):
        response = self.client.post(URL + action, json=data)
        return response.status_code, response.get_json()

    def plan(self, **changes):
        return self.post('plan', **{
            'camera_id': self.camera_id, 'strategy': 'rebuild', 'quality': 'balanced', 'frame_count': 3,
            'exposure_delay': 0, 'exposure_max': 15, 'exposure_step': 5, 'temperature_range': 5, **changes,
        })

    def start(self, plan, **changes):
        return self.post('start', **{
            'camera_id': self.camera_id, 'strategy': plan['strategy'], 'quality': 'balanced',
            'method': 'sigmaclip', 'frame_count': 3, 'exposure_delay': 0, 'exposure_max': 15,
            'exposure_step': 5, 'temperature_range': 5, 'config_signature': plan['config_signature'],
            'camera_covered': True, 'groups': plan['groups'], **changes,
        })


def _exposures(plan):
    return {exposure for group in plan['groups'] for exposure in group['exposures']}


def test_recommended_plan_with_a_fractional_maximum_can_be_started(dark_page):
    dark_page.configure(CCD_EXPOSURE_MAX=7.5)
    page = dark_page.client.get('/indi-allsky/darks').get_data(as_text=True)
    field = page[page.index('id="dark-exposure-max"'):].split('>')[0]
    assert 'step="any"' in field

    status, plan = dark_page.plan(exposure_max=7.5)
    assert status == 200, plan
    assert _exposures(plan) == {8, 3, 1}
    status, started = dark_page.start(plan, exposure_max=7.5)
    assert status == 200, started
    assert IndiAllSkyDbTaskQueueTable.query.filter_by(id=started['task_id']).one().state == TaskQueueState.MANUAL


def test_recommended_plan_with_a_maximum_below_a_second_can_be_started(dark_page):
    dark_page.configure(CCD_EXPOSURE_MAX=0.5)
    page = dark_page.client.get('/indi-allsky/darks').get_data(as_text=True)
    field = page[page.index('id="dark-exposure-max"'):].split('>')[0]
    assert 'min="1" max="1.0"' in field
    assert 'value="1.0"' in field
    assert '1 seconds' not in re.sub('<[^>]*>', '', page)

    status, plan = dark_page.plan(exposure_max=1)
    assert status == 200, plan
    assert _exposures(plan) == {1}
    status, started = dark_page.start(plan, exposure_max=1)
    assert status == 200, started


def test_camera_sqm_exposure_above_the_maximum_can_be_started(dark_page):
    dark_page.configure(CAMERA_SQM={'ENABLE': True, 'EXPOSURE': 45, 'GAIN': 100, 'BINNING': 1})
    status, plan = dark_page.plan()
    assert status == 200, plan
    assert max(_exposures(plan)) == 45
    status, started = dark_page.start(plan)
    assert status == 200, started


def test_exposure_below_a_second_is_refused_before_capture(dark_page):
    status, plan = dark_page.plan(strategy='custom')
    assert status == 200, plan
    groups = [dict(plan['groups'][0], exposures=[0.5])]
    status, answer = dark_page.start(plan, strategy='custom', groups=groups)
    assert status == 400
    assert 'whole seconds' in answer['error']
    assert IndiAllSkyDbTaskQueueTable.query.count() == 0


@pytest.mark.parametrize('images, accepted', (
    ([(timedelta(minutes=2), 20.0)], True),
    ([(timedelta(hours=9), 20.0)], True),  # normal capture was paused or it is still daytime
    ([(timedelta(hours=9), 20.0), (timedelta(minutes=2), -273.15)], False),
    ([(timedelta(hours=9), -273.15)], False),
    ([], False),
))
def test_temperature_series_needs_a_sensor_but_no_recent_image(dark_page, images, accepted):
    for age, temp in images:
        dark_page.add_image(age, temp)
    series = {
        'strategy': 'custom', 'capture_mode': 'temperature_series',
        'temperature_delta': 2, 'temperature_target': 10,
    }
    status, plan = dark_page.plan(**series)
    if not accepted:
        assert status == 400
        assert 'temperature reading' in plan['error']
        return
    assert status == 200, plan
    assert plan['analysis']['temperature_series_available'] is True
    status, started = dark_page.start(plan, **series)
    assert status == 200, started


def test_started_deletion_answers_a_late_cancellation_with_a_conflict(dark_page):
    status, started = dark_page.start(dark_page.plan()[1])
    task = IndiAllSkyDbTaskQueueTable.query.filter_by(id=started['task_id']).one()
    task.state = TaskQueueState.RUNNING
    task.data = {**task.data, 'operation': 'flush', 'status': 'running'}
    db.session.commit()
    dark_automation.begin_removal(db, IndiAllSkyDbStateTable, task)
    status, answer = dark_page.post(f'cancel/{task.id}')
    assert status == 409
    assert 'can no longer be cancelled' in answer['error']


def test_waiting_run_can_be_cancelled(dark_page):
    status, started = dark_page.start(dark_page.plan()[1])
    status, answer = dark_page.post(f"cancel/{started['task_id']}")
    assert status == 200
    assert answer['status'] in ('cancelled', 'cancel_requested')
    status, second = dark_page.start(dark_page.plan()[1])
    assert status == (200 if answer['status'] == 'cancelled' else 409), second


def _add_master_set(camera_id, gain):
    ids = {}
    for key, table in (('dark_ids', IndiAllSkyDbDarkFrameTable), ('bpm_ids', IndiAllSkyDbBadPixelMapTable)):
        frame = table(
            camera_id=camera_id, filename=f'{key}-{camera_id}-{gain}.fit', createDate=datetime(2026, 1, 1),
            bitdepth=16, exposure=1, gain=gain, binmode=1, temp=20.0, width=64, height=48, active=True, data={},
        )
        db.session.add(frame)
        db.session.flush()
        frame.getFilesystemPath().write_bytes(b'data')
        ids[key] = [frame.id]
    db.session.commit()
    return ids


def test_master_set_is_deactivated_with_its_map_and_activated_again(dark_page):
    selection = _add_master_set(dark_page.camera_id, 100)
    selections = [{'camera_id': dark_page.camera_id, 'selection': {'dark_ids': selection['dark_ids']}}]
    request = {'page_camera_id': dark_page.camera_id, 'label': 'one set', 'selections': selections}

    for active in (False, True):
        status, preview = dark_page.post('eligibility', mode='preview', active=active, **request)
        assert status == 200, preview
        assert (preview['dark_frames'], preview['bad_pixel_maps'], preview['unchanged_entry_count']) == (1, 1, 0)
        assert preview['selections'][0]['selection'] == selection
        assert preview['coverage_impact']['level'] == ('safe' if active else 'danger')
        apply = {'mode': 'apply', 'active': active, 'selections': preview['selections']}
        assert dark_page.post('eligibility', selection_signature='outdated', **apply)[0] == 409
        assert dark_page.post('eligibility', selection_signature=preview['selection_signature'], **apply)[0] == 200
        for table in (IndiAllSkyDbDarkFrameTable, IndiAllSkyDbBadPixelMapTable):
            assert [frame.active for frame in table.query.filter_by(camera_id=dark_page.camera_id)] == [active]


def test_deletion_is_queued_only_for_the_previewed_files(dark_page):
    selection = _add_master_set(dark_page.camera_id, 100)
    selections = [{'camera_id': dark_page.camera_id, 'selection': selection}]
    status, preview = dark_page.post(
        'flush', mode='preview', page_camera_id=dark_page.camera_id, label='one set', selections=selections,
    )
    assert status == 200, preview
    assert (preview['dark_frames'], preview['bad_pixel_maps'], preview['size']) == (1, 1, '8 B')
    assert preview['coverage_impact']['level'] == 'danger'

    remove = {'mode': 'remove', 'selections': preview['selections'], 'confirmation': 'DELETE'}
    assert dark_page.post('flush', selection_signature='outdated', **remove)[0] == 409
    remove['selection_signature'] = preview['selection_signature']
    assert dark_page.post('flush', **{**remove, 'confirmation': 'delete'})[0] == 400
    assert IndiAllSkyDbTaskQueueTable.query.count() == 0
    status, started = dark_page.post('flush', **remove)
    assert status == 200, started
    task = IndiAllSkyDbTaskQueueTable.query.filter_by(id=started['task_id']).one()
    assert task.data['removal_batches'] == preview['selections']


def test_selection_of_another_camera_does_not_change_the_coverage_shown(dark_page):
    selection = _add_master_set(dark_page.camera_id, 100)
    selections = [{'camera_id': dark_page.camera_id, 'selection': selection}]
    for action, options in (('flush', {}), ('eligibility', {'active': False})):
        status, preview = dark_page.post(
            action, mode='preview', page_camera_id=dark_page.camera_id + 1, selections=selections, **options,
        )
        assert status == 200, preview
        assert preview['coverage_impact']['level'] == 'other_camera'
        status, answer = dark_page.post(action, mode='preview', **options)
        assert (status, answer['error']) == (400, 'Select at least one library item.')


@pytest.mark.parametrize('action', ('plan', 'start', 'flush', 'eligibility'))
@pytest.mark.parametrize('payload', (['x'], 'text', 123, True, None))
def test_request_that_is_not_an_object_is_refused(dark_page, action, payload):
    response = dark_page.client.post(URL + action, json=payload)
    assert response.status_code == 400
    assert response.get_json()['error']
