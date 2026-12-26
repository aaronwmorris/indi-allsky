"""Task control and cleanup of dark-library jobs against a real database."""

import os
import subprocess
import sys
import time
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from types import SimpleNamespace

import pytest

from indi_allsky import constants
from indi_allsky import dark_automation
from indi_allsky.flask import db
from indi_allsky.flask.models import IndiAllSkyDbBadPixelMapTable
from indi_allsky.flask.models import IndiAllSkyDbCameraTable
from indi_allsky.flask.models import IndiAllSkyDbConfigTable
from indi_allsky.flask.models import IndiAllSkyDbDarkFrameTable
from indi_allsky.flask.models import IndiAllSkyDbStateTable
from indi_allsky.flask.models import IndiAllSkyDbTaskQueueTable
from indi_allsky.flask.models import TaskQueueQueue
from indi_allsky.flask.models import TaskQueueState


MODELS = (IndiAllSkyDbDarkFrameTable, IndiAllSkyDbBadPixelMapTable)


def _utc(minutes_ago=0):
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).isoformat()


@pytest.fixture
def database(app):
    tables = (
        IndiAllSkyDbTaskQueueTable,
        IndiAllSkyDbDarkFrameTable,
        IndiAllSkyDbBadPixelMapTable,
        IndiAllSkyDbConfigTable,
        IndiAllSkyDbCameraTable,
    )

    def clear():
        db.session.rollback()
        for table in tables:
            db.session.query(table).delete()
        db.session.query(IndiAllSkyDbStateTable).filter(
            IndiAllSkyDbStateTable.key.in_(('DARK_CANCEL_TASK', 'DARK_REMOVAL_TASK', 'WATCHDOG'))
        ).delete(synchronize_session=False)
        db.session.commit()

    clear()
    yield app
    clear()


@pytest.fixture
def new_task(database):
    def create(state=TaskQueueState.MANUAL, created_minutes_ago=0, **data):
        task = IndiAllSkyDbTaskQueueTable(
            queue=TaskQueueQueue.MAIN,
            state=state,
            data={
                'action': 'dark_automation',
                'status': 'queued',
                'created_utc': _utc(created_minutes_ago),
                **data,
            },
        )
        db.session.add(task)
        db.session.commit()
        return task
    return create


@pytest.fixture
def library(database, tmp_path):
    """Create library entries with real files in the darks folder."""
    camera = IndiAllSkyDbCameraTable(name='Dark task camera', uuid='dark-task-camera')
    db.session.add(camera)
    db.session.commit()
    darks_dir = tmp_path.joinpath('darks')
    darks_dir.mkdir()

    def add_pair(name, group_id='group-1', active=True, state='active', task_id=1, temperature=10.0):
        entries = []
        for model, prefix in zip(MODELS, ('dark', 'bpm')):
            path = darks_dir.joinpath('{0:s}_{1:s}.fit'.format(prefix, name))
            path.write_bytes(b'master')
            entry = model(
                filename=str(path), camera_id=camera.id, active=active, bitdepth=16,
                exposure=5.0, gain=100.0, binmode=1, temp=temperature, width=100, height=50,
                data={'dark_automation': {
                    'generation_id': 'generation', 'task_id': task_id, 'group_id': group_id,
                    'eligibility': {'state': state},
                }},
            )
            db.session.add(entry)
            entries.append(entry)
        db.session.commit()
        return entries

    return SimpleNamespace(camera=camera, darks_dir=darks_dir, add_pair=add_pair)


def _files(library):
    return sorted(path.name for path in library.darks_dir.iterdir())


def _cancel(task):
    return dark_automation.request_task_cancel(
        db, IndiAllSkyDbTaskQueueTable, IndiAllSkyDbStateTable, TaskQueueState, task.id,
    )


def _cancelled(task):
    return dark_automation.task_cancel_requested(db, IndiAllSkyDbStateTable, task)


# A finished library must survive every automatic cleanup.

def test_cleanup_after_a_run_keeps_equal_masters_of_different_groups(library):
    # Day and night can need the same gain, exposure and binning.
    library.add_pair('night', group_id='night')
    library.add_pair('day', group_id='day')

    result = dark_automation.cleanup_interrupted_capture_artifacts(
        db, MODELS, library.darks_dir, task_ids=(1,),
    )

    assert (result['database_rows'], result['files'], result['warnings']) == (0, 0, [])
    assert len(_files(library)) == 4
    assert [model.query.count() for model in MODELS] == [2, 2]


def test_startup_cleanup_keeps_library_when_files_or_entries_are_missing(library, tmp_path):
    dark, _bpm = library.add_pair('offline')
    os.unlink(dark.filename)
    library.darks_dir.joinpath('dark_automation_restored_backup.fit').write_bytes(b'master')

    result = dark_automation.cleanup_interrupted_capture_artifacts(
        db, MODELS, library.darks_dir, temp_root=tmp_path,
    )

    assert (result['database_rows'], result['files']) == (0, 0)
    assert _files(library) == ['bpm_offline.fit', 'dark_automation_restored_backup.fit']
    assert [model.query.count() for model in MODELS] == [1, 1]


def test_startup_cleanup_does_nothing_while_the_storage_is_not_mounted(library, tmp_path):
    library.add_pair('staged', active=False, state='staged')

    result = dark_automation.cleanup_interrupted_capture_artifacts(
        db, MODELS, tmp_path.joinpath('not-mounted'), temp_root=tmp_path,
    )

    assert (result['database_rows'], result['files']) == (0, 0)
    assert [model.query.count() for model in MODELS] == [1, 1]


def test_cleanup_discards_only_pending_files_of_the_finished_task(library):
    for task_id in (1, 11):
        library.darks_dir.joinpath(
            dark_automation.pending_master_filename(task_id, 'dark_automation_x.fit')
        ).write_bytes(b'part')
    library.add_pair('interrupted', active=False, state='staged', task_id=1)
    library.add_pair('other', active=False, state='staged', task_id=11)

    result = dark_automation.cleanup_interrupted_capture_artifacts(
        db, MODELS, library.darks_dir, task_ids=(1,),
    )

    assert (result['database_rows'], result['files']) == (2, 3)
    assert _files(library) == ['.dark-automation-11-dark_automation_x.fit', 'bpm_other.fit', 'dark_other.fit']


# Cancelling

def test_cancelled_waiting_task_cannot_be_claimed_by_the_controller(new_task):
    task = new_task()

    assert _cancel(task) == dark_automation.CANCEL_RESULT_CANCELLED

    assert dark_automation.claim_task(
        db, IndiAllSkyDbTaskQueueTable, task.id, TaskQueueState.MANUAL, TaskQueueState.QUEUED,
    ) is False
    task = db.session.get(IndiAllSkyDbTaskQueueTable, task.id)
    assert task.state == TaskQueueState.EXPIRED
    assert task.data['status'] == 'cancelled'
    assert task.data['capture_restored'] is True


def test_cancellation_survives_a_simultaneous_progress_update(new_task):
    task = new_task(state=TaskQueueState.RUNNING, status='running')
    stale_data = dict(task.data)

    assert _cancel(task) == dark_automation.CANCEL_RESULT_REQUESTED
    task.data = {**stale_data, 'progress': {'phase': 'capturing'}}  # written by the running capture
    db.session.commit()

    assert _cancelled(task) is True
    status = dark_automation.task_public_status(task, cancel_requested=True)
    assert status['status'] == 'cancel_requested'
    assert status['message'] == dark_automation.CANCEL_REQUESTED_MESSAGE


def test_cancellation_does_not_reach_a_later_task_with_the_same_id(new_task):
    task = new_task(state=TaskQueueState.RUNNING, status='running', created_minutes_ago=5)
    _cancel(task)
    task_id = task.id
    db.session.delete(task)
    db.session.commit()

    later_task = new_task(state=TaskQueueState.RUNNING, status='running')
    later_task.id = task_id
    db.session.commit()

    assert _cancelled(later_task) is False


def test_cancelling_a_finished_task_reports_that_it_finished(new_task):
    task = new_task(state=TaskQueueState.SUCCESS, status='success')
    assert _cancel(task) == dark_automation.CANCEL_RESULT_FINISHED


def _deletion(library, new_task, **data):
    selection = dark_automation.select_camera_library_entries(MODELS, library.camera.id)
    return new_task(
        state=TaskQueueState.QUEUED,
        operation='flush',
        removal_batches=[{
            'camera_id': library.camera.id,
            'selection': selection['selection'],
            'selection_signature': selection['signature'],
        }],
        **data,
    )


def test_deletion_cancelled_at_the_last_moment_keeps_every_file(app, library, new_task, monkeypatch, tmp_path):
    library.add_pair('kept')
    task = _deletion(library, new_task)
    begin_removal = dark_automation.begin_removal

    def cancel_just_before(*args):
        assert _cancel(task) == dark_automation.CANCEL_RESULT_REQUESTED
        return begin_removal(*args)

    monkeypatch.setattr(dark_automation, 'begin_removal', cancel_just_before)

    assert dark_automation.run_task(app, task.id, tmp_path) == 'cancelled'
    assert _files(library) == ['bpm_kept.fit', 'dark_kept.fit']
    assert [model.query.count() for model in MODELS] == [1, 1]
    db.session.expire_all()
    data = db.session.get(IndiAllSkyDbTaskQueueTable, task.id).data
    assert 'no library file was deleted' in data['progress']['message']


def test_deletion_that_has_started_refuses_a_cancellation(app, library, new_task, monkeypatch, tmp_path):
    library.add_pair('removed')
    task = _deletion(library, new_task)
    answers = []
    flush = dark_automation.flush_library_batches

    def cancel_too_late(*args):
        answers.append(_cancel(task))
        return flush(*args)

    monkeypatch.setattr(dark_automation, 'flush_library_batches', cancel_too_late)

    assert dark_automation.run_task(app, task.id, tmp_path) == 'success'
    assert answers == [dark_automation.CANCEL_RESULT_TOO_LATE]
    assert _files(library) == []


# Waiting tasks do not depend on the time zone of the database.

@pytest.mark.parametrize('database_offset_hours', (-5, 0, 5))
def test_waiting_task_expires_by_its_own_creation_time(new_task, database_offset_hours):
    fresh = new_task(created_minutes_ago=1)
    old = new_task(created_minutes_ago=31)
    for task in (fresh, old):
        task.createDate = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(
            hours=database_offset_hours,
        )
    db.session.commit()

    assert dark_automation.queued_task_expired(fresh.data) is False
    assert dark_automation.queued_task_expired(old.data) is True


# A container saves its unchanged configuration again on every start.

def _saved_config(settings):
    entry = IndiAllSkyDbConfigTable(level='user', note='test', data=settings)
    db.session.add(entry)
    db.session.commit()
    return entry.id


def test_saved_copy_of_a_configuration_still_matches(database):
    settings = {'CCD_EXPOSURE_MAX': 15.0, 'FILETRANSFER': {'PASSWORD': '', 'PASSWORD_E': 'first'}}
    first = _saved_config(settings)
    copy = _saved_config({**settings, 'FILETRANSFER': {'PASSWORD': '', 'PASSWORD_E': 'second'}})
    changed = _saved_config({**settings, 'CCD_EXPOSURE_MAX': 20.0})

    assert dark_automation.configurations_match(first, copy) is True
    assert dark_automation.configurations_match(first, changed) is False
    assert dark_automation.configurations_match(first, changed + 1000) is False


def test_waiting_task_survives_a_restart_with_a_saved_copy(new_task):
    first = _saved_config({'CCD_EXPOSURE_MAX': 15.0})
    copy = _saved_config({'CCD_EXPOSURE_MAX': 15.0})
    changed = _saved_config({'CCD_EXPOSURE_MAX': 20.0})
    task = new_task(config_id=first)

    assert dark_automation.reject_task_for_config_drift(
        task, copy, settings_match=dark_automation.configurations_match,
    ) is False
    assert dark_automation.reject_task_for_config_drift(
        task, changed, settings_match=dark_automation.configurations_match,
    ) is True
    assert task.data['status'] == 'review_required'


# The capture process must never outlive its controller loop.

def _monitor(app, task, child, progress_path, **kwargs):
    return dark_automation._monitor_capture_child(
        app, task.id, child, progress_path,
        kwargs.pop('update_data', lambda **changes: None),
        (0, 1, 1, 1),
        kwargs.pop('stop_requested', lambda: False),
    )


@pytest.fixture
def capture_process():
    processes = []

    def start(code='import time; time.sleep(60)'):
        process = subprocess.Popen([sys.executable, '-c', code])
        processes.append(process)
        return process
    yield start
    for process in processes:
        if process.poll() is None:
            process.kill()
        process.wait()


def test_capture_process_is_stopped_when_monitoring_fails(database, new_task, capture_process, tmp_path):
    child = capture_process()

    def fail():
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        _monitor(database, new_task(), child, tmp_path.joinpath('none'), stop_requested=fail)
    assert child.poll() is not None


def test_short_database_failure_does_not_end_a_capture(database, new_task, capture_process, tmp_path, monkeypatch):
    child = capture_process('import time; time.sleep(1.5)')
    calls = []

    def update(**changes):
        calls.append(changes)
        if len(calls) == 1:
            raise RuntimeError('database is locked')

    return_code, _progress = _monitor(
        database, new_task(), child, tmp_path.joinpath('none'), update_data=update,
    )
    assert return_code == 0
    assert len(calls) > 1


def test_long_database_failure_stops_the_capture_process(database, new_task, capture_process, tmp_path, monkeypatch):
    child = capture_process()
    monkeypatch.setattr(dark_automation, 'DATABASE_RETRY_SECONDS', 0.5)

    def update(**changes):
        raise RuntimeError('database is gone')

    with pytest.raises(RuntimeError, match='database is gone'):
        _monitor(database, new_task(), child, tmp_path.joinpath('none'), update_data=update)
    assert child.poll() is not None


def test_service_status_stays_current_during_a_capture(database, new_task, capture_process, tmp_path):
    db.session.add(IndiAllSkyDbStateTable(key='WATCHDOG', value='1', encrypted=False))
    db.session.commit()

    _monitor(database, new_task(), capture_process('pass'), tmp_path.joinpath('none'))
    child = capture_process('import time; time.sleep(1)')
    _monitor(database, new_task(), child, tmp_path.joinpath('none'))

    db.session.expire_all()
    watchdog = db.session.get(IndiAllSkyDbStateTable, 'WATCHDOG').value
    assert abs(time.time() - int(watchdog)) < 60
    assert dark_automation.capture_controller_available(watchdog, constants.STATUS_RUNNING)


# Normal capture is reported as restored only when the camera works again.

@pytest.mark.parametrize('camera_ready,expected', (
    (True, 'normal capture has resumed'),
    (False, 'the camera is not ready for normal capture yet'),
))
def test_finished_task_tells_whether_the_camera_is_back(database, new_task, camera_ready, expected):
    task = new_task(state=TaskQueueState.SUCCESS, status='success')

    assert dark_automation.mark_pending_capture_restored(database, camera_ready=camera_ready) == 1

    db.session.expire_all()
    data = db.session.get(IndiAllSkyDbTaskQueueTable, task.id).data
    assert data['capture_restored'] is True
    assert expected in data['progress']['message']


def test_unexpected_end_of_a_task_is_recorded(database, new_task):
    task = new_task(state=TaskQueueState.RUNNING, status='running')

    assert dark_automation.fail_unfinished_task(database, task.id, 'out of memory') is True
    assert dark_automation.fail_unfinished_task(database, task.id, 'again') is False

    db.session.expire_all()
    task = db.session.get(IndiAllSkyDbTaskQueueTable, task.id)
    assert (task.state, task.data['status'], task.data['error']) == (
        TaskQueueState.FAILED, 'failed', 'out of memory',
    )


def test_failed_capture_reports_its_cause_instead_of_the_last_log_line():
    assert dark_automation._capture_error_summary(
        {'phase': 'failed', 'message': 'The camera cooler did not reach -10°C'}, 'Disconnected\n',
    ) == 'The camera cooler did not reach -10°C'
    assert dark_automation._capture_error_summary({'phase': 'capturing'}, 'ValueError: broken') == 'broken'


# A rebuild only replaces masters of its own temperature.

def _frame(temperature, group_id='', active=True):
    return SimpleNamespace(
        binmode=1, bitdepth=16, width=100, height=50, gain=100.0, exposure=5.0,
        temp=temperature, active=active, data={'dark_automation': {'group_id': group_id}},
    )


def test_warm_capture_does_not_retire_cold_masters():
    group = {'id': 'night', 'binning': 1, 'bit_depth': 16, 'width': 100, 'height': 50, 'temperature': -10.0}
    cold = _frame(-10.0)

    for new_temperature, retired in ((20.0, ()), (-9.0, (cold,)), (None, ())):
        _new, to_deactivate = dark_automation.activation_changes(
            dark_automation.STRATEGY_REBUILD, (_frame(new_temperature, 'night'),), (cold,), (group,), 5.0,
        )
        assert to_deactivate == retired


def test_progress_counts_replaced_masters_across_groups():
    progress = dark_automation._overall_progress(
        {'retired_master_files': 2, 'completed_master_sets': 1}, 1, 3, 2, 2, (), 4,
    )
    assert progress['retired_master_files'] == 6
