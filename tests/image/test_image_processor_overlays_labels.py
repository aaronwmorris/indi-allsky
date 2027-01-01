import ctypes
from datetime import datetime
from multiprocessing import Array
from pathlib import Path
from unittest.mock import MagicMock, patch
from astropy.io import fits
import cv2
import numpy as np
import pytest
from PIL import ImageFont

from indi_allsky import constants
from indi_allsky.processing import ImageProcessor, ImageData
from indi_allsky.flask.models import IndiAllSkyDbTleDataTable


@pytest.fixture
def ol_processor(base_config, tmp_path):
    config = dict(base_config)
    config['VARLIB_FOLDER'] = str(tmp_path)
    config['LOCATION_LATITUDE'] = -34.9285
    config['LOCATION_LONGITUDE'] = 138.6007
    config['LOCATION_ELEVATION'] = 50.0
    config['NIGHT_SUN_ALT_DEG'] = -6.0
    config['TEXT_PROPERTIES'] = {
        'FONT_COLOR': [255, 255, 255],
        'FONT_X': 10,
        'FONT_Y': 20,
        'PIL_FONT_SIZE': 14,
        'FONT_HEIGHT': 18,
        'FONT_FACE': 'FONT_HERSHEY_SIMPLEX',
        'FONT_AA': 'LINE_AA',
        'FONT_SCALE': 0.5,
        'FONT_THICKNESS': 1,
        'FONT_OUTLINE': True,
        'PIL_FONT_FILE': 'DejaVuSans.ttf',
    }

    position_av = Array('d', [0.0] * 5)
    exposure_av = Array(ctypes.c_int32, [1000000, 1000000, 0, 1000, 100, 30000000, 5000000])
    gain_av = Array(ctypes.c_int32, [100000, 100000, 0, 0, 100000, 100000, 400000, 50000, 200000, 100000])
    binning_av = Array('i', [1, 1, 1, 2, 1, 1])
    sensors_temp_av = Array('f', [0.0] * 110)
    sensors_user_av = Array('f', [0.0] * 110)
    night_av = Array('i', [1, 0])
    astro_av = Array('f', [0.0] * 10)

    ip = ImageProcessor(
        config=config,
        position_av=position_av,
        exposure_av=exposure_av,
        gain_av=gain_av,
        binning_av=binning_av,
        sensors_temp_av=sensors_temp_av,
        sensors_user_av=sensors_user_av,
        night_av=night_av,
        astro_av=astro_av,
    )
    ip.text_size_pillow = config['TEXT_PROPERTIES']['PIL_FONT_SIZE']
    ip.text_font_height = config['TEXT_PROPERTIES']['FONT_HEIGHT']
    # Populate mock astrometric data
    ip._astrometric_data.update({
        'sun_alt': 10.0,
        'sun_up': 'Yes',
        'sun_next_rise': '06:00',
        'sun_next_rise_h': 12.0,
        'sun_next_set': '18:00',
        'sun_next_set_h': 6.0,
        'sun_next_astro_twilight_rise': '05:00',
        'sun_next_astro_twilight_rise_h': 11.0,
        'sun_next_astro_twilight_set': '19:00',
        'sun_next_astro_twilight_set_h': 7.0,
        'moon_alt': 30.0,
        'moon_phase': 50.0,
        'moon_cycle': 25.0,
        'moon_up': 'Yes',
        'moon_next_rise': '20:00',
        'moon_next_rise_h': 4.0,
        'moon_next_set': '08:00',
        'moon_next_set_h': 16.0,
        'sun_moon_sep': 90.0,
        'mercury_alt': 15.0,
        'mercury_up': 'Yes',
        'venus_alt': 20.0,
        'venus_phase': 75.0,
        'venus_up': 'Yes',
        'mars_alt': 5.0,
        'mars_up': 'Yes',
        'jupiter_alt': 40.0,
        'jupiter_up': 'Yes',
        'saturn_alt': 25.0,
        'saturn_up': 'Yes',
        'iss_alt': 45.0,
        'iss_up': '45°',
        'iss_next_h': 2.5,
        'iss_next_alt': 60.0,
        'hst_alt': 10.0,
        'hst_up': '10°',
        'hst_next_h': 5.0,
        'hst_next_alt': 30.0,
        'tiangong_alt': 0.0,
        'tiangong_up': 'No data',
        'tiangong_next_h': 0.0,
        'tiangong_next_alt': 0.0,
        'sidereal_time': '12:34:56',
    })
    return ip


def make_ref(ip, data, exposure=2.5):
    hdu = fits.PrimaryHDU(data)
    hdulist = fits.HDUList([hdu])
    i_ref = ImageData(
        config=ip.config,
        hdulist=hdulist,
        exposure=exposure,
        gain=100.0,
        binning=1,
        exp_date=datetime(2026, 9, 13, 2, 0, 0),
        exp_elapsed=exposure,
        day_date=datetime(2026, 9, 13).date(),
        camera_id=1,
        camera_name="TestCam",
        camera_uuid="uuid",
        owner="Admin",
        location="Lab",
        image_bitpix=8,
        image_bayerpat='RGGB',
        target_adu=10000,
    )
    i_ref.opencv_data = data
    return i_ref


def test_apply_image_composition_uses_production_overlay_order(ol_processor):
    ip = ol_processor
    ip.focus_mode = False
    calls = MagicMock()
    methods = (
        'apply_logo_overlay',
        'scale_image',
        'add_border',
        'moon_overlay',
        'lightgraph_overlay',
        'image_overlay',
        'orb_image',
        'cardinal_dirs_label',
    )
    for method_name in methods:
        method = MagicMock()
        setattr(ip, method_name, method)
        calls.attach_mock(method, method_name)

    country_flag_overlay = MagicMock()
    ip._country_flag_overlay = country_flag_overlay
    calls.attach_mock(country_flag_overlay.apply, 'country_flag_apply')

    ip.apply_image_composition(2)

    assert [call[0] for call in calls.mock_calls] == [
        'apply_logo_overlay',
        'scale_image',
        'add_border',
        'moon_overlay',
        'lightgraph_overlay',
        'country_flag_apply',
        'image_overlay',
        'orb_image',
        'cardinal_dirs_label',
    ]
    country_flag_overlay.apply.assert_called_once_with(ip.image, ip.max_bit_depth)
    ip.apply_logo_overlay.assert_called_once_with(2)
    for method_name in methods[1:]:
        getattr(ip, method_name).assert_called_once_with()



def test_get_image_label_independent_group_visibility(ol_processor):
    ip = ol_processor
    i_ref = make_ref(ip, np.full((64, 64, 3), 100, dtype=np.uint8))
    ip.config['IMAGE_LABEL_TEMPLATE'] = (
        '# xy:0,0\nFirst group {temp}\n'
        '# xy:0,100\nSecond group {gain}\n'
        '# xy:0,200\nThird group {stars}'
    )

    # Legacy/default configuration keeps every group visible.
    ip.config.pop('IMAGE_LABEL_GROUPS_DISABLED', None)
    all_groups = ip.get_image_label(i_ref, [], {})
    assert 'First group' in all_groups
    assert 'Second group' in all_groups
    assert 'Third group' in all_groups

    ip.config['IMAGE_LABEL_GROUPS_DISABLED'] = '1'
    hidden_middle = ip.get_image_label(i_ref, [], {})
    assert 'First group' in hidden_middle
    assert 'Second group' not in hidden_middle
    assert 'Third group' in hidden_middle
    # Hidden groups retain their #xy marker so later rendered bounds keep
    # their original IDs for composition-editor drag-to-template mapping.
    assert sum(line.strip().lower().startswith(('# xy:', '#xy:')) for line in hidden_middle.splitlines()) == 3

    # The visibility setting can be cleared without changing the template.
    ip.config['IMAGE_LABEL_GROUPS_DISABLED'] = ''
    restored = ip.get_image_label(i_ref, [], {})
    assert 'First group' in restored
    assert 'Second group' in restored
    assert 'Third group' in restored

    # A preamble before the first # xy directive is its own group zero.
    ip.config['IMAGE_LABEL_TEMPLATE'] = (
        'Preamble {temp}\n'
        '# xy:0,0\nFirst positioned group {gain}\n'
        '# xy:0,100\nSecond positioned group {stars}'
    )
    ip.config['IMAGE_LABEL_GROUPS_DISABLED'] = '1'
    hidden_first_positioned = ip.get_image_label(i_ref, [], {})
    assert 'Preamble' in hidden_first_positioned
    assert 'First positioned group' not in hidden_first_positioned
    assert 'Second positioned group' in hidden_first_positioned

    # Directive-only lines before the first #xy remain part of group zero.
    ip.config['IMAGE_LABEL_TEMPLATE'] = (
        '# size:30\\n# color:10,20,30\\n'
        '# xy:0,0\\nFirst positioned group {gain}\\n'
        '# xy:0,100\\nSecond positioned group {stars}'
    )
    ip.config['IMAGE_LABEL_GROUPS_DISABLED'] = '0'
    hidden_first_without_preamble = ip.get_image_label(i_ref, [], {})
    assert 'First positioned group' not in hidden_first_without_preamble
    assert 'Second positioned group' in hidden_first_without_preamble
    # Size and color carry over to later groups, so hiding one must keep them.
    assert '# size:30' in hidden_first_without_preamble
    assert '# color:10,20,30' in hidden_first_without_preamble


def test_location_text_is_added_above_date_and_coordinates(ol_processor):
    ip = ol_processor
    i_ref = make_ref(ip, np.full((64, 64, 3), 100, dtype=np.uint8))
    place = 'Brisbane, Australia'
    template = (
        '# xy:15,15\nStars {stars:d}\n'
        '# xy:-15,15\n# anchor:ra\n# color:150,0,0\n{timestamp:%Y}\n# color:100,100,0\n'
        'Lat {latitude:+0.0f} Long {longitude:+0.0f}'
    )

    def label(template, install_location=place, enabled=True, hidden=''):
        ip.config.update(
            IMAGE_LABEL_TEMPLATE=template, IMAGE_LABEL_LOCATION_TEXT=enabled, IMAGE_LABEL_GROUPS_DISABLED=hidden)
        with patch('indi_allsky.processing.get_install_location', return_value=install_location):
            return ip.get_image_label(i_ref, [], {}).split('\n')

    lines = label(template)
    position = lines.index(place)
    # It follows the group's directives and keeps the date and coordinates below it.
    assert lines[position - 3:position] == ['# xy:-15,15', '# anchor:ra', '# color:150,0,0']
    assert lines[position + 1].isdigit()
    assert lines[position + 3].startswith('Lat ')
    assert lines.count(place) == 1

    assert place not in label(template, enabled=False)
    assert '' not in label(template, install_location='')
    # Hiding the group hides its location instead of moving it elsewhere.
    assert place not in label(template, hidden='1')

    dated = label('Stars {stars:d}\n# xy:0,50\n{ts:%Y}')
    assert dated[dated.index(place) - 1] == '# xy:0,50'
    assert label('Stars {stars:d}')[0] == place
    assert label('Lat {latitude:0.0f}\nAt {install_location:s}').count(place) == 0
    assert 'At ' + place in label('At {install_location:s}', enabled=False)


def test_get_image_label_variations(ol_processor):
    ip = ol_processor
    data = np.full((64, 64, 3), 100, dtype=np.uint8)
    i_ref = make_ref(ip, data, exposure=2.5)

    # 1. Temperature displays: 'f', 'k', 'c'
    ip.config['TEMP_DISPLAY'] = 'f'
    lbl_f = ip.get_image_label(i_ref, [], {})
    assert 'F' in lbl_f

    ip.config['TEMP_DISPLAY'] = 'k'
    lbl_k = ip.get_image_label(i_ref, [], {})
    assert 'K' in lbl_k

    ip.config['TEMP_DISPLAY'] = 'c'
    lbl_c = ip.get_image_label(i_ref, [], {})
    assert 'C' in lbl_c

    # 2. Rational exposures:
    # 2.5 -> '2 1/2'
    # 2.0 -> '2'
    i_ref_whole = make_ref(ip, data, exposure=2.0)
    lbl_whole = ip.get_image_label(i_ref_whole, [], {})
    assert 'Exposure 2.000000' in lbl_whole

    # 0.25 -> '1/4'
    i_ref_frac = make_ref(ip, data, exposure=0.25)
    lbl_frac = ip.get_image_label(i_ref_frac, [], {})
    assert 'Exposure 0.250000' in lbl_frac

    # 3. Privacy mode
    ip.config['PRIVACY_MODE'] = True
    lbl_priv = ip.get_image_label(i_ref, [], {})
    ip.config['PRIVACY_MODE'] = False
    lbl_nopriv = ip.get_image_label(i_ref, [], {})

    # 4. Stacking data labels
    ip.night_av[constants.NIGHT_MOONMODE] = 1
    ip.config['IMAGE_STACK_MOONMODE'] = False
    lbl_sm = ip.get_image_label(i_ref, [], {})

    ip.night_av[constants.NIGHT_MOONMODE] = 0
    ip.night_av[constants.NIGHT_NIGHT] = 0
    ip.config['IMAGE_STACK_DAY'] = False
    lbl_sd = ip.get_image_label(i_ref, [], {})

    ip.night_av[constants.NIGHT_NIGHT] = 1
    ip.stack_count = 5
    ip.config['IMAGE_STACK_COUNT'] = 5
    ip.config['IMAGE_STACK_METHOD'] = 'average'
    lbl_stack5 = ip.get_image_label(i_ref, [], {})

    ip.stack_count = 1
    lbl_stack1 = ip.get_image_label(i_ref, [], {})

    # 5. Stretching data labels
    ip.config['IMAGE_STRETCH'] = {'CLASSNAME': 'Mode1', 'MOONMODE': False}
    ip.night_av[constants.NIGHT_MOONMODE] = 1
    lbl_str_mm = ip.get_image_label(i_ref, [], {})

    ip.night_av[constants.NIGHT_MOONMODE] = 0
    ip.night_av[constants.NIGHT_NIGHT] = 0
    ip.config['IMAGE_STRETCH'] = {'CLASSNAME': 'Mode1', 'DAYTIME': True}
    lbl_str_day = ip.get_image_label(i_ref, [], {})

    ip.config['IMAGE_STRETCH'] = {'CLASSNAME': 'Mode1', 'DAYTIME': False}
    lbl_str_noday = ip.get_image_label(i_ref, [], {})

    # 6. Rain, Dew heater, Fan, Wind direction
    ip.sensors_user_av[constants.SENSOR_USER_RAIN] = 999.0  # triggers KeyError -> 'Error'
    ip.sensors_user_av[constants.SENSOR_USER_DEW_HEATER_LEVEL] = 1.0  # 'On'
    ip.sensors_user_av[constants.SENSOR_USER_FAN_LEVEL] = 1.0  # 'On'
    ip.sensors_user_av[constants.SENSOR_USER_WIND_DIR] = 99999.0  # triggers IndexError -> 'Error'
    lbl_sensors_err = ip.get_image_label(i_ref, [], {})

    ip.sensors_user_av[constants.SENSOR_USER_RAIN] = 0.0
    ip.sensors_user_av[constants.SENSOR_USER_DEW_HEATER_LEVEL] = 0.0
    ip.sensors_user_av[constants.SENSOR_USER_FAN_LEVEL] = 0.0
    ip.sensors_user_av[constants.SENSOR_USER_WIND_DIR] = 180.0
    lbl_sensors_ok = ip.get_image_label(i_ref, [], {'custom_1': 'val1'})

    # 7. Eclipses and moon mode
    ip.night_av[constants.NIGHT_MOONMODE] = 1
    ip.night_av[constants.NIGHT_NIGHT] = 1
    ip.astrometric_data['sun_moon_sep'] = 0.5  # Lunar eclipse
    lbl_lunar = ip.get_image_label(i_ref, [], {})
    assert '* LUNAR ECLIPSE *' in lbl_lunar
    assert '* Moon Mode *' in lbl_lunar

    ip.night_av[constants.NIGHT_MOONMODE] = 0
    ip.night_av[constants.NIGHT_NIGHT] = 0
    ip.astrometric_data['sun_moon_sep'] = 180.0  # Solar eclipse
    lbl_solar = ip.get_image_label(i_ref, [], {})
    assert '* SOLAR ECLIPSE *' in lbl_solar


def test_smoke_disabled_preserves_image_label_line_breaks(ol_processor):
    ip = ol_processor
    data = np.full((64, 64, 3), 100, dtype=np.uint8)
    i_ref = make_ref(ip, data)
    ip.config['SMOKE_ENABLE'] = False
    ip.config['IMAGE_LABEL_TEMPLATE'] = 'Before\nSmoke {smoke_rating:s}\nAfter'

    label = ip.get_image_label(i_ref, [], {})

    assert 'Before\nAfter' in label
    assert 'Smoke' not in label


@pytest.mark.parametrize('field', ['sun_alt', 'venus_alt'])
def test_disabled_celestial_altitude_removes_label_and_degree_fragment(ol_processor, field):
    ip = ol_processor
    data = np.full((64, 64, 3), 100, dtype=np.uint8)
    i_ref = make_ref(ip, data)
    name = field.split('_')[0]
    ip.config['IMAGE_LABEL_TEMPLATE'] = f'{name.title()} {{{field}:0.1f}}° | Stars {{stars:d}}'
    ip.config['ORB_PROPERTIES'][name.upper() + '_ENABLE'] = False

    label = ip.get_image_label(i_ref, [], {})

    assert f'{{{field}' not in label
    assert f'{name.title()} ' not in label
    assert '°' not in label
    assert 'Stars' in label



def test_disabled_moon_altitude_preserves_moon_phase_label(ol_processor):
    ip = ol_processor
    data = np.full((64, 64, 3), 100, dtype=np.uint8)
    i_ref = make_ref(ip, data)
    ip.config['IMAGE_LABEL_TEMPLATE'] = 'Moon {moon_phase:0.0f}% {moon_alt:0.1f}° | Stars {stars:d}'
    ip.config['ORB_PROPERTIES']['MOON_ENABLE'] = False

    label = ip.get_image_label(i_ref, [], {})

    assert 'Moon 50%' in label
    assert '{moon_alt' not in label
    assert '30.0°' not in label
    assert 'Stars' in label

    # A custom altitude-only label still loses its own preceding label.
    ip.config['IMAGE_LABEL_TEMPLATE'] = 'Moon altitude {moon_alt:0.1f}° | Stars {stars:d}'
    custom_label = ip.get_image_label(i_ref, [], {})
    assert 'Moon altitude' not in custom_label
    assert 'Stars' in custom_label


def test_label_image_pillow_and_opencv(ol_processor, tmp_path):
    ip = ol_processor
    data = np.full((64, 64, 3), 100, dtype=np.uint8)
    i_ref = make_ref(ip, data)
    ip.image_list = [i_ref]
    ip.image = data.copy()

    # 1. Unknown label system
    ip.config['IMAGE_LABEL_SYSTEM'] = 'none'
    ip.label_image()

    # 2. OpenCV labels (normal & focus mode)
    ip.config['IMAGE_LABEL_SYSTEM'] = 'opencv'
    ip.focus_mode = True
    ip.image_xy = [10, 10]
    ip.label_image()
    assert ip.image is not None

    ip.focus_mode = False
    ip.config['IMAGE_LABEL_TEMPLATE'] = '#color:10,20,30\n#xy:5,5\n#anchor:lt\n#size:12\nTest Opencv'
    ip.label_image()
    assert ip.text_color_rgb == [10, 20, 30]
    assert ip.text_xy == [5, 5 + ip.text_font_height]
    assert ip.text_anchor_pillow == 'lt'
    assert ip.text_size_pillow == 12

    # 3. Pillow labels (normal & focus mode & custom font)
    ip.config['IMAGE_LABEL_SYSTEM'] = 'pillow'
    ip.focus_mode = True
    ip.label_image()

    ip.focus_mode = False
    font_file = ip.font_path / 'DejaVuSans.ttf'
    ip.config['TEXT_PROPERTIES']['PIL_FONT_FILE'] = 'custom'
    ip.config['TEXT_PROPERTIES']['PIL_FONT_CUSTOM'] = str(font_file)
    ip.config['TEXT_PROPERTIES']['FONT_OUTLINE'] = False
    ip.label_image()
    assert ip.image is not None


@pytest.mark.parametrize('renderer', ['opencv', 'pillow'])
def test_indented_hash_line_retains_original_text_semantics(ol_processor, renderer):
    ip = ol_processor
    ip.image = np.zeros((64, 64, 3), dtype=np.uint8)
    ip.text_xy = [10, 20]
    ip._processLabelComment = MagicMock()
    ip.drawText_opencv = MagicMock()
    ip.drawText_pillow = MagicMock()

    with patch.object(ip, 'get_image_label', return_value='  #color:10,20,30\nVisible label'):
        if renderer == 'opencv':
            ip._label_image_opencv(MagicMock(), [], {})
        else:
            ip._label_image_pillow(MagicMock(), [], {})

    ip._processLabelComment.assert_not_called()
    if renderer == 'opencv':
        assert ip.drawText_opencv.call_args_list[0].args[1] == '  #color:10,20,30'
        ip.drawText_opencv.assert_called()
        ip.drawText_pillow.assert_not_called()
    else:
        assert ip.drawText_pillow.call_args_list[0].args[1] == '  #color:10,20,30'
        ip.drawText_pillow.assert_called()
        ip.drawText_opencv.assert_not_called()


@pytest.mark.parametrize('position', [
    'top-left', 'top-center', 'top-right',
    'middle-left', 'middle-center', 'middle-right',
    'bottom-left', 'bottom-center', 'bottom-right',
])
@pytest.mark.parametrize('renderer', ['opencv', 'pillow'])
def test_image_label_position_anchors(ol_processor, position, renderer):
    ip = ol_processor
    ip.image = np.zeros((480, 640, 3), dtype=np.uint8)
    ip.text_xy = [10, 20]
    lines = [f'#position:{position}', 'A reasonably long observatory label', 'Second line']
    font_file = ip.font_path / 'DejaVuSans.ttf'

    ip._applyLabelPosition(
        lines,
        640,
        480,
        renderer,
        font_file if renderer == 'pillow' else None,
    )

    margin = max(12, int(min(640, 480) * 0.02))
    assert ip.text_xy[0] >= margin
    assert ip.text_xy[1] >= margin
    assert ip.text_xy != [10, 20]


@pytest.mark.parametrize('renderer', ['opencv', 'pillow'])
def test_image_label_position_reports_lightgraph_overlap_without_relocating(ol_processor, renderer, caplog):
    ip = ol_processor
    ip.image = np.zeros((480, 640, 3), dtype=np.uint8)
    ip.chart_bounds = (0, 170, 640, 140)
    lines = ['#position:middle-center', 'Observatory status']
    font_file = ip.font_path / 'DejaVuSans.ttf'

    ip._applyLabelPosition(
        lines,
        640,
        480,
        renderer,
        font_file if renderer == 'pillow' else None,
    )

    if renderer == 'opencv':
        font_face = getattr(cv2, ip.config['TEXT_PROPERTIES']['FONT_FACE'])
        (block_width, glyph_height), baseline = cv2.getTextSize(
            lines[1],
            font_face,
            ip.config['TEXT_PROPERTIES']['FONT_SCALE'],
            ip.config['TEXT_PROPERTIES']['FONT_THICKNESS']
            + int(ip.config['TEXT_PROPERTIES']['FONT_OUTLINE']),
        )
        block_height = max(ip.text_font_height, glyph_height + baseline)
        y_offset = glyph_height
    else:
        font = ImageFont.truetype(str(font_file), ip.text_size_pillow)
        stroke_width = 4 if ip.config['TEXT_PROPERTIES']['FONT_OUTLINE'] else 0
        box = font.getbbox(lines[1], stroke_width=stroke_width)
        block_width = box[2] - box[0]
        block_height = max(ip.text_font_height, box[3] - box[1] + stroke_width * 2)
        y_offset = 0

    margin = max(12, int(min(640, 480) * 0.02))
    assert ip.text_xy == [
        (640 - block_width) // 2,
        max(margin, (480 - block_height) // 2) + y_offset,
    ]
    assert 'Image label overlaps Lightgraph at configured position' in caplog.text
    assert ip.label_position_dimensions == [block_width, block_height]
    assert ip.label_position_image_dimensions == [640, 480]


@pytest.mark.parametrize('renderer', ['opencv', 'pillow'])
def test_image_label_position_keeps_requested_anchor_when_chart_does_not_overlap(ol_processor, renderer):
    ip = ol_processor
    ip.image = np.zeros((480, 640, 3), dtype=np.uint8)
    ip.chart_bounds = (0, 170, 640, 140)
    lines = ['#position:top-left', 'Observatory status']
    font_file = ip.font_path / 'DejaVuSans.ttf'

    ip._applyLabelPosition(
        lines,
        640,
        480,
        renderer,
        font_file if renderer == 'pillow' else None,
    )

    margin = max(12, int(min(640, 480) * 0.02))
    assert ip.text_xy[0] == margin
    assert ip.text_xy[1] >= margin


@pytest.mark.parametrize('renderer', ['opencv', 'pillow'])
def test_image_label_position_center_is_mathematically_aligned(ol_processor, renderer):
    ip = ol_processor
    ip.image = np.zeros((480, 640, 3), dtype=np.uint8)
    lines = ['#position:middle-center', 'Centre label']
    font_file = ip.font_path / 'DejaVuSans.ttf'
    ip._applyLabelPosition(lines, 640, 480, renderer, font_file if renderer == 'pillow' else None)
    if renderer == 'opencv':
        font_face = getattr(cv2, ip.config['TEXT_PROPERTIES']['FONT_FACE'])
        width = cv2.getTextSize(
            lines[1],
            font_face,
            ip.config['TEXT_PROPERTIES']['FONT_SCALE'],
            ip.config['TEXT_PROPERTIES']['FONT_THICKNESS']
            + int(ip.config['TEXT_PROPERTIES']['FONT_OUTLINE']),
        )[0][0]
    else:
        font = ImageFont.truetype(str(font_file), ip.text_size_pillow)
        stroke_width = 4 if ip.config['TEXT_PROPERTIES']['FONT_OUTLINE'] else 0
        box = font.getbbox(lines[1], stroke_width=stroke_width)
        width = box[2] - box[0]
    assert ip.text_xy[0] == (640 - width) // 2


@pytest.mark.parametrize('legacy', ['#xy:40,50', '#anchor:lt'])
def test_legacy_line_position_directives_disable_whole_block_position(ol_processor, legacy):
    ip = ol_processor
    ip.image = np.zeros((480, 640, 3), dtype=np.uint8)
    ip.text_xy = [10, 20]
    ip._applyLabelPosition(['#position:bottom-right', legacy, 'Label'], 640, 480, 'opencv')
    assert ip.text_xy == [10, 20]


def test_image_label_position_accounts_for_inline_size_directive(ol_processor):
    ip = ol_processor
    ip.image = np.zeros((480, 640, 3), dtype=np.uint8)
    ip.config['TEXT_PROPERTIES']['FONT_OUTLINE'] = False
    ip.text_xy = [0, 0]
    lines = ['#position:bottom-right', 'Small label', '#size:48', 'Large label']
    font_file = ip.font_path / 'DejaVuSans.ttf'

    ip._applyLabelPosition(lines, 640, 480, 'pillow', font_file)

    font = ImageFont.truetype(str(font_file), 48)
    box = font.getbbox('Large label')
    expected_width = box[2] - box[0]
    margin = max(12, int(min(640, 480) * 0.02))
    assert ip.text_xy[0] == max(margin, 640 - margin - expected_width)
    assert ip.text_xy[1] >= 48


def test_image_label_position_accounts_for_inline_size_line_spacing(ol_processor):
    ip = ol_processor
    ip.image = np.zeros((480, 640, 3), dtype=np.uint8)
    ip.text_xy = [0, 0]
    base_line_height = int(ip.text_font_height)
    lines = ['#position:bottom-right', 'Small label', '#size:48', 'Large label']
    ip._applyLabelPosition(lines, 640, 480, 'opencv')

    font_face = getattr(cv2, ip.config['TEXT_PROPERTIES']['FONT_FACE'])
    thickness = ip.config['TEXT_PROPERTIES']['FONT_THICKNESS']
    metrics = [
        cv2.getTextSize(line, font_face, ip.config['TEXT_PROPERTIES']['FONT_SCALE'], thickness)
        for line in ['Small label', 'Large label']
    ]
    heights = [size[0][1] for size in metrics]
    baselines = [size[1] for size in metrics]
    expected_block_height = max(base_line_height, heights[0] + baselines[0]) + max(48, heights[1] + baselines[1])
    margin = max(12, int(min(640, 480) * 0.02))
    assert ip.text_xy[1] == max(margin, 480 - margin - expected_block_height) + max(heights)


def test_invalid_image_label_position_is_ignored(ol_processor):
    ip = ol_processor
    ip.image = np.zeros((480, 640, 3), dtype=np.uint8)
    ip.text_xy = [10, 20]
    ip._applyLabelPosition(['#position:somewhere', 'Label'], 640, 480, 'opencv')
    assert ip.text_xy == [10, 20]


def test_image_label_position_is_opt_in(ol_processor):
    ip = ol_processor
    ip.image = np.zeros((480, 640, 3), dtype=np.uint8)
    ip.text_xy = [10, 20]
    ip._applyLabelPosition(['First line', 'Second line'], 640, 480, 'opencv')
    assert ip.text_xy == [10, 20]
    assert ip.label_position_dimensions is None

    ip.config['_OVERLAY_PREVIEW'] = True
    ip._applyLabelPosition(['First line', 'Second line'], 640, 480, 'opencv')
    assert ip.text_xy == [10, 20]
    assert ip.label_position_dimensions is not None
    assert ip.label_position_image_dimensions == [640, 480]


def test_extra_text_and_adsb_and_satellites(ol_processor, tmp_path):
    ip = ol_processor

    # 1. get_extra_text
    ip.config['IMAGE_EXTRA_TEXT'] = ''
    assert ip.get_extra_text() == []

    ip.config['IMAGE_EXTRA_TEXT'] = str(tmp_path / 'nonexistent.txt')
    assert ip.get_extra_text() == []

    ip.config['IMAGE_EXTRA_TEXT'] = str(tmp_path)  # is a directory
    assert ip.get_extra_text() == []

    large_file = tmp_path / 'large.txt'
    large_file.write_bytes(b'A' * 15000)
    ip.config['IMAGE_EXTRA_TEXT'] = str(large_file)
    assert ip.get_extra_text() == []

    normal_file = tmp_path / 'normal.txt'
    normal_file.write_text("Line 1\nLine 2\n")
    ip.config['IMAGE_EXTRA_TEXT'] = str(normal_file)
    lines = ip.get_extra_text()
    assert lines == ["Line 1", "Line 2"]

    # 2. get_adsb_aircraft_text
    ip.config['ADSB'] = {'ENABLE': False}
    assert ip.get_adsb_aircraft_text([]) == []

    ip.config['ADSB'] = {
        'ENABLE': True,
        'LABEL_ENABLE': True,
        'IMAGE_LABEL_TEMPLATE_PREFIX': 'Aircraft:\n',
        'LABEL_LIMIT': 5,
        'AIRCRAFT_LABEL_TEMPLATE': '{flight:s} {squawk:s} {hex:s} {dir:s}',
    }
    aircraft_list = [
        {'flight': 'FL123', 'squawk': '1200', 'hex': 'ABC', 'az': 90.0},
        {'flight': None, 'squawk': None, 'hex': None, 'az': 5000.0},  # IndexError -> 'Error'
    ]
    adsb_lines = ip.get_adsb_aircraft_text(aircraft_list)
    assert len(adsb_lines) >= 3

    # 3. get_satellite_tracking_text
    ip.config['SATELLITE_TRACK'] = {'ENABLE': False}
    assert ip.get_satellite_tracking_text() == []

    ip.config['SATELLITE_TRACK'] = {'ENABLE': True, 'LABEL_ENABLE': False}
    assert ip.get_satellite_tracking_text() == []

    ip.night_av[constants.NIGHT_NIGHT] = 0
    ip.config['SATELLITE_TRACK'] = {'ENABLE': True, 'LABEL_ENABLE': True, 'DAYTIME_TRACK': False}
    assert ip.get_satellite_tracking_text() == []

    ip.night_av[constants.NIGHT_NIGHT] = 1
    ip.config['SATELLITE_TRACK'] = {
        'ENABLE': True,
        'LABEL_ENABLE': True,
        'DAYTIME_TRACK': True,
        'IMAGE_LABEL_TEMPLATE_PREFIX': 'Satellites:\n',
        'ALT_DEG_MIN': 10,
        'LABEL_LIMIT': 5,
        'SAT_LABEL_TEMPLATE': '{title:s} {alt:0.1f} {az:0.1f} {dir:s}',
    }

    dummy_tle1 = MagicMock(title="ISS", line1="1 25544U ...", line2="2 25544 ...")
    dummy_tle2 = MagicMock(title="BAD", line1="invalid", line2="invalid")
    with patch('indi_allsky.flask.models.IndiAllSkyDbTleDataTable.query') as mock_q:
        mock_q.filter.return_value.order_by.return_value.limit.return_value = [dummy_tle1, dummy_tle2]
        sat_lines = ip.get_satellite_tracking_text()
        assert len(sat_lines) >= 1


def test_cardinal_dirs_orbs_and_overlays(ol_processor):
    ip = ol_processor
    data = np.full((64, 64, 3), 100, dtype=np.uint8)
    i_ref = make_ref(ip, data)
    ip.image_list = [i_ref]
    ip.image = data.copy()

    # 1. cardinal_dirs_label
    ip.focus_mode = True
    ip.cardinal_dirs_label()

    ip.focus_mode = False
    ip.config['CARDINAL_DIRS'] = {'ENABLE': False}
    ip.cardinal_dirs_label()

    ip.config['CARDINAL_DIRS'] = {'ENABLE': True}
    ip._cardinal_dirs_label = MagicMock()
    ip._cardinal_dirs_label.main.return_value = data
    ip.cardinal_dirs_label()
    ip._cardinal_dirs_label.main.assert_called_once()

    # 2. orb_image
    ip.focus_mode = True
    ip.orb_image()

    ip.focus_mode = False
    ip.config['ORB_PROPERTIES']['MODE'] = 'off'
    ip.orb_image()

    ip.config['ORB_PROPERTIES']['MODE'] = 'ha'
    ip.orb_image()

    ip.config['ORB_PROPERTIES']['MODE'] = 'az'
    ip.orb_image()

    ip.config['ORB_PROPERTIES']['MODE'] = 'alt'
    ip.orb_image()

    ip.config['ORB_PROPERTIES']['MODE'] = 'unknown'
    ip.orb_image()

    # 3. moon, lightgraph, image overlays
    ip.focus_mode = True
    ip.moon_overlay()
    ip.lightgraph_overlay()
    ip.image_overlay()

    ip.focus_mode = False
    ip.config['MOON_OVERLAY'] = {'ENABLE': True}
    ip._moon_overlay = MagicMock()
    ip.moon_overlay()
    ip._moon_overlay.apply.assert_called_once()

    ip.config['LIGHTGRAPH_OVERLAY'] = {'ENABLE': True}
    ip._lightgraph_overlay = MagicMock()
    ip.lightgraph_overlay()
    ip._lightgraph_overlay.apply.assert_called_once()

    ip.config['IMAGE_OVERLAY'] = {'ENABLE': True}
    ip._image_overlay_o = MagicMock()
    ip.image_overlay()
    ip._image_overlay_o.apply.assert_called_once()


def test_add_border_translates_logo_bounds_into_final_image_coordinates(ol_processor):
    ip = ol_processor
    ip.image = np.zeros((20, 30, 3), dtype=np.uint8)
    ip.logo_overlay_bounds = (4, 6, 8, 5)
    ip.config['IMAGE_BORDER'] = {
        'TOP': 7,
        'LEFT': 11,
        'RIGHT': 3,
        'BOTTOM': 2,
        'COLOR': [0, 0, 0],
    }

    ip.add_border()

    assert ip.image.shape == (29, 44, 3)
    assert ip.logo_overlay_bounds == (15, 13, 8, 5)


def test_add_border_and_colormap(ol_processor):
    ip = ol_processor
    data = np.full((32, 32, 3), 100, dtype=np.uint8)
    ip.image = data.copy()

    # 1. add_border
    ip.focus_mode = True
    ip.add_border()

    ip.focus_mode = False
    ip.config['IMAGE_BORDER'] = {'TOP': 0, 'LEFT': 0, 'RIGHT': 0, 'BOTTOM': 0}
    ip.add_border()

    ip.config['IMAGE_BORDER'] = {'TOP': 5, 'LEFT': 5, 'RIGHT': 5, 'BOTTOM': 5, 'COLOR': [0, 0, 0]}
    ip.add_border()
    assert ip.image.shape == (42, 42, 3)

    # 2. colormap
    ip.focus_mode = True
    ip.colormap()

    ip.focus_mode = False
    ip.config['IMAGE_COLORMAP'] = ''
    ip.colormap()

    # 2D mono colormap
    ip.image = np.linspace(0, 255, 32 * 32, dtype=np.uint8).reshape((32, 32))
    ip.config['IMAGE_COLORMAP'] = 'COLORMAP_JET'
    ip.colormap()
    assert ip.image.shape == (32, 32, 3)

    # 3D color colormap
    ip.config['IMAGE_COLORMAP'] = 'COLORMAP_HOT'
    ip.colormap()
    assert ip.image.shape == (32, 32, 3)

    # Unknown colormap
    ip.config['IMAGE_COLORMAP'] = 'COLORMAP_NONEXISTENT'
    ip.colormap()


def test_fish2pano_and_circular_display(ol_processor):
    ip = ol_processor
    data = np.full((64, 64, 3), 100, dtype=np.uint8)
    ip.image = data.copy()

    ip.config['LENS_OFFSET_X'] = 2
    ip.config['LENS_OFFSET_Y'] = -2
    ip.config['FISH2PANO'] = {'DIAMETER': 50, 'ROTATE_ANGLE': 45}

    pano = ip.fish2pano(1)
    assert pano is not None

    # fish2pano_cardinal_dirs_label
    ip.config['CARDINAL_DIRS'] = {'ENABLE': False}
    assert ip.fish2pano_cardinal_dirs_label(pano) is pano

    ip.config['CARDINAL_DIRS'] = {'ENABLE': True}
    ip._cardinal_dirs_label = MagicMock()
    ip._cardinal_dirs_label.panorama_label.return_value = pano
    res = ip.fish2pano_cardinal_dirs_label(pano)
    ip._cardinal_dirs_label.panorama_label.assert_called_once_with(pano)

    # circular_display
    ip.config['CIRCULAR_DISPLAY'] = {'IMAGE_CIRCLE_DIAMETER': 40, 'RESOLUTION': 64}
    circ = ip.circular_display(1)
    assert circ.shape == (64, 64, 3)

@pytest.mark.parametrize('renderer', ['opencv', 'pillow'])
@pytest.mark.parametrize('font_outline', [False, True])
@pytest.mark.parametrize('font_size', [14, 24])
def test_rendered_label_pixels_respect_bottom_right_margins(
    ol_processor, renderer, font_outline, font_size
):
    """Check the actual rendered glyph pixels, including outlines and #size."""
    ip = ol_processor
    image_width, image_height = 320, 180
    ip.image = np.zeros((image_height, image_width, 3), dtype=np.uint8)
    ip.config['TEXT_PROPERTIES']['FONT_OUTLINE'] = font_outline
    ip.text_color_rgb = [255, 255, 255]
    ip.text_color_bgr = [255, 255, 255]
    ip.config['TEXT_PROPERTIES']['PIL_FONT_SIZE'] = font_size
    ip.text_size_pillow = font_size
    ip.text_xy = [
        ip.config['TEXT_PROPERTIES']['FONT_X'],
        ip.config['TEXT_PROPERTIES']['FONT_Y'],
    ]
    ip.get_image_label = MagicMock(return_value=(
        '#position:bottom-right\n'
        'Weather label\n'
        f'#size:{font_size}\n'
        'Second line'
    ))

    if renderer == 'opencv':
        ip._label_image_opencv(None, [], {})
    else:
        ip.config['TEXT_PROPERTIES']['PIL_FONT_FILE'] = 'DejaVuSans.ttf'
        ip._label_image_pillow(None, [], {})

    # Only the white glyph fill is counted; black outlines are also rendered
    # and remain within the same glyph bounds on this black test background.
    foreground = np.any(ip.image > 0, axis=2)
    y_pixels, x_pixels = np.where(foreground)
    assert x_pixels.size > 0, 'Expected the label renderer to draw visible pixels'

    margin = max(12, int(min(image_width, image_height) * 0.02))
    assert x_pixels.min() >= margin
    assert x_pixels.max() < image_width - margin
    assert y_pixels.min() >= margin
    assert y_pixels.max() < image_height - margin


@pytest.mark.parametrize('renderer', ['opencv', 'pillow'])
def test_image_label_position_oversized_block_is_pinned_to_safe_origin(ol_processor, renderer):
    ip = ol_processor
    ip.image = np.zeros((90, 160, 3), dtype=np.uint8)
    # The label cannot physically fit; anchor it at the safe leading margin
    # rather than calculating a negative coordinate or moving it off-image.
    lines = ['#position:bottom-right', 'X' * 500, 'Y' * 80]
    font_file = ip.font_path / 'DejaVuSans.ttf'
    ip._applyLabelPosition(lines, 160, 90, renderer, font_file if renderer == 'pillow' else None)

    margin = max(12, int(min(160, 90) * 0.02))
    assert ip.text_xy[0] == margin
    assert ip.text_xy[1] >= margin


@pytest.mark.parametrize('directive', [
    '#position:top-left trailing',
    'prefix #position:top-left',
    '#position:top-left # extra',
])
def test_image_label_position_rejects_partial_or_trailing_directives(ol_processor, directive):
    ip = ol_processor
    ip.image = np.zeros((480, 640, 3), dtype=np.uint8)
    ip.text_xy = [10, 20]
    ip._applyLabelPosition([directive, 'Label'], 640, 480, 'opencv')
    assert ip.text_xy == [10, 20]


def test_image_label_position_does_not_normalize_indented_directives(ol_processor):
    ip = ol_processor
    ip.image = np.zeros((480, 640, 3), dtype=np.uint8)
    ip.text_xy = [10, 20]
    ip._applyLabelPosition(['  # position : top-left  ', 'Label'], 640, 480, 'opencv')
    assert ip.text_xy == [10, 20]


def test_image_label_position_ignores_embedded_legacy_directive_text(ol_processor):
    ip = ol_processor
    ip.image = np.zeros((480, 640, 3), dtype=np.uint8)
    ip.text_xy = [10, 20]
    ip._applyLabelPosition(['prefix #xy:40,50', '#position:bottom-right', 'Label'], 640, 480, 'opencv')
    assert ip.text_xy != [10, 20]


@pytest.mark.parametrize('renderer', ['opencv', 'pillow'])
@pytest.mark.parametrize('blank_lines', [1, 2])
def test_image_label_position_accounts_for_blank_lines(ol_processor, renderer, blank_lines):
    ip = ol_processor
    ip.image = np.zeros((480, 640, 3), dtype=np.uint8)
    lines = ['#position:bottom-right', 'First line'] + ([''] * blank_lines) + ['Last line']
    font_file = ip.font_path / 'DejaVuSans.ttf'

    ip._applyLabelPosition(
        lines,
        640,
        480,
        renderer,
        font_file if renderer == 'pillow' else None,
    )

    margin = max(12, int(min(640, 480) * 0.02))
    if renderer == 'opencv':
        font_face = getattr(cv2, ip.config['TEXT_PROPERTIES']['FONT_FACE'])
        metrics = [
            cv2.getTextSize(line, font_face, ip.config['TEXT_PROPERTIES']['FONT_SCALE'],
                            ip.config['TEXT_PROPERTIES']['FONT_THICKNESS'] + int(ip.config['TEXT_PROPERTIES']['FONT_OUTLINE']))
            for line in ('First line', 'Last line')
        ]
        line_height = max(
            int(ip.text_font_height),
            max(height + baseline for (width, height), baseline in metrics),
        )
        y_offset = max(height for (width, height), baseline in metrics)
    else:
        font = ImageFont.truetype(str(font_file), ip.text_size_pillow)
        stroke_width = 4 if ip.config['TEXT_PROPERTIES']['FONT_OUTLINE'] else 0
        boxes = [font.getbbox(line, stroke_width=stroke_width) for line in ('First line', 'Last line')]
        line_height = max(
            int(ip.text_font_height),
            max(box[3] - box[1] + stroke_width * 2 for box in boxes),
        )
        y_offset = 0

    # Empty Pillow lines have no glyph height; the renderer advances them
    # by the configured line spacing only. Do not give them the tallest glyph's
    # measured height as well.
    expected_block_height = (2 * line_height) + (blank_lines * int(ip.text_font_height))
    expected_y = max(margin, 480 - margin - expected_block_height) + y_offset
    assert ip.text_xy[1] == expected_y


@pytest.mark.parametrize('renderer', ['opencv', 'pillow'])
def test_image_label_position_blank_line_uses_current_inline_font_size(ol_processor, renderer):
    ip = ol_processor
    ip.image = np.zeros((480, 640, 3), dtype=np.uint8)
    lines = ['#position:bottom-right', 'Small line', '#size:48', '', 'Large line']
    font_file = ip.font_path / 'DejaVuSans.ttf'

    ip._applyLabelPosition(
        lines,
        640,
        480,
        renderer,
        font_file if renderer == 'pillow' else None,
    )

    margin = max(12, int(min(640, 480) * 0.02))
    if renderer == 'opencv':
        font_face = getattr(cv2, ip.config['TEXT_PROPERTIES']['FONT_FACE'])
        thickness = ip.config['TEXT_PROPERTIES']['FONT_THICKNESS'] + int(ip.config['TEXT_PROPERTIES']['FONT_OUTLINE'])
        small = cv2.getTextSize('Small line', font_face, ip.config['TEXT_PROPERTIES']['FONT_SCALE'], thickness)
        large = cv2.getTextSize('Large line', font_face, ip.config['TEXT_PROPERTIES']['FONT_SCALE'], thickness)
        small_height = max(int(ip.text_font_height), small[0][1] + small[1])
        large_height = max(48, large[0][1] + large[1])
        blank_height = 48
        y_offset = max(small[0][1], large[0][1])
    else:
        stroke_width = 4 if ip.config['TEXT_PROPERTIES']['FONT_OUTLINE'] else 0
        font = ImageFont.truetype(str(font_file), ip.text_size_pillow)
        small_box = font.getbbox('Small line', stroke_width=stroke_width)
        large_font = ImageFont.truetype(str(font_file), 48)
        large_box = large_font.getbbox('Large line', stroke_width=stroke_width)
        small_height = max(int(ip.text_font_height), small_box[3] - small_box[1] + stroke_width * 2)
        large_height = max(48, large_box[3] - large_box[1] + stroke_width * 2)
        blank_height = 48
        y_offset = 0

    expected_block_height = small_height + blank_height + large_height
    expected_y = max(margin, 480 - margin - expected_block_height) + y_offset
    assert ip.text_xy[1] == expected_y



@pytest.mark.parametrize('renderer', ['opencv', 'pillow'])
@pytest.mark.parametrize('coordinates', [(0, 0), (250, 750), (1000, 1000)])
def test_image_label_free_position_uses_normalized_coordinates(ol_processor, renderer, coordinates):
    ip = ol_processor
    ip.image = np.zeros((480, 640, 3), dtype=np.uint8)
    ip.text_xy = [10, 20]
    x_value, y_value = coordinates
    lines = [f'#position:{x_value},{y_value}', 'Free positioned label']
    font_file = ip.font_path / 'DejaVuSans.ttf'

    ip._applyLabelPosition(
        lines,
        640,
        480,
        renderer,
        font_file if renderer == 'pillow' else None,
    )

    if renderer == 'opencv':
        font_face = getattr(cv2, ip.config['TEXT_PROPERTIES']['FONT_FACE'])
        (block_width, glyph_height), baseline = cv2.getTextSize(
            lines[1],
            font_face,
            ip.config['TEXT_PROPERTIES']['FONT_SCALE'],
            ip.config['TEXT_PROPERTIES']['FONT_THICKNESS']
            + int(ip.config['TEXT_PROPERTIES']['FONT_OUTLINE']),
        )
        block_height = max(ip.text_font_height, glyph_height + baseline)
        y_offset = glyph_height
    else:
        font = ImageFont.truetype(str(font_file), ip.text_size_pillow)
        stroke_width = 4 if ip.config['TEXT_PROPERTIES']['FONT_OUTLINE'] else 0
        box = font.getbbox(lines[1], stroke_width=stroke_width)
        block_width = box[2] - box[0]
        block_height = max(ip.text_font_height, box[3] - box[1] + stroke_width * 2)
        y_offset = 0

    expected_x = round(max(0, 640 - block_width) * x_value / 1000)
    expected_top = round(max(0, 480 - block_height) * y_value / 1000)
    assert ip.text_xy == [expected_x, expected_top + y_offset]


@pytest.mark.parametrize('coordinates', ['1001,500', '500,1001', '-1,500'])
def test_image_label_free_position_rejects_out_of_range_coordinates(ol_processor, coordinates):
    ip = ol_processor
    ip.image = np.zeros((480, 640, 3), dtype=np.uint8)
    ip.text_xy = [10, 20]
    ip._applyLabelPosition([f'#position:{coordinates}', 'Label'], 640, 480, 'opencv')
    assert ip.text_xy == [10, 20]


def test_image_label_free_position_reports_chart_overlap_without_relocating(ol_processor):
    ip = ol_processor
    ip.image = np.zeros((480, 640, 3), dtype=np.uint8)
    ip.chart_bounds = (0, 170, 640, 140)
    lines = ['#position:500,500', 'Observatory status']
    ip._applyLabelPosition(lines, 640, 480, 'opencv')
    assert ip.text_xy[1] > 170

def test_label_group_bounds_are_reported_independently(ol_processor):
    ip = ol_processor
    ip.label_group_bounds = {}
    ip._active_label_group_bounds = None
    ip._label_group_index = 0

    ip._startLabelGroup()
    ip._recordLabelBounds((10, 20, 80, 35))
    ip._recordLabelBounds((12, 38, 55, 53))

    ip._startLabelGroup()
    ip._recordLabelBounds((500, 40, 590, 58))
    ip._recordLabelBounds((505, 61, 570, 79))

    assert ip.getLabelGroupBounds() == {
        'text_1': [10, 20, 70, 33],
        'text_2': [500, 40, 90, 39],
    }

@pytest.mark.parametrize('renderer', ['opencv', 'pillow'])
def test_default_legacy_text_groups_have_independent_rendered_bounds(ol_processor, renderer):
    ip = ol_processor
    ip.image = np.zeros((480, 640, 3), dtype=np.uint8)
    ip.focus_mode = False
    ip.config['IMAGE_LABEL_SYSTEM'] = renderer
    ip.config['TEXT_PROPERTIES']['PIL_FONT_FILE'] = 'DejaVuSans.ttf'
    ip.config['IMAGE_LABEL_TEMPLATE'] = (
        '# size:14\n'
        '# xy:-15,15 (Upper Right)\n'
        '# anchor:ra\n'
        'Date and location\n'
        '# xy:-15,-240 (Lower Right)\n'
        'Sun and planets\n'
        '# xy:15,-120 (Lower Left)\n'
        '# anchor:la\n'
        'Stars 123\n'
        'Kp-index\n'
        '# xy:15,15 (Upper Left)\n'
        'Exposure and camera'
    )
    i_ref = make_ref(ip, ip.image.copy())
    with patch.object(ip, 'get_image_label', return_value=ip.config['IMAGE_LABEL_TEMPLATE']):
        if renderer == 'opencv':
            ip._label_image_opencv(i_ref, [], {})
        else:
            ip._label_image_pillow(i_ref, [], {})

    bounds = ip.getLabelGroupBounds()
    assert set(bounds) == {'text_1', 'text_2', 'text_3', 'text_4'}
    assert bounds['text_1'][0] < 640
    assert bounds['text_2'][1] > 0
    assert 11 <= bounds['text_3'][0] <= 15
    assert bounds['text_3'][1] > 300
    assert 11 <= bounds['text_4'][0] <= 15
    assert bounds['text_4'][1] < 100


def test_logo_overlay_is_translated_and_reports_visible_bounds(ol_processor):
    ip = ol_processor
    ip.image = np.zeros((10, 12, 3), dtype=np.uint8)
    overlay = np.zeros((10, 12, 3), dtype=np.uint8)
    overlay[2:4, 3:6] = (0, 0, 255)
    alpha = np.zeros((10, 12, 3), dtype=np.float32)
    alpha[2:4, 3:6] = 1.0

    ip.config['LOGO_OVERLAY'] = '/tmp/logo.png'
    ip.config['LOGO_OVERLAY_X'] = 2
    ip.config['LOGO_OVERLAY_Y'] = 1
    ip._overlay_dict[1] = overlay
    ip._alpha_mask_dict[1] = alpha

    ip.apply_logo_overlay(1)

    assert ip.logo_overlay_bounds == (5, 3, 3, 2)
    assert np.all(ip.image[3:5, 5:8] == (0, 0, 255))
    assert np.all(ip.image[2:4, 3:5] == (0, 0, 0))


def test_logo_overlay_offsets_clip_to_image_bounds(ol_processor):
    ip = ol_processor
    ip.image = np.zeros((10, 12, 3), dtype=np.uint8)
    overlay = np.zeros((10, 12, 3), dtype=np.uint8)
    overlay[2:4, 3:6] = (0, 255, 0)
    alpha = np.zeros((10, 12, 3), dtype=np.float32)
    alpha[2:4, 3:6] = 1.0

    ip.config['LOGO_OVERLAY'] = '/tmp/logo.png'
    ip.config['LOGO_OVERLAY_X'] = -4
    ip.config['LOGO_OVERLAY_Y'] = -3
    ip._overlay_dict[1] = overlay
    ip._alpha_mask_dict[1] = alpha

    ip.apply_logo_overlay(1)

    assert ip.logo_overlay_bounds == (0, 0, 2, 1)
    assert np.all(ip.image[0:1, 0:2] == (0, 255, 0))


def test_logo_overlay_offsets_use_final_scaled_image_coordinates(ol_processor):
    ip = ol_processor
    ip.image = np.zeros((20, 20, 3), dtype=np.uint8)
    overlay = np.zeros((20, 20, 3), dtype=np.uint8)
    overlay[2:4, 3:6] = (255, 0, 0)
    alpha = np.zeros((20, 20, 3), dtype=np.float32)
    alpha[2:4, 3:6] = 1.0

    ip.config['LOGO_OVERLAY'] = '/tmp/logo.png'
    ip.config['LOGO_OVERLAY_X'] = 4
    ip.config['LOGO_OVERLAY_Y'] = 2
    ip.config['IMAGE_SCALE'] = 50
    ip._overlay_dict[1] = overlay
    ip._alpha_mask_dict[1] = alpha

    ip.apply_logo_overlay(1)
    assert ip.logo_overlay_bounds == (11, 6, 3, 2)

    ip._scale_image(50)

    assert ip.image.shape == (10, 10, 3)
    assert ip.logo_overlay_bounds == (5, 3, 2, 1)



def test_free_position_label_records_absolute_rendered_bounds(ol_processor):
    ip = ol_processor
    ip._applyLabelPosition(
        ['#position:500,500', 'Example label'],
        200,
        120,
        'opencv',
    )

    x, y, width, height = ip.label_position_bounds
    assert width == ip.label_position_dimensions[0]
    assert height == ip.label_position_dimensions[1]
    assert x == round((200 - width) * 0.5)
    assert y >= round((120 - height) * 0.5)



def test_preview_measures_label_bounds_without_explicit_position(ol_processor):
    ip = ol_processor
    ip.config['_OVERLAY_PREVIEW'] = True
    ip.text_xy = [12, 28]
    ip._applyLabelPosition(['Example label'], 200, 120, 'opencv')

    x, y, width, height = ip.label_position_bounds
    assert x == 12
    assert y < 28
    assert y + height >= 28
    assert width == ip.label_position_dimensions[0]
    assert height == ip.label_position_dimensions[1]


def _apply_logo_file(ip, tmp_path, logo, image_shape, binning=1):
    logo_path = tmp_path / 'logo.png'
    cv2.imwrite(str(logo_path), logo)
    ip.config['LOGO_OVERLAY'] = str(logo_path)
    ip.config['LOGO_OVERLAY_X'] = 0
    ip.config['LOGO_OVERLAY_Y'] = 0
    ip.image = np.zeros((*image_shape, 3), dtype=np.uint8)
    ip.apply_logo_overlay(binning)
    return ip.logo_overlay_bounds


@pytest.mark.parametrize('logo_shape, padding, binning, expected', [
    ((1254, 1254), 0, 1, (2597, 831, 416, 416)),   # shrunk to 20% of the height
    ((400, 3000), 0, 1, (2084, 977, 929, 124)),    # shrunk to 30% of the width
    ((1254, 1254), 327, 1, (2597, 831, 416, 416)),  # transparent padding does not count
    ((100, 200), 0, 1, (2813, 989, 200, 100)),     # never enlarged
    ((200, 300), 0, 1, (2713, 939, 300, 200)),     # opaque, so not a full-image canvas
    ((1254, 1254), 0, 2, (1299, 415, 208, 208)),   # same proportions when binned
])
def test_logo_of_another_size_is_resized_in_proportion(ol_processor, tmp_path, logo_shape, padding, binning, expected):
    logo = np.zeros((*logo_shape, 4), dtype=np.uint8)
    logo[padding:logo_shape[0] - padding, padding:logo_shape[1] - padding] = (0, 0, 255, 255)

    bounds = _apply_logo_file(
        ol_processor, tmp_path, logo, (2078 // binning, 3096 // binning), binning)

    assert bounds == pytest.approx(expected, abs=1)
    x, y, width, height = bounds
    assert np.all(ol_processor.image[y:y + height, x:x + width] == (0, 0, 255))
    assert np.count_nonzero(ol_processor.image) == width * height


@pytest.mark.parametrize('canvas_shape', [(1039, 1548), (4156, 6192)])
def test_full_image_logo_canvas_keeps_its_placement_at_another_resolution(ol_processor, tmp_path, canvas_shape):
    scale = canvas_shape[0] / 2078
    canvas = np.zeros((*canvas_shape, 4), dtype=np.uint8)
    canvas[int(1600 * scale):int(1800 * scale), int(200 * scale):int(600 * scale)] = (0, 255, 0, 255)

    assert _apply_logo_file(ol_processor, tmp_path, canvas, (2078, 3096)) == (200, 1600, 400, 200)


def test_resized_logo_edges_ignore_the_color_of_transparent_pixels(ol_processor):
    # White disc on transparent black. Blending the two would outline it in gray.
    logo = np.zeros((1000, 1000, 4), dtype=np.uint8)
    cv2.circle(logo, (500, 500), 400, (255, 255, 255, 255), cv2.FILLED)

    fitted = ol_processor._fit_logo_overlay(logo, 1000, 800)

    edge = (fitted[:, :, 3] > 0) & (fitted[:, :, 3] < 255)
    assert edge.any()
    assert np.all(fitted[edge][:, :3] >= 250)


def test_logo_without_visible_pixels_draws_nothing(ol_processor, tmp_path):
    assert _apply_logo_file(ol_processor, tmp_path, np.zeros((50, 50, 4), dtype=np.uint8), (200, 300)) is None
    assert not ol_processor.image.any()


def test_logo_overlay_trims_transparent_canvas_once_and_preserves_origin(ol_processor):
    ip = ol_processor
    ip.image = np.zeros((10, 12, 3), dtype=np.uint8)
    overlay = np.zeros((10, 12, 3), dtype=np.uint8)
    overlay[2:4, 3:6] = (0, 0, 255)
    alpha = np.zeros((10, 12, 3), dtype=np.float32)
    alpha[2:4, 3:6] = 1.0

    ip.config['LOGO_OVERLAY'] = '/tmp/logo.png'
    ip.config['LOGO_OVERLAY_X'] = 2
    ip.config['LOGO_OVERLAY_Y'] = 1
    ip._overlay_dict[1] = overlay
    ip._alpha_mask_dict[1] = alpha

    ip.apply_logo_overlay(1)

    assert ip._overlay_dict[1].shape == (2, 3, 3)
    assert ip._alpha_mask_dict[1].shape == (2, 3, 3)
    assert ip._logo_overlay_origin_dict[1] == (3, 2)
    assert ip.logo_overlay_bounds == (5, 3, 3, 2)
    np.testing.assert_array_equal(ip.image[3:5, 5:8], overlay[2:4, 3:6])

    # Subsequent frames reuse the crop rather than scanning the full canvas.
    ip.image.fill(0)
    ip.apply_logo_overlay(1)
    assert ip._overlay_dict[1].shape == (2, 3, 3)
    assert ip.logo_overlay_bounds == (5, 3, 3, 2)
    np.testing.assert_array_equal(ip.image[3:5, 5:8], overlay[2:4, 3:6])
