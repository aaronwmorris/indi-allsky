"""Selection of darks and bad pixel maps with real library entries."""

import mmap
from datetime import datetime
from datetime import timedelta
from types import SimpleNamespace

import numpy
import pytest
from astropy.io import fits

from indi_allsky import constants
from indi_allsky.exceptions import CalibrationNotFound
from indi_allsky.flask import db
from indi_allsky.flask.miscDb import miscDb
from indi_allsky.flask.models import IndiAllSkyDbBadPixelMapTable
from indi_allsky.flask.models import IndiAllSkyDbCameraTable
from indi_allsky.flask.models import IndiAllSkyDbDarkFrameTable
from indi_allsky.processing import ImageProcessor
from indi_allsky.processing import _usable_calibration_frame


SHAPE = (6, 8)


@pytest.fixture
def library(app, tmp_path):
    camera = IndiAllSkyDbCameraTable(
        name='Calibration Selection',
        driver='simulator',
        friendlyName='Calibration Selection',
        uuid='calibration-selection',
        data={'camera_capabilities': {'frame': {'x': 100, 'y': 50}}},
    )
    db.session.add(camera)
    db.session.commit()

    count = 0

    def add(model, value, shape=SHAPE, size=SHAPE, origin=None, content=None, missing=False, **fields):
        nonlocal count
        count += 1
        path = tmp_path.joinpath('{0:d}.fit'.format(count))
        if content is not None:
            path.write_bytes(content)
        elif not missing:
            fits.writeto(path, numpy.full(shape, value, dtype=numpy.uint16))
        values = {
            'camera_id': camera.id, 'filename': str(path), 'bitdepth': 16, 'exposure': 10,
            'gain': 100.0, 'binmode': 1, 'temp': 10.0, 'active': True,
            'height': size[0] if size else None, 'width': size[1] if size else None,
            'data': {'frame_origin': {'x': origin[0], 'y': origin[1]}} if origin else {},
            # The newest entry is the first choice of otherwise equal entries.
            'createDate': datetime(2026, 1, 1) + timedelta(days=count),
        }
        values.update(fields)
        db.session.add(model(**values))
        db.session.commit()

    library = SimpleNamespace(
        camera=camera,
        dark=lambda value, **fields: add(IndiAllSkyDbDarkFrameTable, value, **fields),
        bpm=lambda value, **fields: add(IndiAllSkyDbBadPixelMapTable, value, **fields),
    )
    yield library
    for model in (IndiAllSkyDbDarkFrameTable, IndiAllSkyDbBadPixelMapTable):
        model.query.filter(model.camera_id == camera.id).delete()
    db.session.delete(camera)
    db.session.commit()


def _calibrated_image(library, shape=SHAPE, gain=100.0, exposure=10.0, bpm=False):
    processor = ImageProcessor.__new__(ImageProcessor)
    processor.config = {'IMAGE_CALIBRATE_BPM': bpm}
    processor.sensors_temp_av = {constants.SENSOR_TEMP_CCD_TEMP: 10.0}
    data = numpy.full(shape, 1000, dtype=numpy.uint16)
    return processor._apply_calibration(SimpleNamespace(
        hdulist=[SimpleNamespace(data=data)], camera_id=library.camera.id, image_bitpix=16,
        binning=1, gain=gain, exposure=exposure,
    ))


def _calibrate(library, **image):
    """Return the level that was subtracted from an image of 1000 ADU."""
    calibrated = _calibrated_image(library, **image)
    assert calibrated.min() == calibrated.max()
    return 1000 - int(calibrated.min())


UNUSABLE = {
    'missing file': {'missing': True},
    'empty file': {'content': b''},
    'no image file': {'content': b'x' * 5000},
    'truncated file': {'content': fits.Header([('SIMPLE', True), ('BITPIX', 16), ('NAXIS', 2), ('NAXIS1', 8), ('NAXIS2', 6)]).tostring().encode()},
    'other size': {'shape': (3, 4), 'size': (3, 4)},
    'other size in the file only': {'shape': (3, 4)},
    'other size without recorded dimensions': {'shape': (3, 4), 'size': None},
    'other sensor position': {'origin': (0, 0)},
    'slightly larger without a known position': {'shape': (8, 16), 'size': (8, 16)},
    'slightly larger at another position': {'shape': (8, 16), 'size': (8, 16), 'origin': (0, 0)},
    'much larger': {'shape': (6, 40), 'size': (6, 40), 'origin': (100, 50)},
}


@pytest.mark.parametrize('unusable', UNUSABLE.values(), ids=UNUSABLE.keys())
def test_usable_dark_is_found_behind_an_unusable_one(library, unusable):
    library.dark(40)
    library.dark(90, **unusable)
    assert _calibrate(library) == 40


@pytest.mark.parametrize('unusable', UNUSABLE.values(), ids=UNUSABLE.keys())
def test_unusable_bad_pixel_map_does_not_prevent_calibration(library, unusable):
    library.dark(40)
    library.bpm(90, **unusable)
    assert _calibrate(library, bpm=True) == 40
    library.bpm(70, createDate=datetime(2025, 1, 1))
    assert _calibrate(library, bpm=True) == 70


@pytest.mark.parametrize('unusable', UNUSABLE.values(), ids=UNUSABLE.keys())
def test_unusable_darks_alone_leave_the_image_uncalibrated(library, unusable):
    library.dark(90, **unusable)
    with pytest.raises(CalibrationNotFound):
        _calibrate(library)


def test_matching_and_unknown_sensor_positions_are_used(library):
    library.dark(40, size=None)  # entry of an older version
    assert _calibrate(library) == 40
    library.dark(50, origin=(100, 50))
    assert _calibrate(library) == 50


@pytest.mark.parametrize('size', (True, False), ids=('recorded size', 'unknown size'))
def test_masters_cover_a_frame_that_the_driver_has_cut_since(library, size):
    # ZWO and PlayerOne drivers can leave a slightly smaller frame at Bin 1
    # after an image with another binning.
    larger = (SHAPE[0] + 2, SHAPE[1] + 8)
    pattern = numpy.arange(larger[0] * larger[1], dtype=numpy.uint16).reshape(larger)
    library.dark(pattern, shape=larger, size=larger if size else None, origin=(100, 50))
    library.bpm(pattern * 2, shape=larger, size=larger if size else None, origin=(100, 50))

    calibrated = _calibrated_image(library, bpm=True)
    numpy.testing.assert_array_equal(1000 - calibrated, pattern[:SHAPE[0], :SHAPE[1]] * 2)


def test_color_images_use_color_masters(library):
    library.dark(40, shape=(3, ) + SHAPE)
    library.dark(90)
    assert _calibrate(library, shape=(3, ) + SHAPE) == 40


@pytest.mark.parametrize('captured,stored,light', (
    (10.0, 10, 10.0),
    (11.76, 12, 11.76),  # longest exposure of an IMX219
    (0.5, 1, 0.5),
))
def test_master_with_a_fractional_exposure_covers_images_of_that_length(library, app, tmp_path, captured, stored, light):
    path = tmp_path.joinpath('fraction.fit')
    fits.writeto(path, numpy.full(SHAPE, 60, dtype=numpy.uint16))
    metadata = {
        'createDate': datetime(2026, 1, 1), 'bitdepth': 16, 'exposure': captured, 'gain': 100.0,
        'binmode': 1, 'temp': 10.0, 'width': SHAPE[1], 'height': SHAPE[0],
    }
    database = miscDb({})
    dark = database.addDarkFrame(path, library.camera.id, dict(metadata))
    bad_pixel_map = database.addBadPixelMap(path, library.camera.id, dict(metadata))
    assert (dark.exposure, bad_pixel_map.exposure) == (stored, stored)
    assert _calibrate(library, exposure=light, bpm=True) == 60


def test_selected_frame_does_not_depend_on_the_open_file(library, tmp_path):
    # Astropy maps unscaled data, such as floats, into memory unless told otherwise.
    path = tmp_path.joinpath('float.fit')
    fits.writeto(path, numpy.full(SHAPE, 7, dtype=numpy.float32))
    library.dark(0, content=path.read_bytes())
    _, data = _usable_calibration_frame(IndiAllSkyDbDarkFrameTable.query, IndiAllSkyDbDarkFrameTable, SHAPE, None)
    assert (data == 7).all()
    while data is not None:
        assert not isinstance(data, (numpy.memmap, mmap.mmap))
        data = getattr(data, 'base', None)
