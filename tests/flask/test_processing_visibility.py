import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from jinja2 import Environment


ROOT = Path(__file__).resolve().parents[2]
TEMPLATES = ROOT / "indi_allsky" / "flask" / "templates"


def _balanced_div_at(template, opening_start):
    token_pattern = re.compile(r"<div\b[^>]*>|</div\s*>", re.IGNORECASE)
    opening = token_pattern.match(template, opening_start)
    assert opening and opening.group().startswith("<div")
    depth = 1
    end = opening.end()
    for token in token_pattern.finditer(template, end):
        depth += 1 if token.group().lower().startswith("<div") else -1
        if depth == 0:
            return template[opening_start:token.end()]
    raise AssertionError("Unbalanced div block")


def _div_for_id(template, element_id):
    id_position = template.index(f'id="{element_id}"')
    opening_start = template.rfind("<div", 0, id_position)
    return _balanced_div_at(template, opening_start)


def test_processing_visibility_groups_cover_complete_fields():
    processing = (TEMPLATES / "config" / "processing.html").read_text(encoding="utf-8")
    camera = (TEMPLATES / "config" / "camera.html").read_text(encoding="utf-8")
    devices = (TEMPLATES / "config" / "devices.html").read_text(encoding="utf-8")
    image = (TEMPLATES / "config" / "image.html").read_text(encoding="utf-8")
    timelapse = (TEMPLATES / "config" / "timelapse.html").read_text(encoding="utf-8")
    Environment().parse(processing)
    Environment().parse(camera)
    Environment().parse(devices)
    Environment().parse(image)
    Environment().parse(timelapse)

    star_groups = (
        ("DETECT_STARS_THOLD_settings", "DETECT_STARS_THOLD", "== 'sep'"),
        ("DETECT_STARS_SEP_THOLD_settings", "DETECT_STARS_SEP_THOLD", "!= 'sep'"),
        (
            "DETECT_STARS_SEP_MAX_RADIUS_settings",
            "DETECT_STARS_SEP_MAX_RADIUS",
            "!= 'sep'",
        ),
    )
    for group_id, field, condition in star_groups:
        group = _div_for_id(processing, group_id)
        assert f"form_config.{field}" in group
        assert "tw:hidden" in group
        assert "form_config.DETECT_STARS_METHOD.data" in group
        assert condition in group

    circular = _div_for_id(processing, "circular-display-settings")
    assert "form_config.CIRCULAR_DISPLAY__RESOLUTION" in circular
    assert "form_config.CIRCULAR_DISPLAY__IMAGE_CIRCLE_DIAMETER" in circular
    assert "CIRCULAR_DISPLAY__ENABLE.data" in circular

    circular_start = processing.index('id="circular-display-settings"')
    before_circular = processing[:circular_start]
    assert "CIRCULAR_DISPLAY__ENABLE" in before_circular.split("<!-- Circular Display Options -->")[-1]

    alignment = _div_for_id(processing, "image-stack-align-settings")
    for field in (
        "IMAGE_ALIGN_DETECTSIGMA",
        "IMAGE_ALIGN_POINTS",
        "IMAGE_ALIGN_SOURCEMINAREA",
    ):
        assert f"form_config.{field}" in alignment
    assert "IMAGE_STACK_ALIGN.data" in alignment

    alignment_start = processing.index('id="image-stack-align-settings"')
    before_alignment = processing[:alignment_start]
    assert "IMAGE_STACK_ALIGN" in before_alignment.split(
        "<!-- Image Stacking & Alignment Card -->",
    )[-1]

    dependent_groups = (
        (camera, "camera-sqm-day-settings", ("CAMERA_SQM__ENABLE_DAY",)),
        (camera, "camera-sqm-settings", (
            "CAMERA_SQM__EXPOSURE", "CAMERA_SQM__GAIN", "CAMERA_SQM__BINNING",
            "CAMERA_SQM__EXPOSURE_PERIOD", "CAMERA_SQM__MAGNITUDE_OFFSET",
        )),
        (camera, "focus-delay-settings", ("FOCUS_DELAY",)),
        (image, "image-export-settings", (
            "IMAGE_EXPORT_FOLDER", "IMAGE_EXPORT_FLIP_V", "IMAGE_EXPORT_FLIP_H",
        )),
        (image, "fits-pre-dark-settings", ("IMAGE_SAVE_FITS_PRE_DARK",)),
        (image, "fits-period-settings", ("IMAGE_SAVE_FITS_PERIOD",)),
        (image, "fits-header-settings", tuple(
            f"FITSHEADERS__{index}__{part}"
            for index in range(5) for part in ("KEY", "VAL")
        )),
        (processing, "startrails-timelapse-minframes-settings", (
            "STARTRAILS_TIMELAPSE_MINFRAMES",
        )),
        (timelapse, "startrails-scale-settings", (
            "FFMPEG_VFSCALE_STARTRAIL",
        )),
        (timelapse, "daytime-timelapse-custom-settings", (
            "TIMELAPSE__PRE_PROCESSOR_DAY",
            "FFMPEG_FRAMERATE_DAY",
            "FFMPEG_BITRATE_DAY",
            "FFMPEG_VFSCALE_DAY",
            "FFMPEG_EXTRA_OPTIONS_DAY",
        )),
        (image, "daytime-capture-save-settings", (
            "DAYTIME_CAPTURE_SAVE",
        )),
        (processing, "startrails-timelapse-mask-settings", (
            "STARTRAILS__IMAGE_CIRCLE_MASK_ENABLE",
        )),
        (processing, "longterm-keogram-settings", (
            "LONGTERM_KEOGRAM__OFFSET_X",
            "LONGTERM_KEOGRAM__OFFSET_Y",
            "LONGTERM_KEOGRAM__MONTH_LABEL_TEMPLATE",
            "LONGTERM_KEOGRAM__PIL_FONT_SIZE",
            "LONGTERM_KEOGRAM__OPENCV_FONT_SCALE",
        )),
        (processing, "startrails-circle-mask-settings", (
            "STARTRAILS__IMAGE_CIRCLE_MASK_DIAMETER",
            "STARTRAILS__IMAGE_CIRCLE_MASK_BLUR",
            "STARTRAILS__IMAGE_CIRCLE_MASK_OPACITY",
        )),
        (image, "denoise-strength-settings", ("IMAGE_DENOISE_STRENGTH",)),
        (image, "bilateral-settings", (
            "BILATERAL_SIGMA_COLOR", "BILATERAL_SIGMA_SPACE",
        )),
        (image, "day-processing-settings", (
            "SCNR_ALGORITHM_DAY", "SCNR_MTF_MIDTONES_DAY",
            "IMAGE_DENOISE_DAY", "IMAGE_DENOISE_STRENGTH_DAY",
            "BILATERAL_SIGMA_COLOR_DAY", "BILATERAL_SIGMA_SPACE_DAY",
        )),
        (image, "day-white-balance-settings", (
            "WBR_FACTOR_DAY", "WBG_FACTOR_DAY", "WBB_FACTOR_DAY",
            "WBR_MTF_MIDTONES_DAY", "WBG_MTF_MIDTONES_DAY",
            "WBB_MTF_MIDTONES_DAY", "AUTO_WB_DAY",
            "SATURATION_FACTOR_DAY", "GAMMA_CORRECTION_DAY",
            "SHARPEN_AMOUNT_DAY",
        )),
        (devices, "dew-heater-sensor-settings", (
            "DEW_HEATER__TEMP_USER_VAR_SLOT",
            "DEW_HEATER__DEWPOINT_USER_VAR_SLOT",
        )),
        (devices, "dew-heater-manual-target-settings", (
            "DEW_HEATER__MANUAL_TARGET",
        )),
        (devices, "dew-heater-threshold-settings", (
            "DEW_HEATER__LEVEL_LOW", "DEW_HEATER__LEVEL_MED",
            "DEW_HEATER__LEVEL_HIGH", "DEW_HEATER__THOLD_DIFF_LOW",
            "DEW_HEATER__THOLD_DIFF_MED", "DEW_HEATER__THOLD_DIFF_HIGH",
        )),
    )
    for template, group_id, fields in dependent_groups:
        group = _div_for_id(template, group_id)
        assert "tw:hidden" in group
        for field in fields:
            assert f"form_config.{field}" in group

    mask_settings_start = processing.index('id="startrails-circle-mask-settings"')
    mask_toggle_row_start = processing.rfind(
        '<div class="tw:flex tw:items-center tw:justify-between',
        0,
        mask_settings_start,
    )
    mask_toggle_row = _balanced_div_at(processing, mask_toggle_row_start)
    assert "form_config.STARTRAILS__IMAGE_CIRCLE_MASK_ENABLE" in mask_toggle_row
    assert "STARTRAILS__IMAGE_CIRCLE_MASK_ENABLE-error" in mask_toggle_row
    assert mask_toggle_row.index(
        "STARTRAILS__IMAGE_CIRCLE_MASK_ENABLE-error",
    ) < mask_toggle_row.rindex("</div>")

    fits_grid_start = image.index(
        '<div class="tw:grid tw:grid-cols-1 md:tw:grid-cols-5 tw:gap-3 tw:pt-2">',
        image.index('id="fits-header-settings"'),
    )
    fits_grid = _balanced_div_at(image, fits_grid_start)
    for index in range(5):
        assert f"FITSHEADERS__{index}__KEY" in fits_grid
    first_to_second = fits_grid.split("FITSHEADERS__0__KEY", 1)[1].split(
        "FITSHEADERS__1__KEY", 1
    )[0]
    assert first_to_second.count("</div>") == 3


def test_processing_visibility_uses_hidden_groups_and_preserves_submission_values():
    config = (TEMPLATES / "config.html").read_text(encoding="utf-8")

    assert "toggleClass('tw:hidden', useSep)" in config
    assert "toggleClass('tw:hidden', !useSep)" in config
    assert "function updateCircularDisplayVisibility()" in config
    assert "$('#CIRCULAR_DISPLAY__ENABLE').on('change', updateCircularDisplayVisibility);" in config
    assert "updateCircularDisplayVisibility();" in config
    assert "function updateImageStackAlignVisibility()" in config
    assert "$('#IMAGE_STACK_ALIGN').on('change', updateImageStackAlignVisibility);" in config
    assert "updateImageStackAlignVisibility();" in config
    for function_name, trigger in (
        ("updateFocusVisibility", "FOCUS_MODE"),
        ("updateFitsVisibility", "IMAGE_SAVE_FITS"),
        ("updateImageExportVisibility", "IMAGE_EXPORT_RAW"),
        ("updateCameraSqmVisibility", "CAMERA_SQM__ENABLE"),
        ("updateStartrailsTimelapseVisibility", "STARTRAILS_TIMELAPSE"),
        ("updateDaytimeTimelapseCustomSettingsVisibility", "TIMELAPSE__USE_NIGHT_CONFIG"),
        ("updateDaytimeCaptureVisibility", "DAYTIME_CAPTURE"),
        ("updateLongtermKeogramVisibility", "LONGTERM_KEOGRAM__ENABLE"),
        ("updateStartrailsCircleMaskVisibility", "STARTRAILS__IMAGE_CIRCLE_MASK_ENABLE"),
        ("updateNightColorVisibility", "USE_NIGHT_COLOR"),
        ("updateDewHeaterThresholdVisibility", "DEW_HEATER__THOLD_ENABLE"),
    ):
        assert f"function {function_name}()" in config
        assert f"$('#{trigger}').on('change', {function_name});" in config
        assert f"{function_name}();" in config
    assert "group_on_ready('CIRCULAR_DISPLAY__ENABLE'" not in config
    assert "group_on_change('CIRCULAR_DISPLAY__ENABLE'" not in config
    assert "!$('#IMAGE_EXPORT_RAW').val()" in config
    assert "fields[key].input.parents('.tw\\\\:hidden').removeClass('tw:hidden');" in config
    assert "updateDaytimeTimelapseVisibility();" in config
    assert "updateDaytimeTimelapseCustomSettingsVisibility();" in config
    assert "updateDaytimeCaptureVisibility();" in config
    assert "function updateDaytimeTimelapseControlState()" in config
    assert "$('#TIMELAPSE_ENABLE').on('change', updateDaytimeTimelapseControlState);" in config
    assert "$('#DAYTIME_CAPTURE_SAVE').on('change', function() {" in config
    assert "updateDaytimeTimelapseVisibility();\n    updateDaytimeTimelapseControlState();" in config
    assert "$('#DAYTIME_CAPTURE_SAVE').prop('checked', true);" not in config
    capture_handler = config.split(
        "$('#DAYTIME_CAPTURE').on('change', function() {", 1
    )[1].split("\n});", 1)[0]
    assert "DAYTIME_CAPTURE_SAVE').prop('checked'," not in capture_handler
    assert "$('#DAYTIME_TIMELAPSE').prop('checked', false)" not in config
    assert "$('#DAYTIME_CAPTURE').prop('checked')" in config
    assert "$('#DAYTIME_CAPTURE_SAVE').prop('checked')" in config
    assert "&& $('#DAYTIME_TIMELAPSE').prop('checked')" not in config

    timelapse = (TEMPLATES / "config" / "timelapse.html").read_text(encoding="utf-8")
    daytime_card = _div_for_id(timelapse, "daytime-timelapse-overrides")
    assert "form_config.DAYTIME_CAPTURE.data" in daytime_card
    assert "form_config.DAYTIME_CAPTURE_SAVE.data" in daytime_card
    assert "form_config.TIMELAPSE_ENABLE.data" not in daytime_card
    assert "form_config.DAYTIME_TIMELAPSE.data" not in daytime_card

    for field in (
        "DETECT_STARS_THOLD",
        "DETECT_STARS_SEP_THOLD",
        "DETECT_STARS_SEP_MAX_RADIUS",
        "CIRCULAR_DISPLAY__RESOLUTION",
        "CIRCULAR_DISPLAY__IMAGE_CIRCLE_DIAMETER",
        "IMAGE_ALIGN_DETECTSIGMA",
        "IMAGE_ALIGN_POINTS",
        "IMAGE_ALIGN_SOURCEMINAREA",
        "FOCUS_DELAY",
        "IMAGE_SAVE_FITS_PERIOD",
        "IMAGE_EXPORT_FOLDER",
        "CAMERA_SQM__EXPOSURE",
        "CAMERA_SQM__GAIN",
        "CAMERA_SQM__BINNING",
        "CAMERA_SQM__EXPOSURE_PERIOD",
        "CAMERA_SQM__MAGNITUDE_OFFSET",
        "STARTRAILS_TIMELAPSE_MINFRAMES",
        "STARTRAILS__IMAGE_CIRCLE_MASK_DIAMETER",
        "STARTRAILS__IMAGE_CIRCLE_MASK_BLUR",
        "STARTRAILS__IMAGE_CIRCLE_MASK_OPACITY",
        "LONGTERM_KEOGRAM__OFFSET_X",
        "LONGTERM_KEOGRAM__OFFSET_Y",
        "LONGTERM_KEOGRAM__MONTH_LABEL_TEMPLATE",
        "LONGTERM_KEOGRAM__PIL_FONT_SIZE",
        "LONGTERM_KEOGRAM__OPENCV_FONT_SCALE",
        "IMAGE_DENOISE_STRENGTH_DAY",
        "BILATERAL_SIGMA_COLOR",
        "BILATERAL_SIGMA_SPACE",
        "BILATERAL_SIGMA_COLOR_DAY",
        "BILATERAL_SIGMA_SPACE_DAY",
        "DEW_HEATER__TEMP_USER_VAR_SLOT",
        "DEW_HEATER__DEWPOINT_USER_VAR_SLOT",
        "DEW_HEATER__MANUAL_TARGET",
        "DEW_HEATER__LEVEL_LOW",
        "DEW_HEATER__LEVEL_MED",
        "DEW_HEATER__LEVEL_HIGH",
        "DEW_HEATER__THOLD_DIFF_LOW",
        "DEW_HEATER__THOLD_DIFF_MED",
        "DEW_HEATER__THOLD_DIFF_HIGH",
    ):
        assert f"'{field}'" in config


def test_processing_visibility_javascript():
    node = shutil.which("node")
    if node is None:
        if os.environ.get("CI"):
            pytest.fail("Node.js must be available when processing visibility tests run in CI")
        pytest.skip("Node.js is required to run the processing visibility tests")

    result = subprocess.run(
        [node, "--test", str(Path(__file__).with_name("processing_visibility.test.cjs"))],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
