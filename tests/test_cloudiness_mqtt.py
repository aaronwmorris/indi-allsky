import importlib.util
import ssl
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock

import pytest

import indi_allsky
from indi_allsky import constants, cloudiness_mqtt


ROOT = Path(__file__).resolve().parents[1] / 'indi_allsky'


def _load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def mqtt_pipeline(monkeypatch):
    session = SimpleNamespace(add=Mock(), commit=Mock())
    flask = ModuleType('indi_allsky.flask')
    flask.__path__ = []
    flask.db = SimpleNamespace(session=session)
    flask.create_app = lambda: None
    models = ModuleType('indi_allsky.flask.models')
    models.TaskQueueState = SimpleNamespace(QUEUED='queued')
    models.TaskQueueQueue = SimpleNamespace(UPLOAD='upload')
    models.NotificationCategory = SimpleNamespace(UPLOAD='upload')

    class Task:
        id = 1
        state = None
        queue = None
        query = Mock()

        def __init__(self, **kwargs):
            self.data = kwargs['data']
            self.setRunning = Mock()
            self.setSuccess = Mock()
            self.setFailed = Mock()

    models.IndiAllSkyDbTaskQueueTable = Task
    flask.models = models
    misc_db = ModuleType('indi_allsky.flask.miscDb')
    misc_db.miscDb = lambda config: SimpleNamespace(addNotification=Mock())
    monkeypatch.setitem(sys.modules, 'indi_allsky.flask', flask)
    monkeypatch.setitem(sys.modules, 'indi_allsky.flask.models', models)
    monkeypatch.setitem(sys.modules, 'indi_allsky.flask.miscDb', misc_db)

    filetransfer = ModuleType('indi_allsky.filetransfer')
    filetransfer.__path__ = [str(ROOT / 'filetransfer')]
    monkeypatch.setitem(sys.modules, 'indi_allsky.filetransfer', filetransfer)
    monkeypatch.setattr(indi_allsky, 'filetransfer', filetransfer, raising=False)
    for name in ('generic', 'exceptions'):
        module = _load_module('indi_allsky.filetransfer.' + name, ROOT / 'filetransfer' / (name + '.py'))
        monkeypatch.setitem(sys.modules, module.__name__, module)
    filetransfer.exceptions = sys.modules['indi_allsky.filetransfer.exceptions']
    transport = _load_module('indi_allsky.filetransfer.test_transport', ROOT / 'filetransfer' / 'paho_mqtt.py')
    monkeypatch.setattr(transport, 'time', SimpleNamespace(time=Mock(side_effect=[float(i) for i in range(1000)])))
    filetransfer.paho_mqtt = transport.paho_mqtt

    paho = ModuleType('paho')
    paho.__path__ = []
    mqtt = ModuleType('paho.mqtt')
    mqtt.__path__ = []
    mqtt.MQTTException = type('MQTTException', (Exception,), {})
    mqtt.publish = ModuleType('paho.mqtt.publish')
    mqtt.publish.multiple = Mock()
    mqtt.enums = ModuleType('paho.mqtt.enums')
    mqtt.enums.MQTTProtocolVersion = SimpleNamespace(MQTTv5=5)
    paho.mqtt = mqtt
    for name, module in [('paho', paho), ('paho.mqtt', mqtt),
                         ('paho.mqtt.publish', mqtt.publish), ('paho.mqtt.enums', mqtt.enums)]:
        monkeypatch.setitem(sys.modules, name, module)

    upload = _load_module('indi_allsky.test_upload', ROOT / 'miscUpload.py')
    uploader = _load_module('indi_allsky.test_uploader', ROOT / 'uploader.py')
    return SimpleNamespace(
        upload=upload.miscUpload, uploader=uploader.FileUploader, uploader_module=uploader,
        task=Task, session=session, publish=mqtt.publish.multiple,
    )


def _config(cloudiness, mqtt=True):
    return {
        'TEMP_SENSOR': {'CLOUDINESS_INDEX_ENABLE': cloudiness},
        'MQTTPUBLISH': {
            'ENABLE': mqtt, 'TRANSPORT': 'tcp', 'PROTOCOL': 'MQTTv5',
            'HOST': 'broker', 'PORT': 1883, 'USERNAME': '', 'PASSWORD': '',
            'TLS': False, 'BASE_TOPIC': 'test', 'QOS': 0, 'PUBLISH_IMAGE': True,
        },
    }


def _run_task(pipeline, config, task, upload_q=None):
    pipeline.task.query.filter.return_value.filter.return_value.filter.return_value.one.return_value = task
    worker = pipeline.uploader(1, config, None, upload_q)
    worker.processUpload({'task_id': task.id})
    return worker


@pytest.mark.parametrize('before,after,old_mqtt,new_mqtt,queued', [
    (True, False, True, True, True),
    (True, False, True, False, True),
    (True, False, False, True, True),
    (True, False, False, False, False),
    (False, False, True, True, False),
    (False, True, True, True, False),
    (True, True, True, True, False),
])
def test_cloudiness_disable_queues_one_clear(mqtt_pipeline, before, after, old_mqtt, new_mqtt, queued):
    queue = Mock()
    upload = mqtt_pipeline.upload(_config(after, new_mqtt), queue, None)
    upload.mqtt_clear_cloudiness(_config(before, old_mqtt))
    upload.mqtt_clear_cloudiness(_config(after, new_mqtt))
    assert mqtt_pipeline.session.add.call_count == int(queued)
    assert queue.put.call_count == int(queued)
    if queued:
        task = mqtt_pipeline.session.add.call_args.args[0]
        assert task.data == {
            'action': constants.TRANSFER_MQTT,
            'metadata': {'cloudiness_index': ''},
            'cloudiness_clear': True,
        }
        _run_task(mqtt_pipeline, _config(False, new_mqtt), task)
        messages = mqtt_pipeline.publish.call_args.args[0]
        assert messages == [{'topic': 'test/cloudiness_index', 'payload': '', 'qos': 0, 'retain': True}]
        task.setSuccess.assert_called_once()


@pytest.mark.parametrize('enabled', [False, True])
def test_queued_reading_follows_current_feature_setting(mqtt_pipeline, tmp_path, enabled):
    image = tmp_path / 'image.jpg'
    image.write_bytes(b'image')
    task = mqtt_pipeline.task(data={
        'action': constants.TRANSFER_MQTT, 'local_file': str(image),
        'image_topic': 'latest', 'metadata': {'cloudiness_index': 42.0, 'other': 3},
    })
    _run_task(mqtt_pipeline, _config(enabled), task)
    messages = mqtt_pipeline.publish.call_args.args[0]
    topics = [message['topic'] for message in messages]
    assert topics == (['test/latest', 'test/cloudiness_index', 'test/other'] if enabled
                      else ['test/latest', 'test/other'])


def test_pending_clear_is_skipped_when_reenabled(mqtt_pipeline):
    task = mqtt_pipeline.task(data={
        'action': constants.TRANSFER_MQTT, 'cloudiness_clear': True,
        'metadata': {'cloudiness_index': ''},
    })
    _run_task(mqtt_pipeline, _config(True), task)
    mqtt_pipeline.publish.assert_not_called()
    task.setSuccess.assert_called_once()


def test_clear_publish_failure_is_reported(mqtt_pipeline):
    task = mqtt_pipeline.task(data={
        'action': constants.TRANSFER_MQTT, 'cloudiness_clear': True,
        'metadata': {'cloudiness_index': ''},
        'cloudiness_clear_retries': 3,
    })
    mqtt_pipeline.publish.side_effect = OSError('broker unavailable')
    _run_task(mqtt_pipeline, _config(False), task)
    task.setFailed.assert_called_once_with('Connection failure')


@pytest.mark.parametrize('retry_count, expected_delay', [(0, 5), (1, 15), (2, 30)])
def test_cloudiness_clear_retries_transient_connection_failures(mqtt_pipeline, monkeypatch, retry_count, expected_delay):
    queue = Mock()
    worker = mqtt_pipeline.uploader(1, _config(False), None, queue)
    task = mqtt_pipeline.task(data={
        'action': constants.TRANSFER_MQTT,
        'cloudiness_clear': True,
        'metadata': {'cloudiness_index': ''},
        'cloudiness_clear_retries': retry_count,
    })
    timer = Mock()
    timer_instance = SimpleNamespace(daemon=False, start=Mock())
    timer.return_value = timer_instance
    monkeypatch.setattr(mqtt_pipeline.uploader_module.threading, 'Timer', timer)

    assert worker._retry_cloudiness_clear(task) is True

    assert task.data['cloudiness_clear_retries'] == retry_count + 1
    assert task.state == 'queued'
    mqtt_pipeline.session.commit.assert_called_once()
    timer.assert_called_once_with(expected_delay, queue.put, args=({'task_id': task.id},))
    assert timer_instance.daemon is True
    timer_instance.start.assert_called_once_with()
    queue.put.assert_not_called()


def test_cloudiness_clear_stops_after_three_retries(mqtt_pipeline):
    worker = mqtt_pipeline.uploader(1, _config(False), None, Mock())
    task = mqtt_pipeline.task(data={
        'action': constants.TRANSFER_MQTT,
        'cloudiness_clear': True,
        'cloudiness_clear_retries': 3,
    })

    assert worker._retry_cloudiness_clear(task) is False
    mqtt_pipeline.session.commit.assert_not_called()


def test_cloudiness_clear_retries_connection_failure(mqtt_pipeline, monkeypatch):
    task = mqtt_pipeline.task(data={
        'action': constants.TRANSFER_MQTT,
        'cloudiness_clear': True,
        'metadata': {'cloudiness_index': ''},
    })
    queue = Mock()
    timer_instance = Mock()
    timer = Mock(return_value=timer_instance)
    monkeypatch.setattr(mqtt_pipeline.uploader_module.threading, 'Timer', timer)
    mqtt_pipeline.publish.side_effect = mqtt_pipeline.uploader_module.filetransfer.exceptions.ConnectionFailure('broker unavailable')

    _run_task(mqtt_pipeline, _config(False), task, queue)

    assert task.data['cloudiness_clear_retries'] == 1
    assert task.state == 'queued'
    task.setFailed.assert_not_called()
    timer.assert_called_once_with(5, queue.put, args=({'task_id': task.id},))
    timer_instance.start.assert_called_once_with()



def test_cloudiness_clear_does_not_retry_mqtt_certificate_failure(mqtt_pipeline, monkeypatch):
    task = mqtt_pipeline.task(data={
        'action': constants.TRANSFER_MQTT,
        'cloudiness_clear': True,
        'metadata': {'cloudiness_index': ''},
    })
    queue = Mock()
    timer = Mock()
    monkeypatch.setattr(mqtt_pipeline.uploader_module.threading, 'Timer', timer)
    mqtt_pipeline.publish.side_effect = ssl.SSLCertVerificationError('certificate verify failed')
    config = _config(False)
    config['MQTTPUBLISH']['TLS'] = True

    _run_task(mqtt_pipeline, config, task, queue)

    task.setFailed.assert_called_once_with('Certificate validation failure')
    assert task.data.get('cloudiness_clear_retries', 0) == 0
    timer.assert_not_called()


@pytest.mark.parametrize('image_topic, metadata, publish_image', [
    ('latest', {'exposure': 1.0}, True),
    ('latest', {'exposure': 1.0}, False),
    ('panorama', {}, True),
])
@pytest.mark.parametrize('error, failure, notification', [
    (ssl.SSLCertVerificationError('certificate verify failed'), 'Certificate validation failure', 'certificate'),
    # Other TLS and network errors are still connection failures.
    (ssl.SSLError('handshake failure'), 'Connection failure', 'connection'),
    (ConnectionRefusedError('refused'), 'Connection failure', 'connection'),
])
def test_every_image_publish_reports_mqtt_failures(
        mqtt_pipeline, monkeypatch, tmp_path, image_topic, metadata, publish_image, error, failure, notification):
    timer = Mock()
    monkeypatch.setattr(mqtt_pipeline.uploader_module.threading, 'Timer', timer)
    image = tmp_path / 'image.jpg'
    image.write_bytes(b'image')
    config = _config(False)
    config['MQTTPUBLISH'].update(TLS=True, PUBLISH_IMAGE=publish_image)
    mqtt_pipeline.upload(config, Mock(), None).mqtt_publish_image(image, image_topic, metadata)
    task = mqtt_pipeline.session.add.call_args.args[0]
    mqtt_pipeline.publish.side_effect = error

    worker = _run_task(mqtt_pipeline, config, task)

    mqtt_pipeline.publish.assert_called_once()
    task.setFailed.assert_called_once_with(failure)
    task.setSuccess.assert_not_called()
    worker._miscDb.addNotification.assert_called_once()
    assert worker._miscDb.addNotification.call_args.args[1] == notification
    timer.assert_not_called()
    assert image.exists()


def test_cloudiness_enable_publish_disable_clear_sequence(mqtt_pipeline, tmp_path):
    image = tmp_path / 'image.jpg'
    image.write_bytes(b'image')

    # An enabled image publishes the retained numeric value.
    publish_task = mqtt_pipeline.task(data={
        'action': constants.TRANSFER_MQTT,
        'local_file': str(image),
        'image_topic': 'latest',
        'metadata': {'cloudiness_index': 63.5},
    })
    _run_task(mqtt_pipeline, _config(True), publish_task)
    published = mqtt_pipeline.publish.call_args.args[0]
    assert {'topic': 'test/cloudiness_index', 'payload': 63.5, 'qos': 0, 'retain': True} in published

    # Disabling the feature queues and then publishes an empty retained value.
    queue = Mock()
    upload = mqtt_pipeline.upload(_config(False), queue, None)
    upload.mqtt_clear_cloudiness(_config(True))
    assert queue.put.call_count == 1
    clear_task = mqtt_pipeline.session.add.call_args.args[0]
    _run_task(mqtt_pipeline, _config(False), clear_task)
    cleared = mqtt_pipeline.publish.call_args.args[0]
    assert cleared == [{'topic': 'test/cloudiness_index', 'payload': '', 'qos': 0, 'retain': True}]
    clear_task.setSuccess.assert_called_once()


def test_unavailable_cloudiness_metadata_is_never_published_as_zero(mqtt_pipeline, tmp_path):
    image = tmp_path / 'image.jpg'
    image.write_bytes(b'image')
    task = mqtt_pipeline.task(data={
        'action': constants.TRANSFER_MQTT,
        'local_file': str(image),
        'image_topic': 'latest',
        'metadata': {'cloudiness_index': None},
    })

    _run_task(mqtt_pipeline, _config(True), task)

    messages = mqtt_pipeline.publish.call_args.args[0]
    cloudiness_message = next(
        message for message in messages if message['topic'] == 'test/cloudiness_index')
    assert cloudiness_message['payload'] is None


@pytest.mark.parametrize('retry_count, expected', [
    (0, 5), (1, 15), (2, 30), (3, None), (-1, None), ('0', None), (True, None),
])
def test_cloudiness_mqtt_retry_policy_is_bounded(retry_count, expected):
    assert cloudiness_mqtt.cloudiness_clear_retry_delay(retry_count) == expected


@pytest.mark.parametrize('before, after, old_mqtt, new_mqtt, expected', [
    (True, False, True, True, True),
    (True, False, True, False, True),
    (True, False, False, True, True),
    (True, False, False, False, False),
    (False, False, True, True, False),
    (False, True, True, True, False),
    (True, True, True, True, False),
])
def test_cloudiness_mqtt_transition_policy(before, after, old_mqtt, new_mqtt, expected):
    assert cloudiness_mqtt.should_queue_cloudiness_clear(
        _config(before, old_mqtt), _config(after, new_mqtt)
    ) is expected


def test_cloudiness_mqtt_metadata_filter_preserves_other_values():
    metadata = {'cloudiness_index': 42.0, 'temperature': 12.5}
    assert cloudiness_mqtt.metadata_without_cloudiness(metadata) == {'temperature': 12.5}
    assert metadata == {'cloudiness_index': 42.0, 'temperature': 12.5}
