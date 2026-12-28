"""Behaviour of the dark-capture process without a camera."""

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import cv2
import numpy
import pytest
from astropy.io import fits

import darks_automation
from indi_allsky import dark_automation
from indi_allsky import darks as darks_module
from indi_allsky import temperature
from indi_allsky.capture_control import capture_worker_ready
from indi_allsky.capture_state import CameraCapabilities
from indi_allsky.dark_validation import InvalidDarkMasterError
from indi_allsky.dark_validation import validate_dark_master_data
from indi_allsky.darks import DarkCapturePlanChanged
from indi_allsky.darks import IndiAllSkyDarks
from indi_allsky.darks import IndiAllSkyDarksAverage
from indi_allsky.darks import IndiAllSkyDarksSigmaClip
from indi_allsky.exceptions import BadImage
from indi_allsky.flask.models import IndiAllSkyDbCameraTable


@pytest.fixture
def clock(monkeypatch):
    state = SimpleNamespace(now=0.0)
    state.sleep = lambda seconds: setattr(state, 'now', state.now + seconds)
    monkeypatch.setattr(temperature, 'time', SimpleNamespace(monotonic=lambda: state.now))
    return state


@pytest.fixture
def capture(app, monkeypatch, tmp_path):
    monkeypatch.setattr(darks_module, 'IndiAllSkyConfig', lambda: SimpleNamespace(config={
        'CAMERA_INTERFACE': 'indi', 'IMAGE_FOLDER': str(tmp_path),
        'LOCATION_LATITUDE': 0.0, 'LOCATION_LONGITUDE': 0.0, 'LOCATION_ELEVATION': 0,
    }))
    capture = IndiAllSkyDarks()
    capture.indiclient = MagicMock(disconnected=False)
    capture.camera_server = 'indi_simulator_ccd'
    capture.automation_manifest = {'automation': True, 'temperature_range': 5.0}
    capture.progress_file = str(tmp_path.joinpath('progress.json'))
    return capture


def _progress(capture):
    return json.loads(Path(capture.progress_file).read_text(encoding='utf-8'))


# Cooling follows the measured temperature and can be cancelled.

def _cooler(capture, clock, readings, target_accepted=True):
    """readings: function of the elapsed seconds"""
    capture.indiclient.getCcdTemperature.side_effect = lambda: readings(clock.now)
    capture.indiclient.setCcdTemperature.return_value = target_accepted
    capture._sleep_interruptibly = clock.sleep


def test_cooling_ends_once_the_measured_temperature_is_stable(capture, clock):
    _cooler(capture, clock, lambda seconds: max(-10.0, 20.0 - seconds))
    capture._prepare_cooling(-10.0)
    assert clock.now == pytest.approx(34.5, abs=1.0)
    # The driver's own waiting cannot be cancelled.
    assert capture.indiclient.setCcdTemperature.call_args.kwargs == {'sync': False}
    assert _progress(capture)['phase'] == 'cooling'


def test_cooling_can_be_cancelled_at_once(capture, clock):
    _cooler(capture, clock, lambda seconds: 20.0)

    def sleep(seconds):
        clock.sleep(seconds)
        if clock.now >= 3:
            capture._shutdown = True
        capture._check_shutdown()

    capture._sleep_interruptibly = sleep
    with pytest.raises(KeyboardInterrupt):
        capture._prepare_cooling(-10.0)
    assert clock.now == 3


@pytest.mark.parametrize('reached,accepted', ((-6.0, True), (-4.0, False)))
def test_weak_cooler_is_accepted_only_within_the_temperature_range(capture, clock, reached, accepted):
    _cooler(capture, clock, lambda seconds: reached)
    if accepted:
        capture._prepare_cooling(-10.0)
    else:
        with pytest.raises(temperature.CoolingError, match='did not reach -10°C within 20 minutes'):
            capture._prepare_cooling(-10.0)
    assert clock.now == pytest.approx(1200, abs=1)


@pytest.mark.parametrize('refusal', (None, False))
def test_refused_target_temperature_stops_a_warm_capture(capture, clock, refusal):
    _cooler(capture, clock, lambda seconds: 20.0, target_accepted=refusal)
    with pytest.raises(temperature.CoolingError, match='does not accept a target temperature'):
        capture._prepare_cooling(-10.0)
    assert clock.now == 0


def test_refused_target_temperature_does_not_stop_a_temperature_series(capture, clock):
    capture.automation_manifest['temperature_series'] = True
    _cooler(capture, clock, lambda seconds: 20.0, target_accepted=None)
    capture._prepare_cooling(-10.0)


def test_working_cooler_refuses_a_temperature_series(capture, clock):
    # The cooler holds its target, so the series would wait without an end.
    capture.automation_manifest['temperature_series'] = True
    _cooler(capture, clock, lambda seconds: 20.0)
    with pytest.raises(temperature.CoolingError, match='keeps the sensor at -10°C'):
        capture._prepare_cooling(-10.0)
    assert clock.now == 0


def test_disconnected_camera_ends_the_cooling_wait(capture, clock):
    _cooler(capture, clock, lambda seconds: 20.0)
    capture.indiclient.disconnected = True
    with pytest.raises(temperature.CoolingError, match='disconnected'):
        capture._prepare_cooling(-10.0)


def test_qhy_target_equal_to_the_reading_is_sent_again(capture, clock):
    # Switching on the cooler selects 0°C, so the sensor warms up first.
    capture.camera_server = 'indi_qhy_ccd'
    _cooler(capture, clock, lambda seconds: -10.0 if seconds in (0, ) or seconds > 5 else -9.0)
    capture._prepare_cooling(-10.0)
    assert capture.indiclient.setCcdTemperature.call_count == 2


def test_qhy_cooler_that_stays_at_its_target_does_not_wait_20_minutes(capture, clock):
    capture.camera_server = 'indi_qhy_ccd'
    _cooler(capture, clock, lambda seconds: -10.0)
    capture._prepare_cooling(-10.0)
    assert clock.now == pytest.approx(60, abs=1)


@pytest.mark.parametrize('manifest,cooler_off', (
    ({'keep_cooler': True}, False),
    ({}, True),
))
def test_cooler_stays_on_between_capture_groups(capture, manifest, cooler_off):
    capture.automation_manifest.update(manifest)
    capture._camera_geometry = None
    capture._restore_camera_geometry = lambda: None
    capture._cleanup_capture()
    assert capture.indiclient.disableCcdCooler.called is cooler_off


def test_cooler_is_switched_off_when_a_group_fails(capture):
    capture.automation_manifest['keep_cooler'] = True
    capture._restore_camera_geometry = lambda: None
    with pytest.raises(RuntimeError):
        try:
            raise RuntimeError('camera error')
        finally:
            capture._cleanup_capture()
    assert capture.indiclient.disableCcdCooler.called


# A run must use the camera that the plan was made for.

@pytest.mark.parametrize('connected,allowed', (
    (SimpleNamespace(uuid='planned'), True),
    (SimpleNamespace(uuid='other'), False),
    (None, False),
))
def test_second_camera_of_the_same_model_is_refused(capture, connected, allowed):
    capture.automation_manifest['expected_camera_uuid'] = 'planned'
    capture._miscDb = MagicMock()
    capture._miscDb.findCamera.return_value = connected
    if allowed:
        capture._validate_camera_identity({})
    else:
        with pytest.raises(DarkCapturePlanChanged, match='camera identity'):
            capture._validate_camera_identity({})
        assert _progress(capture)['phase'] == 'review_required'
    assert not capture._miscDb.addCamera.called


class _CuttingDriver:
    """Cuts the frame for a binned image to whole steps and keeps it cut."""

    def __init__(self, width, height, binning, refuses=False):
        self.frame = [0, 0, width, height]
        self.binning = binning
        self.refuses = refuses
        self.commands = 0

    def setCcdBinning(self, binning):
        self.commands += 1
        self.binning = binning
        self.frame[2] = self.frame[2] // (binning * 4) * binning * 4
        self.frame[3] = self.frame[3] // (binning * 2) * binning * 2

    def setCcdFrame(self, *frame):
        self.commands += 1
        if not self.refuses:
            self.frame = list(frame)

    def getCcdFrame(self):
        return {name: {'current': value} for name, value in zip(('X', 'Y', 'WIDTH', 'HEIGHT'), self.frame)}

    def getCcdBinning(self):
        return {'current': self.binning}

    def getCcdInfo(self):
        return {'CCD_FRAME': self.getCcdFrame(), 'BINNING_INFO': self.getCcdBinning()}


@pytest.mark.parametrize('live,planned,refuses,expected', (
    ((9568, 6384, 4), (0, 0, 9576, 6388), False, ([0, 0, 9576, 6388], 1)),
    # Another frame, an unchanged one and a camera without a planned frame are left alone.
    ((4800, 3200, 1), (0, 0, 9576, 6388), False, None),
    ((9576, 6388, 1), (0, 0, 9576, 6388), False, None),
    ((9568, 6384, 4), None, False, None),
    ((9568, 6384, 4), (0, 0, None, None), False, None),
    ((9568, 6384, 4), (0, 0, 9576, 6388), True, ([0, 0, 9568, 6384], 1)),
))
def test_frame_cut_by_a_binned_normal_image_is_undone(capture, live, planned, refuses, expected):
    driver = capture.indiclient = _CuttingDriver(*live, refuses=refuses)
    capture.automation_manifest['source_frame'] = planned
    info = capture._undo_frame_cut(driver.getCcdInfo())
    assert info == driver.getCcdInfo()
    if expected is None:
        assert not driver.commands
        assert (*driver.frame[2:], driver.binning) == live
    else:
        assert (driver.frame, driver.binning) == expected


def test_series_restores_the_frame_before_the_plan_is_checked_again(capture, monkeypatch):
    steps = []
    capture._restore_camera_geometry = lambda: steps.append('restore')
    capture.indiclient.getCcdInfo.side_effect = lambda: steps.append('read') or {}
    capture._validate_automation_preflight = lambda capabilities: steps.append('check')
    capture._revalidate_temperature_series_plan()
    assert steps == ['restore', 'read', 'check']


@pytest.mark.parametrize('target,readings,captured,planned', (
    # one reading before every set, then the readings while waiting
    (10.0, [20.0, 18.0, 16.0, 14.0, 12.0, 10.0], [20.0, 18.0, 16.0, 14.0, 12.0, 10.0], [6, 6, 6, 6, 6, 6]),
    # A quick drop passes several steps: one set covers them all.
    (10.0, [20.0, 12.5, 12.3, 12.1, 12.0, 10.0], [20.0, 12.5, 12.0, 10.0], [6, 4, 4, 4]),
    (10.0, [20.0, 18.5, 5.0], [20.0, 5.0], [6, 2]),
    # Small swings and a rise do not repeat a step.
    (10.0, [20.0, 18.0, 18.4, 17.9, 19.0, 16.0, 9.0], [20.0, 18.0, 16.0, 9.0], [6, 6, 6, 4]),
    (None, [20.0, 12.5, 12.3, 11.9, 9.9], [20.0, 12.5, 11.9, 9.9], [None, None, None, None]),
))
def test_series_captures_each_temperature_step_once(capture, target, readings, captured, planned):
    remaining = iter(readings)
    sets = []

    def read():
        value = next(remaining, None)
        if value is None:
            raise KeyboardInterrupt
        capture.sensors_temp_av[darks_module.constants.SENSOR_TEMP_CCD_TEMP] = value
        return value

    capture._initialize = capture._pre_run_tasks = lambda: None
    capture._sleep_interruptibly = lambda seconds: None
    capture._read_temperature_series_value = read
    capture.temp_delta = 2.0
    capture.temperature_target = target
    capture._run = lambda stacking_class: sets.append((
        capture.sensors_temp_av[darks_module.constants.SENSOR_TEMP_CCD_TEMP],
        capture._progress_planned_temperature_sets,
    ))
    try:
        capture._run_temperature_series(IndiAllSkyDarksAverage)
    except KeyboardInterrupt:
        assert target is None
    assert [temperature for temperature, _ in sets] == pytest.approx(captured)
    assert [count for _, count in sets] == planned


@pytest.mark.parametrize('completed,outcome', (
    ([], 'no dark frames were taken'),
    ([{'gain': 1}], 'completed master sets remain active'),
))
def test_changed_plan_says_whether_masters_were_kept(capture, completed, outcome):
    capture._progress_completed_master_details = completed
    with pytest.raises(DarkCapturePlanChanged):
        capture._require_plan_review(['camera settings'])
    assert outcome in _progress(capture)['message']


# Unusable images and masters

def _start_exposures(
        capture, images, stacking_class=IndiAllSkyDarksAverage, count=3,
        shoot=lambda *args, **kwargs: None, temperatures=lambda: 10.0,
):
    capture.count = count
    capture._pre_shoot_reconfigure = lambda: None
    capture._resolve_automation_geometry = lambda *args: None
    capture.shoot = shoot
    capture.getCcdTemperature = temperatures
    capture._wait_for_image = images
    return capture._take_exposures(1.0, 1.0, 1, 'dark_{2:d}.fit', 'bpm_{2:d}.fit', stacking_class)


def test_camera_that_only_returns_bad_images_stops_the_run(capture):
    attempts = []

    def bad_image(exposure):
        attempts.append(exposure)
        raise BadImage('Invalid frame')

    with pytest.raises(RuntimeError, match='no usable image 5 times in a row: Invalid frame'):
        _start_exposures(capture, bad_image)
    assert len(attempts) == 5


def _cooled_set(capture, clock, readings, count=3):
    """Cool to -10°C and take a set, each image lasts 20 seconds."""
    _cooler(capture, clock, readings)
    capture.camera_id = 1
    capture._prepare_cooling(-10.0)
    images = []
    masters = []

    class Finished(Exception):
        pass

    class Stacker:
        def __init__(self, *args):
            pass

        def stack(self, folder, *args, master_temperature=None):
            masters.append((len(list(Path(folder).glob('*.fit'))), master_temperature))
            raise Finished

    def shoot(*args, **kwargs):
        clock.sleep(20)
        images.append(readings(clock.now))

    try:
        _start_exposures(
            capture,
            lambda exposure: fits.HDUList([fits.PrimaryHDU(numpy.ones((4, 4), dtype=numpy.uint16))]),
            stacking_class=Stacker, count=count, shoot=shoot, temperatures=lambda: readings(clock.now),
        )
    except Finished:
        pass
    return images, masters


def test_images_taken_without_cooler_power_are_replaced(capture, clock):
    # The power fails for 80 seconds after the first image.
    images, masters = _cooled_set(capture, clock, lambda seconds: 5.0 if 30 < seconds < 110 else -10.0)
    assert images == [-10.0, 5.0, -10.0, -10.0]
    assert masters == [(3, -10.0)]
    assert clock.now > 110


def test_temperature_script_does_not_look_like_a_lost_cooler(capture, clock):
    _cooler(capture, clock, lambda seconds: -10.0)
    capture.camera_id = 1
    capture._prepare_cooling(-10.0)
    capture.getCcdTemperature = lambda: 25.0
    assert capture._lost_cooling_temperature() is None


def test_cooler_that_stays_without_power_stops_the_run(capture, clock):
    with pytest.raises(temperature.CoolingError, match='did not reach -10°C within 20 minutes'):
        _cooled_set(capture, clock, lambda seconds: 20.0 if seconds > 30 else -10.0)


def test_cooler_that_fails_during_every_image_stops_the_run(capture, clock):
    exposing = []

    def reading(seconds):
        return 5.0 if exposing else -10.0

    _cooler(capture, clock, reading)
    capture._prepare_cooling(-10.0)
    capture._sleep_interruptibly = lambda seconds: (clock.sleep(seconds), exposing.clear())
    with pytest.raises(temperature.CoolingError, match='lost its temperature 5 times in a row'):
        _start_exposures(
            capture,
            lambda exposure: fits.HDUList([fits.PrimaryHDU(numpy.ones((4, 4), dtype=numpy.uint16))]),
            shoot=lambda *args, **kwargs: exposing.append(1), temperatures=lambda: 5.0,
        )


def test_small_changes_of_a_cooled_sensor_are_accepted(capture, clock):
    images, masters = _cooled_set(capture, clock, lambda seconds: -10.0 if seconds < 30 else -8.5)
    assert len(images) == 3
    assert masters == [(3, -9.0)]


@pytest.mark.parametrize('readings,stored', (
    ([15.1, 15.0, 17.9, 21.8], 17.45),  # a sensor that warms up during the set
    ([-9.9, -10.1, -10.0, -10.0], -10.0),
    ([15.0, -300.0, 17.0, -273.15], 16.0),  # a reading can fail
    ([-273.15] * 4, -273.15),  # camera without a sensor
))
def test_dark_is_stored_with_the_average_temperature_of_its_images(capture, readings, stored):
    remaining = iter(readings)
    capture.camera_id = 1
    masters = []

    class Finished(Exception):
        pass

    class Stacker:
        def __init__(self, *args):
            pass

        def stack(self, *args, master_temperature=None):
            masters.append(master_temperature)
            raise Finished

    with pytest.raises(Finished):
        _start_exposures(
            capture,
            lambda exposure: fits.HDUList([fits.PrimaryHDU(numpy.ones((4, 4), dtype=numpy.uint16))]),
            stacking_class=Stacker, count=4, temperatures=lambda: next(remaining),
        )
    assert masters == pytest.approx([stored])


@pytest.mark.parametrize('position', ({}, {'current': 0}))
def test_received_image_size_is_stored_for_the_next_plan(capture, db, position):
    # Only INDI cameras report a frame position.
    capabilities = CameraCapabilities.from_ccd_info({'CCD_FRAME': {
        'X': position, 'Y': position,
        'WIDTH': {'current': 4056, 'max': 4056}, 'HEIGHT': {'current': 3040, 'max': 3040},
    }})
    camera = IndiAllSkyDbCameraTable(name='size', data={'camera_capabilities': capabilities.to_dict()})
    db.session.add(camera)
    db.session.commit()
    capture.camera_id = camera.id
    capture._live_capabilities = capabilities
    capture.indiclient.getCcdBinning.return_value = {'current': 4}

    capture._resolve_automation_geometry(1332, 990, 4, 1)
    capture._resolve_automation_geometry(4056, 3040, 4, 3)
    learned = CameraCapabilities.from_camera(camera)
    assert [(learned.binned_width(4, planes), learned.binned_height(4, planes)) for planes in (1, 3)] == [
        (1332, 990), (4056, 3040),
    ]
    assert learned.binned_width(2) == 2028


@pytest.mark.parametrize('content', (None, b''))
def test_failed_exposure_is_taken_again(capture, tmp_path, content):
    # libcamera programs that fail leave no image file or an empty one.
    capture.image_q = MagicMock()
    exposures = []

    class Finished(Exception):
        pass

    def shoot(*args, **kwargs):
        image = tmp_path / '{0:d}.png'.format(len(exposures))
        exposures.append(image)
        if len(exposures) == 4:
            raise Finished
        if len(exposures) != 2:
            cv2.imwrite(str(image), numpy.ones((4, 4), dtype=numpy.uint16))
        elif content is not None:
            image.write_bytes(content)
        capture.image_q.get.return_value = {'filename': str(image)}

    with pytest.raises(Finished):
        _start_exposures(capture, capture._wait_for_image, shoot=shoot, count=3)
    assert _progress(capture)['current_frame'] == 3
    assert not any(image.exists() for image in exposures)


def test_single_bad_images_are_replaced(capture):
    attempts = []

    class Finished(Exception):
        pass

    def every_second_image_is_bad(exposure):
        attempts.append(exposure)
        if len(attempts) % 2:
            raise BadImage('Invalid frame')
        if len(attempts) > 14:
            raise Finished
        return fits.HDUList([fits.PrimaryHDU(numpy.ones((4, 4), dtype=numpy.uint16))])

    with pytest.raises(Finished):
        _start_exposures(capture, every_second_image_is_bad, count=20)


def test_a_finished_group_does_not_report_the_end_of_the_run(capture):
    messages = []
    capture.gain_list, capture.exposure_list = [0], [1, 5]
    capture._configure_target_profile = lambda: None
    capture._take_exposures = lambda *args: {'activated': 2, 'deactivated': 0}
    capture._publish_progress = lambda phase, message, **kwargs: messages.append((phase, message))

    capture._run_targeted(object)

    assert messages[-1] == ('capturing', 'Completed gain 0, exposure 1s.')


@pytest.mark.parametrize('planned', (16, None))
def test_dark_run_follows_the_bit_depth_of_the_received_files(capture, planned):
    capture.automation_manifest['bit_depth'] = planned
    capture._resolve_automation_format(fits.PrimaryHDU(numpy.ones((4, 4), dtype=numpy.uint8)))
    assert capture.automation_manifest['bit_depth'] == 8
    capture._publish_progress('capturing', '')
    assert _progress(capture)['resolved_bit_depth'] == 8


def test_temperature_series_checks_the_masters_against_the_received_files(capture, monkeypatch):
    checked = []
    monkeypatch.setattr(dark_automation, '_activate_generation', lambda db, models, task: checked.append(task))
    capture._run_targeted = lambda *args, **kwargs: capture.automation_manifest.update(
        width=1280, height=960, bit_depth=8,
    )
    capture.automation_manifest.update(task_id=1, groups=[{
        'id': 'night', 'capture_profile': 'night', 'capture_period': 'night', 'binning': 1,
        'bit_depth': 16, 'width': 1284, 'height': 964, 'gains': [0], 'exposures': [1], 'target_count': 1,
    }])
    capture._run_automation_temperature_set(object, 1)
    group = checked[0]['groups'][0]
    assert (group['width'], group['height'], group['bit_depth']) == (1280, 960, 8)


def test_color_images_are_averaged_and_recorded_as_such(capture, monkeypatch, tmp_path):
    capture.darks_dir = tmp_path
    capture.camera_id = 1
    capture.automation_manifest.update(task_id=1, method='sigmaclip')
    capture._expUtils = SimpleNamespace(GAIN_CURRENT=1.0, BINNING_CURRENT=1)
    capture._automation_frame_data = lambda *args: {'method': 'sigmaclip'}
    capture._miscDb = MagicMock()
    used = []

    class Stacker:
        def __init__(self, *args):
            used.append(type(self))

        def stack(self, source, output, *args, **kwargs):
            output.write_bytes(b'dark')
            return 1, 0

        buildBadPixelMap = stack

    class SigmaClip(Stacker):
        pass

    class Average(Stacker):
        pass

    monkeypatch.setattr(darks_module, 'IndiAllSkyDarksSigmaClip', SigmaClip)
    monkeypatch.setattr(darks_module, 'IndiAllSkyDarksAverage', Average)
    monkeypatch.setattr('indi_allsky.dark_automation.checkpoint_master_pair', lambda *args: {'activated': 2, 'deactivated': 0})

    _start_exposures(
        capture,
        lambda exposure: fits.HDUList([fits.PrimaryHDU(numpy.ones((3, 4, 4), dtype=numpy.uint16))]),
        stacking_class=SigmaClip,
    )

    assert used == [Average]
    metadata = capture._miscDb.addDarkFrame.call_args.args[-1]
    assert metadata['data']['dark_automation']['method'] == 'average'
    # Finished masters only appear under their final names.
    assert sorted(path.name for path in tmp_path.glob('*.fit')) == ['bpm_automation_1.fit', 'dark_automation_1.fit']


@pytest.mark.parametrize('dtype', (numpy.uint8, numpy.uint16, numpy.uint32, numpy.float32))
def test_sigma_clipping_rejects_a_single_outlier(tmp_path, dtype):
    source = tmp_path.joinpath('source')
    source.mkdir()
    noise = numpy.random.default_rng(1)
    for index in range(10):
        data = noise.integers(99, 102, (8, 8)).astype(dtype)
        if index == 4:
            data[2, 3] = 250
        hdu = fits.PrimaryHDU(data)
        hdu.header['BUNIT'] = 'ADU'
        hdu.writeto(source.joinpath('{0:d}.fit'.format(index)))
    stacker = IndiAllSkyDarksSigmaClip.__new__(IndiAllSkyDarksSigmaClip)
    stacker._expUtils = SimpleNamespace(GAIN_CURRENT=1.0, BINNING_CURRENT=1)
    stacker._bitmax = 0
    output = tmp_path.joinpath('master.fit')

    stacker.stack(source, output, 1.0, {'f': -32}.get(numpy.dtype(dtype).kind, 8 * numpy.dtype(dtype).itemsize))

    with fits.open(output) as hdulist:
        assert len(hdulist) == 1  # a mask or uncertainty would not fit the storage estimate
    master = fits.getdata(output)
    assert master.dtype.newbyteorder('=') == numpy.dtype(dtype)
    assert 99 <= master[2, 3] <= 101  # the average is 115
    assert abs(float(master.mean()) - 100) < 1


@pytest.mark.parametrize('count', (5, 10, 20))
def test_sigma_clipping_keeps_good_values_of_images_with_coarse_steps(tmp_path, count):
    """12 bit data in 16 bit files has steps of 16, often larger than the noise."""
    source = tmp_path.joinpath('source')
    source.mkdir()
    noise = numpy.random.default_rng(1)
    images = (numpy.rint(noise.normal(20.4, 0.6, (count, 64, 64))) * 16).astype(numpy.uint16)
    for index, data in enumerate(images):
        hdu = fits.PrimaryHDU(data)
        hdu.header['BUNIT'] = 'ADU'
        hdu.writeto(source.joinpath('{0:d}.fit'.format(index)))
    stacker = IndiAllSkyDarksSigmaClip.__new__(IndiAllSkyDarksSigmaClip)
    stacker._expUtils = SimpleNamespace(GAIN_CURRENT=1.0, BINNING_CURRENT=1)
    stacker._bitmax = 0
    output = tmp_path.joinpath('master.fit')

    stacker.stack(source, output, 1.0, 16)

    difference = numpy.abs(fits.getdata(output) - images.mean(axis=0))
    assert numpy.mean(difference > 1) < 0.01


@pytest.mark.parametrize('value', (numpy.nan, numpy.inf))
def test_master_with_invalid_values_is_rejected(value):
    data = numpy.ones((4, 4), dtype=numpy.float32)
    data[1, 1] = value
    with pytest.raises(InvalidDarkMasterError, match='invalid pixel values'):
        validate_dark_master_data(data)


# The controller learns the cause of a failure.

def test_launcher_reports_the_cause_of_a_failure(monkeypatch, tmp_path):
    progress_file = tmp_path.joinpath('progress.json')
    manifest_file = tmp_path.joinpath('manifest.json')
    manifest_file.write_text(json.dumps({
        'automation': True, 'method': 'average', 'frame_count': 3, 'progress_file': str(progress_file),
        'capture_period': 'night', 'binning': 1, 'gains': [1], 'exposures': [1],
    }), encoding='utf-8')
    capture = MagicMock()
    error = temperature.CoolingError('The camera cooler did not reach -10°C')
    capture.average.side_effect = error
    monkeypatch.setattr(darks_module, 'IndiAllSkyDarks', lambda: capture)
    monkeypatch.setattr(darks_automation, 'signal', MagicMock())
    monkeypatch.setattr(darks_automation, 'multiprocessing', MagicMock())

    assert darks_automation.main(['--manifest', str(manifest_file)]) == 1
    capture.report_failure.assert_called_once_with(error)


@pytest.mark.parametrize('alive,initialized,ready', (
    (True, True, True),
    (True, False, False),
    (False, True, False),
))
def test_capture_counts_as_restored_only_with_an_initialized_camera(alive, initialized, ready):
    worker = SimpleNamespace(
        is_alive=lambda: alive,
        camera_ready=SimpleNamespace(is_set=lambda: initialized),
    )
    assert capture_worker_ready(worker) is ready
    assert capture_worker_ready(None) is False
