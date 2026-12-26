"""Light and dark FITS frames carry the connected camera's serial number
(CAMSN) and the camera's database UUID (CAMUUID), so frames from different
units of the same model can be told apart."""
import ast
from pathlib import Path
from types import SimpleNamespace

import pytest
from astropy.io import fits
import numpy


ROOT = Path(__file__).resolve().parents[1]


def identity_block(filename):
    # The statements from `live_serial = ...` through the CAMUUID header
    tree = ast.parse((ROOT / 'indi_allsky' / filename).read_text(encoding='utf-8'))
    for node in ast.walk(tree):
        body = getattr(node, 'body', None)
        if not isinstance(body, list):
            continue
        for i, stmt in enumerate(body):
            if isinstance(stmt, ast.Assign) and ast.unparse(stmt.targets[0]) == 'live_serial':
                block = body[i:i + 3]
                assert 'CAMUUID' in ast.unparse(block[-1])
                return compile(ast.fix_missing_locations(ast.Module(body=block, type_ignores=[])), filename, 'exec')
    raise AssertionError('camera identity block not found in {0}'.format(filename))


def new_hdulist():
    return fits.HDUList([fits.PrimaryHDU(numpy.zeros((2, 2), dtype=numpy.uint16))])


@pytest.mark.parametrize('serial', ['B1C963', None])
def test_light_frames_identify_the_camera(serial):
    hdulist = new_hdulist()
    camera = SimpleNamespace(data={'LIVE_SERIAL': serial}, uuid='0f1e2d3c-0000-4000-8000-000000000001')
    exec(identity_block('processing.py'), {'camera': camera, 'hdulist': hdulist})

    header = hdulist[0].header
    assert header['CAMUUID'] == camera.uuid
    if serial:
        assert header['CAMSN'] == serial
    else:
        assert 'CAMSN' not in header  # never guess a serial


def test_light_frames_without_camera_data():
    hdulist = new_hdulist()
    camera = SimpleNamespace(data=None, uuid=None)
    exec(identity_block('processing.py'), {'camera': camera, 'hdulist': hdulist})
    assert 'CAMSN' not in hdulist[0].header
    assert 'CAMUUID' not in hdulist[0].header


@pytest.mark.parametrize('serial', ['B1C963', None])
def test_dark_frames_identify_the_camera(serial):
    hdulist = new_hdulist()
    darks = SimpleNamespace(ccd_info={'SERIALNUMBER_INFO': {'text': serial}},
                            camera_uuid='0f1e2d3c-0000-4000-8000-000000000002')
    exec(identity_block('darks.py'), {'self': darks, 'hdulist': hdulist})

    header = hdulist[0].header
    assert header['CAMUUID'] == darks.camera_uuid
    assert header.get('CAMSN') == serial
