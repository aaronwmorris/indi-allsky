from contextlib import nullcontext
from datetime import datetime
from multiprocessing import Array
import os
from pathlib import Path
import queue
import sys
from types import ModuleType, SimpleNamespace

os.environ.setdefault(
    'INDI_ALLSKY_FLASK_CONFIG',
    str(Path(__file__).resolve().parents[1] / 'flask.json_template'),
)

if 'PyIndi' not in sys.modules:
    try:
        import PyIndi  # noqa: F401
    except ImportError:
        fake_pyindi = ModuleType('PyIndi')
        fake_pyindi.BaseClient = type('BaseClient', (), {})
        sys.modules['PyIndi'] = fake_pyindi

from indi_allsky import constants
from indi_allsky import capture


class _StopLoop(Exception):
    pass


def _make_worker(monkeypatch, config, states):
    monkeypatch.setattr(capture, 'app', SimpleNamespace(app_context=nullcontext))

    worker = object.__new__(capture.CaptureWorker)
    worker.config = config
    worker.health = capture.CaptureHealth()
    worker.deadline = capture.ExposureDeadline(300)
    worker.activity = capture.WorkerActivity(config, 'capture')
    worker.capture_q = queue.Queue()
    worker.night_av = Array('i', [0, 0])
    worker.night = states[0][0]
    worker.moonmode = states[0][1]
    worker._shutdown = False
    worker.generate_timelapse_flag = True
    worker.reconfigure_camera = False
    worker.camera_id = 1
    worker.exposure_timeout = 300
    worker.periodic_tasks_time = float('inf')
    worker.update_time_offset = None
    worker.sqm_tasks_time = float('inf')
    worker.sqm_camera_enable = False
    worker.sqm_camera_enable_day = False
    worker.focus_mode = False
    worker.image_q = queue.Queue()
    worker.image_queue_min = 0
    worker.add_period_delay = 0.0
    worker.capture_pre_hook = lambda: None

    status_calls = []
    worker._miscDb = SimpleNamespace(
        setState=lambda key, value: status_calls.append((key, value)),
    )

    worker.indiclient = SimpleNamespace(
        disconnected=False,
        ccd_removed=False,
        disableCcdCooler=lambda: None,
        enableCcdCooler=lambda: None,
        setCcdTemperature=lambda *_args, **_kwargs: None,
        configureCcdDevice=lambda *_args, **_kwargs: None,
        disconnectServer=lambda: None,
        getCcdExposureStatus=lambda: (True, 'Idle'),
    )

    worker._dateCalcs = SimpleNamespace(
        getNextDayNightTransition=lambda: datetime(2030, 1, 1, 0, 0, 0),
        getDayDate=lambda: datetime(2030, 1, 1).date(),
    )

    worker._initialize = lambda: None
    worker._restoreDarkCaptureGeometry = lambda **_kwargs: None
    worker.camera_ready = SimpleNamespace(set=lambda: None)
    worker._pre_run_tasks = lambda: worker._miscDb.setState('STATUS', constants.STATUS_RUNNING)
    worker.getCcdTemperature = lambda: None
    worker.getTelescopeRaDec = lambda: None
    worker.getGpsPosition = lambda: None
    worker._expireData = lambda *_args, **_kwargs: None
    worker._generateNightKeogram = lambda *_args, **_kwargs: None
    worker._generateNightTimelapse = lambda *_args, **_kwargs: None
    worker._uploadAllskyEndOfNight = lambda *_args, **_kwargs: None
    worker._generateDayKeogram = lambda *_args, **_kwargs: None
    worker._generateDayTimelapse = lambda *_args, **_kwargs: None
    worker.shoot = lambda *_args, **_kwargs: None
    worker._expUtils = SimpleNamespace(
        EXPOSURE_CURRENT=1.0,
        EXPOSURE_NEXT=1.0,
        GAIN_NEXT=0,
        GAIN_MIN_NIGHT=0,
        GAIN_MAX_NIGHT=100,
        GAIN_MIN_MOONMODE=0,
        GAIN_MAX_MOONMODE=100,
        GAIN_MIN_DAY=0,
        GAIN_MAX_DAY=100,
        BINNING_NEXT=1,
        BINNING_NIGHT=1,
        BINNING_MOONMODE=1,
        BINNING_DAY=1,
    )

    return worker, status_calls


def test_daytime_disabled_updates_night_av_and_resets_status(monkeypatch):
    # Sequence: initial night, then sunrise (day), still day, then dusk (night)
    states = [
        (True, True),
        (False, False),
        (False, False),
        (True, False),
    ]
    config = {
        'DAYTIME_CAPTURE': False,
        'DAYTIME_CAPTURE_SAVE': False,
        'CAPTURE_PAUSE': False,
        'INDI_CONFIG_DEFAULTS': {},
        'CAMERA_INTERFACE': 'indi',
        'EXPOSURE_PERIOD': 15.0,
        'EXPOSURE_PERIOD_DAY': 15.0,
    }
    worker, status_calls = _make_worker(monkeypatch, config, states)

    state_iter = iter(states[1:])
    transition_calls = []

    def fake_detect_night():
        try:
            worker.night, worker.moonmode = next(state_iter)
        except StopIteration:
            raise _StopLoop()

    # detectNight is called once before loop, then once per loop iteration
    detect_calls = [0]

    def detect_night_wrapper():
        detect_calls[0] += 1
        if detect_calls[0] == 1:
            worker.night, worker.moonmode = states[0]
        else:
            fake_detect_night()

    worker.detectNight = detect_night_wrapper

    orig_next_transition = worker._dateCalcs.getNextDayNightTransition

    def tracked_transition():
        transition_calls.append((worker.night, worker.night_av[constants.NIGHT_NIGHT]))
        return orig_next_transition()

    worker._dateCalcs.getNextDayNightTransition = tracked_transition

    monkeypatch.setattr(capture.time, 'sleep', lambda *_args, **_kwargs: None)

    # Advance slowly enough for at least one inner-loop iteration so reconfigureCcd() runs
    now = [1000.0]

    def fake_time():
        now[0] += 4.0
        return now[0]

    monkeypatch.setattr(capture.time, 'time', fake_time)
    monkeypatch.setattr(capture.time, 'monotonic', fake_time)

    # After dusk reconfiguration runs, stop on the next detectNight()
    try:
        worker.saferun()
    except _StopLoop:
        pass

    # Night -> Day transition should have updated night_av to 0 during daytime sleep
    # and Day -> Night transition should have updated night_av back to 1 in reconfigureCcd.
    assert worker.night_av[constants.NIGHT_NIGHT] == 1
    assert worker.night_av[constants.NIGHT_MOONMODE] == 0

    # Transition check: initial (1), sunrise (1), dusk (1); NOT repeated on second day iteration
    assert len(transition_calls) == 3

    statuses = [val for key, val in status_calls if key == 'STATUS']
    assert statuses == [
        constants.STATUS_RUNNING,   # _pre_run_tasks
        constants.STATUS_SLEEPING,  # first day iteration
        constants.STATUS_SLEEPING,  # second day iteration
        constants.STATUS_RUNNING,   # dusk resumed night capture
    ]


def test_daytime_disabled_night_to_day_sets_night_av_zero(monkeypatch):
    states = [
        (True, True),   # startup at night
        (False, False), # sunrise
    ]
    config = {
        'DAYTIME_CAPTURE': False,
        'DAYTIME_CAPTURE_SAVE': False,
        'CAPTURE_PAUSE': False,
        'INDI_CONFIG_DEFAULTS': {},
        'CAMERA_INTERFACE': 'indi',
        'EXPOSURE_PERIOD': 15.0,
        'EXPOSURE_PERIOD_DAY': 15.0,
    }
    worker, status_calls = _make_worker(monkeypatch, config, states)

    detect_calls = [0]

    def detect_night_wrapper():
        detect_calls[0] += 1
        if detect_calls[0] == 1:
            worker.night, worker.moonmode = states[0]
        elif detect_calls[0] == 2:
            worker.night, worker.moonmode = states[1]
        else:
            raise _StopLoop()

    worker.detectNight = detect_night_wrapper
    monkeypatch.setattr(capture.time, 'sleep', lambda *_args, **_kwargs: None)

    try:
        worker.saferun()
    except _StopLoop:
        pass

    assert worker.night_av[constants.NIGHT_NIGHT] == 0
    assert worker.night_av[constants.NIGHT_MOONMODE] == 0
    statuses = [val for key, val in status_calls if key == 'STATUS']
    assert statuses == [constants.STATUS_RUNNING, constants.STATUS_SLEEPING]


def test_capture_pause_resumes_running_status(monkeypatch):
    states = [(True, False)]
    config = {
        'DAYTIME_CAPTURE': True,
        'CAPTURE_PAUSE': True,
        'INDI_CONFIG_DEFAULTS': {},
        'CAMERA_INTERFACE': 'indi',
        'EXPOSURE_PERIOD': 15.0,
        'EXPOSURE_PERIOD_DAY': 15.0,
    }
    worker, status_calls = _make_worker(monkeypatch, config, states)

    detect_calls = [0]

    def detect_night_wrapper():
        detect_calls[0] += 1
        worker.night, worker.moonmode = (True, False)
        if detect_calls[0] == 3:
            config['CAPTURE_PAUSE'] = False
        elif detect_calls[0] >= 4:
            raise _StopLoop()

    worker.detectNight = detect_night_wrapper
    monkeypatch.setattr(capture.time, 'sleep', lambda *_args, **_kwargs: None)

    now = [1000.0]

    def fake_time():
        now[0] += 12.0
        return now[0]

    monkeypatch.setattr(capture.time, 'time', fake_time)
    monkeypatch.setattr(capture.time, 'monotonic', fake_time)

    try:
        worker.saferun()
    except _StopLoop:
        pass

    statuses = [val for key, val in status_calls if key == 'STATUS']
    assert statuses == [
        constants.STATUS_RUNNING,  # _pre_run_tasks
        constants.STATUS_PAUSED,   # paused iteration
        constants.STATUS_RUNNING,  # unpaused iteration
    ]
