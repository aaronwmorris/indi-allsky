import json
import os
from pathlib import Path
import queue
import tempfile
import unittest
from unittest.mock import MagicMock

_TMP_FLASK_CFG = tempfile.NamedTemporaryFile('w', suffix='.json', delete=False)
json.dump(
    {
        'SECRET_KEY': 'test-secret',
        'SQLALCHEMY_DATABASE_URI': 'sqlite:///:memory:',
        'INDI_ALLSKY_DOCROOT': '/tmp',
        'MIGRATION_FOLDER': 'migrations',
    },
    _TMP_FLASK_CFG,
)
_TMP_FLASK_CFG.close()
os.environ.setdefault('INDI_ALLSKY_FLASK_CONFIG', _TMP_FLASK_CFG.name)

from indi_allsky.allsky import IndiAllSky, app  # noqa: E402
from indi_allsky.flask import db  # noqa: E402
from indi_allsky.flask.models import (  # noqa: E402
    IndiAllSkyDbTaskQueueTable,
    TaskQueueQueue,
    TaskQueueState,
)
from indi_allsky.video import VideoWorker  # noqa: E402


class TestVideoTaskQueue(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        with app.app_context():
            db.create_all()

    @classmethod
    def tearDownClass(cls):
        try:
            Path(_TMP_FLASK_CFG.name).unlink()
        except OSError:
            pass

    def setUp(self):
        with app.app_context():
            IndiAllSkyDbTaskQueueTable.query.delete()
            db.session.commit()

    def _make_daemon_stub(self):
        ia = IndiAllSky.__new__(IndiAllSky)
        ia.video_q = queue.Queue()
        ia.misc_q = queue.Queue()
        return ia

    def test_trigger_allsky_map_ping_deduplicates_and_routes_to_misc_q(self):
        ia = self._make_daemon_stub()

        with app.app_context():
            ia._triggerAllskyMapPing()
            ia._triggerAllskyMapPing()
            ia._triggerAllskyMapPing()

            rows = IndiAllSkyDbTaskQueueTable.query.all()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0].data['action'], 'sendAllskyMapPing')

            self.assertEqual(ia.misc_q.qsize(), 1)
            self.assertEqual(ia.video_q.qsize(), 0)

            # Once the queued task moves to RUNNING, a new ping may be queued.
            rows[0].setRunning()
            ia._triggerAllskyMapPing()
            self.assertEqual(IndiAllSkyDbTaskQueueTable.query.count(), 2)
            self.assertEqual(ia.misc_q.qsize(), 2)

    def test_deduplication_respects_distinct_kwargs(self):
        ia = self._make_daemon_stub()

        with app.app_context():
            ia._enqueueVideoTask('updateAuroraData', kwargs={'camera_id': 1}, target_queue=ia.misc_q)
            ia._enqueueVideoTask('updateAuroraData', kwargs={'camera_id': 1}, target_queue=ia.misc_q)
            ia._enqueueVideoTask('updateAuroraData', kwargs={'camera_id': 2}, target_queue=ia.misc_q)

            self.assertEqual(IndiAllSkyDbTaskQueueTable.query.count(), 2)
            self.assertEqual(ia.misc_q.qsize(), 2)

    def test_backup_database_routes_to_video_q_and_deduplicates(self):
        ia = self._make_daemon_stub()

        with app.app_context():
            ia._backupDatabase()
            ia._backupDatabase()

            self.assertEqual(IndiAllSkyDbTaskQueueTable.query.count(), 1)
            self.assertEqual(ia.video_q.qsize(), 1)
            self.assertEqual(ia.misc_q.qsize(), 0)

    def test_video_worker_misc_task_worker_processes_misc_q(self):
        misc_q = queue.Queue()
        worker = VideoWorker(1, {'IMAGE_FOLDER': '/tmp'}, queue.Queue(), queue.Queue(), queue.Queue(), [0, 0], [1], misc_q=misc_q)
        worker.processTask = MagicMock()

        misc_q.put({'task_id': 42})
        misc_q.put({'stop': True})
        worker._miscTaskWorker()

        worker.processTask.assert_called_once_with({'task_id': 42})

    def test_stale_misc_task_is_expired_and_reenqueued(self):
        from datetime import datetime, timedelta, timezone
        from indi_allsky.flask.models import TaskQueueState

        ia = self._make_daemon_stub()

        with app.app_context():
            first = ia._enqueueVideoTask('sendAllskyMapPing', target_queue=ia.misc_q)
            first.createDate = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=70)
            db.session.commit()

            second = ia._triggerAllskyMapPing()
            self.assertIsNotNone(second)
            db.session.refresh(first)
            self.assertEqual(first.state, TaskQueueState.EXPIRED)
            self.assertEqual(second.state, TaskQueueState.QUEUED)
            self.assertEqual(ia.misc_q.qsize(), 2)


    def _make_video_worker(self):
        return VideoWorker(
            1,
            {'IMAGE_FOLDER': '/tmp'},
            queue.Queue(),
            queue.Queue(),
            queue.Queue(),
            [0, 0],
            [1],
            misc_q=queue.Queue(),
        )

    def _create_video_task(self, action, kwargs=None):
        task = IndiAllSkyDbTaskQueueTable(
            queue=TaskQueueQueue.VIDEO,
            state=TaskQueueState.QUEUED,
            data={'action': action, 'kwargs': kwargs or {}},
        )
        db.session.add(task)
        db.session.commit()
        return task

    def test_video_worker_fails_task_without_action(self):
        worker = self._make_video_worker()
        task = IndiAllSkyDbTaskQueueTable(
            queue=TaskQueueQueue.VIDEO,
            state=TaskQueueState.QUEUED,
            data={'kwargs': {}},
        )

        with app.app_context():
            db.session.add(task)
            db.session.commit()
            worker.processTask({'task_id': task.id})

            db.session.refresh(task)
            self.assertEqual(task.state, TaskQueueState.FAILED)
            self.assertEqual(task.result, 'Unknown action: None')

    def test_video_worker_fails_unknown_action(self):
        worker = self._make_video_worker()

        with app.app_context():
            task = self._create_video_task('missingVideoAction')
            worker.processTask({'task_id': task.id})

            db.session.refresh(task)
            self.assertEqual(task.state, TaskQueueState.FAILED)
            self.assertEqual(task.result, 'Unknown action: missingVideoAction')

    def test_video_worker_fails_invalid_task_data(self):
        worker = self._make_video_worker()

        with app.app_context():
            for invalid_data in (None, [], 'not a mapping'):
                task = IndiAllSkyDbTaskQueueTable(
                    queue=TaskQueueQueue.VIDEO,
                    state=TaskQueueState.QUEUED,
                    data=invalid_data,
                )
                db.session.add(task)
                db.session.commit()

                worker.processTask({'task_id': task.id})

                db.session.refresh(task)
                self.assertEqual(task.state, TaskQueueState.FAILED)
                self.assertEqual(
                    task.result,
                    'Invalid task data: expected an object',
                )

    def test_video_worker_fails_invalid_task_arguments(self):
        worker = self._make_video_worker()

        with app.app_context():
            for invalid_kwargs in (None, [], 'not a mapping'):
                task = IndiAllSkyDbTaskQueueTable(
                    queue=TaskQueueQueue.VIDEO,
                    state=TaskQueueState.QUEUED,
                    data={
                        'action': 'generateVideo',
                        'kwargs': invalid_kwargs,
                    },
                )
                db.session.add(task)
                db.session.commit()

                worker.processTask({'task_id': task.id})

                db.session.refresh(task)
                self.assertEqual(task.state, TaskQueueState.FAILED)
                self.assertEqual(
                    task.result,
                    'Invalid task arguments: expected an object',
                )

    def test_video_worker_fails_missing_required_arguments(self):
        worker = self._make_video_worker()

        with app.app_context():
            task = self._create_video_task('generateVideo', {'timespec': '20261225', 'night': True})
            worker.processTask({'task_id': task.id})

            db.session.refresh(task)
            self.assertEqual(task.state, TaskQueueState.FAILED)
            self.assertEqual(task.result, 'Missing required task arguments: camera_id')

    def test_video_worker_fails_invalid_argument_value(self):
        worker = self._make_video_worker()
        kwargs = {
            'image_id': 1,
            'camera_id': 1,
            'pre_seconds': 'invalid',
            'post_seconds': 60,
            'framerate': 25,
            'note': 'test',
        }

        with app.app_context():
            task = self._create_video_task('generateMiniVideo', kwargs)
            worker.processTask({'task_id': task.id})

            db.session.refresh(task)
            self.assertEqual(task.state, TaskQueueState.FAILED)
            self.assertEqual(task.result, 'Video task failed; check logs')

    def test_video_worker_fails_non_callable_action(self):
        worker = self._make_video_worker()
        worker.generateVideo = None

        with app.app_context():
            task = self._create_video_task('generateVideo')
            worker.processTask({'task_id': task.id})

            db.session.refresh(task)
            self.assertEqual(task.state, TaskQueueState.FAILED)
            self.assertEqual(task.result, 'Unknown action: generateVideo')

    def test_video_worker_rejects_callable_method_not_in_allowlist(self):
        worker = self._make_video_worker()
        worker.saferun = MagicMock()

        with app.app_context():
            task = self._create_video_task('saferun')
            worker.processTask({'task_id': task.id})

            db.session.refresh(task)
            self.assertEqual(task.state, TaskQueueState.FAILED)
            self.assertEqual(task.result, 'Unknown action: saferun')
            worker.saferun.assert_not_called()

    def test_video_worker_runs_allowlisted_action(self):
        worker = self._make_video_worker()
        worker.generateVideo = MagicMock()

        with app.app_context():
            kwargs = {'timespec': '20261225', 'night': True, 'camera_id': 1}
            task = self._create_video_task('generateVideo', kwargs)
            worker.processTask({'task_id': task.id})

            db.session.refresh(task)
            self.assertEqual(task.state, TaskQueueState.RUNNING)
            worker.generateVideo.assert_called_once_with(task, **kwargs)


if __name__ == '__main__':
    unittest.main()
