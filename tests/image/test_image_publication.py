from datetime import datetime
import errno
from types import SimpleNamespace

import cv2
import numpy
import pytest

from indi_allsky import constants
from indi_allsky import image as image_module


@pytest.fixture
def capture(tmp_path):
    worker = image_module.ImageWorker.__new__(image_module.ImageWorker)
    worker.image_dir = tmp_path / 'images'
    worker.image_dir.mkdir()
    archive_dir = tmp_path / 'exposures'
    archive_dir.mkdir()
    worker._getImageFolder = lambda *args: archive_dir
    worker.filename_t = 'ccd{0:d}_{1:s}.{2:s}'
    worker.config = {'IMAGE_FILE_TYPE': 'png', 'IMAGE_FILE_COMPRESSION': {'png': 0}}
    worker.night_av = [0] * (constants.NIGHT_NIGHT + 1)
    worker.night_av[constants.NIGHT_NIGHT] = 1
    captured = datetime(2026, 12, 27, 12, 30)
    frame = SimpleNamespace(exp_date=captured, day_date=captured.date(), camera_id=1)
    image = numpy.random.default_rng(42).integers(0, 256, (1024, 1024, 3), dtype=numpy.uint8)
    return worker, archive_dir, frame, image


def test_latest_and_archive_are_published_atomically_with_streaming_copy(capture, monkeypatch):
    worker, archive_dir, frame, image = capture
    latest = worker.image_dir / 'latest.png'
    latest.write_bytes(b'old image')
    expected_archive = archive_dir / 'ccd1_20261227_123000.png'
    replace = image_module.os.replace
    copyfileobj = image_module.shutil.copyfileobj
    replacements = []
    read_sizes = []

    def observe_replace(source, destination):
        source = image_module.Path(source)
        destination = image_module.Path(destination)
        assert source.parent == destination.parent
        if destination == latest:
            assert latest.read_bytes() == b'old image'
        else:
            assert destination == expected_archive
            assert not destination.exists()
            assert source.read_bytes() == latest.read_bytes()
        replacements.append(destination)
        replace(str(source), str(destination))

    class BoundedReader:
        def __init__(self, source):
            self.source = source

        def read(self, size=-1):
            assert size > 0
            read_sizes.append(size)
            return self.source.read(size)

    def observe_copy(source, destination):
        copyfileobj(BoundedReader(source), destination)

    monkeypatch.setattr(image_module.os, 'replace', observe_replace)
    monkeypatch.setattr(image_module.shutil, 'copyfileobj', observe_copy)

    result_latest, result_archive = worker.write_img(image, frame, SimpleNamespace())

    assert (result_latest, result_archive) == (latest, expected_archive)
    assert replacements == [latest]
    assert len(read_sizes) > 2
    assert latest.read_bytes() == expected_archive.read_bytes()
    assert numpy.array_equal(cv2.imread(str(latest)), image)
    assert list(worker.image_dir.iterdir()) == [latest]
    assert list(archive_dir.iterdir()) == [expected_archive]


def test_failed_encoding_preserves_latest_and_cleans_temp(capture, monkeypatch):
    worker, archive_dir, frame, image = capture
    latest = worker.image_dir / 'latest.png'
    latest.write_bytes(b'old image')
    monkeypatch.setattr(image_module.cv2, 'imwrite', lambda *args: False)

    with pytest.raises(OSError, match='Failed to write PNG'):
        worker.write_img(image, frame, SimpleNamespace())

    assert latest.read_bytes() == b'old image'
    assert list(worker.image_dir.iterdir()) == [latest]
    assert list(archive_dir.iterdir()) == []


def test_failed_archive_copy_never_publishes_partial_file(capture, monkeypatch):
    worker, archive_dir, frame, image = capture

    def fail_copy(source, destination):
        destination.write(source.read(64))
        raise OSError('copy failed')

    monkeypatch.setattr(image_module.shutil, 'copyfileobj', fail_copy)

    with pytest.raises(OSError, match='copy failed'):
        worker.write_img(image, frame, SimpleNamespace())

    latest = worker.image_dir / 'latest.png'
    assert numpy.array_equal(cv2.imread(str(latest)), image)
    assert list(worker.image_dir.iterdir()) == [latest]
    assert list(archive_dir.iterdir()) == []


def test_short_archive_copy_never_publishes_partial_file(capture, monkeypatch):
    worker, archive_dir, frame, image = capture

    def short_copy(source, destination):
        destination.write(source.read(64))

    monkeypatch.setattr(image_module.shutil, 'copyfileobj', short_copy)

    with pytest.raises(OSError, match='Incomplete archive image copy'):
        worker.write_img(image, frame, SimpleNamespace())

    assert numpy.array_equal(cv2.imread(str(worker.image_dir / 'latest.png')), image)
    assert list(archive_dir.iterdir()) == []


def test_failed_archive_link_cleans_temp(capture, monkeypatch):
    worker, archive_dir, frame, image = capture
    def fail_archive_link(source, destination):
        raise OSError('archive link failed')

    monkeypatch.setattr(image_module.os, 'link', fail_archive_link)

    with pytest.raises(OSError, match='archive link failed'):
        worker.write_img(image, frame, SimpleNamespace())

    assert numpy.array_equal(cv2.imread(str(worker.image_dir / 'latest.png')), image)
    assert list(archive_dir.iterdir()) == []


def test_failed_latest_rename_preserves_previous_image(capture, monkeypatch):
    worker, archive_dir, frame, image = capture
    latest = worker.image_dir / 'latest.png'
    latest.write_bytes(b'old image')

    def fail_replace(source, destination):
        raise OSError('rename failed')

    monkeypatch.setattr(image_module.os, 'replace', fail_replace)

    with pytest.raises(OSError, match='rename failed'):
        worker.write_img(image, frame, SimpleNamespace())

    assert latest.read_bytes() == b'old image'
    assert list(worker.image_dir.iterdir()) == [latest]
    assert list(archive_dir.iterdir()) == []


def test_concurrent_archive_publication_never_overwrites_existing_file(capture, monkeypatch):
    worker, archive_dir, frame, image = capture
    expected_archive = archive_dir / 'ccd1_20261227_123000.png'
    existing_contents = b'archive published by competing writer'
    link = image_module.os.link

    def publish_competing_archive(source, destination):
        destination = image_module.Path(destination)
        destination.write_bytes(existing_contents)
        # The competing writer wins immediately before our atomic publication.
        link(source, destination)

    monkeypatch.setattr(image_module.os, 'link', publish_competing_archive)

    result_latest, result_archive = worker.write_img(image, frame, SimpleNamespace())

    assert result_latest == worker.image_dir / 'latest.png'
    assert result_archive is None
    assert expected_archive.read_bytes() == existing_contents
    assert list(archive_dir.iterdir()) == [expected_archive]


@pytest.mark.parametrize('error_number', [
    errno.EPERM,
    errno.ENOTSUP,
    errno.EXDEV,
])
def test_unsupported_archive_hard_links_fall_back_to_atomic_replace(capture, monkeypatch, error_number):
    worker, archive_dir, frame, image = capture
    expected_archive = archive_dir / 'ccd1_20261227_123000.png'
    replace = image_module.os.replace
    replacements = []

    def unsupported_link(source, destination):
        raise OSError(error_number, 'hard links are not supported')

    def observe_replace(source, destination):
        source = image_module.Path(source)
        destination = image_module.Path(destination)
        assert source.parent == destination.parent
        if destination == worker.image_dir / 'latest.png':
            replace(str(source), str(destination))
            return

        assert destination == expected_archive
        assert not destination.exists()
        assert source.read_bytes() == (worker.image_dir / 'latest.png').read_bytes()
        replacements.append(destination)
        replace(str(source), str(destination))

    monkeypatch.setattr(image_module.os, 'link', unsupported_link)
    monkeypatch.setattr(image_module.os, 'replace', observe_replace)

    result_latest, result_archive = worker.write_img(image, frame, SimpleNamespace())

    assert result_latest == worker.image_dir / 'latest.png'
    assert result_archive == expected_archive
    assert replacements == [expected_archive]
    assert expected_archive.read_bytes() == result_latest.read_bytes()
    assert list(archive_dir.iterdir()) == [expected_archive]


def test_unsupported_hard_link_fallback_serializes_concurrent_publishers(capture, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    worker, archive_dir, frame, image = capture
    second_worker = image_module.ImageWorker.__new__(image_module.ImageWorker)
    second_worker.__dict__.update(worker.__dict__)

    def unsupported_link(source, destination):
        raise OSError(errno.EPERM, 'hard links are not supported')

    monkeypatch.setattr(image_module.os, 'link', unsupported_link)

    # Both writers target the same archive name. The directory lock must let
    # only one fallback rename publish it; the other writer must skip it.
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(
            lambda item: item.write_img(image, frame, SimpleNamespace()),
            (worker, second_worker),
        ))

    assert sum(archive is not None for _, archive in results) == 1
    archives = list(archive_dir.iterdir())
    assert len(archives) == 1
    assert archives[0].read_bytes() == (worker.image_dir / 'latest.png').read_bytes()
    assert numpy.array_equal(cv2.imread(str(archives[0])), image)


def test_unsupported_hard_link_fallback_does_not_replace_racing_archive(capture, monkeypatch):
    worker, archive_dir, frame, image = capture
    expected_archive = archive_dir / 'ccd1_20261227_123000.png'
    existing_contents = b'archive published by competing writer'

    def competing_link(source, destination):
        image_module.Path(destination).write_bytes(existing_contents)
        raise OSError(errno.EPERM, 'hard links are not supported')

    monkeypatch.setattr(image_module.os, 'link', competing_link)

    result_latest, result_archive = worker.write_img(image, frame, SimpleNamespace())

    assert result_latest == worker.image_dir / 'latest.png'
    assert result_archive is None
    assert expected_archive.read_bytes() == existing_contents
    assert list(archive_dir.iterdir()) == [expected_archive]
