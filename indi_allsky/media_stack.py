"""Select and stream source images for keograms and star trails."""
from importlib import import_module
import logging
from pathlib import Path

import cv2
from PIL import Image

from .exceptions import KeogramMismatchException

# Older stations have only the original camera pixels. If available, use the
# saved orientation for both scheduled stacks and any later regeneration.
try:
    aligned_media = import_module('.aligned_media', __package__)
except ModuleNotFoundError as exc:
    if exc.name != __package__ + '.aligned_media':
        raise
    aligned_media = None

logger = logging.getLogger('indi_allsky')


def read_frame(path):
    if path.suffix.lower() in ('.jpg', '.jpeg'):
        import simplejpeg
        with path.open('rb') as stream:
            return simplejpeg.decode_jpeg(stream.read(), colorspace='BGR')
    if path.suffix.lower() == '.png':
        return cv2.imread(str(path), cv2.IMREAD_COLOR)
    import numpy
    with Image.open(path) as image:
        return cv2.cvtColor(numpy.array(image), cv2.COLOR_RGB2BGR)


def stack_entries(entries):
    """Select one coordinate system and count the rows before processing the stack."""
    if aligned_media is None:
        return entries, entries.count()
    from .flask.models import IndiAllSkyDbImageTable
    return aligned_media.stack_entries(entries, IndiAllSkyDbImageTable)


def process_frames(config, entries, kg, stg, checkpoint=None):
    """Use the same ordered sources, skip and quality filters as normal generation."""
    remap = aligned_media.SkyRemap() if aligned_media is not None else None
    # On a storage failure, release the suspended database cursor and stop
    # reporting progress before the caller rolls back or closes its session.
    rows = iter(entries)
    try:
        for i, entry in enumerate(rows):
            if i % 50 == 0:
                logger.info('Processing frame %d for keogram / star trails', i)
                if checkpoint is not None:
                    checkpoint()
            path = Path(entry.getFilesystemPath())
            try:
                if not path.stat().st_size:
                    continue
                data = read_frame(path)
            except (OSError, ValueError, cv2.error) as exc:
                if isinstance(exc, OSError) and exc.errno is not None and not isinstance(exc, FileNotFoundError):
                    raise
                logger.warning('Skipping unavailable image %s: %s', path, exc)
                continue
            if data is None:
                continue
            try:
                if remap is not None:
                    aligned_media.process_stack_frame(entry, path, data, remap, kg, stg,
                                                      config.get('STARTRAILS_USE_DB_DATA', True))
                    continue
                if kg is not None:
                    try:
                        kg.processImage(data, path.stat().st_mtime)
                    except KeogramMismatchException as exc:
                        logger.warning('Skipping incompatible keogram image: %s', exc)
                if stg is not None:
                    saved = config.get('STARTRAILS_USE_DB_DATA', True)
                    stg.processImage(path, data, entry.binmode, adu=entry.adu if saved else None,
                                     star_count=entry.stars if saved else None)
            except FileNotFoundError as exc:
                # A source may expire after decoding. Missing output or scratch
                # directories are storage errors and must still reach the caller.
                if exc.filename != str(path):
                    raise
                logger.warning('Source image disappeared while stacking: %s', path)
    finally:
        if hasattr(rows, 'close'):
            rows.close()
