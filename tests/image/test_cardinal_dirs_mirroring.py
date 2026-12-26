"""Burned-in cardinal labels follow the VirtualSky overlay orientation."""
import pytest

from indi_allsky.overlay.cardinalDirsLabel import IndiAllskyCardinalDirsLabel


def labels(image_flip_h=False, image_flip_v=False, vs_flip_h=False, vs_flip_v=False, swap_ew=False):
    config = {
        'IMAGE_FLIP_H': image_flip_h,
        'IMAGE_FLIP_V': image_flip_v,
        'LENS_AZIMUTH': 0,
        'VIRTUALSKY': {'FLIP_H': vs_flip_h, 'FLIP_V': vs_flip_v},
        'CARDINAL_DIRS': {'SWAP_EW': swap_ew},
    }
    label = IndiAllskyCardinalDirsLabel(config)
    return label.NORTH_CHAR, label.EAST_CHAR, label.SOUTH_CHAR, label.WEST_CHAR


def test_unmirrored_overlay_keeps_labels():
    assert labels() == ('N', 'E', 'S', 'W')


@pytest.mark.parametrize('kwargs,expected', [
    ({'vs_flip_h': True}, ('N', 'W', 'S', 'E')),
    ({'vs_flip_v': True}, ('S', 'E', 'N', 'W')),
    ({'vs_flip_h': True, 'vs_flip_v': True}, ('S', 'W', 'N', 'E')),
])
def test_overlay_mirroring_swaps_labels(kwargs, expected):
    assert labels(**kwargs) == expected


def test_overlay_flip_combines_with_image_flip_and_manual_swap():
    # Two horizontal flips cancel; a manual swap still applies on top.
    assert labels(image_flip_h=True, vs_flip_h=True) == ('N', 'E', 'S', 'W')
    assert labels(vs_flip_h=True, swap_ew=True) == ('N', 'E', 'S', 'W')
