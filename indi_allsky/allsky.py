import platform
import sys
import locale
import fcntl
#import errno
import os
import shutil
import time
import json
import io
import re
import psutil
from pathlib import Path
from datetime import datetime
from datetime import timedelta
from datetime import timezone
#from pprint import pformat
import signal
import ctypes
import logging

import queue
from multiprocessing import Queue
from multiprocessing import Array

from .version import __version__
from .version import __config_level__

from .config import IndiAllSkyConfig

from . import constants
from .capture_health import CaptureHealth, RestartDelay
from .archive_health import (ArchiveMonitor, ArchiveUnavailable, BLOCKED, DEFERRED, LOW, OK,
                             VIDEO_ACTIONS, image_dir, require_writable_archive, storage_errno)
from .storage_startup import retry_storage_start
from .sensor_health import SensorHealth
from . import dark_automation
from .capture_control import capture_worker_ready
from .capture_control import request_worker_stop

from .exceptions import TimeOutException
from .exceptions import ConfigSaveException

from .flask import create_app
from .flask import db
from .flask.miscDb import miscDb

from .flask.models import TaskQueueQueue
from .flask.models import TaskQueueState
from .flask.models import NotificationCategory

from .flask.models import IndiAllSkyDbCameraTable
from .flask.models import IndiAllSkyDbDarkFrameTable
from .flask.models import IndiAllSkyDbBadPixelMapTable
from .flask.models import IndiAllSkyDbImageTable
from .flask.models import IndiAllSkyDbVideoTable
from .flask.models import IndiAllSkyDbKeogramTable
from .flask.models import IndiAllSkyDbStarTrailsTable
from .flask.models import IndiAllSkyDbStarTrailsVideoTable
from .flask.models import IndiAllSkyDbPanoramaImageTable
from .flask.models import IndiAllSkyDbPanoramaVideoTable
from .flask.models import IndiAllSkyDbStateTable
from .flask.models import IndiAllSkyDbTaskQueueTable
from .flask.models import IndiAllSkyDbTleDataTable

from sqlalchemy import or_
from sqlalchemy.orm.exc import NoResultFound
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.sql.expression import false as sa_false


app = create_app()

logger = logging.getLogger('indi_allsky')


class IndiAllSky(object):

    periodic_tasks_offset = 300         # 5 minutes
    cleanup_tasks_offset = 43200        # 12 hours
    aurora_tasks_offset = 1800          # 30 minutes
    smoke_tasks_offset = 10800          # 3 hours
    sat_data_tasks_offset = 259200      # 3 days
    backup_tasks_offset = 3600          # 1 hour


    def __init__(self):
        self.name = 'Main'

        self.pid_lock = None

        with app.app_context():
            try:
                self._config_obj = IndiAllSkyConfig()
                #logger.info('Loaded config id: %d', self._config_obj.config_id)
            except NoResultFound:
                logger.error('No config file found, please import a config')
                sys.exit(1)

            self.config = self._config_obj.config


        self._miscDb = miscDb(self.config)


        if __config_level__ != self._config_obj.config_level:
            logger.error('indi-allsky version does not match config, please upgrade/reconfigure indi-allsky')

            with app.app_context():
                self._miscDb.addNotification(
                    NotificationCategory.STATE,
                    'config_version',
                    'WARNING: indi-allsky version does not match config, please upgrade indi-allsky',
                    expire=timedelta(hours=2),
                )

            sys.exit(1)


        with app.app_context():
            self._miscDb.setState('CONFIG_ID', self._config_obj.config_id)

        now_time = time.time()

        self.periodic_tasks_time = now_time + self.periodic_tasks_offset
        #self.periodic_tasks_time = now_time  # testing
        self.cleanup_tasks_time = now_time   # run asap
        self.aurora_tasks_time = now_time    # run asap
        self.smoke_tasks_time = now_time     # run asap
        # satellite tle task time based on persistent state and cache freshness


        with app.app_context():
            try:
                sat_next_attempt = int(self._miscDb.getState('SATELLITE_TLE_NEXT_ATTEMPT_TS'))
            except (NoResultFound, ValueError, TypeError):
                sat_next_attempt = 0

            if sat_next_attempt > now_time:
                self.sat_data_tasks_time = sat_next_attempt
            else:
                try:
                    sat_last_ts = int(self._miscDb.getState('SATELLITE_TLE_TS'))
                except (NoResultFound, ValueError, TypeError):
                    sat_last_ts = 0

                if not sat_last_ts:
                    latest_sat = IndiAllSkyDbTleDataTable.query\
                        .filter(IndiAllSkyDbTleDataTable.group == constants.SATELLITE_VISUAL)\
                        .order_by(IndiAllSkyDbTleDataTable.createDate.desc())\
                        .first()
                    if latest_sat and latest_sat.createDate:
                        sat_last_ts = int(latest_sat.createDate.timestamp())
                        self._miscDb.setState('SATELLITE_TLE_TS', sat_last_ts)

                if sat_last_ts and (sat_last_ts + self.sat_data_tasks_offset > now_time):
                    self.sat_data_tasks_time = sat_last_ts + self.sat_data_tasks_offset
                else:
                    self.sat_data_tasks_time = now_time  # run asap


        self.backup_tasks_time = now_time    # run asap
        self.allskymap_tasks_time = now_time  # run asap


        self.position_av = Array('f', [
            float(self.config['LOCATION_LATITUDE']),
            float(self.config['LOCATION_LONGITUDE']),
            float(self.config.get('LOCATION_ELEVATION', 300)),
            0.0,  # Ra
            0.0,  # Dec
        ])


        ### temperature values in this array should always be in Celsius
        # 0 ccd temp
        # 1-9 reserved for future use
        # 10-59 system temperatures
        self.sensors_temp_av = Array('f', [0.0 for x in range(60)])

        # sensors (temp, humidity, wind, sqm, etc)
        # 0 ccd temp
        # 1 dew heater level
        # 2 dew point
        # 3 frost point
        # 4 fan level
        # 5 heat index
        # 6 wind direction in degrees
        # 7 sensor sqm mag
        # 8 camera sqm mag
        # 9 camera sqm adu
        # 100 rain value
        # 101 reserved for future use
        # 102 reserved for future use
        # 103 reserved for future use
        # 104 reserved for future use
        # 105 reserved for future use
        # 106 reserved for future use
        # 107 reserved for future use
        # 108 reserved for future use
        # 109 reserved for future use
        self.sensors_user_av = Array('f', [0.0 for x in range(110)])
        self.sensor_health = SensorHealth()


        ### all values in microseconds (0.000001 second)
        self.exposure_av = Array(ctypes.c_int32, [
            -1,  # current exposure - these must be -1 to indicate unset
            -1,  # next exposure
            -1,  # exposure delta
            -1,  # night minimum
            -1,  # day minimum
            -1,  # maximum
            -1,  # sqm
        ])


        ### unit 1/1000 gain (0.001 gain)
        self.gain_av = Array(ctypes.c_int32, [
            -1,  # current gain
            -1,  # next gain
            -1,  # gain delta
            -1,  # day minimum
            -1,  # day maximum
            -1,  # night minimum
            -1,  # night maximum
            -1,  # moon mode minimum
            -1,  # moon mode maximum
            -1,  # sqm
        ])


        self.binning_av = Array('i', [
            -1,  # current bin
            -1,  # next bin
            -1,  # day bin
            -1,  # night bin
            -1,  # moonmode bin
            -1,  # sqm
        ])


        # These shared values are to indicate when the camera is in night/moon modes
        self.night_av = Array('i', [
            -1,  # night, bogus initial value
            -1,  # moonmode, bogus initial value
        ])


        self.astro_av = Array('f', [
            0.0,  # sun alt
            0.0,  # moon alt
            0.0,  # moon percent
        ])


        self.capture_health = CaptureHealth()
        self.pending_recovery = None
        self.restart_delay = {role: RestartDelay() for role in ('capture', 'image')}
        self.recovery_history = {role: [] for role in self.restart_delay}
        self.health_write_time = 0
        self.capture_q = Queue()
        self.capture_error_q = Queue()
        self.capture_worker = None
        self.capture_worker_idx = 0

        self.image_q = Queue()
        self.image_error_q = Queue()
        self.image_worker = None
        self.image_worker_idx = 0
        self.image_worker_restart_count = 0

        self.video_q = Queue()
        self.misc_q = Queue()
        self.video_error_q = Queue()
        self.video_worker = None
        self.video_worker_idx = 0
        self.video_worker_restart_count = 0

        self.sensor_q = Queue()
        self.sensor_error_q = Queue()
        self.sensor_worker = None
        self.sensor_worker_idx = 0
        self.sensor_worker_restart_count = 0

        self.upload_q = Queue()
        self.upload_worker_list = []
        self.upload_worker_idx = 0
        self.upload_worker_restart_count = 0

        for x in range(self.config.get('UPLOAD_WORKERS', 1)):
            self.upload_worker_list.append({
                'worker'  : None,
                'error_q' : Queue(),
            })


        if self.config['IMAGE_FOLDER']:
            self.image_dir = Path(self.config['IMAGE_FOLDER']).absolute()
        else:
            self.image_dir = Path(__file__).parent.parent.joinpath('html', 'images').absolute()


        # scratch files which may be deleted
        self.scratch_base_dir = self.image_dir.joinpath('scratch')

        varlib_folder = self.config.get('VARLIB_FOLDER', '/var/lib/indi-allsky')
        self.varlib_folder_p = Path(varlib_folder)

        self.archive_monitor = ArchiveMonitor(self.config)
        self.archive_scratch_pending = True
        self._pid_file = self.varlib_folder_p.joinpath('indi-allsky.pid')


        self.generate_timelapse_flag = False   # This is updated once images have been generated


        self._reload = False
        self._shutdown = False
        self._terminate = False
        self._dark_automation_task_id = None
        self._dark_restore_audit_complete = False
        self._dark_restore_deadline = (
            time.monotonic() + dark_automation.CAPTURE_RESTORE_TIMEOUT_SECONDS
        )
        self._capture_worker_stop_requested = False

        signal.signal(signal.SIGALRM, self.sigalarm_handler_main)
        signal.signal(signal.SIGHUP, self.sighup_handler_main)
        signal.signal(signal.SIGTERM, self.sigterm_handler_main)
        signal.signal(signal.SIGINT, self.sigint_handler_main)



    @property
    def pid_file(self):
        return self._pid_file

    @pid_file.setter
    def pid_file(self, new_pid_file):
        self._pid_file = Path(new_pid_file)


    def sighup_handler_main(self, signum, frame):
        logger.warning('Caught HUP signal')

        self._reload = True


    def sigterm_handler_main(self, signum, frame):
        logger.warning('Caught TERM signal, shutting down')

        # set flag for program to stop processes
        self._shutdown = True
        self._terminate = True


    def sigint_handler_main(self, signum, frame):
        logger.warning('Caught INT signal, shutting down')

        # set flag for program to stop processes
        self._shutdown = True


    def sigalarm_handler_main(self, signum, frame):
        raise TimeOutException()


    def write_pid(self):
        pid = os.getpid()

        if self.pid_lock is None:
            # Lock before changing the PID file. Reuse the lock when database
            # initialization has to retry; never truncate another live PID.
            try:
                lock = io.open(self.pid_file, 'a+')
            except PermissionError as exc:
                logger.error('Cannot open PID file %s: %s', self.pid_file, exc)
                sys.exit(1)
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except PermissionError as exc:
                lock.close()
                logger.error('Cannot lock PID file %s: %s', self.pid_file, exc)
                sys.exit(1)
            except BlockingIOError:
                lock.close()
                logger.error('Failed to get lock, indi-allsky may already be running')
                sys.exit(1)
            self.pid_lock = lock
        self.pid_lock.seek(0)
        self.pid_lock.truncate()
        self.pid_lock.write(str(pid))
        self.pid_lock.flush()
        self.pid_file.chmod(0o644)
        self._miscDb.setState('PID', pid)
        self._miscDb.setState('PID_FILE', self.pid_file)


    def _startup(self):
        now_time = time.time()


        try:
            last_state = int(self._miscDb.getState('STATUS'))
        except NoResultFound:
            last_state = constants.STATUS_STOPPED
        except ValueError:
            last_state = constants.STATUS_STOPPED


        if last_state not in (constants.STATUS_STOPPED, constants.STATUS_NOCAMERA, constants.STATUS_NOINDISERVER):
            self._miscDb.addNotification(
                NotificationCategory.STATE,
                'indi-allsky',
                'indi-allsky was abnormally shutdown',
                expire=timedelta(hours=24),
            )


        self._miscDb.setState('WATCHDOG', int(now_time))
        self._miscDb.setState('STATUS', constants.STATUS_STARTING)

        logger.info('indi-allsky release: %s', str(__version__))
        logger.info('indi-allsky config level: %s', str(__config_level__))

        logger.info('Python version: %s', platform.python_version())
        logger.info('Platform: %s', platform.machine())


        if sys.maxsize > 2147483648:
            logger.info('Bits: 64')
        else:
            logger.info('Bits: 32')


        logger.info('System Type: %s', self._getSystemType())

        logger.info('System CPUs: %d', psutil.cpu_count())

        memory_info = psutil.virtual_memory()
        memory_total_mb = int(memory_info[0] / 1024.0 / 1024.0)

        logger.info('System memory: %d MB', memory_total_mb)

        uptime_s = time.time() - psutil.boot_time()
        logger.info('System uptime: %ds', uptime_s)

        logger.info('System timezone: %s', datetime.now(timezone.utc).astimezone().tzinfo)

        locale_info = locale.getlocale()
        logger.info('System locale: %s', '.'.join([str(x) for x in locale_info]))

        #logger.info('Temp dir: %s', tempfile.gettempdir())


    def _getSystemType(self):
        # This is available for SBCs and systems using device trees
        model_p = Path('/proc/device-tree/model')

        try:
            if model_p.exists():
                with io.open(str(model_p), 'r') as f:
                    system_type = f.readline()  # only first line
            else:
                return 'Generic PC'
        except PermissionError as e:
            app.logger.error('Permission error: %s', str(e))
            return 'Unknown'


        system_type = system_type.strip()


        if not system_type:
            return 'Unknown'


        return str(system_type)


    def _startCaptureWorker(self):
        from .capture import CaptureWorker

        if self.capture_worker:
            if self.capture_worker.is_alive():
                return

            try:
                capture_error, capture_traceback = self.capture_error_q.get_nowait()
                for line in capture_traceback.split('\n'):
                    logger.error('Capture worker exception: %s', line)
            except queue.Empty:
                pass


        if not self.restart_delay['capture'].ready(self.capture_worker, time.monotonic(), self.capture_health.frames.value):
            return
        self.capture_health.capture_stage('starting')
        self.capture_worker_idx += 1
        self._capture_worker_stop_requested = False

        logger.info('Starting Capture-%d worker', self.capture_worker_idx)
        self.capture_worker = CaptureWorker(
            self.capture_worker_idx,
            self.config,
            self.capture_error_q,
            self.capture_q,
            self.image_q,
            self.video_q,
            self.upload_q,
            self.position_av,
            self.exposure_av,
            self.gain_av,
            self.binning_av,
            self.sensors_temp_av,
            self.sensors_user_av,
            self.night_av,
            self.astro_av,
            self.capture_health,
        )
        self.capture_worker.start()


    def _requestCaptureWorkerStop(self):
        """Queue at most one graceful stop while the capture worker drains."""
        stop_requested, queued = request_worker_stop(
            self.capture_worker,
            self.capture_q,
            self._capture_worker_stop_requested,
        )
        if queued:
            logger.info('Requesting Capture worker drain')
        self._capture_worker_stop_requested = stop_requested
        return stop_requested


    def _stopCaptureWorker(self):
        if not self.capture_worker:
            self._capture_worker_stop_requested = False
            return

        if not self.capture_worker.is_alive():
            if self._capture_worker_stop_requested:
                # The maintenance handoff already drained the worker between ticks.
                self.capture_worker = None
            self._capture_worker_stop_requested = False
            return

        if self._terminate:
            logger.info('Terminating Capture worker')
            self.capture_worker.terminate()
        else:
            self._requestCaptureWorkerStop()

        logger.info('Stopping Capture worker')
        self._join_worker(self.capture_worker)
        self.capture_worker = None
        self._capture_worker_stop_requested = False


    def _recordWorkerRestart(
            self,
            restarting,
            planned_restart,
            counter_attribute,
            notification_interval,
            notification_item,
            worker_label,
    ):
        """Count unexpected restarts without treating maintenance handoffs as faults."""
        if not restarting or planned_restart:
            return

        restart_count = getattr(self, counter_attribute) + 1
        setattr(self, counter_attribute, restart_count)
        if restart_count % notification_interval:
            return

        with app.app_context():
            self._miscDb.addNotification(
                NotificationCategory.WORKER,
                notification_item,
                'WARNING: {0:s} was restarted {1:d} times'.format(
                    worker_label,
                    restart_count,
                ),
                expire=timedelta(hours=2),
            )


    def _startImageWorker(self, planned_restart=False):
        from .image import ImageWorker

        restarting = self.image_worker is not None
        if self.image_worker:
            if self.image_worker.is_alive():
                return

            try:
                image_error, image_traceback = self.image_error_q.get_nowait()
                for line in image_traceback.split('\n'):
                    logger.error('Image worker exception: %s', line)
            except queue.Empty:
                pass


        if not self.restart_delay['image'].ready(self.image_worker, time.monotonic(), self.capture_health.publications.value):
            return
        self.capture_health.misses.value = 0
        self.capture_health.image_busy.value = 0
        self.capture_health.image_pulse.value = int(time.monotonic())
        self.image_worker_idx += 1

        logger.info('Starting Image-%d worker', self.image_worker_idx)
        self.image_worker = ImageWorker(
            self.image_worker_idx,
            self.config,
            self.image_error_q,
            self.image_q,
            self.upload_q,
            self.position_av,
            self.exposure_av,
            self.gain_av,
            self.binning_av,
            self.sensors_temp_av,
            self.sensors_user_av,
            self.night_av,
            self.astro_av,
            self.capture_health,
            self.sensor_health,
        )
        self.image_worker.start()
        self._recordWorkerRestart(
            restarting,
            planned_restart,
            'image_worker_restart_count',
            10,
            'ImageWorker',
            'Image worker',
        )


    def _stopImageWorker(self):
        if not self.image_worker:
            return

        if not self.image_worker.is_alive():
            return

        if self._terminate:
            logger.info('Terminating Image worker')
            self.image_worker.terminate()

        logger.info('Stopping Image worker')

        self.image_q.put({'stop' : True})
        self._join_worker(self.image_worker)
        self.image_worker = None


    def _exit_service(self, code):
        # Killing a single worker mid-write can leave multiprocessing queues
        # or shared locks unusable. Start a fresh service incarnation instead.
        if os.environ.get('INDI_ALLSKY_SUPERVISED') != '1':
            # Manual foreground runs have no systemd control group to reap.
            children = psutil.Process().children(recursive=True)
            for proc in children:
                try:
                    proc.terminate()
                except psutil.NoSuchProcess:
                    pass
            _, remaining = psutil.wait_procs(children, timeout=5)
            for proc in remaining:
                try:
                    proc.kill()
                except psutil.NoSuchProcess:
                    pass
            psutil.wait_procs(remaining, timeout=5)
        os._exit(code)


    def _join_worker(self, worker):
        # A planned stop/reload gets a full configured exposure to finish.
        worker.join(timeout=max(60, self.config.get('CCD_EXPOSURE_TIMEOUT', 330) + 30))
        if worker.is_alive():
            logger.error('%s did not exit during stop/reload; ending the service', worker.name)
            self._exit_service(0 if self._shutdown else 75)


    def _check_capture_health(self):
        now = time.monotonic()
        stalled = self.capture_health.stalled(now, self.config.get('CCD_EXPOSURE_TIMEOUT', 330))
        if self._shutdown or self._reload:
            return
        if self.pending_recovery:
            role, pid, started = self.pending_recovery
            worker = getattr(self, role + '_worker')
            if not worker or not worker.is_alive() or worker.pid != pid:
                self.pending_recovery = None
            elif now - started >= 30:
                logger.error('%s did not exit after TERM; ending service for clean recovery', worker.name)
                self._exit_service(75)
        recovery = None
        if stalled and not self.pending_recovery:
            history = self.recovery_history[stalled]
            history[:] = [attempt for attempt in history if now - attempt < 3600]
            worker = getattr(self, stalled + '_worker')
            if len(history) >= 2:
                recovery = stalled + '_backoff'
            elif worker and worker.is_alive():
                history.append(now)
                logger.error('%s has made no progress; requesting graceful exit (pid %d)', worker.name, worker.pid)
                self.capture_health.last_failure.value = int(time.time())
                self.pending_recovery = (stalled, worker.pid, now)
                self.health_write_time = 0
                worker.terminate()

        if now >= self.health_write_time:
            self.health_write_time = now + 30
            if self.pending_recovery:
                recovery = self.pending_recovery[0]
            with app.app_context():
                try:
                    self._miscDb.setState('CAPTURE_HEALTH', json.dumps(self.capture_health.status(recovery)))
                except SQLAlchemyError as e:
                    db.session.rollback()
                    self._storage_failed(e)
                    logger.error('Cannot publish capture health: %s', e)


    def _startVideoWorker(self, planned_restart=False):
        from .video import VideoWorker

        restarting = self.video_worker is not None
        if self.video_worker:
            if self.video_worker.is_alive():
                return


            try:
                video_error, video_traceback = self.video_error_q.get_nowait()
                for line in video_traceback.split('\n'):
                    logger.error('Video worker exception: %s', line)
            except queue.Empty:
                pass


        if self.video_worker_idx > 0:
            # Drop stale misc_q items and orphaned VIDEO tasks when respawning VideoWorker.
            # The old queue cannot be emptied: a worker that ended while it was reading
            # leaves half a message in it.
            self.misc_q = Queue()

            with app.app_context():
                orphaned_video = IndiAllSkyDbTaskQueueTable.query\
                    .filter(IndiAllSkyDbTaskQueueTable.queue == TaskQueueQueue.VIDEO)\
                    .filter(IndiAllSkyDbTaskQueueTable.state.in_((
                        TaskQueueState.MANUAL,
                        TaskQueueState.QUEUED,
                        TaskQueueState.RUNNING,
                    )))
                for task in orphaned_video:
                    logger.warning('Expiring orphaned video task %d on worker restart', task.id)
                    task.state = TaskQueueState.EXPIRED
                db.session.commit()


        self.video_worker_idx += 1

        logger.info('Starting Video-%d worker', self.video_worker_idx)
        self.video_worker = VideoWorker(
            self.video_worker_idx,
            self.config,
            self.video_error_q,
            self.video_q,
            self.upload_q,
            self.night_av,
            self.binning_av,
            misc_q=self.misc_q,
        )
        self.video_worker.start()
        self._recordWorkerRestart(
            restarting,
            planned_restart,
            'video_worker_restart_count',
            10,
            'VideoWorker',
            'Video worker',
        )


    def _stopVideoWorker(self):
        if not self.video_worker:
            return

        if not self.video_worker.is_alive():
            return

        if self._terminate:
            logger.info('Terminating Video worker')
            self.video_worker.terminate()

        logger.info('Stopping Video worker')

        self.video_q.put({'stop' : True})
        self.misc_q.put({'stop' : True})
        self.video_worker.join()


    def _startSensorWorker(self, planned_restart=False):
        from .sensor import SensorWorker

        restarting = self.sensor_worker is not None
        if self.sensor_worker:
            if self.sensor_worker.is_alive():
                return


            try:
                sensor_error, sensor_traceback = self.sensor_error_q.get_nowait()
                for line in sensor_traceback.split('\n'):
                    logger.error('Sensor worker exception: %s', line)
            except queue.Empty:
                pass


        self.sensor_worker_idx += 1

        logger.info('Starting Sensor-%d worker', self.sensor_worker_idx)
        self.sensor_worker = SensorWorker(
            self.sensor_worker_idx,
            self.config,
            self.sensor_q,
            self.sensor_error_q,
            self.sensors_temp_av,
            self.sensors_user_av,
            self.night_av,
            self.astro_av,
            self.sensor_health,
        )
        self.sensor_worker.start()
        self._recordWorkerRestart(
            restarting,
            planned_restart,
            'sensor_worker_restart_count',
            10,
            'SensorWorker',
            'Sensor worker',
        )


    def _stopSensorWorker(self):
        if not self.sensor_worker:
            return

        if not self.sensor_worker.is_alive():
            return

        logger.info('Stopping Sensor worker')

        self.sensor_q.put({'stop' : True})
        self.sensor_worker.join()


    def _startFileUploadWorkers(self, planned_restart=False):
        for upload_worker_dict in self.upload_worker_list:
            self._fileUploadWorkerStart(upload_worker_dict, planned_restart=planned_restart)


    def _fileUploadWorkerStart(self, uw_dict, planned_restart=False):
        from .uploader import FileUploader

        restarting = uw_dict['worker'] is not None
        if uw_dict['worker']:
            if uw_dict['worker'].is_alive():
                return


            try:
                upload_error, upload_traceback = uw_dict['error_q'].get_nowait()
                for line in upload_traceback.split('\n'):
                    logger.error('Upload worker exception: %s', line)
            except queue.Empty:
                pass


        self.upload_worker_idx += 1

        logger.info('Starting Upload-%d worker', self.upload_worker_idx)
        uw_dict['worker'] = FileUploader(
            self.upload_worker_idx,
            self.config,
            uw_dict['error_q'],
            self.upload_q,
        )

        uw_dict['worker'].start()
        self._recordWorkerRestart(
            restarting,
            planned_restart,
            'upload_worker_restart_count',
            20,
            'FileUploader',
            'Upload worker',
        )


    def _stopFileUploadWorkers(self):
        active_worker_list = list()
        for upload_worker_dict in self.upload_worker_list:
            if not upload_worker_dict['worker']:
                continue

            if not upload_worker_dict['worker'].is_alive():
                continue

            #if self._terminate:
            #    logger.info('Terminating Upload worker')
            #    upload_worker_dict['worker'].terminate()

            active_worker_list.append(upload_worker_dict)

            # need to put the stops in the queue before waiting on workers to join
            #self.upload_q.put({'stop' : True})
            upload_worker_dict['worker'].stop()


        for upload_worker_dict in active_worker_list:
            self._fileUploadWorkerStop(upload_worker_dict)


    def _fileUploadWorkerStop(self, uw_dict):
        logger.info('Stopping Upload worker')

        uw_dict['worker'].join()


    def _prepare_run(self):
        with app.app_context():
            self.write_pid()
            self._expireOrphanedTasks()
            self._startup()


    def _cleanupInterruptedDarkCapture(self):
        # Wait for the archive mount before reconciling database rows with files.
        with app.app_context():
            try:
                dark_cleanup = dark_automation.cleanup_interrupted_capture_artifacts(
                    db,
                    (IndiAllSkyDbDarkFrameTable, IndiAllSkyDbBadPixelMapTable),
                    self._miscDb.image_dir.joinpath('darks'),
                )
            except Exception:
                db.session.rollback()
                logger.exception('Unable to clean interrupted dark-capture artifacts')
            else:
                if any(
                        dark_cleanup[key]
                        for key in ('database_rows', 'files', 'temporary_directories')
                ):
                    logger.warning(
                        'Discarded interrupted dark-capture artifacts: '
                        '%d database rows, %d files, %d temporary directories',
                        dark_cleanup['database_rows'],
                        dark_cleanup['files'],
                        dark_cleanup['temporary_directories'],
                    )
                for cleanup_warning in dark_cleanup['warnings']:
                    logger.warning('Dark-capture cleanup warning: %s', cleanup_warning)


    def _storage_failed(self, error):
        number = storage_errno(error)
        if number:
            self.capture_health.archive_error.value = number
            self.capture_health.archive_blocked.value = 1
        return bool(number)

    def _stop_state(self, status):
        # A full/readonly SQLite database must not interrupt a planned stop.
        with app.app_context():
            try:
                self._miscDb.setState('STATUS', status)
            except SQLAlchemyError as exc:
                db.session.rollback()
                if not storage_errno(exc):
                    raise
                logger.warning('Cannot store the shutdown status while storage is unavailable')

    def _reload_config(self):
        with app.app_context():
            self.reload_handler()

    def run(self):
        retry_storage_start(self._prepare_run, lambda: self._shutdown)
        if self._shutdown:  # stopped before starting any worker
            if self.pid_lock:
                self.pid_lock.close()
            return

        while True:
            if self._shutdown:
                self._stop_state(constants.STATUS_STOPPING)


                logger.warning('Shutting down')
                self._stopCaptureWorker()  # stop this first so image queue is cleared out
                self._stopImageWorker()
                self._stopVideoWorker()
                self._stopSensorWorker()
                self._stopFileUploadWorkers()


                self._stop_state(constants.STATUS_STOPPED)


                if self.pid_lock:
                    fcntl.flock(self.pid_lock, fcntl.LOCK_UN)

                sys.exit()


            if self._reload:
                logger.warning('Restarting processes')
                self._reload = False
                self._stopCaptureWorker()  # stop this first so image queue is cleared out
                self._stopImageWorker()
                self._stopVideoWorker()
                self._stopSensorWorker()
                self._stopFileUploadWorkers()
                # processes will start at the next loop

                retry_storage_start(self._reload_config, lambda: self._shutdown)
                continue


            if self._dark_automation_task_id is not None:
                self._runDarkAutomationTask()
                continue


            # do *NOT* start workers inside of a flask context
            # doing so will cause TLS/SSL problems connecting to databases

            # restart worker if it has failed
            error = self.capture_health.archive_error.value
            self.capture_health.archive_error.value = 0
            level = self.archive_monitor.tick(error)
            self.capture_health.archive_blocked.value = int(level == BLOCKED)
            self.capture_health.archive_device.value = self.archive_monitor.device or 0
            if level == OK and self.archive_scratch_pending:
                self.archive_scratch_pending = False
                try:
                    require_writable_archive(self.config)
                    self._cleanupInterruptedDarkCapture()
                    self._deleteScratchFolder()
                except (OSError, ArchiveUnavailable) as exc:
                    logger.error('Archive scratch cleanup skipped: %s', exc)
            if level != BLOCKED:
                self._startCaptureWorker()
                self._startImageWorker()
            self._startVideoWorker()
            self._startSensorWorker()
            self._startFileUploadWorkers()
            self._check_capture_health()

            if not self._dark_restore_audit_complete:
                self._reportCaptureRestored()


            # Queue externally defined tasks
            with app.app_context():
                try:
                    self._queueManualTasks()
                    self._periodic_tasks()
                except SQLAlchemyError as exc:
                    db.session.rollback()
                    if not self._storage_failed(exc):
                        raise
                    logger.warning('Database tasks are waiting for writable storage')


            time.sleep(13)


    def _runDarkAutomationTask(self):
        task_id = self._dark_automation_task_id
        logger.warning('Entering dark-library maintenance mode for task %d', task_id)

        self._stopCaptureWorker()
        self._stopImageWorker()
        self._stopVideoWorker()
        self._stopSensorWorker()
        self._stopFileUploadWorkers()

        try:
            dark_automation.run_task(
                app,
                task_id,
                Path(__file__).parent.parent,
                stop_requested=lambda: self._shutdown,
            )
        except Exception as error:
            # Whatever happened to the task, normal capture has to come back.
            logger.exception('Dark-library task %d ended unexpectedly', task_id)
            try:
                dark_automation.fail_unfinished_task(app, task_id, error)
            except Exception:
                logger.exception('Unable to record the failed dark-library task')
        finally:
            self._dark_automation_task_id = None

        if self._shutdown:
            return

        self._startCaptureWorker()
        self._startImageWorker(planned_restart=True)
        self._startVideoWorker(planned_restart=True)
        self._startSensorWorker(planned_restart=True)
        self._startFileUploadWorkers(planned_restart=True)

        # The capture worker still has to connect to the camera and check it.
        # The main loop reports capture as restored once that has succeeded.
        self._dark_restore_audit_complete = False
        self._dark_restore_deadline = (
            time.monotonic() + dark_automation.CAPTURE_RESTORE_TIMEOUT_SECONDS
        )


    def _reportCaptureRestored(self):
        camera_ready = capture_worker_ready(self.capture_worker)
        if not camera_ready and time.monotonic() < self._dark_restore_deadline:
            return

        try:
            restored_count = dark_automation.mark_pending_capture_restored(
                app,
                camera_ready=camera_ready,
            )
        except Exception as error:
            logger.error('Unable to update finished dark-library tasks: %s', str(error))
            return

        self._dark_restore_audit_complete = True
        if not restored_count:
            return
        if camera_ready:
            logger.warning('Normal capture restored after a dark-library task')
        else:
            logger.error('The camera did not become ready again after a dark-library task')


    def reload_handler(self):
        logger.warning('Reconfiguring...')

        self._config_obj = IndiAllSkyConfig()

        # overwrite config
        self.config = self._config_obj.config


        if __config_level__ != self._config_obj.config_level:
            logger.error('indi-allsky version does not match config, please upgrade/reconfigure indi-allsky')

            self._miscDb.addNotification(
                NotificationCategory.STATE,
                'config_version',
                'WARNING: indi-allsky version does not match config, please upgrade indi-allsky',
                expire=timedelta(hours=2),
            )

            return


        self.archive_monitor.reconfigure(self.config)
        self.image_dir = Path(image_dir(self.config))
        self.scratch_base_dir = self.image_dir / 'scratch'
        # indicate newer config is loaded
        self._miscDb.setState('CONFIG_ID', self._config_obj.config_id)


    def _systemHealthCheck(self, task_state=TaskQueueState.QUEUED):
        # This will delete old images from the filesystem and DB
        jobdata = {
            'action' : 'systemHealthCheck',
            'kwargs' : {},
        }

        task = IndiAllSkyDbTaskQueueTable(
            queue=TaskQueueQueue.VIDEO,
            state=task_state,
            data=jobdata,
        )
        db.session.add(task)
        db.session.commit()

        self.video_q.put({'task_id' : task.id})


    def dbImportImages(self):
        with app.app_context():
            self._dbImportImages()


    def _dbImportImages(self):
        try:
            IndiAllSkyDbCameraTable.query\
                .limit(1)\
                .one()

            logger.error('Imports may only be performed before the first camera is connected')
            sys.exit(1)

        except NoResultFound:
            # need to get camera info before adding to DB
            print('')
            print('')
            camera_name = input('Please enter the camera name: ')
            camera_metadata = {
                'type'        : constants.CAMERA,
                'name'        : camera_name.rstrip(),
                'driver'      : 'import',
                'serialNumber': None,
                'latitude'    : 0.0,
                'longitude'   : 0.0,
                'elevation'   : 0,
                'alt'         : 0,
                'az'          : 0,
                'nightSunAlt' : -6.0,
            }
            camera = self._miscDb.addCamera(camera_metadata)
            camera_id = camera.id


        file_list_videos = list()
        self._getFolderFilesByExt(self.image_dir, file_list_videos, extension_list=['mp4', 'webm'])


        ### Timelapse
        timelapse_videos_tl = filter(lambda p: 'timelapse' in p.name, file_list_videos)
        timelapse_videos = filter(lambda p: 'startrail' not in p.name, timelapse_videos_tl)  # exclude star trail timelapses

        # timelapse/20210915/allsky-timelapse_ccd1_20210915_night_1747415591.mp4
        re_video = re.compile(r'(?P<dayDate_str>\d{8})\/.+timelapse_ccd(?P<ccd_id_str>\d+)_\d{8}_(?P<timeofday_str>[a-z]+)_?(?P<timestamp_str>\d+)?\.[a-z0-9]+$')

        video_entries = list()
        for f in timelapse_videos:
            #logger.info('Timelapse: %s', f)

            m = re.search(re_video, str(f))
            if not m:
                logger.error('Regex did not match file: %s', f)
                continue

            #logger.info('dayDate string: %s', m.group('dayDate_str'))
            #logger.info('Time of day string: %s', m.group('timeofday_str'))

            d_dayDate = datetime.strptime(m.group('dayDate_str'), '%Y%m%d').date()
            #logger.info('dayDate: %s', str(d_dayDate))

            if m.group('timeofday_str') == 'night':
                night = True
            else:
                night = False

            d_createDate = datetime.fromtimestamp(f.stat().st_mtime)

            video_dict = {
                'filename'   : str(f.relative_to(self.image_dir)),
                'success'    : True,
                'createDate' : d_createDate,
                'dayDate'    : d_dayDate,
                'dayDate_year'  : d_dayDate.year,
                'dayDate_month' : d_dayDate.month,
                'dayDate_day'   : d_dayDate.day,
                'night'      : night,
                'uploaded'   : False,
                'camera_id'  : camera_id,
            }

            video_entries.append(video_dict)


        try:
            db.session.bulk_insert_mappings(IndiAllSkyDbVideoTable, video_entries)
            db.session.commit()

            logger.warning('*** Timelapse videos inserted: %d ***', len(video_entries))
            try:
                from .events import event_manager
                for ventry in video_entries:
                    event_manager.broadcast('timelapse_complete', ventry)
            except Exception as ev_err:
                logger.error('Error broadcasting timelapse_complete event: %s', str(ev_err))
        except IntegrityError as e:
            logger.warning('Integrity error: %s', str(e))
            db.session.rollback()



        ### find all images
        file_list_images = list()
        self._getFolderFilesByExt(self.image_dir, file_list_images, extension_list=['jpg', 'jpeg', 'png', 'tif', 'tiff', 'webp'])


        ### Keograms
        file_list_keograms = filter(lambda p: 'keogram' in p.name, file_list_images)

        # timelapse/20210915/allsky-keogram_ccd1_20210915_night_1747415591.jpg
        re_keogram = re.compile(r'(?P<dayDate_str>\d{8})\/.+keogram_ccd(?P<ccd_id_str>\d+)_\d{8}_(?P<timeofday_str>[a-z]+)_?(?P<timestamp_str>\d+)?\.[a-z]+$')

        keogram_entries = list()
        for f in file_list_keograms:
            #logger.info('Keogram: %s', f)

            m = re.search(re_keogram, str(f))
            if not m:
                logger.error('Regex did not match file: %s', f)
                continue

            #logger.info('dayDate string: %s', m.group('dayDate_str'))
            #logger.info('Time of day string: %s', m.group('timeofday_str'))

            d_dayDate = datetime.strptime(m.group('dayDate_str'), '%Y%m%d').date()
            #logger.info('dayDate: %s', str(d_dayDate))

            if m.group('timeofday_str') == 'night':
                night = True
            else:
                night = False

            d_createDate = datetime.fromtimestamp(f.stat().st_mtime)

            keogram_dict = {
                'filename'   : str(f.relative_to(self.image_dir)),
                'success'    : True,
                'createDate' : d_createDate,
                'dayDate'    : d_dayDate,
                'night'      : night,
                'uploaded'   : False,
                'camera_id'  : camera_id,
            }

            keogram_entries.append(keogram_dict)


        try:
            db.session.bulk_insert_mappings(IndiAllSkyDbKeogramTable, keogram_entries)
            db.session.commit()

            logger.warning('*** Keograms inserted: %d ***', len(keogram_entries))
            try:
                from .events import event_manager
                for kentry in keogram_entries:
                    event_manager.broadcast('keogram_complete', kentry)
            except Exception as ev_err:
                logger.error('Error broadcasting keogram_complete event: %s', str(ev_err))
        except IntegrityError as e:
            logger.warning('Integrity error: %s', str(e))
            db.session.rollback()


        ### Star trails
        file_list_startrail = filter(lambda p: 'startrail' in p.name, file_list_images)

        # timelapse/20210915/allsky-startrail_ccd1_20210915_night_1747415591.jpg
        re_startrail = re.compile(r'(?P<dayDate_str>\d{8})\/.+startrail_ccd(?P<ccd_id_str>\d+)_\d{8}_(?P<timeofday_str>[a-z]+)_?(?P<timestamp_str>\d+)?\.[a-z]+$')

        startrail_entries = list()
        for f in file_list_startrail:
            #logger.info('Star trail: %s', f)

            m = re.search(re_startrail, str(f))
            if not m:
                logger.error('Regex did not match file: %s', f)
                continue

            #logger.info('dayDate string: %s', m.group('dayDate_str'))
            #logger.info('Time of day string: %s', m.group('timeofday_str'))

            d_dayDate = datetime.strptime(m.group('dayDate_str'), '%Y%m%d').date()
            #logger.info('dayDate: %s', str(d_dayDate))

            if m.group('timeofday_str') == 'night':
                night = True
            else:
                night = False

            d_createDate = datetime.fromtimestamp(f.stat().st_mtime)

            startrail_dict = {
                'filename'   : str(f.relative_to(self.image_dir)),
                'success'    : True,
                'createDate' : d_createDate,
                'dayDate'    : d_dayDate,
                'night'      : night,
                'uploaded'   : False,
                'camera_id'  : camera_id,
            }

            startrail_entries.append(startrail_dict)


        try:
            db.session.bulk_insert_mappings(IndiAllSkyDbStarTrailsTable, startrail_entries)
            db.session.commit()

            logger.warning('*** Star trails inserted: %d ***', len(startrail_entries))
            try:
                from .events import event_manager
                for stentry in startrail_entries:
                    event_manager.broadcast('startrail_complete', stentry)
            except Exception as ev_err:
                logger.error('Error broadcasting startrail_complete event: %s', str(ev_err))
        except IntegrityError as e:
            logger.warning('Integrity error: %s', str(e))
            db.session.rollback()


        ### Star trail Videos
        file_list_startrail_video_tl = filter(lambda p: 'timelapse' in p.name, file_list_videos)
        file_list_startrail_video = filter(lambda p: 'startrail' in p.name, file_list_startrail_video_tl)

        # timelapse/20210915/allsky-startrail_timelapse_ccd1_20210915_night_1747415591.mp4
        re_startrail_video = re.compile(r'(?P<dayDate_str>\d{8})\/.+startrail_timelapse_ccd(?P<ccd_id_str>\d+)_\d{8}_(?P<timeofday_str>[a-z]+)_?(?P<timestamp_str>\d+)?\.[a-z0-9]+$')

        startrail_video_entries = list()
        for f in file_list_startrail_video:
            #logger.info('Star trail timelapse: %s', f)

            m = re.search(re_startrail_video, str(f))
            if not m:
                logger.error('Regex did not match file: %s', f)
                continue

            #logger.info('dayDate string: %s', m.group('dayDate_str'))
            #logger.info('Time of day string: %s', m.group('timeofday_str'))

            d_dayDate = datetime.strptime(m.group('dayDate_str'), '%Y%m%d').date()
            #logger.info('dayDate: %s', str(d_dayDate))

            if m.group('timeofday_str') == 'night':
                night = True
            else:
                night = False

            d_createDate = datetime.fromtimestamp(f.stat().st_mtime)

            startrail_video_dict = {
                'filename'   : str(f.relative_to(self.image_dir)),
                'success'    : True,
                'createDate' : d_createDate,
                'dayDate'    : d_dayDate,
                'night'      : night,
                'uploaded'   : False,
                'camera_id'  : camera_id,
            }

            startrail_video_entries.append(startrail_video_dict)


        try:
            db.session.bulk_insert_mappings(IndiAllSkyDbStarTrailsVideoTable, startrail_video_entries)
            db.session.commit()

            logger.warning('*** Star trail timelapses inserted: %d ***', len(startrail_video_entries))
        except IntegrityError as e:
            logger.warning('Integrity error: %s', str(e))
            db.session.rollback()


        ### Panorama Videos
        file_list_panorama_video_tl = filter(lambda p: 'timelapse' in p.name, file_list_videos)
        file_list_panorama_video = filter(lambda p: 'panorama' in p.name, file_list_panorama_video_tl)

        # timelapse/20210915/allsky-panorama_timelapse_ccd1_20210915_night_1747415591.mp4
        re_panorama_video = re.compile(r'(?P<dayDate_str>\d{8})\/.+panorama_timelapse_ccd(?P<ccd_id_str>\d+)_\d{8}_(?P<timeofday_str>[a-z]+)_?(?P<timestamp_str>\d+)?\.[a-z0-9]+$')

        panorama_video_entries = list()
        for f in file_list_panorama_video:
            #logger.info('Panorama timelapse: %s', f)

            m = re.search(re_panorama_video, str(f))
            if not m:
                logger.error('Regex did not match file: %s', f)
                continue

            #logger.info('dayDate string: %s', m.group('dayDate_str'))
            #logger.info('Time of day string: %s', m.group('timeofday_str'))

            d_dayDate = datetime.strptime(m.group('dayDate_str'), '%Y%m%d').date()
            #logger.info('dayDate: %s', str(d_dayDate))

            if m.group('timeofday_str') == 'night':
                night = True
            else:
                night = False

            d_createDate = datetime.fromtimestamp(f.stat().st_mtime)

            panorama_video_dict = {
                'filename'   : str(f.relative_to(self.image_dir)),
                'success'    : True,
                'createDate' : d_createDate,
                'dayDate'    : d_dayDate,
                'night'      : night,
                'uploaded'   : False,
                'camera_id'  : camera_id,
            }

            panorama_video_entries.append(panorama_video_dict)


        try:
            db.session.bulk_insert_mappings(IndiAllSkyDbPanoramaVideoTable, panorama_video_entries)
            db.session.commit()

            logger.warning('*** Panorama timelapses inserted: %d ***', len(panorama_video_entries))
        except IntegrityError as e:
            logger.warning('Integrity error: %s', str(e))
            db.session.rollback()


        ### Images
        # Exclude keograms and star trails
        file_list_images_nok = filter(lambda p: 'keogram' not in p.name, file_list_images)
        file_list_images_nok_nost = filter(lambda p: 'startrail' not in p.name, file_list_images_nok)
        file_list_images_nok_nost_noraw = filter(lambda p: 'raw' not in p.name, file_list_images_nok_nost)
        file_list_images_nok_nost_noraw_nopan = filter(lambda p: 'panorama' not in p.name, file_list_images_nok_nost_noraw)
        file_list_images_nok_nost_noraw_nopan_nothumb = filter(lambda p: 'thumbnail' not in p.name, file_list_images_nok_nost_noraw_nopan)

        # exposures/20210825/night/26_02/ccd1_20210826_020202.jpg
        re_image = re.compile(r'(?P<dayDate_str>\d{8})\/(?P<timeofday_str>[a-z]+)\/\d{2}_\d{2}\/ccd(?P<ccd_id_str>\d+)_(?P<createDate_str>[0-9_]+)\.[a-z]+$')

        image_entries = list()
        for f in file_list_images_nok_nost_noraw_nopan_nothumb:
            #logger.info('Image: %s', f)

            m = re.search(re_image, str(f))
            if not m:
                logger.error('Regex did not match file: %s', f)
                continue

            #logger.info('dayDate string: %s', m.group('dayDate_str'))
            #logger.info('Time of day string: %s', m.group('timeofday_str'))
            #logger.info('createDate string: %s', m.group('createDate_str'))

            d_dayDate = datetime.strptime(m.group('dayDate_str'), '%Y%m%d').date()
            #logger.info('dayDate: %s', str(d_dayDate))

            if m.group('timeofday_str') == 'night':
                night = True
            else:
                night = False

            #d_createDate = datetime.strptime(m.group('createDate_str'), '%Y%m%d_%H%M%S')
            d_createDate = datetime.fromtimestamp(f.stat().st_mtime)
            #logger.info('createDate: %s', str(d_createDate))


            image_dict = {
                'filename'   : str(f.relative_to(self.image_dir)),
                'camera_id'  : camera_id,
                'createDate' : d_createDate,
                'createDate_year'   : d_createDate.year,
                'createDate_month'  : d_createDate.month,
                'createDate_day'    : d_createDate.day,
                'createDate_hour'   : d_createDate.hour,
                'dayDate'    : d_dayDate,
                'exposure'   : 0.0,
                'gain'       : -1.0,
                'binmode'    : 1,
                'night'      : night,
                'adu'        : 0.0,
                'stable'     : True,
                'moonmode'   : False,
                'adu_roi'    : False,
                'uploaded'   : False,
            }


            image_entries.append(image_dict)

        try:
            db.session.bulk_insert_mappings(IndiAllSkyDbImageTable, image_entries)
            db.session.commit()

            logger.warning('*** Images inserted: %d ***', len(image_entries))
            try:
                from .events import event_manager
                for img_entry in image_entries:
                    event_manager.broadcast('exposure_complete', img_entry)
            except Exception as ev_err:
                logger.error('Error broadcasting exposure_complete event: %s', str(ev_err))
        except IntegrityError as e:
            logger.warning('Integrity error: %s', str(e))
            db.session.rollback()


        ### Panorama images
        file_list_panorama_images = filter(lambda p: 'panoram' in p.name, file_list_images)

        # panoramas/20210825/night/26_02/panorama_ccd1_20210826_020202.jpg
        re_image = re.compile(r'(?P<dayDate_str>\d{8})\/(?P<timeofday_str>[a-z]+)\/\d{2}_\d{2}\/panorama_ccd(?P<ccd_id_str>\d+)_(?P<createDate_str>[0-9_]+)\.[a-z]+$')

        panorama_image_entries = list()
        for f in file_list_panorama_images:
            #logger.info('Image: %s', f)

            m = re.search(re_image, str(f))
            if not m:
                logger.error('Regex did not match file: %s', f)
                continue

            #logger.info('dayDate string: %s', m.group('dayDate_str'))
            #logger.info('Time of day string: %s', m.group('timeofday_str'))
            #logger.info('createDate string: %s', m.group('createDate_str'))

            d_dayDate = datetime.strptime(m.group('dayDate_str'), '%Y%m%d').date()
            #logger.info('dayDate: %s', str(d_dayDate))

            if m.group('timeofday_str') == 'night':
                night = True
            else:
                night = False

            #d_createDate = datetime.strptime(m.group('createDate_str'), '%Y%m%d_%H%M%S')
            d_createDate = datetime.fromtimestamp(f.stat().st_mtime)
            #logger.info('createDate: %s', str(d_createDate))


            panorama_image_dict = {
                'filename'   : str(f.relative_to(self.image_dir)),
                'camera_id'  : camera_id,
                'createDate' : d_createDate,
                'createDate_year'   : d_createDate.year,
                'createDate_month'  : d_createDate.month,
                'createDate_day'    : d_createDate.day,
                'createDate_hour'   : d_createDate.hour,
                'dayDate'    : d_dayDate,
                'exposure'   : 0.0,
                'gain'       : -1.0,
                'binmode'    : 1,
                'night'      : night,
                'uploaded'   : False,
            }


            panorama_image_entries.append(panorama_image_dict)

        try:
            db.session.bulk_insert_mappings(IndiAllSkyDbPanoramaImageTable, panorama_image_entries)
            db.session.commit()

            logger.warning('*** Panorama images inserted: %d ***', len(panorama_image_entries))
        except IntegrityError as e:
            logger.warning('Integrity error: %s', str(e))
            db.session.rollback()


    def _getFolderFilesByExt(self, folder, file_list, extension_list=None):
        """Recursively append matching files under folder to file_list.

        Matches extension_list, or the configured image type if it is empty or
        omitted.
        """
        if not extension_list:
            extension_list = [self.config['IMAGE_FILE_TYPE']]

        #logger.info('Searching for image files in %s', folder)

        dot_extension_list = ['.{0:s}'.format(e) for e in extension_list]

        for item in Path(folder).iterdir():
            if item.is_file() and item.suffix in dot_extension_list:
                file_list.append(item)
            elif item.is_dir():
                self._getFolderFilesByExt(item, file_list, extension_list=extension_list)  # recursion


    def _expireOrphanedTasks(self):
        orphaned_statuses = (
            TaskQueueState.MANUAL,
            TaskQueueState.QUEUED,
            TaskQueueState.RUNNING,
        )

        old_task_list = IndiAllSkyDbTaskQueueTable.query\
            .filter(IndiAllSkyDbTaskQueueTable.state.in_(orphaned_statuses))

        for task in old_task_list:
            if task.result == DEFERRED and task.state in (TaskQueueState.MANUAL, TaskQueueState.QUEUED):
                task.state = TaskQueueState.MANUAL
                continue
            task_data = dict(task.data or {})
            if task_data.get('action') == 'dark_automation':
                removal_task = task_data.get('operation') == 'flush'
                cancelled = dark_automation.task_cancel_requested(
                    db,
                    IndiAllSkyDbStateTable,
                    task,
                )
                if (
                        task.state == TaskQueueState.MANUAL
                        and not cancelled
                        and not dark_automation.queued_task_expired(task_data)
                ):
                    # A dark job may have been submitted while a native
                    # service was stopped.  Preserve it so startup can accept
                    # it without requiring a second click.  Never retain the
                    # covered-camera confirmation beyond this short window.
                    continue

                task_data['status'] = 'cancelled' if cancelled else 'failed'
                task_data['completed_utc'] = datetime.now(timezone.utc).isoformat()
                if cancelled:
                    task_data['error'] = None
                    message = (
                        'Library deletion was cancelled.' if removal_task
                        else 'Dark capture was cancelled.'
                    )
                else:
                    message = (
                        'Library deletion stopped when the capture service restarted.'
                        if removal_task else
                        'Dark capture stopped when the capture service restarted.'
                    )
                    task_data['error'] = message
                progress = dict(task_data.get('progress') or {})
                progress['phase'] = task_data['status']
                progress['message'] = message
                task_data['progress'] = progress
                task.data = task_data

            logger.warning('Expiring orphaned task %d', task.id)
            task.state = TaskQueueState.EXPIRED

        db.session.commit()


    def _flushOldTasks(self):
        now_minus_3d = datetime.now() - timedelta(days=3)

        flush_old_tasks = IndiAllSkyDbTaskQueueTable.query\
            .filter(IndiAllSkyDbTaskQueueTable.createDate < now_minus_3d)

        logger.warning('Found %d expired tasks to delete', flush_old_tasks.count())
        flush_old_tasks.filter(or_(IndiAllSkyDbTaskQueueTable.result.is_(None),
                                  IndiAllSkyDbTaskQueueTable.result != DEFERRED,
                                  ~IndiAllSkyDbTaskQueueTable.state.in_((TaskQueueState.QUEUED, TaskQueueState.MANUAL)))).delete(synchronize_session=False)
        db.session.commit()


    def _deleteScratchFolder(self):
        if self.scratch_base_dir.is_dir():
            logger.warning('Clearing scratch folder')
            shutil.rmtree(str(self.scratch_base_dir), ignore_errors=True)


    def _queueManualTasks(self):
        #logger.info('Checking for manually submitted tasks')
        manual_tasks = IndiAllSkyDbTaskQueueTable.query\
            .filter(IndiAllSkyDbTaskQueueTable.state == TaskQueueState.MANUAL)\
            .filter(
                or_(
                    IndiAllSkyDbTaskQueueTable.queue == TaskQueueQueue.MAIN,
                    IndiAllSkyDbTaskQueueTable.queue == TaskQueueQueue.VIDEO,
                    IndiAllSkyDbTaskQueueTable.queue == TaskQueueQueue.UPLOAD,
                )
            )\
            .order_by(
                IndiAllSkyDbTaskQueueTable.priority.asc(),  # lower value, higher priority
                IndiAllSkyDbTaskQueueTable.createDate.asc(),
            )


        reload_received = False
        pause_received = False

        paused = self.archive_monitor.level != OK
        # Resume in batches, while normal control tasks keep their own priority.
        resume_ids = [] if paused else [
            task_id for (task_id,) in manual_tasks.with_entities(IndiAllSkyDbTaskQueueTable.id)
            .filter(IndiAllSkyDbTaskQueueTable.result == DEFERRED).limit(32)]
        manual_tasks = manual_tasks.filter(or_(IndiAllSkyDbTaskQueueTable.result.is_(None),
                                               IndiAllSkyDbTaskQueueTable.result != DEFERRED,
                                               ((IndiAllSkyDbTaskQueueTable.queue == TaskQueueQueue.VIDEO)
                                                & (IndiAllSkyDbTaskQueueTable.data['action'].as_string() == 'expireData'))
                                               if self.archive_monitor.level == LOW else False,
                                               IndiAllSkyDbTaskQueueTable.id.in_(resume_ids)))
        for task in manual_tasks:
            if paused and (task.queue == TaskQueueQueue.UPLOAD or
                           (task.queue == TaskQueueQueue.VIDEO and task.data.get('action') in VIDEO_ACTIONS)):
                task.result = DEFERRED
                db.session.commit()
                continue
            if task.queue == TaskQueueQueue.VIDEO:
                logger.info('Queuing manual video task %d', task.id)
                task.setQueued()
                self.video_q.put({'task_id' : task.id})

            elif task.queue == TaskQueueQueue.UPLOAD:
                logger.info('Queuing manual upload task %d', task.id)
                task.setQueued()
                self.upload_q.put({'task_id' : task.id})

            elif task.queue == TaskQueueQueue.MAIN:
                logger.info('Picked up MAIN task')

                action = task.data['action']

                if action == 'reload':
                    if reload_received:
                        logger.warning('Skipping duplicate reload signal')
                        task.setExpired()
                        continue

                    logger.warning('Reload initiated')

                    reload_received = True
                    self._reload = True

                    task.setSuccess('Reloaded indi-allsky process')

                elif action == 'settime':
                    self.update_time_offset = task.data['time_offset']
                    logger.info('Set time offset: %ds', int(self.update_time_offset))

                    self.capture_q.put({
                        'settime' : int(self.update_time_offset),
                    })

                    task.setSuccess('Set time queued')

                elif action == 'setlocation':
                    logger.info('Set location initiated')

                    camera_id = task.data['camera_id']
                    latitude = task.data['latitude']
                    longitude = task.data['longitude']
                    elevation = task.data['elevation']

                    self.updateConfigLocation(latitude, longitude, elevation, camera_id)

                    task.setSuccess('Updated config location')

                elif action == 'setpaused':
                    if pause_received:
                        logger.warning('Skipping duplicate pause action')
                        task.setExpired()
                        continue

                    logger.info('Set paused/unpaused')

                    pause = task.data['pause']

                    self.updateConfigPaused(pause)

                    pause_received = True
                    self._reload = True

                    task.setSuccess('Updated paused status')

                elif action == 'dark_automation':
                    # The page may cancel or expire this task at any moment.
                    # From here on only the controller writes its data.
                    if not dark_automation.claim_task(
                            db,
                            IndiAllSkyDbTaskQueueTable,
                            task.id,
                            TaskQueueState.MANUAL,
                            TaskQueueState.QUEUED,
                    ):
                        logger.warning('Dark-library task is no longer waiting')
                        continue

                    if self._dark_automation_task_id is not None:
                        logger.warning('Skipping duplicate dark automation task')
                        task_data = dict(task.data or {})
                        task_data['status'] = 'failed'
                        task_data['completed_utc'] = datetime.now(timezone.utc).isoformat()
                        task_data['capture_restored'] = True
                        task_data['error'] = 'Another dark capture was already accepted.'
                        progress = dict(task_data.get('progress') or {})
                        progress.update({
                            'phase': 'failed',
                            'message': 'Another dark capture was already accepted.',
                        })
                        task_data['progress'] = progress
                        task.data = task_data
                        task.setExpired()
                        continue

                    task_data = dict(task.data or {})
                    if dark_automation.task_cancel_requested(
                            db,
                            IndiAllSkyDbStateTable,
                            task,
                    ):
                        task_data['status'] = 'cancelled'
                        task_data['completed_utc'] = datetime.now(timezone.utc).isoformat()
                        task_data['capture_restored'] = True
                        progress = dict(task_data.get('progress') or {})
                        progress.update({
                            'phase': 'cancelled',
                            'message': 'Cancelled before normal capture paused.',
                        })
                        task_data['progress'] = progress
                        task.data = task_data
                        task.setExpired()
                        continue

                    if dark_automation.reject_task_for_config_drift(
                            task,
                            self._config_obj.config_id,
                            settings_match=dark_automation.configurations_match,
                    ):
                        logger.warning(
                            'Dark-library task requires a service reload before capture'
                        )
                        continue

                    logger.warning('Dark-library maintenance requested')
                    try:
                        capture_status = int(self._miscDb.getState('STATUS'))
                    except (NoResultFound, TypeError, ValueError):
                        capture_status = None
                    night_value = int(self.night_av[0])
                    night = bool(night_value) if night_value in (0, 1) else None
                    restore_state = dark_automation.determine_capture_restore_state(
                        self.config,
                        status=capture_status,
                        night=night,
                    )
                    task_data['capture_restore_state'] = restore_state
                    task_data['status'] = 'preparing'
                    progress = dict(task_data.get('progress') or {})
                    removal_task = task_data.get('operation') == 'flush'
                    if removal_task and restore_state == dark_automation.CAPTURE_RESTORE_PAUSED:
                        preparing_message = (
                            'Normal image capture is paused; preparing library deletion.'
                        )
                    elif removal_task and restore_state == dark_automation.CAPTURE_RESTORE_SLEEPING:
                        preparing_message = (
                            'Normal image capture is sleeping; preparing library deletion.'
                        )
                    elif removal_task and restore_state == dark_automation.CAPTURE_RESTORE_RUNNING:
                        preparing_message = (
                            'Finishing the current exposure before deleting the selected files.'
                        )
                    elif removal_task:
                        preparing_message = 'Preparing the selected library files for deletion.'
                    elif restore_state == dark_automation.CAPTURE_RESTORE_PAUSED:
                        preparing_message = (
                            'Normal image capture is paused; preparing dark capture.'
                        )
                    elif restore_state == dark_automation.CAPTURE_RESTORE_SLEEPING:
                        preparing_message = (
                            'Normal image capture is sleeping; preparing dark capture.'
                        )
                    elif restore_state == dark_automation.CAPTURE_RESTORE_RUNNING:
                        preparing_message = (
                            'Finishing the current exposure before dark capture.'
                        )
                    else:
                        preparing_message = 'Preparing the camera for dark capture.'
                    progress.update({
                        'phase': 'waiting_for_current_exposure',
                        'message': preparing_message,
                    })
                    task_data['progress'] = progress
                    task.data = task_data
                    task.setRunning()
                    self._dark_automation_task_id = task.id
                    self._requestCaptureWorkerStop()

                else:
                    logger.error('Unknown action: %s', action)
                    task.setFailed('Unknown action: {0:s}'.format(action))

            else:
                logger.error('Unmanaged queue %s', task.queue.name)
                task.setFailed('Unmanaged queue {0:s}'.format(task.queue.name))


    def _periodic_tasks(self):

        # Tasks that need to be run periodically
        now_time = time.time()

        if self.periodic_tasks_time > now_time:
            return

        # set next reconfigure time
        self.periodic_tasks_time = now_time + self.periodic_tasks_offset

        logger.warning('Periodic tasks triggered')


        # cleanup data
        if self.cleanup_tasks_time < now_time:
            self.cleanup_tasks_time = now_time + self.cleanup_tasks_offset

            self._flushOldTasks()
            self._systemHealthCheck()


        # aurora data update
        if self.aurora_tasks_time < now_time:
            self.aurora_tasks_time = now_time + self.aurora_tasks_offset

            logger.info('Creating aurora update task')
            self._updateAuroraData()


        # smoke data update
        if self.smoke_tasks_time < now_time:
            self.smoke_tasks_time = now_time + self.smoke_tasks_offset

            if self.config.get('SMOKE_ENABLE', True):
                logger.info('Creating smoke update task')
                self._updateSmokeData()


        # satellite tle data update
        if self.sat_data_tasks_time < now_time:
            self.sat_data_tasks_time = now_time + self.sat_data_tasks_offset

            # check if backoff cooldown is active
            try:
                sat_next_attempt = int(self._miscDb.getState('SATELLITE_TLE_NEXT_ATTEMPT_TS'))
            except (NoResultFound, ValueError, TypeError):
                sat_next_attempt = 0

            if sat_next_attempt > now_time:
                self.sat_data_tasks_time = sat_next_attempt
            else:
                logger.info('Creating satellite tle data update task')
                self._updateSatelliteTleData()


        # check if we need to backup database
        if self.backup_tasks_time < now_time:
            self.backup_tasks_time = now_time + self.backup_tasks_offset


            backup_db_period_s = self.config.get('BACKUP_DB_PERIOD_DAYS', 7) * 86400

            if backup_db_period_s > 0:
                try:
                    backup_db_ts = int(self._miscDb.getState('BACKUP_DB_TS'))
                except NoResultFound:
                    backup_db_ts = 0  # run immediately


                if backup_db_ts + backup_db_period_s < now_time:
                    logger.warning('Creating database backup task')
                    self._backupDatabase()


        # Allsky Map Ping integration
        if self.config.get('ALLSKYMAP', {}).get('ENABLE'):
            if self.allskymap_tasks_time < now_time:
                interval_mins = self.config['ALLSKYMAP'].get('INTERVAL', 10)
                if not isinstance(interval_mins, int) or interval_mins < 1:
                    interval_mins = 10
                self.allskymap_tasks_time = now_time + (interval_mins * 60)

                logger.info('Triggering Allsky Map Ping thread')
                self._triggerAllskyMapPing()


    def _updateAuroraData(self, task_state=TaskQueueState.QUEUED):

        active_cameras = IndiAllSkyDbCameraTable.query\
            .filter(IndiAllSkyDbCameraTable.hidden == sa_false())\
            .order_by(IndiAllSkyDbCameraTable.id.desc())


        for camera in active_cameras:
            self._enqueueVideoTask(
                'updateAuroraData',
                kwargs={'camera_id' : camera.id},
                task_state=task_state,
                target_queue=self.misc_q,
            )


    def _updateSmokeData(self, task_state=TaskQueueState.QUEUED):

        active_cameras = IndiAllSkyDbCameraTable.query\
            .filter(IndiAllSkyDbCameraTable.hidden == sa_false())\
            .order_by(IndiAllSkyDbCameraTable.id.desc())


        for camera in active_cameras:
            self._enqueueVideoTask(
                'updateSmokeData',
                kwargs={'camera_id' : camera.id},
                task_state=task_state,
                target_queue=self.misc_q,
            )


    def _updateSatelliteTleData(self, task_state=TaskQueueState.QUEUED):
        self._enqueueVideoTask(
            'updateSatelliteTleData',
            task_state=task_state,
            target_queue=self.misc_q,
        )


    def _backupDatabase(self, task_state=TaskQueueState.QUEUED):
        self._enqueueVideoTask(
            'backupDatabase',
            task_state=task_state,
            target_queue=self.video_q,
        )


    def updateConfigLocation(self, latitude, longitude, elevation, camera_id):
        logger.warning('Updating indi-allsky config with new geographic location')

        self.config['LOCATION_LATITUDE'] = round(float(latitude), 3)
        self.config['LOCATION_LONGITUDE'] = round(float(longitude), 3)
        self.config['LOCATION_ELEVATION'] = int(elevation)


        # save new config
        try:
            self._config_obj.save('system', '*Auto* Location updated')
            logger.info('Wrote new config')
        except ConfigSaveException:
            return


        #logger.info('Updating camera %d location %0.2f, %0.2f', camera_id, self.config['LOCATION_LATITUDE'], self.config['LOCATION_LONGITUDE'])
        try:
            camera = IndiAllSkyDbCameraTable.query\
                .filter(IndiAllSkyDbCameraTable.id == camera_id)\
                .one()

            camera.latitude = float(self.config['LOCATION_LATITUDE'])
            camera.longitude = float(self.config['LOCATION_LONGITUDE'])
            camera.elevation = int(self.config['LOCATION_ELEVATION'])

            db.session.commit()

        except NoResultFound:
            logger.error('Camera ID %d not found', camera_id)


    def updateConfigPaused(self, pause):
        if pause:
            logger.warning('Pausing capture')
        else:
            logger.warning('Unpausing capture')

        self.config['CAPTURE_PAUSE'] = bool(pause)

        # save new config
        try:
            self._config_obj.save('system', '*Auto* Pause/Unpause Capture')
            logger.info('Wrote new config')
        except ConfigSaveException:
            return


    def _enqueueVideoTask(
        self,
        action,
        kwargs=None,
        task_state=TaskQueueState.QUEUED,
        target_queue=None,
        deduplicate=True,
    ):
        """Enqueue a VIDEO-queue task unless an identical QUEUED task is pending."""
        job_kwargs = kwargs if kwargs is not None else {}
        jobdata = {
            'action' : action,
            'kwargs' : job_kwargs,
        }

        if deduplicate and task_state == TaskQueueState.QUEUED:
            queued_tasks = IndiAllSkyDbTaskQueueTable.query\
                .filter(IndiAllSkyDbTaskQueueTable.queue == TaskQueueQueue.VIDEO)\
                .filter(IndiAllSkyDbTaskQueueTable.state == TaskQueueState.QUEUED)\
                .all()

            stale_cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=60)
            expired_any = False

            for existing in queued_tasks:
                existing_data = existing.data or {}
                if (
                    existing_data.get('action') == action
                    and existing_data.get('kwargs', {}) == job_kwargs
                ):
                    if target_queue is self.misc_q and existing.createDate and existing.createDate < stale_cutoff:
                        logger.warning('Expiring stale misc task %s (id=%d)', action, existing.id)
                        existing.state = TaskQueueState.EXPIRED
                        expired_any = True
                        continue

                    logger.info('Task %s already queued (id=%d), skipping duplicate', action, existing.id)
                    return None

            if expired_any:
                db.session.commit()

        task = IndiAllSkyDbTaskQueueTable(
            queue=TaskQueueQueue.VIDEO,
            state=task_state,
            data=jobdata,
        )
        db.session.add(task)
        db.session.commit()

        q = target_queue if target_queue is not None else self.video_q
        q.put({'task_id' : task.id})
        return task


    def _triggerAllskyMapPing(self, task_state=TaskQueueState.QUEUED):
        return self._enqueueVideoTask(
            'sendAllskyMapPing',
            task_state=task_state,
            target_queue=self.misc_q,
        )

