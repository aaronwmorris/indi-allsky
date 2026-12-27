import ast
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from indi_allsky.exceptions import BackupFailure


REPO_ROOT = Path(__file__).resolve().parents[2]


def _load_method(rel_path, class_name, method_name, namespace):
    # Execute production methods without importing camera, D-Bus, or Flask app services.
    path = REPO_ROOT / rel_path
    tree = ast.parse(path.read_text(encoding='utf-8'))
    cls = next(
        node for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == class_name
    )
    method = next(
        node for node in cls.body
        if isinstance(node, ast.FunctionDef) and node.name == method_name
    )
    exec(compile(ast.Module(body=[method], type_ignores=[]), str(path), 'exec'), namespace)
    return namespace[method_name]


@pytest.mark.parametrize('mountpoint', ['/', '/var'])
def test_backup_check_available_space_uses_free_bytes(mountpoint):
    partitions = [
        SimpleNamespace(mountpoint='/boot'),
        SimpleNamespace(mountpoint=mountpoint),
    ]
    checked = []

    def low_free_usage(mp):
        checked.append(mp)
        return SimpleNamespace(total=32 * 1024**3, free=500 * 1024**2)

    ns = {
        'psutil': SimpleNamespace(
            disk_partitions=lambda all=True: partitions,
            disk_usage=low_free_usage,
        ),
        'logger': Mock(),
        'BackupFailure': BackupFailure,
    }
    check_space = _load_method(
        'indi_allsky/backup.py',
        'IndiAllskyDatabaseBackup',
        'checkAvailableSpace',
        ns,
    )

    with pytest.raises(
        BackupFailure,
        match=f'^Not enough available space on {re.escape(mountpoint)} filesystem$',
    ):
        check_space(SimpleNamespace())
    assert checked == [mountpoint]

    checked.clear()

    def enough_free_usage(mp):
        checked.append(mp)
        return SimpleNamespace(total=32 * 1024**3, free=2000 * 1024**2)

    ns['psutil'] = SimpleNamespace(
        disk_partitions=lambda all=True: partitions,
        disk_usage=enough_free_usage,
    )
    check_space(SimpleNamespace())
    assert checked == [mountpoint]


def test_darks_check_available_space_matches_exact_tmp_and_uses_free_bytes():
    partitions = [
        SimpleNamespace(mountpoint='/'),
        SimpleNamespace(mountpoint='/t'),
        SimpleNamespace(mountpoint='/tmp'),
        SimpleNamespace(mountpoint='/tmp2'),
    ]
    checked = []
    mock_logger = Mock()
    mock_sleep = Mock()

    def low_free_usage(mp):
        checked.append(mp)
        return SimpleNamespace(total=4 * 1024**3, free=100 * 1024**2)

    ns = {
        'psutil': SimpleNamespace(
            disk_partitions=lambda all=True: partitions,
            disk_usage=low_free_usage,
        ),
        'logger': mock_logger,
        'time': SimpleNamespace(sleep=mock_sleep),
    }
    check_space = _load_method(
        'indi_allsky/darks.py',
        'IndiAllSkyDarks',
        'checkAvailableSpace',
        ns,
    )

    check_space(SimpleNamespace())
    assert checked == ['/tmp']
    mock_logger.warning.assert_called_once()
    mock_sleep.assert_called_once_with(10)

    checked.clear()
    mock_logger.reset_mock()
    mock_sleep.reset_mock()

    def enough_free_usage(mp):
        checked.append(mp)
        return SimpleNamespace(total=4 * 1024**3, free=1000 * 1024**2)

    ns['psutil'] = SimpleNamespace(
        disk_partitions=lambda all=True: partitions,
        disk_usage=enough_free_usage,
    )
    check_space(SimpleNamespace())
    assert checked == ['/tmp']
    mock_logger.warning.assert_not_called()
    mock_sleep.assert_not_called()


@pytest.mark.parametrize('mountpoint', ['/', '/var'])
def test_upgrade_view_available_space_uses_free_bytes(mountpoint):
    partitions = [
        SimpleNamespace(mountpoint='/boot'),
        SimpleNamespace(mountpoint=mountpoint),
    ]
    checked = []

    def low_free_usage(mp):
        checked.append(mp)
        return SimpleNamespace(total=32 * 1024**3, free=500 * 1024**2)

    fake_form = Mock()
    fake_form.validate.return_value = True
    fake_form.errors = {}

    fake_app = SimpleNamespace(
        config={
            'LOGIN_DISABLED': True,
            'INDISERVER_SERVICE_NAME': 'indiserver',
            'ALLSKY_SERVICE_NAME': 'indi-allsky',
            'GUNICORN_SERVICE_NAME': 'gunicorn-indi-allsky',
            'UPGRADE_ALLSKY_SERVICE_NAME': 'upgrade-indi-allsky',
        },
        logger=Mock(),
    )
    fake_request = SimpleNamespace(
        json={
            'CAMERA_ID': '1',
            'SERVICE_HIDDEN': 'upgrade-indi-allsky',
            'COMMAND_HIDDEN': 'start',
        }
    )

    ns = {
        '__file__': '/opt/indi-allsky/indi_allsky/flask/views.py',
        'Path': Path,
        'IndiAllskySystemInfoForm': lambda data: fake_form,
        'request': fake_request,
        'app': fake_app,
        'current_user': SimpleNamespace(is_admin=True),
        'jsonify': lambda payload: payload,
        'psutil': SimpleNamespace(
            disk_partitions=lambda all=True: partitions,
            disk_usage=low_free_usage,
        ),
    }
    dispatch = _load_method(
        'indi_allsky/flask/views.py',
        'AjaxSystemInfoView',
        'dispatch_request',
        ns,
    )

    view = Mock()
    view.startSystemdUnit.return_value = 'started'

    payload, status = dispatch(view)
    assert status == 400
    assert payload == {
        'COMMAND_HIDDEN': [f'Not enough available space on {mountpoint} filesystem'],
    }
    assert checked == [mountpoint]
    view.startSystemdUnit.assert_not_called()

    checked.clear()

    def enough_free_usage(mp):
        checked.append(mp)
        return SimpleNamespace(total=32 * 1024**3, free=2000 * 1024**2)

    ns['psutil'] = SimpleNamespace(
        disk_partitions=lambda all=True: partitions,
        disk_usage=enough_free_usage,
    )

    result = dispatch(view)
    assert result == {'success-message': 'Job submitted'}
    assert checked == [mountpoint]
    view.startSystemdUnit.assert_called_once_with('upgrade-indi-allsky')
