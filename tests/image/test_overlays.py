import io
import time
from concurrent.futures import Future, ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch
from urllib.error import URLError

import cv2
import numpy as np
import pytest
from PIL import Image

from indi_allsky.overlay.cardinalDirsLabel import IndiAllskyCardinalDirsLabel
from indi_allsky.overlay.countryFlagOverlay import IndiAllskyCountryFlagOverlay
from indi_allsky.overlay import countryFlagCache, imageOverlay
from indi_allsky.overlay.imageOverlay import IndiAllSkyImageOverlay
from indi_allsky.overlay.moonOverlay import IndiAllSkyMoonOverlay
from indi_allsky.overlay.lightgraphOverlay import IndiAllSkyLightgraphOverlay


def test_cardinal_dirs_label_opencv():
    config = {
        'IMAGE_FLIP_V': False,
        'IMAGE_FLIP_H': False,
        'IMAGE_LABEL_SYSTEM': 'opencv',
        'LENS_AZIMUTH': 0,
        'CARDINAL_DIRS': {
            'CHAR_NORTH': 'N',
            'CHAR_EAST': 'E',
            'CHAR_WEST': 'W',
            'CHAR_SOUTH': 'S',
            'OFFSET_TOP': 10,
            'OFFSET_BOTTOM': 10,
            'OFFSET_LEFT': 10,
            'OFFSET_RIGHT': 10,
            'OUTLINE_CIRCLE': True,
            'FONT_COLOR': [255, 255, 255],
        },
        'TEXT_PROPERTIES': {
            'FONT_FACE': 'FONT_HERSHEY_SIMPLEX',
            'FONT_AA': 'LINE_AA',
            'FONT_SCALE': 1.0,
            'FONT_THICKNESS': 1,
            'FONT_OUTLINE': True,
        },
    }

    labeler = IndiAllskyCardinalDirsLabel(config)
    img = np.zeros((300, 300, 3), dtype=np.uint8)

    res = labeler.main(img.copy())
    assert res.shape == (300, 300, 3)
    assert not np.array_equal(res, img)


def test_moon_overlay_apply():
    config = {
        'MOON_OVERLAY': {
            'SCALE': 0.5,
            'X': 50,
            'Y': 50,
            'FLIP_V': False,
            'FLIP_H': False,
            'DARK_SIDE_SCALE': 0.3,
        }
    }

    moon_overlay = IndiAllSkyMoonOverlay(config)
    # Mock moon_orig to a synthetic 100x100 4-channel image
    fake_moon = np.zeros((100, 100, 4), dtype=np.uint8)
    cv2.circle(fake_moon, (50, 50), 40, (255, 255, 255, 255), -1)
    moon_overlay.moon_orig = fake_moon

    target_img = np.zeros((300, 300, 3), dtype=np.uint8)
    # Apply waxing crescent (cycle 15%, illumination phase 20%) - modifies target_img in place
    moon_overlay.apply(target_img, moon_cycle_percent=15.0, moon_phase=20.0)
    assert target_img.shape == (300, 300, 3)
    assert moon_overlay.last_bounds == (50, 50, 50, 50)
    assert np.any(target_img > 0)

    # Apply full moon (cycle 50%, illumination phase 100%)
    target_img_full = np.zeros((300, 300, 3), dtype=np.uint8)
    moon_overlay.apply(target_img_full, moon_cycle_percent=50.0, moon_phase=100.0)
    assert target_img_full.shape == (300, 300, 3)
    assert np.any(target_img_full > 0)
    assert target_img_full.sum() > target_img.sum()

    # Test moon_cycle_percent <= 75 and moon_cycle_percent > 75
    target_img_waning = np.zeros((300, 300, 3), dtype=np.uint8)
    moon_overlay.apply(target_img_waning, moon_cycle_percent=65.0, moon_phase=70.0)
    assert np.any(target_img_waning > 0)

    target_img_crescent = np.zeros((300, 300, 3), dtype=np.uint8)
    moon_overlay.apply(target_img_crescent, moon_cycle_percent=85.0, moon_phase=30.0)
    assert np.any(target_img_crescent > 0)

    # Test flips and negative coordinates
    config_flipped = {
        'MOON_OVERLAY': {
            'SCALE': 0.5,
            'X': -10,
            'Y': -10,
            'FLIP_V': True,
            'FLIP_H': True,
            'DARK_SIDE_SCALE': 0.3,
        }
    }
    moon_overlay_flipped = IndiAllSkyMoonOverlay(config_flipped)
    moon_overlay_flipped.moon_orig = fake_moon.copy()
    target_img_flipped = np.zeros((300, 300, 3), dtype=np.uint8)
    moon_overlay_flipped.apply(target_img_flipped, moon_cycle_percent=30.0, moon_phase=40.0)
    assert np.any(target_img_flipped > 0)

    # Test boundary check (coordinates exceeding boundary)
    config_boundary = {
        'MOON_OVERLAY': {
            'SCALE': 0.5,
            'X': 500,
            'Y': 500,
            'FLIP_V': False,
            'FLIP_H': False,
            'DARK_SIDE_SCALE': 0.3,
        }
    }
    moon_overlay_boundary = IndiAllSkyMoonOverlay(config_boundary)
    moon_overlay_boundary.moon_orig = fake_moon.copy()
    target_img_boundary = np.zeros((300, 300, 3), dtype=np.uint8)
    moon_overlay_boundary.apply(target_img_boundary, moon_cycle_percent=30.0, moon_phase=40.0)
    assert np.any(target_img_boundary > 0)

    # Test negative coordinates exceeding image width/height (lines 202 and 204: clamp to 0)
    config_neg = {
        'MOON_OVERLAY': {
            'SCALE': 0.5,
            'X': -400,
            'Y': -400,
            'FLIP_V': False,
            'FLIP_H': False,
            'DARK_SIDE_SCALE': 0.3,
        }
    }
    moon_overlay_neg = IndiAllSkyMoonOverlay(config_neg)
    moon_overlay_neg.moon_orig = fake_moon.copy()
    target_img_neg = np.zeros((300, 300, 3), dtype=np.uint8)
    moon_overlay_neg.apply(target_img_neg, moon_cycle_percent=30.0, moon_phase=40.0)
    assert np.any(target_img_neg > 0)

    # Test image smaller than moon (line 178)
    small_img = np.zeros((10, 10, 3), dtype=np.uint8)
    moon_overlay_neg.apply(small_img, moon_cycle_percent=30.0, moon_phase=40.0)

    # Test lazy image loading via cv2.imread when moon_orig is None (line 45)
    moon_overlay_load = IndiAllSkyMoonOverlay(config)
    moon_overlay_load.moon_orig = None
    with patch('cv2.imread', return_value=fake_moon.copy()):
        target_img_lazy = np.zeros((300, 300, 3), dtype=np.uint8)
        moon_overlay_load.apply(target_img_lazy, moon_cycle_percent=20.0, moon_phase=20.0)
        assert moon_overlay_load.moon_orig is not None



from indi_allsky.overlay.imageOverlay import IndiAllSkyImageOverlay
from unittest.mock import MagicMock, patch
import pycurl


def test_image_overlay_apply_bounds_and_channels():
    config = {
        'IMAGE_OVERLAY': {
            'LOAD_INTERVAL': 99999,
            'A_WIDTH': 50,
            'A_HEIGHT': 50,
            'A_X': -30,
            'A_Y': -30,
        },
        'FILETRANSFER': {},
    }
    overlay = IndiAllSkyImageOverlay(config)
    img = np.zeros((200, 200, 3), dtype=np.uint8)

    # 1. No data loaded -> returns None safely
    overlay.apply(img)
    assert np.all(img == 0)
    assert overlay.last_bounds is None

    # 2. 4-channel overlay with negative and clamped coords
    overlay_rgba = np.full((50, 50, 4), 200, dtype=np.uint8)
    overlay.images_dict['a']['data'] = overlay_rgba
    overlay.images_dict['a']['x'] = -30
    overlay.images_dict['a']['y'] = -30
    overlay.apply(img)
    assert np.any(img > 0)
    assert overlay.last_bounds == (150, 150, 50, 50)

    # Coords exceeding boundary
    overlay.images_dict['a']['x'] = 190
    overlay.images_dict['a']['y'] = 190
    overlay.apply(img)
    assert overlay.last_bounds == (150, 150, 50, 50)

    # 3. 3-channel overlay
    img3 = np.zeros((200, 200, 3), dtype=np.uint8)
    overlay_bgr = np.full((50, 50, 3), 150, dtype=np.uint8)
    overlay.images_dict['a']['data'] = overlay_bgr
    overlay.images_dict['a']['x'] = 20
    overlay.images_dict['a']['y'] = 20
    overlay.apply(img3)
    assert np.any(img3 > 0)
    assert overlay.last_bounds == (20, 20, 50, 50)



def test_image_overlay_rejects_file_urls_before_opening_curl():
    overlay = IndiAllSkyImageOverlay({
        'IMAGE_OVERLAY': {'A_URL': 'file://remote-host/etc/passwd'},
        'FILETRANSFER': {},
    })

    with patch('pycurl.Curl') as curl_mock:
        overlay.load_image()

    curl_mock.assert_not_called()


def test_country_flag_dimension_validation_is_shared():
    valid_flag = Image.new('RGBA', (160, 90))
    IndiAllskyCountryFlagOverlay._validate_dimensions(valid_flag)

    oversized_flag = Image.new('RGBA', (IndiAllskyCountryFlagOverlay.MAX_FLAG_DIMENSION + 1, 1))
    with pytest.raises(ValueError, match='dimensions are too large'):
        IndiAllskyCountryFlagOverlay._validate_dimensions(oversized_flag)


def test_image_overlay_load_image_jpeg_and_png():
    config = {
        'IMAGE_OVERLAY': {
            'LOAD_INTERVAL': 100,
            'A_URL': 'http://camera.local/overlay.jpg',
            'A_IMAGE_FILE_TYPE': 'jpg',
            'A_USERNAME': 'admin',
            'A_PASSWORD': 'secretpassword',
            'A_WIDTH': 40,
            'A_HEIGHT': 40,
            'A_X': 10,
            'A_Y': 10,
        },
        'FILETRANSFER': {
            'FORCE_IPV4': True,
            'LIBCURL_OPTIONS': {
                '#comment': 'ignore',
                'CURLOPT_TIMEOUT': 5,
            },
        },
    }

    # Generate real test JPEG bytes
    raw_img = np.zeros((50, 50, 3), dtype=np.uint8)
    raw_img[10:30, 10:30] = 255
    _, jpg_bytes = cv2.imencode('.jpg', raw_img)

    mock_curl = MagicMock()
    write_callbacks = []

    def fake_setopt(opt, val):
        if opt == pycurl.WRITEFUNCTION:
            write_callbacks.append(val)

    def fake_perform():
        if write_callbacks:
            write_callbacks[-1](jpg_bytes.tobytes())

    mock_curl.setopt.side_effect = fake_setopt
    mock_curl.perform.side_effect = fake_perform
    mock_curl.getinfo.return_value = 200

    with patch('pycurl.Curl', return_value=mock_curl):
        overlay = IndiAllSkyImageOverlay(config)
        overlay.load_image()
        assert overlay.images_dict['a']['data'] is not None
        assert overlay.images_dict['a']['data'].shape == (40, 40, 3)
        if hasattr(pycurl, 'REDIR_PROTOCOLS'):
            mock_curl.setopt.assert_any_call(
                pycurl.REDIR_PROTOCOLS,
                pycurl.PROTO_HTTP | pycurl.PROTO_HTTPS,
            )

        # Corrupt JPEG
        def fake_corrupt_perform():
            if write_callbacks:
                write_callbacks[-1](b'bad jpeg data')
        mock_curl.perform.side_effect = fake_corrupt_perform
        overlay.load_image()

        # PNG loading
        _, png_bytes = cv2.imencode('.png', raw_img)
        def fake_png_perform():
            if write_callbacks:
                write_callbacks[-1](png_bytes.tobytes())
        mock_curl.perform.side_effect = fake_png_perform
        overlay.images_dict['a']['image_file_type'] = 'png'
        overlay.load_image()
        assert overlay.images_dict['a']['data'] is not None
        assert overlay.images_dict['a']['data'].shape == (40, 40, 3)

        # Corrupt PNG
        mock_curl.perform.side_effect = fake_corrupt_perform
        overlay.load_image()

        # HTTP error >= 400 closes the curl handle and response buffer.
        mock_curl.getinfo.return_value = 404
        mock_curl.reset_mock()
        overlay.load_image()
        mock_curl.close.assert_called_once()


@pytest.mark.parametrize('err_code', [
    pycurl.E_LOGIN_DENIED,
    pycurl.E_COULDNT_RESOLVE_HOST,
    pycurl.E_COULDNT_CONNECT,
    pycurl.E_OPERATION_TIMEDOUT,
    pycurl.E_URL_MALFORMAT,
    pycurl.E_UNSUPPORTED_PROTOCOL,
    999,
])
def test_image_overlay_load_image_errors(err_code):
    config = {
        'IMAGE_OVERLAY': {
            'A_URL': 'http://invalid.url',
            'A_IMAGE_FILE_TYPE': 'jpg',
        },
        'FILETRANSFER': {
            'FORCE_IPV6': True,
        },
    }
    mock_curl = MagicMock()
    mock_curl.perform.side_effect = pycurl.error(err_code, 'curl error')

    with patch('pycurl.Curl', return_value=mock_curl):
        overlay = IndiAllSkyImageOverlay(config)
        # Should catch gracefully and return
        overlay.load_image()


from indi_allsky import constants
from indi_allsky.overlay.lightgraphOverlay import IndiAllSkyLightgraphOverlay


def test_lightgraph_overlay_generate_and_apply():
    font_file = "hack/Hack-Regular.ttf"
    config = {
        'LIGHTGRAPH_OVERLAY': {
            'GRAPH_HEIGHT': 20,
            'GRAPH_BORDER': 2,
            'NOW_MARKER_SIZE': 6,
            'Y': 10,
            'OFFSET_X': 0,
            'SCALE': 0.2,
            'OPACITY': 80,
            'LABEL': True,
            'HOUR_LINES': True,
            'OPENCV_FONT_SCALE': 0.5,
            'PIL_FONT_SIZE': 12,
            'NOW_COLOR': [100, 100, 200],
            'DAY_COLOR': [140, 140, 140],
            'DUSK_COLOR': [180, 90, 50],
            'NIGHT_COLOR': [20, 20, 20],
            'MOONMODE_COLOR': [40, 40, 40],
            'HOUR_COLOR': [10, 10, 80],
            'BORDER_COLOR': [5, 5, 5],
            'FONT_COLOR': [180, 180, 180],
        },
        'TEXT_PROPERTIES': {
            'FONT_FACE': 'FONT_HERSHEY_SIMPLEX',
            'FONT_AA': 'LINE_AA',
            'FONT_SCALE': 0.8,
            'FONT_THICKNESS': 1,
            'FONT_OUTLINE': True,
            'PIL_FONT_FILE': font_file,
        },
        'IMAGE_LABEL_SYSTEM': 'pillow',
    }

    position_av = {
        constants.POSITION_LATITUDE: -34.9285,
        constants.POSITION_LONGITUDE: 138.6007,
    }

    overlay = IndiAllSkyLightgraphOverlay(config, position_av)
    
    # 1. Test generate directly
    lg = overlay.generate()
    assert lg is not None
    assert len(lg.shape) == 3
    overlay.lightgraph = lg

    # Test hour_lines = False
    overlay.hour_lines = False
    lg_no_hour = overlay.generate()
    assert lg_no_hour is not None
    overlay.hour_lines = True

    # Test mapColor directly to cover all color math
    assert overlay.mapColor(0.5, (100, 50, 20), (50, 20, 10)) == (75, 35, 15)

    # 2. Test apply with pillow label
    target_img = np.zeros((400, 600, 3), dtype=np.uint8)
    overlay.apply(target_img)
    assert np.any(target_img > 0)

    # 3. Test apply with opencv label and negative y
    config['IMAGE_LABEL_SYSTEM'] = 'opencv'
    overlay.y = -50
    overlay.offset_x = 10
    overlay.next_generate = 0  # Trigger generate() inside apply()
    overlay.apply(target_img)

    # 4. Test apply with rescale when new_lightgraph_width > image_width
    overlay.scale = 2.0  # Lightgraph is 1440+ border px, > 600 px image width
    overlay.y = 500  # Outside boundary, should clamp y
    overlay.offset_x = -500  # Outside boundary, should clamp x < 0
    overlay.apply(target_img)
    assert overlay.scale <= 600 / 1440

    # 5. Test apply with x + new_lightgraph_width > image_width
    overlay.offset_x = 500
    overlay.apply(target_img)

    # 6. Test pillow label with custom font and outline=False, label=False
    overlay.label = False
    overlay.apply(target_img)

    overlay.label = True
    config['IMAGE_LABEL_SYSTEM'] = 'pillow'
    config['TEXT_PROPERTIES']['PIL_FONT_FILE'] = 'custom'
    # Use real font path for custom font
    base_font_p = overlay.font_path.joinpath(font_file)
    config['TEXT_PROPERTIES']['PIL_FONT_CUSTOM'] = str(base_font_p)
    config['TEXT_PROPERTIES']['FONT_OUTLINE'] = False
    overlay.apply(target_img)


def test_cardinal_dirs_label_extended(tmp_path):
    font_file = "hack/Hack-Regular.ttf"
    config = {
        'IMAGE_FLIP_V': True,
        'IMAGE_FLIP_H': True,
        'IMAGE_LABEL_SYSTEM': 'pillow',
        'LENS_AZIMUTH': 45,
        'CARDINAL_DIRS': {
            'CHAR_NORTH': 'N',
            'CHAR_EAST': 'E',
            'CHAR_WEST': 'W',
            'CHAR_SOUTH': 'S',
            'OFFSET_TOP': 50,
            'OFFSET_BOTTOM': 50,
            'OFFSET_LEFT': 50,
            'OFFSET_RIGHT': 50,
            'OUTLINE_CIRCLE': True,
            'FONT_COLOR': [255, 255, 255],
            'SWAP_NS': True,
            'SWAP_EW': True,
            'DIAMETER': 200,
            'PIL_FONT_SIZE': 20,
        },
        'TEXT_PROPERTIES': {
            'FONT_FACE': 'FONT_HERSHEY_SIMPLEX',
            'FONT_AA': 'LINE_AA',
            'FONT_SCALE': 1.0,
            'FONT_THICKNESS': 1,
            'FONT_OUTLINE': True,
            'PIL_FONT_FILE': font_file,
        },
        'FISH2PANO': {
            'DIRS_OFFSET_BOTTOM': 30,
            'ROTATE_ANGLE': 15,
            'FLIP_H': True,
            'OPENCV_FONT_SCALE': 0.8,
            'PIL_FONT_SIZE': 18,
        },
        'IMAGE_BORDER': {'TOP': 10, 'LEFT': 10, 'RIGHT': 0, 'BOTTOM': 0},
        'LENS_OFFSET_X': 5,
        'LENS_OFFSET_Y': -5,
    }

    labeler = IndiAllskyCardinalDirsLabel(config)
    assert labeler.az == 225.0
    labeler.az = 180
    assert labeler.az == 180.0
    assert labeler.diameter == 200
    labeler.diameter = 250
    assert labeler.diameter == 250

    img = np.zeros((300, 300, 3), dtype=np.uint8)

    # Test main with pillow and outline=True
    res = labeler.main(img.copy())
    assert not np.array_equal(res, img)

    # Small image to trigger boundary clamps in pillow main (x < left_offset, x > width - right_offset, etc.)
    small_img = np.zeros((60, 60, 3), dtype=np.uint8)
    labeler.main(small_img)

    # Test pillow with custom font and outline=False
    config['TEXT_PROPERTIES']['PIL_FONT_FILE'] = 'custom'
    base_font_p = labeler.font_path.joinpath(font_file)
    config['TEXT_PROPERTIES']['PIL_FONT_CUSTOM'] = str(base_font_p)
    config['TEXT_PROPERTIES']['FONT_OUTLINE'] = False
    labeler_custom = IndiAllskyCardinalDirsLabel(config)
    res_custom = labeler_custom.main(img.copy())
    assert not np.array_equal(res_custom, img)

    # Test all angle branches in findDirectionCoordinate and getCircleOppAdj
    # switch angles are around 45 degrees
    test_angles = [10, 40, 50, 80, 100, 130, 140, 170, 190, 220, 230, 260, 280, 310, 320, 350]
    for ang in test_angles:
        x, y = labeler.findDirectionCoordinate(img, ang)
        assert isinstance(x, int)
        assert isinstance(y, int)

    # Test getCircleOppAdj when adj > radius (large angle)
    opp, adj = labeler.getCircleOppAdj(89.9, 45, 150, 150)
    assert opp > 0
    opp2, adj2 = labeler.getCircleOppAdj(0.1, 45, 150, 150)
    assert opp2 >= 0

    # Test panorama_label with pillow (standard font, outline=True and clamps)
    config['TEXT_PROPERTIES']['PIL_FONT_FILE'] = font_file
    config['TEXT_PROPERTIES']['FONT_OUTLINE'] = True
    pano_img = np.zeros((100, 400, 3), dtype=np.uint8)
    labeler_pano_pillow = IndiAllskyCardinalDirsLabel(config)
    res_pano = labeler_pano_pillow.panorama_label(pano_img.copy())
    assert not np.array_equal(res_pano, pano_img)

    # Small pano image to trigger clamps in pillow and opencv
    small_pano = np.zeros((40, 50, 3), dtype=np.uint8)
    labeler_pano_pillow.panorama_label(small_pano)

    # Test panorama_label with opencv (FLIP_H = False, outline = True)
    config['IMAGE_LABEL_SYSTEM'] = 'opencv'
    config['TEXT_PROPERTIES']['FONT_OUTLINE'] = True
    config['FISH2PANO']['FLIP_H'] = False
    labeler_pano_cv = IndiAllskyCardinalDirsLabel(config)
    res_pano_cv = labeler_pano_cv.panorama_label(pano_img.copy())
    assert not np.array_equal(res_pano_cv, pano_img)
    labeler_pano_cv.panorama_label(small_pano)

    # Test panorama_label with pillow custom font and outline=False (covers lines 506, 523)
    config['IMAGE_LABEL_SYSTEM'] = 'pillow'
    config['TEXT_PROPERTIES']['PIL_FONT_FILE'] = 'custom'
    config['TEXT_PROPERTIES']['FONT_OUTLINE'] = False
    labeler_pano_custom = IndiAllskyCardinalDirsLabel(config)
    labeler_pano_custom.panorama_label(pano_img.copy())

    # Trigger x > width - right_offset in panorama_label_opencv (covers line 472)
    config['IMAGE_LABEL_SYSTEM'] = 'opencv'
    config['CARDINAL_DIRS']['OFFSET_RIGHT'] = 200
    labeler_pano_cv2 = IndiAllskyCardinalDirsLabel(config)
    labeler_pano_cv2.panorama_label(pano_img.copy())

def test_country_flag_overlay_composites_small_flag(tmp_path):
    config = {'COUNTRY_FLAG': 'AU', 'COUNTRY_FLAG_POSITION': 'top-right', 'VARLIB_FOLDER': str(tmp_path)}
    overlay = IndiAllskyCountryFlagOverlay(config)
    flag = np.zeros((28, 56, 4), dtype=np.uint8)
    flag[:, :, :3] = (0, 0, 255)  # red in RGB
    flag[:, :, 3] = 255
    overlay._load_flag = lambda country: flag

    image = np.zeros((100, 160, 3), dtype=np.uint8)
    overlay.apply(image)

    assert image[12, 160 - 12 - 56].tolist() == [255, 0, 0]
    assert overlay.last_bounds == (160 - 12 - 56, 12, 56, 28)
    assert image[0, 0].tolist() == [0, 0, 0]



@pytest.mark.parametrize(
    ('position', 'expected_x', 'expected_y'),
    [
        ('top-left', 12, 12),
        ('top-right', 92, 12),
        ('bottom-left', 12, 140),
        ('bottom-right', 92, 260),
    ],
)
def test_country_flag_overlay_supports_each_corner(tmp_path, position, expected_x, expected_y):
    overlay = IndiAllskyCountryFlagOverlay({
        'COUNTRY_FLAG': 'AU',
        'COUNTRY_FLAG_POSITION': position,
        'VARLIB_FOLDER': str(tmp_path),
    })
    flag = np.zeros((28, 56, 4), dtype=np.uint8)
    flag[:, :, :3] = (0, 0, 255)
    flag[:, :, 3] = 255
    overlay._load_flag = lambda country: flag

    image = np.zeros((300, 160, 3), dtype=np.uint8)
    overlay.apply(image)

    assert image[expected_y, expected_x].tolist() == [255, 0, 0]



@pytest.mark.parametrize('size', [(160, 100), (80, 60), (40, 40), (25, 25), (24, 24)])
@pytest.mark.parametrize('position', ['top-left', 'top-right', 'bottom-left', 'bottom-right'])
def test_country_flag_overlay_stays_within_small_image_bounds(tmp_path, size, position):
    overlay = IndiAllskyCountryFlagOverlay({
        'COUNTRY_FLAG': 'AU',
        'COUNTRY_FLAG_POSITION': position,
        'VARLIB_FOLDER': str(tmp_path),
    })
    flag = np.zeros((28, 56, 4), dtype=np.uint8)
    flag[:, :, :3] = (0, 0, 255)
    flag[:, :, 3] = 255
    overlay._load_flag = lambda country: flag

    width, height = size
    image = np.zeros((height, width, 3), dtype=np.uint8)
    overlay.apply(image)

    assert image.shape == (height, width, 3)
    if width <= overlay.FLAG_MARGIN * 2 or height <= overlay.FLAG_MARGIN * 2:
        assert not np.any(image)
    else:
        # Every painted pixel must remain inside the image, even when the
        # flag is scaled down or cannot fit alongside the star-count label.
        y_pixels, x_pixels = np.where(np.any(image, axis=2))
        assert x_pixels.size == 0 or (
            x_pixels.min() >= 0
            and x_pixels.max() < width
            and y_pixels.min() >= 0
            and y_pixels.max() < height
        )




def test_country_flag_overlay_contain_preserves_aspect_ratio_without_upscaling(tmp_path):
    overlay = IndiAllskyCountryFlagOverlay({
        'COUNTRY_FLAG': 'AU',
        'COUNTRY_FLAG_POSITION': 'top-left',
        'VARLIB_FOLDER': str(tmp_path),
    })
    flag = np.zeros((28, 56, 4), dtype=np.uint8)
    flag[:, :, 3] = 255
    overlay._load_flag = lambda country: flag

    # The normal-size flag is not enlarged to fill the available image area.
    image = np.zeros((100, 160, 3), dtype=np.uint8)
    overlay.apply(image)
    assert overlay.last_bounds == (12, 12, 56, 28)

    # A small frame constrains the flag to the available 16x16 box.
    small_image = np.zeros((40, 40, 3), dtype=np.uint8)
    overlay.apply(small_image)
    assert overlay.last_bounds == (12, 12, 16, 8)


def test_country_flag_overlay_renders_cached_flag_at_standard_size(tmp_path):
    cache_folder = tmp_path / 'country_flags'
    cache_folder.mkdir()
    Image.new('RGBA', (320, 160), (255, 0, 0, 255)).save(cache_folder / 'au.png')
    overlay = IndiAllskyCountryFlagOverlay({
        'COUNTRY_FLAG': 'AU',
        'COUNTRY_FLAG_POSITION': 'top-left',
        'VARLIB_FOLDER': str(tmp_path),
    })

    overlay.apply(np.zeros((300, 400, 3), dtype=np.uint8))
    assert overlay.last_bounds == (12, 12, 224, 112)


def test_country_flag_overlay_upgrades_low_resolution_cache(tmp_path):
    cache_folder = tmp_path / 'country_flags'
    cache_folder.mkdir()
    cache_path = cache_folder / 'au.png'
    Image.new('RGBA', (160, 80), (255, 0, 0, 255)).save(cache_path)
    overlay = IndiAllskyCountryFlagOverlay({'COUNTRY_FLAG': 'AU', 'VARLIB_FOLDER': str(tmp_path)})

    # Keep showing the old flag while offline, but request a sharper one.
    image = np.zeros((300, 400, 3), dtype=np.uint8)
    overlay.apply(image)
    assert np.any(image)
    with patch('indi_allsky.overlay.countryFlagOverlay.urlopen', return_value=io.BytesIO(_png_bytes())) as urlopen_mock:
        assert overlay.prepare_cache('AU')
    assert '/w320/au.png' in urlopen_mock.call_args.args[0].full_url
    with Image.open(cache_path) as cached:
        assert cached.width == 320


def test_country_flag_overlay_uses_free_coordinates(tmp_path):
    overlay = IndiAllskyCountryFlagOverlay({
        'COUNTRY_FLAG': 'AU',
        'COUNTRY_FLAG_POSITION': 'bottom-left',
        'COUNTRY_FLAG_X': 35,
        'COUNTRY_FLAG_Y': 45,
        'VARLIB_FOLDER': str(tmp_path),
    })
    flag = np.zeros((28, 56, 4), dtype=np.uint8)
    flag[:, :, :3] = (0, 0, 255)  # opaque red in RGB
    flag[:, :, 3] = 255
    overlay._load_flag = lambda country: flag

    image = np.zeros((300, 400, 3), dtype=np.uint8)
    overlay.apply(image)

    assert overlay.last_bounds == (35, 45, 56, 28)
    assert np.any(image[45:73, 35:91])


def test_country_flag_overlay_capture_path_never_downloads(tmp_path):
    overlay = IndiAllskyCountryFlagOverlay({'COUNTRY_FLAG': 'AU', 'VARLIB_FOLDER': str(tmp_path)})
    image = np.zeros((100, 160, 3), dtype=np.uint8)

    with patch('indi_allsky.overlay.countryFlagOverlay.urlopen') as urlopen_mock:
        overlay.apply(image)

    urlopen_mock.assert_not_called()
    assert not np.any(image)


def test_country_flag_overlay_disabled_does_not_load_flag(tmp_path):
    overlay = IndiAllskyCountryFlagOverlay({'COUNTRY_FLAG': '', 'VARLIB_FOLDER': str(tmp_path)})
    overlay._load_flag = lambda country: pytest.fail('Disabled flag must not load')

    image = np.zeros((100, 100, 3), dtype=np.uint8)
    overlay.apply(image)
    assert not np.any(image)


def test_country_flag_overlay_rejects_invalid_country(tmp_path):
    overlay = IndiAllskyCountryFlagOverlay({'COUNTRY_FLAG': 'not-a-country', 'VARLIB_FOLDER': str(tmp_path)})

    image = np.zeros((100, 100, 3), dtype=np.uint8)
    with patch('indi_allsky.overlay.countryFlagOverlay.urlopen') as mock_urlopen:
        overlay.apply(image)
    mock_urlopen.assert_not_called()
    assert not np.any(image)


def _png_bytes():
    image = Image.new('RGBA', (320, 160), (255, 0, 0, 255))
    stream = io.BytesIO()
    image.save(stream, format='PNG')
    return stream.getvalue()


def test_country_flag_overlay_prepares_cache_outside_capture(tmp_path):
    overlay = IndiAllskyCountryFlagOverlay({'COUNTRY_FLAG': 'AU', 'VARLIB_FOLDER': str(tmp_path)})
    image = np.zeros((100, 160, 3), dtype=np.uint8)

    assert not overlay.cache_is_valid('AU')
    with patch('indi_allsky.overlay.countryFlagOverlay.urlopen', side_effect=URLError('offline')) as urlopen_mock:
        assert not overlay.prepare_cache('AU')
    assert urlopen_mock.call_count == 1

    with patch('indi_allsky.overlay.countryFlagOverlay.urlopen', return_value=io.BytesIO(_png_bytes())) as urlopen_mock:
        assert overlay.prepare_cache('AU')
    assert urlopen_mock.call_count == 1
    assert overlay.cache_is_valid('AU')

    overlay.apply(image)
    assert np.any(image)
    assert (tmp_path / 'country_flags' / 'au.png').is_file()


def test_country_flag_cache_validation_does_not_prepare_render_pixels(tmp_path):
    overlay = IndiAllskyCountryFlagOverlay({'COUNTRY_FLAG': 'AU', 'VARLIB_FOLDER': str(tmp_path)})
    cache_folder = tmp_path / 'country_flags'
    cache_folder.mkdir()
    (cache_folder / 'au.png').write_bytes(_png_bytes())

    with patch.object(
            IndiAllskyCountryFlagOverlay,
            '_prepare_flag',
            side_effect=AssertionError('cache validation must not prepare render pixels'),
    ):
        assert overlay.cache_is_valid('AU')


def test_country_flag_overlay_download_uses_timeout_and_bounded_response(tmp_path):
    overlay = IndiAllskyCountryFlagOverlay({'COUNTRY_FLAG': 'AU', 'VARLIB_FOLDER': str(tmp_path)})

    class FakeResponse(io.BytesIO):
        read_size = None

        def read(self, size=-1):
            self.read_size = size
            return super().read(size)

    response = FakeResponse(_png_bytes())
    with patch('indi_allsky.overlay.countryFlagOverlay.urlopen', return_value=response) as urlopen_mock:
        assert overlay.prepare_cache('AU')

    urlopen_mock.assert_called_once()
    assert urlopen_mock.call_args.kwargs['timeout'] == overlay.DOWNLOAD_TIMEOUT
    assert response.read_size == overlay.MAX_DOWNLOAD_BYTES + 1


def test_country_flag_overlay_reloads_cache_after_initial_miss(tmp_path):
    overlay = IndiAllskyCountryFlagOverlay({'COUNTRY_FLAG': 'AU', 'VARLIB_FOLDER': str(tmp_path)})
    image = np.zeros((100, 160, 3), dtype=np.uint8)

    # The processor starts before the Config-save cache preparation completes.
    overlay.apply(image)
    assert overlay._image is None
    retry_at = overlay._next_load_attempt

    with patch('indi_allsky.overlay.countryFlagOverlay.urlopen', return_value=io.BytesIO(_png_bytes())):
        assert overlay.prepare_cache('AU')

    # Do not hit the filesystem on every captured frame while waiting to retry.
    early_image = np.zeros_like(image)
    with patch('indi_allsky.overlay.countryFlagOverlay.time.monotonic', return_value=retry_at - 0.1):
        overlay.apply(early_image)
    assert not np.any(early_image)

    # Once the retry interval expires, apply() reloads the local cache only.
    with patch('indi_allsky.overlay.countryFlagOverlay.time.monotonic', return_value=retry_at + 0.1):
        with patch('indi_allsky.overlay.countryFlagOverlay.urlopen') as urlopen_mock:
            overlay.apply(image)
    urlopen_mock.assert_not_called()
    assert np.any(image)


def test_country_flag_overlay_concurrent_cache_writes_use_unique_temp_files(tmp_path):
    overlay = IndiAllskyCountryFlagOverlay({'COUNTRY_FLAG': 'AU', 'VARLIB_FOLDER': str(tmp_path)})
    barrier = Barrier(2)

    def concurrent_download(*args, **kwargs):
        barrier.wait(timeout=5)
        return io.BytesIO(_png_bytes())

    with patch('indi_allsky.overlay.countryFlagOverlay.urlopen', side_effect=concurrent_download):
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(overlay.prepare_cache, ['AU', 'AU']))

    assert results == [True, True]
    cache_path = tmp_path / 'country_flags' / 'au.png'
    with Image.open(cache_path) as cached:
        cached.verify()
    assert not list(cache_path.parent.glob('au.*.tmp'))


def test_country_flag_overlay_replaces_corrupt_cache(tmp_path):
    cache_folder = tmp_path / 'country_flags'
    cache_folder.mkdir()
    cache_path = cache_folder / 'au.png'
    cache_path.write_bytes(b'not a png')

    overlay = IndiAllskyCountryFlagOverlay({'COUNTRY_FLAG': 'AU', 'VARLIB_FOLDER': str(tmp_path)})
    with patch('indi_allsky.overlay.countryFlagOverlay.urlopen', return_value=io.BytesIO(_png_bytes())) as urlopen_mock:
        assert overlay.prepare_cache('AU')

    assert urlopen_mock.call_count == 1
    flag = overlay._load_flag('au')
    assert flag is not None
    with Image.open(cache_path) as cached:
        cached.verify()


@pytest.mark.parametrize(
    ('dtype', 'bit_depth', 'expected_red'),
    [(np.uint8, 8, 255), (np.uint16, 12, 4095), (np.uint16, 16, 65535)],
)
def test_country_flag_overlay_preserves_image_bit_depth(tmp_path, dtype, bit_depth, expected_red):
    overlay = IndiAllskyCountryFlagOverlay({
        'COUNTRY_FLAG': 'AU',
        'COUNTRY_FLAG_POSITION': 'bottom-left',
        'VARLIB_FOLDER': str(tmp_path),
    })
    flag = np.zeros((28, 56, 4), dtype=np.uint8)
    flag[:, :, :3] = (0, 0, 255)  # opaque red in RGB
    flag[:, :, 3] = 255
    overlay._load_flag = lambda country: flag

    image = np.zeros((100, 160, 3), dtype=dtype)
    overlay.apply(image, bit_depth)

    assert image.dtype == np.dtype(dtype)
    assert image[12, 12].tolist() == [expected_red, 0, 0]


def test_country_flag_overlay_rejects_oversized_flag_dimensions(tmp_path):
    overlay = IndiAllskyCountryFlagOverlay({'COUNTRY_FLAG': 'AU', 'VARLIB_FOLDER': str(tmp_path)})
    oversized = Image.new('RGBA', (overlay.MAX_FLAG_DIMENSION + 1, 1))

    with pytest.raises(ValueError, match='dimensions are too large'):
        overlay._prepare_flag(oversized)


def test_country_flag_overlay_ignores_four_channel_images(tmp_path):
    overlay = IndiAllskyCountryFlagOverlay({'COUNTRY_FLAG': 'AU', 'VARLIB_FOLDER': str(tmp_path)})
    flag = np.zeros((28, 56, 4), dtype=np.uint8)
    flag[:, :, 3] = 255
    overlay._load_flag = lambda country: flag

    image = np.zeros((100, 160, 4), dtype=np.uint8)
    original = image.copy()
    overlay.apply(image)

    np.testing.assert_array_equal(image, original)




def test_lightgraph_overlay_clamps_to_image_and_returns_rendered_bounds():
    config = {
        'LIGHTGRAPH_OVERLAY': {
            'GRAPH_HEIGHT': 30,
            'GRAPH_BORDER': 3,
            'NOW_MARKER_SIZE': 8,
            'Y': -1,
            'OFFSET_X': 0,
            'SCALE': 1.0,
            'OPACITY': 100,
            'LABEL': False,
            'HOUR_LINES': False,
        },
        'TEXT_PROPERTIES': {
            'FONT_AA': 'LINE_AA',
        },
    }
    overlay = IndiAllSkyLightgraphOverlay(config, {0: 0.0, 1: 0.0})
    # A 1440px-wide generated graph must be scaled to fit this 100px image.
    overlay.lightgraph = np.full((50, 1440, 3), 100, dtype=np.uint8)
    overlay.next_generate = float('inf')

    image = np.zeros((100, 100, 3), dtype=np.uint8)
    bounds = overlay.apply(image)

    assert bounds == (0, 97, 100, 3)
    assert image.shape == (100, 100, 3)



def test_country_flag_cache_worker_failure_cooldown_and_expiry(tmp_path):
    country = 'au'
    worker_key = (str(tmp_path.resolve()), country)
    failed_at = 1000.0
    cooldown = countryFlagCache.COUNTRY_FLAG_CACHE_FAILURE_COOLDOWN_SECONDS

    with countryFlagCache._workers_lock:
        countryFlagCache._workers.discard(worker_key)
        countryFlagCache._failed_workers.pop(worker_key, None)

    try:
        with patch.object(countryFlagCache, '_prepare_cache', return_value=False):
            with patch.object(countryFlagCache.time, 'monotonic', return_value=failed_at):
                assert countryFlagCache._run_worker(country, str(tmp_path), worker_key) is False

        assert countryFlagCache._failed_workers[worker_key] == failed_at

        with patch.object(countryFlagCache.threading, 'Thread') as thread_mock:
            with patch.object(countryFlagCache.time, 'monotonic', return_value=failed_at + cooldown - 1):
                assert countryFlagCache.start_country_flag_cache_worker(country, str(tmp_path)) is None
            thread_mock.assert_not_called()

        with patch.object(countryFlagCache.threading, 'Thread') as thread_mock:
            with patch.object(countryFlagCache.time, 'monotonic', return_value=failed_at + cooldown):
                worker = countryFlagCache.start_country_flag_cache_worker(country, str(tmp_path))
            assert worker is thread_mock.return_value
            thread_mock.return_value.start.assert_called_once()
            assert worker_key in countryFlagCache._workers
            assert worker_key not in countryFlagCache._failed_workers
    finally:
        with countryFlagCache._workers_lock:
            countryFlagCache._workers.discard(worker_key)
            countryFlagCache._failed_workers.pop(worker_key, None)


def test_country_flag_cache_success_clears_previous_failure(tmp_path):
    worker_key = (str(tmp_path.resolve()), 'au')
    with countryFlagCache._workers_lock:
        countryFlagCache._workers.discard(worker_key)
        countryFlagCache._failed_workers[worker_key] = 1000.0

    try:
        with patch.object(countryFlagCache, '_prepare_cache', return_value=True):
            assert countryFlagCache._run_worker('au', str(tmp_path), worker_key) is True
        assert worker_key not in countryFlagCache._failed_workers
    finally:
        with countryFlagCache._workers_lock:
            countryFlagCache._workers.discard(worker_key)
            countryFlagCache._failed_workers.pop(worker_key, None)


def test_remote_image_overlay_fetch_is_scheduled_off_capture_path():
    config = {
        'IMAGE_OVERLAY': {
            'A_URL': 'https://example.com/image.jpg',
            'A_IMAGE_FILE_TYPE': 'jpg',
            'A_WIDTH': 32,
            'A_HEIGHT': 32,
            'A_X': 0,
            'A_Y': 0,
        },
        'FILETRANSFER': {},
    }
    overlay = IndiAllSkyImageOverlay(config)
    image = np.zeros((100, 100, 3), dtype=np.uint8)
    future = Future()
    submitted = []

    class DeferredExecutor:
        def submit(self, function):
            submitted.append(function)
            return future

    cache_key = overlay._cache_key()
    with imageOverlay._IMAGE_OVERLAY_CACHE_LOCK:
        imageOverlay._IMAGE_OVERLAY_CACHE.pop(cache_key, None)
        imageOverlay._IMAGE_OVERLAY_RETRY_AFTER.pop(cache_key, None)
        imageOverlay._IMAGE_OVERLAY_WORKERS.discard(cache_key)

    try:
        with patch.object(imageOverlay, '_IMAGE_OVERLAY_EXECUTOR', DeferredExecutor()):
            with patch.object(overlay, 'load_image') as load_mock:
                overlay.apply(image)

        assert len(submitted) == 1
        load_mock.assert_not_called()
        assert not np.any(image)
        assert cache_key in imageOverlay._IMAGE_OVERLAY_WORKERS
    finally:
        with imageOverlay._IMAGE_OVERLAY_CACHE_LOCK:
            imageOverlay._IMAGE_OVERLAY_WORKERS.discard(cache_key)
            imageOverlay._IMAGE_OVERLAY_CACHE.pop(cache_key, None)
            imageOverlay._IMAGE_OVERLAY_RETRY_AFTER.pop(cache_key, None)


def test_remote_image_overlay_keeps_worker_active_until_cache_publication():
    config = {
        'IMAGE_OVERLAY': {
            'A_URL': 'https://example.com/image.jpg',
            'A_IMAGE_FILE_TYPE': 'jpg',
            'A_WIDTH': 32,
            'A_HEIGHT': 32,
            'A_X': 0,
            'A_Y': 0,
        },
        'FILETRANSFER': {},
    }
    overlay = IndiAllSkyImageOverlay(config)
    future = Future()
    cache_key = overlay._cache_key()
    original_cache = imageOverlay._IMAGE_OVERLAY_CACHE
    observed_worker_state = []

    class TrackingCache(type(original_cache)):
        def __setitem__(self, key, value):
            if key == cache_key:
                observed_worker_state.append(key in imageOverlay._IMAGE_OVERLAY_WORKERS)
            super().__setitem__(key, value)

    with imageOverlay._IMAGE_OVERLAY_CACHE_LOCK:
        original_cache.pop(cache_key, None)
        imageOverlay._IMAGE_OVERLAY_RETRY_AFTER.pop(cache_key, None)
        imageOverlay._IMAGE_OVERLAY_WORKERS.discard(cache_key)

    try:
        imageOverlay._IMAGE_OVERLAY_CACHE = TrackingCache()
        with patch.object(imageOverlay, '_IMAGE_OVERLAY_EXECUTOR') as executor:
            executor.submit.return_value = future
            overlay.apply(np.zeros((100, 100, 3), dtype=np.uint8))
            overlay.images_dict['a']['data'] = np.full((32, 32, 3), 255, dtype=np.uint8)
            future.set_result(None)

        assert observed_worker_state == [True]
        assert cache_key not in imageOverlay._IMAGE_OVERLAY_WORKERS
        assert cache_key in imageOverlay._IMAGE_OVERLAY_CACHE
    finally:
        imageOverlay._IMAGE_OVERLAY_CACHE = original_cache
        with imageOverlay._IMAGE_OVERLAY_CACHE_LOCK:
            original_cache.pop(cache_key, None)
            imageOverlay._IMAGE_OVERLAY_WORKERS.discard(cache_key)
            imageOverlay._IMAGE_OVERLAY_RETRY_AFTER.pop(cache_key, None)


def test_remote_image_overlay_clears_worker_after_executor_submission_failure():
    config = {
        'IMAGE_OVERLAY': {
            'A_URL': 'https://example.com/image.jpg',
            'A_IMAGE_FILE_TYPE': 'jpg',
            'A_WIDTH': 32,
            'A_HEIGHT': 32,
            'A_X': 0,
            'A_Y': 0,
        },
        'FILETRANSFER': {},
    }
    overlay = IndiAllSkyImageOverlay(config)
    cache_key = overlay._cache_key()

    class FailingExecutor:
        def submit(self, function):
            raise RuntimeError('executor is shutting down')

    with imageOverlay._IMAGE_OVERLAY_CACHE_LOCK:
        imageOverlay._IMAGE_OVERLAY_CACHE.pop(cache_key, None)
        imageOverlay._IMAGE_OVERLAY_RETRY_AFTER.pop(cache_key, None)
        imageOverlay._IMAGE_OVERLAY_WORKERS.discard(cache_key)

    try:
        with patch.object(imageOverlay, '_IMAGE_OVERLAY_EXECUTOR', FailingExecutor()):
            overlay.apply(np.zeros((100, 100, 3), dtype=np.uint8))

        with imageOverlay._IMAGE_OVERLAY_CACHE_LOCK:
            assert cache_key not in imageOverlay._IMAGE_OVERLAY_WORKERS
            assert imageOverlay._IMAGE_OVERLAY_RETRY_AFTER[cache_key] > time.time()
    finally:
        with imageOverlay._IMAGE_OVERLAY_CACHE_LOCK:
            imageOverlay._IMAGE_OVERLAY_CACHE.pop(cache_key, None)
            imageOverlay._IMAGE_OVERLAY_WORKERS.discard(cache_key)
            imageOverlay._IMAGE_OVERLAY_RETRY_AFTER.pop(cache_key, None)


def test_remote_image_overlay_reuses_process_cache_without_fetching():
    config = {
        'IMAGE_OVERLAY': {
            'A_URL': 'https://example.com/image.jpg',
            'A_IMAGE_FILE_TYPE': 'jpg',
            'A_WIDTH': 32,
            'A_HEIGHT': 32,
            'A_X': 0,
            'A_Y': 0,
            'LOAD_INTERVAL': 600,
        },
        'FILETRANSFER': {},
    }
    overlay = IndiAllSkyImageOverlay(config)
    image = np.zeros((100, 100, 3), dtype=np.uint8)
    future = Future()
    submitted = []

    class DeferredExecutor:
        def submit(self, function):
            submitted.append(function)
            return future

    cache_key = overlay._cache_key()
    with imageOverlay._IMAGE_OVERLAY_CACHE_LOCK:
        imageOverlay._IMAGE_OVERLAY_CACHE.pop(cache_key, None)
        imageOverlay._IMAGE_OVERLAY_RETRY_AFTER.pop(cache_key, None)
        imageOverlay._IMAGE_OVERLAY_WORKERS.discard(cache_key)

    try:
        with patch.object(imageOverlay, '_IMAGE_OVERLAY_EXECUTOR', DeferredExecutor()):
            overlay.apply(image)
            cached_image = np.full((32, 32, 3), 255, dtype=np.uint8)
            overlay.images_dict['a']['data'] = cached_image
            future.set_result(None)

            next_overlay = IndiAllSkyImageOverlay(config)
            next_overlay.apply(image)

        assert len(submitted) == 1
        assert next_overlay.images_dict['a']['data'] is cached_image
        assert np.all(image[0:32, 0:32] == 255)
    finally:
        with imageOverlay._IMAGE_OVERLAY_CACHE_LOCK:
            imageOverlay._IMAGE_OVERLAY_WORKERS.discard(cache_key)
            imageOverlay._IMAGE_OVERLAY_CACHE.pop(cache_key, None)
            imageOverlay._IMAGE_OVERLAY_RETRY_AFTER.pop(cache_key, None)




@pytest.mark.parametrize(
    ('url', 'expected'),
    [
        ('https://example.com/overlay.png', True),
        ('http://192.168.1.10/overlay.png', True),
        ('file:///var/lib/indi-allsky/overlay.png', True),
        ('file://localhost/var/lib/indi-allsky/overlay.png', True),
        ('file://remote-host/share/overlay.png', False),
        ('ftp://example.com/overlay.png', False),
        ('file:relative.png', False),
    ],
)
def test_remote_image_overlay_accepts_http_and_local_file_urls(url, expected):
    assert IndiAllSkyImageOverlay._is_supported_url(url) is expected

@pytest.mark.parametrize(
    ('x', 'y', 'overlay_shape', 'expected_bounds', 'source_slice'),
    [
        (-15, -12, (8, 8, 3), (0, 0, 3, 4), (slice(4, 8), slice(5, 8))),
        (0, 0, (14, 12, 3), (0, 0, 10, 8), (slice(0, 8), slice(0, 10))),
    ],
)
def test_remote_image_overlay_clips_source_and_reports_visible_bounds(
        x, y, overlay_shape, expected_bounds, source_slice):
    config = {
        'IMAGE_OVERLAY': {
            'A_URL': '',
            'A_IMAGE_FILE_TYPE': 'png',
            'A_WIDTH': overlay_shape[1],
            'A_HEIGHT': overlay_shape[0],
            'A_X': x,
            'A_Y': y,
            'LOAD_INTERVAL': 600,
        },
        'FILETRANSFER': {},
    }
    overlay = IndiAllSkyImageOverlay(config)
    source = np.arange(np.prod(overlay_shape), dtype=np.uint8).reshape(overlay_shape)
    overlay.images_dict['a']['data'] = source
    cache_key = overlay._cache_key()

    with imageOverlay._IMAGE_OVERLAY_CACHE_LOCK:
        imageOverlay._IMAGE_OVERLAY_RETRY_AFTER[cache_key] = time.time() + 60

    try:
        image = np.zeros((8, 10, 3), dtype=np.uint8)
        overlay.apply(image)

        assert overlay.last_bounds == expected_bounds
        source_y, source_x = source_slice
        expected = source[source_y, source_x]
        assert image[
            expected_bounds[1]:expected_bounds[1] + expected_bounds[3],
            expected_bounds[0]:expected_bounds[0] + expected_bounds[2],
        ].shape == expected.shape
        np.testing.assert_array_equal(
            image[
                expected_bounds[1]:expected_bounds[1] + expected_bounds[3],
                expected_bounds[0]:expected_bounds[0] + expected_bounds[2],
            ],
            expected,
        )
        assert image.shape == (8, 10, 3)
    finally:
        with imageOverlay._IMAGE_OVERLAY_CACHE_LOCK:
            imageOverlay._IMAGE_OVERLAY_RETRY_AFTER.pop(cache_key, None)
            imageOverlay._IMAGE_OVERLAY_CACHE.pop(cache_key, None)
            imageOverlay._IMAGE_OVERLAY_WORKERS.discard(cache_key)
