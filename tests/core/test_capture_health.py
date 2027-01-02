import ast
from contextlib import nullcontext
from datetime import datetime
import json
import logging
from multiprocessing import Array
from pathlib import Path
from queue import Queue
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from indi_allsky.capture_health import CameraImageQueue, CaptureHealth, ExposureDeadline, RestartDelay
from indi_allsky import constants


@pytest.mark.parametrize(('server_lost', 'status'), [
    (True, constants.STATUS_NOINDISERVER), (False, constants.STATUS_NOCAMERA),
])
def test_worker_reports_device_loss_before_exiting(server_lost, status):
    # Run the actual capture loop without loading camera drivers on the test host.
    path = Path(__file__).resolve().parents[2] / 'indi_allsky/capture.py'
    klass = next(n for n in ast.parse(path.read_text()).body if isinstance(n, ast.ClassDef) and n.name == 'CaptureWorker')
    loop = next(n for n in klass.body if isinstance(n, ast.FunctionDef) and n.name == 'saferun')
    scope = dict(constants=constants, datetime=datetime, app=SimpleNamespace(app_context=nullcontext),
                 time=SimpleNamespace(time=lambda: 1000, monotonic=lambda: 1000), logger=logging.getLogger('indi_allsky'))
    exec(compile(ast.Module(body=[loop], type_ignores=[]), str(path), 'exec'), scope)
    worker = Mock(night=True, moonmode=False, night_av=Array('i', 2), health=CaptureHealth())
    worker.indiclient.disconnected = server_lost
    worker.indiclient.ccd_removed = not server_lost
    worker._dateCalcs.getNextDayNightTransition.return_value = datetime.fromtimestamp(2000)
    scope['saferun'](worker)
    worker._miscDb.setState.assert_called_once_with('STATUS', status)
    worker.capture_q.get.assert_not_called()


def test_deadline_requires_a_real_frame_and_a_ready_driver():
    d = ExposureDeadline(60)
    assert d.poll(999_999, True, 0) == 'ready'  # idle schedules create no deadline
    d.start(100, 180, 4)
    assert d.poll(275, True, 4) == 'wait'  # READY can arrive before the BLOB
    assert d.poll(278, False, 5) == 'wait'
    assert d.poll(280, True, 5) == 'ready'
    assert d.poll(1_000_000, True, 5) == 'ready'


def test_abort_retry_then_reconnect_without_faking_ready():
    d = ExposureDeadline(60)
    d.start(100, 10, 4)
    assert d.poll(161, False, 4) == 'abort'
    assert d.poll(168, False, 4) == 'wait'
    assert d.poll(170, True, 4) == 'retry'
    d.start(180, 10, 4)
    assert d.poll(181, True, 4, failed=True) == 'abort'
    assert d.poll(182, False, 4) == 'wait'
    assert d.poll(197, False, 4) == 'reconnect'


def test_planned_stop_drains_its_request_and_never_reports_failure():
    d = ExposureDeadline(60)
    assert d.poll(10, False, 4, stopping=True) == 'stop'
    d.start(100, 10, 4)
    assert d.poll(110, False, 4, stopping=True) == 'wait'
    assert d.poll(120, True, 5, stopping=True) == 'stop'
    assert d.poll(161, False, 4, stopping=True) == 'stop_abort'
    assert not d.aborting and d.failures == 0


def test_reconnect_only_times_a_previously_owned_busy_exposure():
    d = ExposureDeadline(60)
    assert d.poll(100, False, 4) == d.poll(1000, False, 4) == 'wait'
    assert d.poll(1010, False, 4, unfinished=True) == 'wait'
    assert d.poll(1069, False, 4, unfinished=True) == 'wait'
    assert d.poll(1070, False, 4, unfinished=True) == 'reconnect'
    assert d.poll(1071, False, 4, unfinished=True, stopping=True) == 'stop_abort'
    assert d.poll(1072, True, 4, unfinished=True) == 'ready'
    assert d.previous_until is None


def test_queue_records_only_nonempty_capture_files(tmp_path):
    q, health = Queue(), CaptureHealth()
    proxy = CameraImageQueue(q, health)
    path = tmp_path / 'raw.jpg'
    proxy.put({'filename': str(path)})
    path.touch()
    proxy.put({'filename': str(path)})
    path.write_bytes(b'frame')
    proxy.put({'filename': str(path)})
    assert q.qsize() == 3 and health.frames.value == 1
    assert health.status(None)['raw_received'] is not None


def test_health_detects_frozen_worker_and_continued_rejections(monkeypatch):
    # capture_stage stamps its own heartbeat. Use the same clock as stalled(),
    # even when the host running the test booted only a few seconds ago.
    tick = 100
    monkeypatch.setattr('indi_allsky.capture_health.time', SimpleNamespace(monotonic=lambda: tick))
    health = CaptureHealth()
    health.capture_stage('idle')
    health.image_pulse.value = 200
    assert health.stalled(580, 330) == 'capture'
    tick = 580
    health.capture_stage('idle')
    assert health.stalled(590, 330) is None
    assert health.stalled(591, 330) == 'image'

    tick = 591
    health.image_pulse.value = tick
    for now in (201, 350, 440, tick):
        health.publication_result(False, now, 390)
    assert health.stalled(tick, 330) == 'image'
    health.capture_stage('paused')
    assert health.pulse.value == tick
    assert health.stalled(tick, 330) is None
    # Pausing exempts the frame requirement, but a missing heartbeat still matters.
    assert health.stalled(tick + 391, 330) == 'capture'
    health.capture_stage('idle')
    health.publication_result(True, tick, 390)
    assert health.stalled(tick, 330) is None
    for now in (592, 602, 1200):
        health.publication_result(False, now, 390)
    assert health.misses.value == 1  # a genuine scheduling gap


def test_exited_pid_is_throttled_once_and_good_progress_resets_backoff():
    policy = RestartDelay()
    assert policy.ready(None, 0, 0)
    first = SimpleNamespace(pid=7)
    assert not policy.ready(first, 100, 0)
    assert not policy.ready(first, 110, 0)
    assert policy.ready(first, 115, 0)
    second = SimpleNamespace(pid=8)
    assert not policy.ready(second, 120, 0)
    assert policy.ready(second, 150, 0)
    third = SimpleNamespace(pid=9)
    assert not policy.ready(third, 180, 5)
    assert policy.ready(third, 195, 5)
    assert policy.ready(None, 196, 5)


def test_supervisor_scopes_recovery_to_same_pid_and_ignores_planned_stop():
    path = Path(__file__).resolve().parents[2] / 'indi_allsky/allsky.py'
    cls = next(n for n in ast.parse(path.read_text()).body if isinstance(n, ast.ClassDef) and n.name == 'IndiAllSky')
    method = next(n for n in cls.body if getattr(n, 'name', None) == '_check_capture_health')
    tick = 1000
    scope = dict(time=SimpleNamespace(monotonic=lambda: tick, time=lambda: tick), json=json,
                 app=SimpleNamespace(app_context=nullcontext), logger=logging.getLogger('indi_allsky'))
    exec(compile(ast.Module(body=[method], type_ignores=[]), str(path), 'exec'), scope)
    poll = scope[method.name]
    worker = Mock(pid=11, name='image')
    service = SimpleNamespace(config={}, capture_health=CaptureHealth(), _shutdown=False, _reload=True,
                              pending_recovery=None, health_write_time=0, image_worker=worker,
                              recovery_history={'image': []}, _miscDb=Mock(),
                              _exit_service=Mock(side_effect=SystemExit(75)))
    service.capture_health.image_pulse.value = 100
    poll(service)
    worker.terminate.assert_not_called()
    service._reload = False
    poll(service)
    worker.terminate.assert_called_once()
    assert service.pending_recovery == ('image', 11, 1000)

    # A fresh worker arriving inside the grace period is never killed on
    # account of its predecessor's signal.
    service.image_worker = Mock(pid=12)
    service.capture_health.image_pulse.value = tick
    tick += 31
    poll(service)
    assert service.pending_recovery is None
    service._exit_service.assert_not_called()

    service.capture_health.image_pulse.value = 1
    poll(service)
    service.image_worker.terminate.assert_called_once()
    tick += 30
    with pytest.raises(SystemExit):
        poll(service)
    service._exit_service.assert_called_once_with(75)

    # Suppress a third recovery within an hour instead of cycling workers.
    service.image_worker = Mock(pid=13)
    poll(service)
    service.image_worker.terminate.assert_not_called()
