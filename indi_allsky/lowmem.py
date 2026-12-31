### Low memory versions of common full frame operations
###
### Numpy evaluates expressions like (image * alpha).astype(numpy.uint8) by
### creating full size temporary arrays, usually 32 or 64 bits per value.  A 12MP
### color frame is only 35MB, but the temporaries can add up to 500MB, which is
### enough to start swapping on a small SBC.
###
### These functions work on a few rows at a time so the temporaries stay small (and
### in the CPU cache).  The results are identical to the full frame expressions.

import ctypes
import numpy
import cv2
from PIL import Image


CHUNK_ROWS = 64


try:
    _malloc_trim = ctypes.CDLL(None).malloc_trim
except (AttributeError, OSError, TypeError):
    # only available with glibc
    _malloc_trim = None


def release_memory():
    """Return freed memory to the system

    glibc keeps freed image buffers in the heap of the process, which would be swapped out
    """
    if _malloc_trim:
        _malloc_trim(0)


def row_chunks(height):
    for y in range(0, height, CHUNK_ROWS):
        yield slice(y, min(y + CHUNK_ROWS, height))


def apply_lut(data, lut):
    """Same as lut.take(data, mode='raise')"""
    if data.dtype == lut.dtype == numpy.uint8 and lut.size == 256 and data.shape[2:] in ((), (3,)):
        # 8-bit mono or color
        return cv2.LUT(data, lut)


    # take() converts the indices to 64-bit integers
    out = numpy.empty(data.shape, dtype=lut.dtype)
    for rows in row_chunks(data.shape[0]):
        out[rows] = lut.take(data[rows], mode='raise')

    return out


def apply_alpha(data, alpha):
    """Multiply a mono or color image by a single channel alpha mask, returns uint8"""
    if data.shape[:2] != alpha.shape:
        raise ValueError('Alpha mask dimensions do not match image')

    if data.ndim == 3:
        alpha = alpha[:, :, numpy.newaxis]  # view, not a copy

    out = numpy.empty(data.shape, dtype=numpy.uint8)
    for rows in row_chunks(data.shape[0]):
        out[rows] = (data[rows] * alpha[rows]).astype(numpy.uint8)

    return out


def blend_overlay(data, overlay, alpha):
    """Blend a color overlay into a color image using a single channel alpha mask, returns uint8"""
    if data.shape != overlay.shape or data.shape[:2] != alpha.shape:
        raise ValueError('Overlay dimensions do not match image')

    alpha = alpha[:, :, numpy.newaxis]  # view, not a copy

    out = numpy.empty(data.shape, dtype=numpy.uint8)
    for rows in row_chunks(data.shape[0]):
        a = alpha[rows]
        out[rows] = (data[rows] * (1 - a) + overlay[rows] * a).astype(numpy.uint8)

    return out


def bgr_to_pillow(data):
    """Same as Image.fromarray(cv2.cvtColor(data, cv2.COLOR_BGR2RGB))"""
    height, width = data.shape[:2]

    img = Image.new('RGB', (width, height))
    for rows in row_chunks(height):
        img.paste(Image.fromarray(cv2.cvtColor(data[rows], cv2.COLOR_BGR2RGB)), (0, rows.start))

    return img


def pillow_to_bgr(img):
    """Same as cv2.cvtColor(numpy.array(img), cv2.COLOR_RGB2BGR)"""
    width, height = img.size

    out = numpy.empty((height, width, 3), dtype=numpy.uint8)
    for rows in row_chunks(height):
        out[rows] = cv2.cvtColor(numpy.asarray(img.crop((0, rows.start, width, rows.stop))), cv2.COLOR_RGB2BGR)

    return out
