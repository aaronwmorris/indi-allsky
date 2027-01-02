from types import SimpleNamespace

import cv2
import numpy as np
import pytest
from PIL import Image

from indi_allsky import lowmem
from indi_allsky.keogram import KeogramGenerator
from indi_allsky.processing import ImageProcessor
from indi_allsky.stack import IndiAllskyStacker


# not a multiple of the chunk size
HEIGHT, WIDTH = (lowmem.CHUNK_ROWS * 2) + 7, 53


@pytest.fixture
def rng():
    return np.random.default_rng(0)


@pytest.mark.parametrize('shape', [(HEIGHT, WIDTH), (HEIGHT, WIDTH, 3)])
@pytest.mark.parametrize('dtype,bits', [(np.uint8, 8), (np.uint16, 12), (np.uint16, 16)])
def test_apply_lut(rng, shape, dtype, bits):
    data = rng.integers(0, 2 ** bits, shape, dtype=dtype)
    lut = rng.integers(0, 2 ** bits, 2 ** bits, dtype=dtype)

    result = lowmem.apply_lut(data, lut)

    assert result.dtype == dtype
    np.testing.assert_array_equal(result, lut.take(data, mode='raise'))


def test_apply_lut_out_of_range():
    data = np.full((HEIGHT, WIDTH), 5000, dtype=np.uint16)

    with pytest.raises(IndexError):
        lowmem.apply_lut(data, np.arange(4096, dtype=np.uint16))


@pytest.mark.parametrize('channels', [None, 3])
def test_apply_alpha(rng, channels):
    alpha = rng.random((HEIGHT, WIDTH), dtype=np.float32)
    shape = (HEIGHT, WIDTH, channels) if channels else (HEIGHT, WIDTH)
    data = rng.integers(0, 256, shape, dtype=np.uint8)
    full_alpha = np.dstack([alpha] * channels) if channels else alpha

    np.testing.assert_array_equal(
        lowmem.apply_alpha(data, alpha),
        (data * full_alpha).astype(np.uint8),
    )


def test_blend_overlay(rng):
    alpha = rng.random((HEIGHT, WIDTH), dtype=np.float32)
    data, overlay = rng.integers(0, 256, (2, HEIGHT, WIDTH, 3), dtype=np.uint8)
    full_alpha = np.dstack([alpha] * 3)

    np.testing.assert_array_equal(
        lowmem.blend_overlay(data, overlay, alpha),
        (data * (1 - full_alpha) + overlay * full_alpha).astype(np.uint8),
    )


def test_dimension_mismatch():
    data = np.zeros((HEIGHT, WIDTH, 3), dtype=np.uint8)
    alpha = np.zeros((HEIGHT - 1, WIDTH), dtype=np.float32)

    with pytest.raises(ValueError):
        lowmem.apply_alpha(data, alpha)

    with pytest.raises(ValueError):
        lowmem.blend_overlay(data, data, alpha)


def test_stack_average_registered_floats(rng):
    # registered images are float64, the reference image is not
    reference = rng.integers(0, 4096, (HEIGHT, WIDTH, 3), dtype=np.uint16)
    stack = [reference, rng.random(reference.shape) * 4095, rng.random(reference.shape) * 4095]

    result = IndiAllskyStacker({}, mask={1: None}).average(stack, np.uint16)

    np.testing.assert_array_equal(result, np.mean(stack, axis=0).astype(np.uint16))


@pytest.mark.parametrize('stack_count', [1, 3])
def test_release_images(stack_count):
    image = ImageProcessor.__new__(ImageProcessor)
    image.stack_count = stack_count
    frame = SimpleNamespace(opencv_data='data', hdulist='raw')
    image.image_list = [frame]
    image._image = 'data'

    image.releaseStackData()
    assert frame.opencv_data == (None if stack_count == 1 else 'data')
    assert frame.hdulist == (None if stack_count == 1 else 'raw')

    image.releaseImages()
    assert image.image is None
    assert image.image_list == ([] if stack_count == 1 else [frame])


def test_pillow_conversion_matches_full_frame(rng):
    image = rng.integers(0, 256, (150, 91, 3), dtype=np.uint8)

    img = lowmem.bgr_to_pillow(image)
    assert img.mode == 'RGB'
    assert img.tobytes() == Image.fromarray(cv2.cvtColor(image, cv2.COLOR_BGR2RGB)).tobytes()

    np.testing.assert_array_equal(lowmem.pillow_to_bgr(img), image)


@pytest.mark.parametrize('angle', [0, 90, -90, 180, 30.5])
@pytest.mark.parametrize('offset', [(0, 0), (12, -7)])
def test_keogram_line_matches_full_rotation(rng, angle, offset):
    image = cv2.GaussianBlur(rng.integers(0, 256, (240, 320, 3), dtype=np.uint8), (5, 5), 0)
    original = image.copy()

    keogram = KeogramGenerator({'KEOGRAM_ANGLE': angle})
    keogram.x_offset, keogram.y_offset = offset
    keogram.processImage(image, 0)

    x, y = offset
    height, width = 240 + (abs(y) * 2), 320 + (abs(x) * 2)
    centered = np.zeros((height, width, 3), dtype=np.uint8)
    centered[abs(y) + y:abs(y) + y + 240, abs(x) - x:abs(x) - x + 320] = image

    rot = cv2.getRotationMatrix2D((width // 2, height // 2), angle, 1.0)
    bound_w = int((height * abs(rot[0, 1])) + (width * abs(rot[0, 0])))
    bound_h = int((height * abs(rot[0, 0])) + (width * abs(rot[0, 1])))
    rot[0, 2] += (bound_w / 2) - (width // 2)
    rot[1, 2] += (bound_h / 2) - (height // 2)
    expected = cv2.warpAffine(centered, rot, (bound_w, bound_h))[:, bound_w // 2]

    assert (keogram.rotated_width, keogram.rotated_height) == (bound_w, bound_h)
    # interpolation may round differently at arbitrary angles
    np.testing.assert_allclose(keogram.keogram_data[:, -1], expected, atol=0 if angle % 90 == 0 else 1)
    np.testing.assert_array_equal(image, original)
