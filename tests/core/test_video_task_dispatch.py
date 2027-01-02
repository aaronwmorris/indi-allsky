from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from indi_allsky import video


@pytest.fixture
def dispatch(monkeypatch, tmp_path):
    model = MagicMock()
    logger = MagicMock()
    monkeypatch.setattr(video, 'IndiAllSkyDbTaskQueueTable', model)
    monkeypatch.setattr(video, 'TaskQueueState', SimpleNamespace(QUEUED='queued', FAILED='failed'))
    monkeypatch.setattr(video, 'TaskQueueQueue', SimpleNamespace(VIDEO='video'))
    monkeypatch.setattr(video, 'NoResultFound', LookupError)
    monkeypatch.setattr(video, 'logger', logger)

    task = model.query.filter.return_value.filter.return_value.filter.return_value.one.return_value
    task.id = 42
    worker = video.VideoWorker.__new__(video.VideoWorker)
    worker.config = {'IMAGE_FOLDER': str(tmp_path)}
    worker.activity = MagicMock()
    return worker, task, logger


@pytest.mark.parametrize(
    'action',
    [
        'expireData',
        'generateAsi676mcCalibration',
        'generateKeogramStarTrails',
        'generateMiniVideo',
        'generatePanoramaMiniVideo',
        'generatePanoramaVideo',
        'generateVideo',
        'updateAuroraData',
        'updateSmokeData',
        'uploadAllskyEndOfNight',
    ],
)
def test_missing_required_arguments_fail_before_running(dispatch, action):
    worker, task, _ = dispatch
    task.data = {'action': action, 'kwargs': {}}
    setattr(worker, action, MagicMock())

    worker.processTask({'task_id': task.id})

    task.setRunning.assert_not_called()
    task.setFailed.assert_called_once()
    assert 'Missing required task arguments' in task.setFailed.call_args.args[0]


@pytest.mark.parametrize('data', [None, [], {'action': 'generateVideo', 'kwargs': []}])
def test_invalid_task_data_fails_before_running(dispatch, data):
    worker, task, _ = dispatch
    task.data = data

    worker.processTask({'task_id': task.id})

    task.setRunning.assert_not_called()
    task.setFailed.assert_called_once()


def test_unknown_action_fails_before_running(dispatch):
    worker, task, _ = dispatch
    task.data = {'action': 'saferun'}

    worker.processTask({'task_id': task.id})

    task.setRunning.assert_not_called()
    task.setFailed.assert_called_once()


def test_missing_one_argument_identifies_it(dispatch):
    worker, task, _ = dispatch
    task.data = {'action': 'generateVideo', 'kwargs': {'timespec': '20261225', 'night': True}}
    worker.generateVideo = MagicMock()

    worker.processTask({'task_id': task.id})

    task.setRunning.assert_not_called()
    task.setFailed.assert_called_once_with('Missing required task arguments: camera_id')


def test_invalid_argument_value_fails_task(dispatch):
    worker, task, logger = dispatch
    task.data = {'action': 'generateVideo', 'kwargs': {'timespec': 'bad', 'night': True, 'camera_id': 1}}
    worker.generateVideo = MagicMock(side_effect=ValueError('bad argument'))

    worker.processTask({'task_id': task.id})

    task.setFailed.assert_called_once_with('Video task failed; check logs')
    logger.exception.assert_called_once()


@pytest.mark.parametrize(
    ('action', 'kwargs'),
    [
        ('generateVideo', {'timespec': '20261225', 'night': True, 'camera_id': 1}),
        ('generateMiniVideo', {
            'image_id': 1, 'camera_id': 1, 'pre_seconds': 60,
            'post_seconds': 60, 'framerate': 25, 'note': 'test',
        }),
        ('updateAuroraData', {'camera_id': 1}),
        ('updateSatelliteTleData', {}),
        ('systemHealthCheck', {}),
    ],
)
def test_valid_action_is_dispatched(dispatch, action, kwargs):
    worker, task, _ = dispatch
    task.data = {'action': action, 'kwargs': kwargs}
    action_method = MagicMock()
    setattr(worker, action, action_method)

    worker.processTask({'task_id': task.id})

    task.setRunning.assert_called_once()
    task.setFailed.assert_not_called()
    action_method.assert_called_once_with(task, **kwargs)
