from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from flask import current_app
import pytest

from indi_allsky import sensors_mapping
from indi_allsky.events import event_manager
from indi_allsky.flask import models, syncapi_views


@pytest.fixture
def station(tmp_path, monkeypatch, db):
    """Use the same Flask and database fixtures as the HTTP sync tests."""
    monkeypatch.setattr(event_manager, 'broadcast', lambda *args: None)
    monkeypatch.setattr(sensors_mapping, 'get_latest_sensors_payload', lambda config: {})
    camera = models.IndiAllSkyDbCameraTable(uuid='station', name='Station', local=False)
    db.session.add(camera)
    db.session.add(models.IndiAllSkyDbConfigTable(
        data={'IMAGE_FOLDER': str(tmp_path)}, level='1.0', note='sync test',
    ))
    db.session.commit()
    view = syncapi_views.SyncApiImageView()
    return camera, view, models


def metadata(stamp, offset, **extra):
    fields = dict(createDate=stamp, dayDate='20261024', utc_offset=offset, exposure=1,
                  exp_elapsed=1, gain=1, binmode=1, temp=0, adu=1, stable=True, moonmode=False,
                  moonphase=10, night=True, adu_roi=False, calibrated=False, stars=0,
                  sqm=10, detections=0, process_elapsed=1, height=100, width=100)
    fields.update(extra)
    return fields


@pytest.mark.parametrize(('original', 'wire', 'expected'), [
    (None, 0, 0), (None, 19800.0, 19800), (0, 7200, 0), (None, None, None),
])
def test_writer_preserves_known_capture_offset(station, tmp_path, original, wire, expected):
    camera, view, _ = station
    sensor = {'reading': 4}
    if original is not None:
        sensor['utc_offset'] = original
    row = view._miscDb.addImage(tmp_path / 'one.jpg', camera.id,
                                metadata(datetime(2026, 10, 24, 23), wire, data=sensor))
    assert row.data['reading'] == 4
    assert row.data.get('utc_offset') == expected
    assert ('utc_offset' in row.data) == (expected is not None)
    assert ('utc_offset' in sensor) == (original is not None)


def test_sync_keeps_both_occurrences_and_retries(station, tmp_path):
    camera, view, models = station
    wall = datetime(2026, 10, 25, 2, 15)
    pixels = [[2, 4, 8]] * 5

    def upload(offset, payload, *, overwrite=False, **extra):
        upload_path = tmp_path / 'request.jpg'
        upload_path.write_bytes(payload)
        stamp = wall.replace(tzinfo=timezone(timedelta(seconds=offset))).timestamp()
        info = metadata(stamp, offset, keogram_pixels=pixels, **extra)
        return view.processPost(camera, info, upload_path, overwrite=overwrite)

    first = upload(7200, b'first capture')
    later = upload(3600, b'later capture')
    assert first.id != later.id and first.createDate == later.createDate == wall
    assert first.data['utc_offset'] == 7200 and later.data['utc_offset'] == 3600
    assert first.getFilesystemPath().name == f'ccd{camera.id}_20261025_021500.jpg'
    assert later.getFilesystemPath().name == f'ccd{camera.id}_20261025_021500_1792890900.jpg'
    with pytest.raises(syncapi_views.EntryExists):
        upload(7200, b'duplicate POST')
    assert upload(7200, b'first capture', overwrite=True).id == first.id
    assert upload(3600, b'later capture', overwrite=True).id == later.id
    assert first.getFilesystemPath().read_bytes() == b'first capture'
    assert later.getFilesystemPath().read_bytes() == b'later capture'
    pixels = [[3, 5, 9]] * 5
    corrected = upload(3600, b'corrected', overwrite=True, stars=42)
    assert corrected.id == later.id and corrected.stars == 42
    assert corrected.getFilesystemPath().read_bytes() == b'corrected'
    assert first.getFilesystemPath().read_bytes() == b'first capture'
    assert models.IndiAllSkyDbImageTable.query.count() == 2
    samples = models.IndiAllSkyDbLongTermKeogramTable
    assert [(s.ts, s.r1) for s in samples.query.order_by(samples.ts)] == [(1792887300, 2), (1792890900, 3)]


def test_remote_retry_preserves_legacy_file_and_fills_missing_media(station, tmp_path):
    camera, view, _ = station
    wall = datetime(2026, 10, 25, 2, 15)
    folder = view.getImageFolder(wall, True, camera)
    path = folder / f'ccd{camera.id}_20261025_021500.jpg'
    path.write_bytes(b'archived camera frame')
    legacy = view._miscDb.addImage(path, camera.id, metadata(wall, None))
    stamp = wall.replace(tzinfo=timezone.utc).timestamp()
    info = metadata(stamp, 0)
    upload = tmp_path / 'request.jpg'
    upload.write_bytes(b'archived camera frame')
    with pytest.raises(syncapi_views.EntryExists):
        view.processPost(camera, info, upload)
    assert not upload.exists() and path.read_bytes() == b'archived camera frame'
    upload.write_bytes(b'')
    new = view.processPost(camera, info, upload)
    assert new.id != legacy.id and not new.getFilesystemPath().exists()
    upload.write_bytes(b'other exposure')
    assert view.processPost(camera, info, upload).id == new.id
    assert new.getFilesystemPath().read_bytes() == b'other exposure'
    assert path.read_bytes() == b'archived camera frame'


def test_put_can_change_image_format_without_replacing_the_other_fold(station, tmp_path):
    camera, view, models = station
    upload = tmp_path / 'upload.jpg'
    upload.write_bytes(b'early')
    early = view.processPost(camera, metadata(1792887300, 7200), upload)
    upload.write_bytes(b'late')
    late = view.processPost(camera, metadata(1792890900, 3600), upload)
    original = late.getFilesystemPath()
    replacement = tmp_path / 'upload.png'
    replacement.write_bytes(b'png')
    updated = view.processPost(camera, metadata(1792890900, 3600), replacement, overwrite=True)
    assert updated.id == late.id
    assert updated.getFilesystemPath() == original.with_suffix('.png')
    assert updated.getFilesystemPath().read_bytes() == b'png'
    assert not original.exists()
    assert early.getFilesystemPath().read_bytes() == b'early'
    assert models.IndiAllSkyDbImageTable.query.count() == 2


def test_delayed_upload_uses_capture_time_not_receiver_current_offset(station, tmp_path, monkeypatch):
    camera, view, _ = station
    receiver_zone = ZoneInfo('America/New_York')

    class ReceiverClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return SimpleNamespace(astimezone=lambda: datetime(2026, 7, 15, 12, tzinfo=receiver_zone))

        @classmethod
        def fromtimestamp(cls, stamp, tz=None):
            if tz is None:
                return datetime.fromtimestamp(stamp, receiver_zone).replace(tzinfo=None)
            return datetime.fromtimestamp(stamp, tz)

    monkeypatch.setattr(syncapi_views, 'datetime', ReceiverClock)
    wall = datetime(2026, 1, 10, 2, 15)
    source_offset = 19800
    stamp = wall.replace(tzinfo=timezone(timedelta(seconds=source_offset))).timestamp()
    upload = tmp_path / 'received.jpg'
    upload.write_bytes(b'image')
    row = view.processPost(camera, metadata(stamp, source_offset), upload)
    assert row.createDate == wall and row.data['utc_offset'] == source_offset


def test_concurrent_sync_retries_reserve_one_file_per_instant(station, tmp_path):
    camera, view, models = station
    station_id = SimpleNamespace(id=camera.id, uuid=camera.uuid)
    app = current_app._get_current_object()
    barrier = Barrier(3)
    wall = datetime(2026, 10, 25, 2, 15)

    def send(index, offset):
        with app.app_context():
            upload = tmp_path / f'transfer_{index}.jpg'
            upload.write_bytes(str(offset).encode())
            stamp = wall.replace(tzinfo=timezone(timedelta(seconds=offset))).timestamp()
            barrier.wait(timeout=10)
            return view.processPost(station_id, metadata(stamp, offset), upload, overwrite=True).id

    with ThreadPoolExecutor(max_workers=3) as pool:
        sent = [pool.submit(send, i, offset) for i, offset in enumerate((7200, 3600, 7200))]
        ids = [future.result(timeout=10) for future in sent]
    assert ids[0] == ids[2] and ids[0] != ids[1]
    for row in models.IndiAllSkyDbImageTable.query.all():
        assert row.getFilesystemPath().read_bytes() == str(row.data['utc_offset']).encode()
