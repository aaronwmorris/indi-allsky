import importlib.util
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock

import pytest

import indi_allsky
from indi_allsky import constants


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
    monkeypatch.setattr(transport, 'time', SimpleNamespace(time=Mock(side_effect=[0.0, 1.0])))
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
        upload=upload.miscUpload, uploader=uploader.FileUploader,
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


def _run_task(pipeline, config, task):
    pipeline.task.query.filter.return_value.filter.return_value.filter.return_value.one.return_value = task
    worker = pipeline.uploader(1, config, None, None)
    worker.processUpload({'task_id': task.id})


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
    })
    mqtt_pipeline.publish.side_effect = OSError('broker unavailable')
    _run_task(mqtt_pipeline, _config(False), task)
    task.setFailed.assert_called_once_with('Connection failure')
