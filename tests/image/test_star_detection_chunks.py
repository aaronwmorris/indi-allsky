import cv2
import numpy as np
import pytest

from indi_allsky.stars import IndiAllSkyStars


@pytest.fixture
def rng():
    return np.random.default_rng(0)


@pytest.mark.parametrize('shape', [(700, 900), (700, 900, 3)])
@pytest.mark.parametrize('masked', [False, True])
def test_star_detection_matches_full_frame_search(rng, shape, masked):
    image = rng.normal(20, 4, shape).clip(0, 255).astype(np.uint8)
    # include stars crossing the boundary between the chunks
    centers = [(100, 256), (300, 255), (450, 262), (500, 512), (640, 330), (880, 690)]
    for center in centers:
        cv2.circle(image, center, 3, (255, 255, 255), cv2.FILLED)

    mask = np.full(shape[:2], 255, dtype=np.uint8)
    if masked:
        mask[:] = 0
        cv2.circle(mask, (450, 350), 300, 255, cv2.FILLED)

    stars = IndiAllSkyStars({'IMAGE_FOLDER': '/tmp'}, mask={1: mask})

    masked_image = cv2.bitwise_and(image, image, mask=mask)
    grey = masked_image if image.ndim == 2 else cv2.cvtColor(masked_image, cv2.COLOR_BGR2GRAY)
    result = cv2.matchTemplate(grey, stars.star_template, cv2.TM_CCOEFF_NORMED)
    expected = [(x, y) for y, x in np.argwhere(result >= 0.6)]

    assert expected
    assert list(stars._matchTemplate(image, mask)) == expected


def test_star_detection_mask_edge_cases():
    image = np.full((100, 100), 20, dtype=np.uint8)
    empty = np.zeros((100, 100), dtype=np.uint8)
    corner = empty.copy()
    corner[99, 99] = 255

    for mask in (empty, corner):
        stars = IndiAllSkyStars({'IMAGE_FOLDER': '/tmp'}, mask={1: mask})
        assert stars.detectObjects(image, 1) == []
