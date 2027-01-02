const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const source = fs.readFileSync(
    path.join(__dirname, '../../indi_allsky/flask/templates/config.html'),
    'utf8',
).replace(/\r\n/g, '\n');

function extractFunction(name) {
    const match = source.match(new RegExp(
        'function ' + name + '\\([^)]*\\) \\{([\\s\\S]*?)\\n\\}',
    ));
    assert.ok(match, `${name} must exist`);
    return match;
}

test('save errors name span-titled fields instead of their field ID', () => {
    const key = 'TEMP_SENSOR__CLOUDINESS_INDEX_STARS_CLEAR_COUNT';
    let title = 'Clear-Night Reference Star Count(s) (required when enabled)';
    const text = value => ({ first: () => ({ text: () => value }) });
    const $ = selector => (selector.startsWith('label')
        ? text('')
        : { siblings: () => text(title) });
    const input = { closest: () => ({ find: () => text('') }) };
    const label = vm.runInNewContext(`(${extractFunction('errorFieldLabel')[0]})`, { $ });

    assert.equal(label(key, input), 'Clear-Night Reference Star Count(s)');
    title = '';
    assert.equal(label(key, input), key);
});

test('all sensor slots share GPIO I2C address handling', () => {
    const elements = new Map();
    const $ = selector => {
        if (!elements.has(selector)) {
            elements.set(selector, {
                value: '', disabled: false, handlers: [], errorsHidden: false,
                val() { return this.value; },
                on(event, handler) { this.handlers.push(handler); return this; },
                prop(name, value) { this[name] = value; return this; },
                toggleClass() { return this; },
                removeClass() { return this; },
                hide() { this.errorsHidden = true; return this; },
            });
        }
        return elements.get(selector);
    };
    const letters = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ';
    const gpioSensors = [
        'blinka_rain_sensor_fc37',
        'blinka_rain_sensor_wh_sp_rg',
        'blinka_wind_speed_sensor_wh_sp_ws01',
    ];
    const start = source.indexOf('function updateSensorI2cAddressState(');
    const end = source.indexOf("$('#form_config').on('submit'", start);
    assert.ok(start >= 0 && end > start);
    assert.equal((source.match(/function updateSensorI2cAddressState\(/g) || []).length, 1);
    const setup = source.slice(start, end)
        .replace('{{ form_config.non_i2c_sensors|tojson }}', JSON.stringify(gpioSensors))
        .replace('{{ form_config.sensor_letters|tojson }}', JSON.stringify(letters));
    vm.runInNewContext(setup, { $ });
    for (const letter of letters) {
        const sensor = $(`#TEMP_SENSOR__${letter}_CLASSNAME`);
        const address = $(`#TEMP_SENSOR__${letter}_I2C_ADDRESS`);
        assert.equal(sensor.handlers.length, 1);
        for (const classname of gpioSensors) {
            sensor.value = classname;
            sensor.handlers[0]();
            assert.equal(address.disabled, true);
            assert.equal($(`#TEMP_SENSOR__${letter}_I2C_ADDRESS-error`).errorsHidden, true);
        }
        sensor.value = 'blinka_temp_sensor_bme280_i2c';
        sensor.handlers[0]();
        assert.equal(address.disabled, false);
    }
});

function createPage(
    method = 'template',
    circularEnabled = false,
    alignmentEnabled = false,
    focused = false,
    fitsEnabled = false,
    exportType = '',
    cameraSqmEnabled = false,
    startrailsEnabled = false,
    longtermKeogramEnabled = false,
    startrailsCircleMaskEnabled = false,
    useNightColor = false,
    dewThresholdEnabled = false,
    denoiseMethod = 'bilateral',
    denoiseDayMethod = 'bilateral',
) {
    const elements = new Map();
    const $ = (selector) => {
        if (!elements.has(selector)) {
            elements.set(selector, {
                checked: false,
                disabled: false,
                readonly: false,
                value: '',
                visible: true,
                hiddenParents: [],
                prop(name) {
                    return this[name];
                },
                val() {
                    return this.value;
                },
                parents(selector) {
                    assert.equal(selector, '.tw\\:hidden');
                    const element = this;
                    return {
                        removeClass(className) {
                            for (const parent of element.hiddenParents) {
                                parent.removeClass(className);
                            }
                            return this;
                        },
                    };
                },
                removeClass(className) {
                    assert.equal(className, 'tw:hidden');
                    this.visible = true;
                    return this;
                },
                toggleClass(className, hidden) {
                    assert.equal(className, 'tw:hidden');
                    this.visible = !hidden;
                    return this;
                },
            });
        }
        return elements.get(selector);
    };
    $('#DETECT_STARS_METHOD').value = method;
    $('#CIRCULAR_DISPLAY__ENABLE').checked = circularEnabled;
    $('#IMAGE_STACK_ALIGN').checked = alignmentEnabled;
    $('#FOCUS_MODE').checked = focused;
    $('#IMAGE_SAVE_FITS').checked = fitsEnabled;
    $('#IMAGE_EXPORT_RAW').value = exportType;
    $('#CAMERA_SQM__ENABLE').checked = cameraSqmEnabled;
    $('#STARTRAILS_TIMELAPSE').checked = startrailsEnabled;
    $('#LONGTERM_KEOGRAM__ENABLE').checked = longtermKeogramEnabled;
    $('#STARTRAILS__IMAGE_CIRCLE_MASK_ENABLE').checked = startrailsCircleMaskEnabled;
    $('#USE_NIGHT_COLOR').checked = useNightColor;
    $('#DEW_HEATER__THOLD_ENABLE').checked = dewThresholdEnabled;
    $('#IMAGE_DENOISE').value = denoiseMethod;
    $('#IMAGE_DENOISE_DAY').value = denoiseDayMethod;
    $('#DETECT_STARS_THOLD').value = '0.55';
    $('#DETECT_STARS_SEP_THOLD').value = '4.5';
    $('#DETECT_STARS_SEP_MAX_RADIUS').value = '9';
    $('#CIRCULAR_DISPLAY__RESOLUTION').value = '1080';
    $('#CIRCULAR_DISPLAY__IMAGE_CIRCLE_DIAMETER').value = '2100';
    $('#IMAGE_ALIGN_DETECTSIGMA').value = '5.0';
    $('#IMAGE_ALIGN_POINTS').value = '120';
    $('#IMAGE_ALIGN_SOURCEMINAREA').value = '4';
    $('#FOCUS_DELAY').value = '2.5';
    $('#IMAGE_SAVE_FITS_PERIOD').value = '300';
    $('#IMAGE_SAVE_FITS_PRE_DARK').checked = true;
    $('#FITSHEADERS__0__KEY').value = 'TEST';
    $('#FITSHEADERS__0__VAL').value = 'VALUE';
    $('#IMAGE_EXPORT_FOLDER').value = '/exports';
    $('#IMAGE_EXPORT_FLIP_V').checked = true;
    $('#IMAGE_EXPORT_FLIP_H').checked = false;
    $('#CAMERA_SQM__EXPOSURE').value = '20';
    $('#CAMERA_SQM__GAIN').value = '1.0';
    $('#CAMERA_SQM__BINNING').value = '1';
    $('#CAMERA_SQM__EXPOSURE_PERIOD').value = '300';
    $('#CAMERA_SQM__MAGNITUDE_OFFSET').value = '0.25';
    $('#CAMERA_SQM__ENABLE_DAY').checked = false;
    $('#STARTRAILS_TIMELAPSE_MINFRAMES').value = '10';
    $('#STARTRAILS__IMAGE_CIRCLE_MASK_DIAMETER').value = '1900';
    $('#STARTRAILS__IMAGE_CIRCLE_MASK_BLUR').value = '8';
    $('#STARTRAILS__IMAGE_CIRCLE_MASK_OPACITY').value = '50';
    $('#LONGTERM_KEOGRAM__OFFSET_X').value = '12';
    $('#LONGTERM_KEOGRAM__OFFSET_Y').value = '34';
    $('#LONGTERM_KEOGRAM__MONTH_LABEL_TEMPLATE').value = '{month:%B}';
    $('#LONGTERM_KEOGRAM__PIL_FONT_SIZE').value = '32';
    $('#LONGTERM_KEOGRAM__OPENCV_FONT_SCALE').value = '0.8';
    $('#IMAGE_DENOISE_STRENGTH').value = '4';
    $('#IMAGE_DENOISE_STRENGTH_DAY').value = '2';
    $('#BILATERAL_SIGMA_COLOR').value = '10';
    $('#BILATERAL_SIGMA_SPACE').value = '15';
    $('#BILATERAL_SIGMA_COLOR_DAY').value = '12';
    $('#BILATERAL_SIGMA_SPACE_DAY').value = '18';
    $('#DEW_HEATER__LEVEL_DEF').value = '65';
    $('#DEW_HEATER__TEMP_USER_VAR_SLOT').value = 'sensor_user_10';
    $('#DEW_HEATER__DEWPOINT_USER_VAR_SLOT').value = 'sensor_user_2';
    $('#DEW_HEATER__MANUAL_TARGET').value = '4';
    $('#DEW_HEATER__LEVEL_LOW').value = '20';
    $('#DEW_HEATER__LEVEL_MED').value = '50';
    $('#DEW_HEATER__LEVEL_HIGH').value = '80';
    $('#DEW_HEATER__THOLD_DIFF_LOW').value = '1';
    $('#DEW_HEATER__THOLD_DIFF_MED').value = '2';
    $('#DEW_HEATER__THOLD_DIFF_HIGH').value = '3';

    const fields = {
        IMAGE_DENOISE_STRENGTH: { input: $('#IMAGE_DENOISE_STRENGTH') },
    };
    const context = vm.createContext({ $, fields });
    const reveal = extractFunction('revealErroredFields');
    const stars = extractFunction('applyDetectStarsMethod');
    const circular = extractFunction('updateCircularDisplayVisibility');
    const alignment = extractFunction('updateImageStackAlignVisibility');
    const focus = extractFunction('updateFocusVisibility');
    const fits = extractFunction('updateFitsVisibility');
    const imageExport = extractFunction('updateImageExportVisibility');
    const cameraSqm = extractFunction('updateCameraSqmVisibility');
    const startrails = extractFunction('updateStartrailsTimelapseVisibility');
    const longtermKeogram = extractFunction('updateLongtermKeogramVisibility');
    const startrailsMask = extractFunction('updateStartrailsCircleMaskVisibility');
    const nightColor = extractFunction('updateNightColorVisibility');
    const dewThreshold = extractFunction('updateDewHeaterThresholdVisibility');
    const denoise = extractFunction('updateDenoiseVisibility');
    const nightDenoise = extractFunction('updateNightDenoiseVisibility');
    const dayDenoise = extractFunction('updateDayDenoiseVisibility');
    vm.runInContext(`apply = function${stars[0].slice(stars[0].indexOf('('))}`, context);
    vm.runInContext(`circular = function${circular[0].slice(circular[0].indexOf('('))}`, context);
    vm.runInContext(`alignment = function${alignment[0].slice(alignment[0].indexOf('('))}`, context);
    vm.runInContext(`focus = function${focus[0].slice(focus[0].indexOf('('))}`, context);
    vm.runInContext(`fits = function${fits[0].slice(fits[0].indexOf('('))}`, context);
    vm.runInContext(`imageExport = function${imageExport[0].slice(imageExport[0].indexOf('('))}`, context);
    vm.runInContext(`cameraSqm = function${cameraSqm[0].slice(cameraSqm[0].indexOf('('))}`, context);
    vm.runInContext(`startrails = function${startrails[0].slice(startrails[0].indexOf('('))}`, context);
    vm.runInContext(`longtermKeogram = function${longtermKeogram[0].slice(longtermKeogram[0].indexOf('('))}`, context);
    vm.runInContext(`startrailsMask = function${startrailsMask[0].slice(startrailsMask[0].indexOf('('))}`, context);
    vm.runInContext(`nightColor = function${nightColor[0].slice(nightColor[0].indexOf('('))}`, context);
    vm.runInContext(`dewThreshold = function${dewThreshold[0].slice(dewThreshold[0].indexOf('('))}`, context);
    vm.runInContext(`updateDenoiseVisibility = function${denoise[0].slice(denoise[0].indexOf('('))}`, context);
    vm.runInContext(`nightDenoise = function${nightDenoise[0].slice(nightDenoise[0].indexOf('('))}`, context);
    vm.runInContext(`dayDenoise = function${dayDenoise[0].slice(dayDenoise[0].indexOf('('))}`, context);
    vm.runInContext(`reveal = function${reveal[0].slice(reveal[0].indexOf('('))}`, context);
    return {
        $, apply: context.apply, circular: context.circular, alignment: context.alignment,
        focus: context.focus, fits: context.fits, imageExport: context.imageExport,
        cameraSqm: context.cameraSqm, startrails: context.startrails,
        longtermKeogram: context.longtermKeogram, startrailsMask: context.startrailsMask,
        nightColor: context.nightColor, dewThreshold: context.dewThreshold,
        nightDenoise: context.nightDenoise, dayDenoise: context.dayDenoise,
        reveal: context.reveal,
    };
}

function savedValues(page) {
    return {
        template: page.$('#DETECT_STARS_THOLD').value,
        sep: page.$('#DETECT_STARS_SEP_THOLD').value,
        radius: page.$('#DETECT_STARS_SEP_MAX_RADIUS').value,
        resolution: page.$('#CIRCULAR_DISPLAY__RESOLUTION').value,
        diameter: page.$('#CIRCULAR_DISPLAY__IMAGE_CIRCLE_DIAMETER').value,
        detectSigma: page.$('#IMAGE_ALIGN_DETECTSIGMA').value,
        points: page.$('#IMAGE_ALIGN_POINTS').value,
        sourceMinArea: page.$('#IMAGE_ALIGN_SOURCEMINAREA').value,
        focusDelay: page.$('#FOCUS_DELAY').value,
        fitsPeriod: page.$('#IMAGE_SAVE_FITS_PERIOD').value,
        fitsHeaderKey: page.$('#FITSHEADERS__0__KEY').value,
        fitsHeaderValue: page.$('#FITSHEADERS__0__VAL').value,
        exportFolder: page.$('#IMAGE_EXPORT_FOLDER').value,
        exportFlipV: page.$('#IMAGE_EXPORT_FLIP_V').checked,
        exportFlipH: page.$('#IMAGE_EXPORT_FLIP_H').checked,
        sqmExposure: page.$('#CAMERA_SQM__EXPOSURE').value,
        sqmGain: page.$('#CAMERA_SQM__GAIN').value,
        sqmBinning: page.$('#CAMERA_SQM__BINNING').value,
        sqmPeriod: page.$('#CAMERA_SQM__EXPOSURE_PERIOD').value,
        sqmOffset: page.$('#CAMERA_SQM__MAGNITUDE_OFFSET').value,
        startrailsMinFrames: page.$('#STARTRAILS_TIMELAPSE_MINFRAMES').value,
        startrailsMaskDiameter: page.$('#STARTRAILS__IMAGE_CIRCLE_MASK_DIAMETER').value,
        startrailsMaskBlur: page.$('#STARTRAILS__IMAGE_CIRCLE_MASK_BLUR').value,
        startrailsMaskOpacity: page.$('#STARTRAILS__IMAGE_CIRCLE_MASK_OPACITY').value,
        longtermOffsetX: page.$('#LONGTERM_KEOGRAM__OFFSET_X').value,
        longtermOffsetY: page.$('#LONGTERM_KEOGRAM__OFFSET_Y').value,
        longtermMonthTemplate: page.$('#LONGTERM_KEOGRAM__MONTH_LABEL_TEMPLATE').value,
        longtermPilFont: page.$('#LONGTERM_KEOGRAM__PIL_FONT_SIZE').value,
        longtermOpencvFont: page.$('#LONGTERM_KEOGRAM__OPENCV_FONT_SCALE').value,
        denoiseStrength: page.$('#IMAGE_DENOISE_STRENGTH').value,
        denoiseStrengthDay: page.$('#IMAGE_DENOISE_STRENGTH_DAY').value,
        bilateralColor: page.$('#BILATERAL_SIGMA_COLOR').value,
        bilateralSpace: page.$('#BILATERAL_SIGMA_SPACE').value,
        bilateralColorDay: page.$('#BILATERAL_SIGMA_COLOR_DAY').value,
        bilateralSpaceDay: page.$('#BILATERAL_SIGMA_SPACE_DAY').value,
        dewDefault: page.$('#DEW_HEATER__LEVEL_DEF').value,
        dewTempSlot: page.$('#DEW_HEATER__TEMP_USER_VAR_SLOT').value,
        dewDewpointSlot: page.$('#DEW_HEATER__DEWPOINT_USER_VAR_SLOT').value,
        dewManual: page.$('#DEW_HEATER__MANUAL_TARGET').value,
        dewLevelLow: page.$('#DEW_HEATER__LEVEL_LOW').value,
        dewLevelMed: page.$('#DEW_HEATER__LEVEL_MED').value,
        dewLevelHigh: page.$('#DEW_HEATER__LEVEL_HIGH').value,
    };
}

test('star method visibility changes without altering either set of values', () => {
    const page = createPage('sep');
    const values = savedValues(page);

    page.apply(page.$('#DETECT_STARS_METHOD').value);
    assert.equal(page.$('#DETECT_STARS_THOLD_settings').visible, false);
    assert.equal(page.$('#DETECT_STARS_SEP_THOLD_settings').visible, true);
    assert.equal(page.$('#DETECT_STARS_SEP_MAX_RADIUS_settings').visible, true);

    page.$('#DETECT_STARS_METHOD').value = 'template';
    page.apply(page.$('#DETECT_STARS_METHOD').value);
    assert.equal(page.$('#DETECT_STARS_THOLD_settings').visible, true);
    assert.equal(page.$('#DETECT_STARS_SEP_THOLD_settings').visible, false);
    assert.equal(page.$('#DETECT_STARS_SEP_MAX_RADIUS_settings').visible, false);
    assert.deepEqual(savedValues(page), values);
});

test('existing dependency groups hide and reveal without altering values', () => {
    const first = createPage('sep', false, false, true, true, 'png', true, true, true, true);
    first.focus();
    first.fits();
    first.imageExport();
    first.cameraSqm();
    first.startrails();
    first.longtermKeogram();
    first.startrailsMask();
    const payload = savedValues(first);

    for (const selector of [
        '#focus-delay-settings', '#fits-pre-dark-settings', '#fits-period-settings',
        '#fits-header-settings', '#image-export-settings', '#camera-sqm-day-settings',
        '#camera-sqm-settings', '#startrails-timelapse-minframes-settings',
        '#startrails-timelapse-mask-settings',
        '#longterm-keogram-settings', '#startrails-circle-mask-settings',
    ]) {
        assert.equal(first.$(selector).visible, true);
    }

    first.$('#FOCUS_MODE').checked = false;
    first.$('#IMAGE_SAVE_FITS').checked = false;
    first.$('#IMAGE_EXPORT_RAW').value = '';
    first.$('#CAMERA_SQM__ENABLE').checked = false;
    first.$('#STARTRAILS_TIMELAPSE').checked = false;
    first.$('#LONGTERM_KEOGRAM__ENABLE').checked = false;
    first.$('#STARTRAILS__IMAGE_CIRCLE_MASK_ENABLE').checked = false;
    first.focus();
    first.fits();
    first.imageExport();
    first.cameraSqm();
    first.startrails();
    first.longtermKeogram();
    first.startrailsMask();

    for (const selector of [
        '#focus-delay-settings', '#fits-pre-dark-settings', '#fits-period-settings',
        '#fits-header-settings', '#image-export-settings', '#camera-sqm-day-settings',
        '#camera-sqm-settings', '#startrails-timelapse-minframes-settings',
        '#startrails-timelapse-mask-settings',
        '#longterm-keogram-settings', '#startrails-circle-mask-settings',
    ]) {
        assert.equal(first.$(selector).visible, false);
    }
    assert.deepEqual(savedValues(first), payload);
});

test('raw export visibility treats null-like form values as disabled', () => {
    const page = createPage('template', false, false, false, false, null);

    page.imageExport();
    assert.equal(page.$('#image-export-settings').visible, false);

    page.$('#IMAGE_EXPORT_RAW').value = 'png';
    page.imageExport();
    assert.equal(page.$('#image-export-settings').visible, true);
});

test('circle mask visibility honors its initial disabled state', () => {
    const page = createPage('template', false, false, false, false, '', false, true, true, false);
    const values = savedValues(page);

    page.startrails();
    page.startrailsMask();

    assert.equal(page.$('#startrails-timelapse-mask-settings').visible, true);
    assert.equal(page.$('#startrails-circle-mask-settings').visible, false);
    assert.deepEqual(savedValues(page), values);
});

test('night color, denoise, and dew threshold groups preserve values', () => {
    const page = createPage(
        'template', false, false, false, false, '', false, false, false, false,
        false, true, 'bilateral', 'bilateral',
    );
    const values = savedValues(page);

    page.nightColor();
    page.nightDenoise();
    page.dayDenoise();
    page.dewThreshold();
    assert.equal(page.$('#day-processing-settings').visible, true);
    assert.equal(page.$('#day-white-balance-settings').visible, true);
    assert.equal(page.$('#denoise-strength-settings').visible, true);
    assert.equal(page.$('#bilateral-settings').visible, true);
    assert.equal(page.$('#denoise-strength-day-settings').visible, true);
    assert.equal(page.$('#bilateral-settings-day').visible, true);
    assert.equal(page.$('#dew-heater-sensor-settings').visible, true);
    assert.equal(page.$('#dew-heater-manual-target-settings').visible, true);
    assert.equal(page.$('#dew-heater-threshold-settings').visible, true);
    assert.deepEqual(savedValues(page), values);

    page.$('#USE_NIGHT_COLOR').checked = true;
    page.$('#DEW_HEATER__THOLD_ENABLE').checked = false;
    page.$('#IMAGE_DENOISE').value = '';
    page.$('#IMAGE_DENOISE_DAY').value = 'wavelet';
    page.nightColor();
    page.nightDenoise();
    page.dayDenoise();
    page.dewThreshold();
    assert.equal(page.$('#day-processing-settings').visible, false);
    assert.equal(page.$('#day-white-balance-settings').visible, false);
    assert.equal(page.$('#denoise-strength-settings').visible, false);
    assert.equal(page.$('#bilateral-settings').visible, false);
    assert.equal(page.$('#denoise-strength-day-settings').visible, true);
    assert.equal(page.$('#bilateral-settings-day').visible, false);
    assert.equal(page.$('#dew-heater-sensor-settings').visible, false);
    assert.equal(page.$('#dew-heater-manual-target-settings').visible, false);
    assert.equal(page.$('#dew-heater-threshold-settings').visible, false);
    assert.equal(page.$('#DEW_HEATER__LEVEL_DEF').value, values.dewDefault);
    assert.deepEqual(savedValues(page), values);
});

test('validation reveals a field in a hidden group', () => {
    const page = createPage();
    const group = page.$('#denoise-strength-settings');
    const input = page.$('#IMAGE_DENOISE_STRENGTH');
    group.visible = false;
    input.hiddenParents = [group];

    page.reveal({
        IMAGE_DENOISE_STRENGTH: ['Number must be at least 1.'],
    });

    assert.equal(group.visible, true);
});

test('GPIO sensors share one I2C handler and wind visibility remains independent', () => {
    const script = source.match(/<script>\s*([\s\S]*?)<\/script>/)[1]
        .replace(/\{\{[\s\S]*?\}\}/g, 'null')
        .replace(/\{%[\s\S]*?%\}/g, '');
    assert.doesNotThrow(() => new vm.Script(script));

    const elements = new Map();
    const $ = selector => {
        if (!elements.has(selector)) {
            elements.set(selector, {
                value: '', visible: true, handlers: [], disabled: false,
                data: () => 'blinka_wind_speed_sensor_wh_sp_ws01',
                val() { return this.value; },
                on(event, handler) { this.handlers.push(handler); return this; },
                toggleClass(name, hidden) { if (name === 'tw:hidden') this.visible = !hidden; return this; },
                prop(name, value) { this[name] = value; return this; },
                removeClass() { this.visible = true; return this; },
                hide() { this.visible = false; return this; },
                parents() { return $('#denoise-strength-settings'); },
            });
        }
        return elements.get(selector);
    };
    const settings = $('#windspeed-sensor-settings');
    const fields = { IMAGE_DENOISE_STRENGTH: { input: $('#IMAGE_DENOISE_STRENGTH') } };
    const start = source.indexOf('function updateWindSpeedSensorVisibility()');
    const end = source.indexOf("$('#form_config').on('submit'", start);
    assert.ok(start >= 0 && end > start);
    assert.equal((source.match(/function updateSensorI2cAddressState\(/g) || []).length, 1);
    const gpioSensors = [
        'blinka_rain_sensor_fc37',
        'blinka_rain_sensor_wh_sp_rg',
        'blinka_wind_speed_sensor_wh_sp_ws01',
    ];
    const setup = source.slice(start, end)
        .replace('{{ form_config.non_i2c_sensors|tojson }}', JSON.stringify(gpioSensors))
        .replaceAll('{{ form_config.sensor_letters|tojson }}', JSON.stringify('ABCDEFGHIJKLMNOPQRSTUVWXYZ'));
    const context = vm.createContext({ $, fields });
    vm.runInContext(setup, context);

    assert.equal(settings.visible, false);
    for (const slot of 'ABCDEFGHIJKLMNOPQRSTUVWXYZ') {
        const input = $('#TEMP_SENSOR__' + slot + '_CLASSNAME');
        const address = $('#TEMP_SENSOR__' + slot + '_I2C_ADDRESS');
        assert.equal(input.handlers.length, 2);
        for (const sensor of gpioSensors) {
            input.value = sensor;
            input.handlers.forEach(handler => handler());
            assert.equal(address.disabled, true);
            assert.equal(settings.visible, sensor === gpioSensors[2]);
        }
        input.value = 'blinka_temp_sensor_bme280_i2c';
        input.handlers.forEach(handler => handler());
        assert.equal(settings.visible, false);
        assert.equal(address.disabled, false);
        input.value = '';
    }
    const denoiseSettings = $('#denoise-strength-settings');
    denoiseSettings.visible = false;
    context.revealErroredFields({ IMAGE_DENOISE_STRENGTH: ['Invalid value'] });
    assert.equal(denoiseSettings.visible, true);
    assert.equal(settings.visible, false);
});

test('cloudiness controls remain available and show only relevant settings', () => {
    const elements = new Map();
    const $ = selector => {
        if (!elements.has(selector)) {
            elements.set(selector, {
                value: '', checked: false, disabled: false, visible: true,
                handlers: [], attributes: {},
                data: () => ['mlx-sensor'],
                val(value) {
                    if (arguments.length) { this.value = value; return this; }
                    return this.value;
                },
                on(event, handler) { this.handlers.push(handler); return this; },
                empty() { this.children = []; return this; },
                append(child) { (this.children ||= []).push(child); return this; },
                text(value) { this.textValue = value; return this; },
                toggle(visible) { this.visible = visible; return this; },
                prop(name, value) {
                    if (arguments.length === 1) return this[name];
                    this[name] = value;
                    return this;
                },
                attr(name, value) { this.attributes[name] = value; return this; },
                parents() { return $('#denoise-strength-settings'); },
                removeClass() { this.visible = true; return this; },
                toggleClass(name, hidden) { if (name === 'tw:hidden') this.visible = !hidden; return this; },
                hide() { this.visible = false; return this; },
            });
        }
        return elements.get(selector);
    };
    const fields = { IMAGE_DENOISE_STRENGTH: { input: $('#IMAGE_DENOISE_STRENGTH') } };
    const start = source.indexOf('function updateCloudinessIndexVisibility()');
    const end = source.indexOf("$('#form_config').on('submit'", start);
    assert.ok(start >= 0 && end > start);
    const sensorScript = source.slice(start, end)
        .replaceAll('{{ form_config.sensor_letters|tojson }}', JSON.stringify('ABCDEFGHIJKLMNOPQRSTUVWXYZ'))
        .replaceAll('{{ form_config.non_i2c_sensors|tojson }}', JSON.stringify([]));
    const context = vm.createContext({ $, fields });
    $('#TEMP_SENSOR__A_CLASSNAME').value = 'mlx-sensor';
    $('#TEMP_SENSOR__A_USER_VAR_SLOT').value = 'sensor_user_10';
    vm.runInContext(sensorScript, context);

    const panel = $('#cloudiness-index-panel');
    const enabled = $('#TEMP_SENSOR__CLOUDINESS_INDEX_ENABLE');
    const starsEnabled = $('#TEMP_SENSOR__CLOUDINESS_INDEX_STARS_ENABLE');
    const mlxEnabled = $('#TEMP_SENSOR__CLOUDINESS_INDEX_MLX_ENABLE');
    assert.equal(panel.visible, true);

    enabled.checked = true;
    context.updateCloudinessIndexVisibility();
    assert.equal($('#cloudiness-index-settings').visible, true);
    assert.equal($('#cloudiness-index-stars-settings').visible, false);

    starsEnabled.checked = true;
    context.updateCloudinessIndexVisibility();
    assert.equal($('#cloudiness-index-stars-settings').visible, true);

    for (const useMlx of [false, true]) {
        mlxEnabled.checked = useMlx;
        context.updateCloudinessIndexVisibility();
        assert.equal($('#cloudiness-index-mlx-source').visible, true);
        assert.equal($('#cloudiness-index-mlx-settings').visible, useMlx);
        assert.equal($('#cloudiness-index-star-weight-settings').visible, useMlx);
        assert.equal($('#cloudiness-index-settings').visible, true);
    }

    $('#TEMP_SENSOR__CLOUDINESS_INDEX_SHOW_TUNING').checked = true;
    starsEnabled.checked = false;
    context.updateCloudinessIndexVisibility();
    assert.equal($('#cloudiness-index-stars-settings').visible, false);
    assert.equal($('#cloudiness-index-tuning').visible, true);
    assert.equal($('#TEMP_SENSOR__CLOUDINESS_INDEX_SHOW_TUNING').attributes['aria-expanded'], 'true');
    assert.equal(panel.visible, true);
});

test('conditional processing settings survive simulated save and reload', () => {
    const first = createPage('sep', true, true);
    first.apply('sep');
    first.circular();
    first.alignment();
    const payload = savedValues(first);
    assert.equal(first.$('#circular-display-settings').visible, true);
    assert.equal(first.$('#image-stack-align-settings').visible, true);

    first.$('#DETECT_STARS_METHOD').value = 'template';
    first.$('#CIRCULAR_DISPLAY__ENABLE').checked = false;
    first.$('#IMAGE_STACK_ALIGN').checked = false;
    first.apply('template');
    first.circular();
    first.alignment();
    assert.deepEqual(savedValues(first), payload);
    assert.equal(first.$('#circular-display-settings').visible, false);
    assert.equal(first.$('#image-stack-align-settings').visible, false);

    const reloaded = createPage('template', false, false);
    Object.assign(reloaded.$('#DETECT_STARS_THOLD'), { value: payload.template });
    Object.assign(reloaded.$('#DETECT_STARS_SEP_THOLD'), { value: payload.sep });
    Object.assign(reloaded.$('#DETECT_STARS_SEP_MAX_RADIUS'), { value: payload.radius });
    Object.assign(reloaded.$('#CIRCULAR_DISPLAY__RESOLUTION'), { value: payload.resolution });
    Object.assign(reloaded.$('#CIRCULAR_DISPLAY__IMAGE_CIRCLE_DIAMETER'), { value: payload.diameter });
    Object.assign(reloaded.$('#IMAGE_ALIGN_DETECTSIGMA'), { value: payload.detectSigma });
    Object.assign(reloaded.$('#IMAGE_ALIGN_POINTS'), { value: payload.points });
    Object.assign(reloaded.$('#IMAGE_ALIGN_SOURCEMINAREA'), { value: payload.sourceMinArea });
    reloaded.apply('template');
    reloaded.circular();
    reloaded.alignment();

    assert.deepEqual(savedValues(reloaded), payload);
    for (const selector of [
        '#DETECT_STARS_THOLD', '#DETECT_STARS_SEP_THOLD', '#DETECT_STARS_SEP_MAX_RADIUS',
        '#CIRCULAR_DISPLAY__RESOLUTION', '#CIRCULAR_DISPLAY__IMAGE_CIRCLE_DIAMETER',
        '#IMAGE_ALIGN_DETECTSIGMA', '#IMAGE_ALIGN_POINTS', '#IMAGE_ALIGN_SOURCEMINAREA',
        '#IMAGE_DENOISE_STRENGTH', '#IMAGE_DENOISE_STRENGTH_DAY',
        '#BILATERAL_SIGMA_COLOR', '#BILATERAL_SIGMA_SPACE',
        '#BILATERAL_SIGMA_COLOR_DAY', '#BILATERAL_SIGMA_SPACE_DAY',
        '#DEW_HEATER__TEMP_USER_VAR_SLOT', '#DEW_HEATER__DEWPOINT_USER_VAR_SLOT',
        '#DEW_HEATER__MANUAL_TARGET', '#DEW_HEATER__LEVEL_LOW',
        '#DEW_HEATER__LEVEL_MED', '#DEW_HEATER__LEVEL_HIGH',
        '#DEW_HEATER__THOLD_DIFF_LOW', '#DEW_HEATER__THOLD_DIFF_MED',
        '#DEW_HEATER__THOLD_DIFF_HIGH',
    ]) {
        assert.equal(reloaded.$(selector).disabled, false);
        assert.equal(reloaded.$(selector).readonly, false);
    }
});


test('night and day denoise visibility covers every method independently', () => {
    const methods = ['', 'gaussian_blur', 'median_blur', 'bilateral', 'wavelet'];

    for (const nightMethod of methods) {
        for (const dayMethod of methods) {
            const page = createPage(
                'template', false, false, false, false, '', false, false, false, false,
                false, false, nightMethod, dayMethod,
            );
            const values = savedValues(page);

            page.nightDenoise();
            page.dayDenoise();
            assert.equal(page.$('#denoise-strength-settings').visible, Boolean(nightMethod));
            assert.equal(page.$('#bilateral-settings').visible, nightMethod === 'bilateral');
            assert.equal(page.$('#denoise-strength-day-settings').visible, Boolean(dayMethod));
            assert.equal(page.$('#bilateral-settings-day').visible, dayMethod === 'bilateral');

            let currentDayMethod = dayMethod;
            for (const nextMethod of methods) {
                page.$('#IMAGE_DENOISE').value = nextMethod;
                page.nightDenoise();
                assert.equal(page.$('#denoise-strength-settings').visible, Boolean(nextMethod));
                assert.equal(page.$('#bilateral-settings').visible, nextMethod === 'bilateral');
                assert.equal(page.$('#bilateral-settings-day').visible, currentDayMethod === 'bilateral');

                page.$('#IMAGE_DENOISE_DAY').value = nextMethod;
                page.dayDenoise();
                assert.equal(page.$('#denoise-strength-day-settings').visible, Boolean(nextMethod));
                assert.equal(page.$('#bilateral-settings-day').visible, nextMethod === 'bilateral');
                assert.equal(page.$('#bilateral-settings').visible, nextMethod === 'bilateral');
                currentDayMethod = nextMethod;
            }

            assert.deepEqual(savedValues(page), values);
        }
    }
});

test('night color hides the day parent without changing its bilateral selection', () => {
    for (const dayMethod of ['', 'gaussian_blur', 'median_blur', 'bilateral', 'wavelet']) {
        const page = createPage(
            'template', false, false, false, false, '', false, false, false, false,
            false, false, 'wavelet', dayMethod,
        );

        page.nightColor();
        page.dayDenoise();
        assert.equal(page.$('#day-processing-settings').visible, true);
        assert.equal(page.$('#bilateral-settings-day').visible, dayMethod === 'bilateral');

        page.$('#USE_NIGHT_COLOR').checked = true;
        page.nightColor();
        assert.equal(page.$('#day-processing-settings').visible, false);
        assert.equal(page.$('#bilateral-settings-day').visible, dayMethod === 'bilateral');

        page.$('#USE_NIGHT_COLOR').checked = false;
        page.nightColor();
        assert.equal(page.$('#day-processing-settings').visible, true);
        assert.equal(page.$('#bilateral-settings-day').visible, dayMethod === 'bilateral');
    }
});


test('daytime capture toggles preserve the image-saving preference and dependencies', () => {
    const elements = new Map();
    const $ = selector => {
        if (!elements.has(selector)) {
            elements.set(selector, {
                checked: false,
                disabled: false,
                readonly: false,
                visible: true,
                prop(name, value) {
                    if (arguments.length > 1) { this[name] = value; return this; }
                    return this[name];
                },
                toggleClass(className, hidden) {
                    assert.equal(className, 'tw:hidden');
                    this.visible = !hidden;
                    return this;
                },
                removeAttr() { this.disabled = false; this.readonly = false; return this; },
                attr() { this.disabled = true; this.readonly = true; return this; },
            });
        }
        return elements.get(selector);
    };
    const context = vm.createContext({ $ });
    for (const name of ['updateDaytimeTimelapseVisibility', 'updateDaytimeTimelapseControlState']) {
        const match = extractFunction(name);
        vm.runInContext(`fn = function${match[0].slice(match[0].indexOf('('))}`, context);
        context[name] = context.fn;
    }

    const capture = $('#DAYTIME_CAPTURE');
    const save = $('#DAYTIME_CAPTURE_SAVE');
    const globalTimelapse = $('#TIMELAPSE_ENABLE');
    const daytimeTimelapse = $('#DAYTIME_TIMELAPSE');
    const overrides = $('#daytime-timelapse-overrides');

    const captureHandlerStart = source.indexOf(
        "$('#DAYTIME_CAPTURE').on('change', function() {",
    );
    const captureHandlerBodyStart = source.indexOf('{', captureHandlerStart) + 1;
    const captureHandlerEnd = source.indexOf('\n});', captureHandlerBodyStart);
    assert.ok(captureHandlerStart >= 0 && captureHandlerEnd > captureHandlerBodyStart);
    const captureHandlerBody = source.slice(captureHandlerBodyStart, captureHandlerEnd);
    const onCaptureChange = vm.runInNewContext(
        `(function() {${captureHandlerBody}\n})`,
        {
            $,
            updateDaytimeCaptureVisibility() {},
            updateDaytimeTimelapseControlState: context.updateDaytimeTimelapseControlState,
        },
    );

    // Disabling and re-enabling capture must not change the saved preference.
    capture.checked = true;
    save.checked = false;
    onCaptureChange();
    assert.equal(save.checked, false);
    assert.equal(save.disabled, false);
    capture.checked = false;
    onCaptureChange();
    assert.equal(save.checked, false);
    assert.equal(save.disabled, true);
    capture.checked = true;
    onCaptureChange();
    assert.equal(save.checked, false);
    assert.equal(save.disabled, false);

    // The overrides depend on capture + saving, not automatic timelapse.
    globalTimelapse.checked = false;
    context.updateDaytimeTimelapseVisibility();
    assert.equal(overrides.visible, false);
    save.checked = true;
    context.updateDaytimeTimelapseVisibility();
    assert.equal(overrides.visible, true);
    context.updateDaytimeTimelapseControlState();
    assert.equal(daytimeTimelapse.disabled, true);

    // Every prerequisite combination must set visibility and control state
    // without clearing the user's daytime timelapse selection.
    daytimeTimelapse.checked = true;
    for (const captureEnabled of [false, true]) {
        for (const saveEnabled of [false, true]) {
            for (const timelapseEnabled of [false, true]) {
                capture.checked = captureEnabled;
                save.checked = saveEnabled;
                globalTimelapse.checked = timelapseEnabled;
                context.updateDaytimeTimelapseVisibility();
                context.updateDaytimeTimelapseControlState();

                assert.equal(overrides.visible, captureEnabled && saveEnabled);
                assert.equal(save.disabled, !captureEnabled);
                assert.equal(
                    daytimeTimelapse.disabled,
                    !(captureEnabled && saveEnabled && timelapseEnabled),
                );
                assert.equal(daytimeTimelapse.checked, true);
            }
        }
    }
});

test('cloudiness sensor choices follow reading-slot changes', () => {
    const elements = new Map();
    const makeElement = () => ({
        value: '', children: [], handlers: [],
        data() { return ['mlx-sensor']; },
        val(value) {
            if (!arguments.length) return this.value;
            this.value = value;
            return this;
        },
        attr() { return this; },
        text() { return this; },
        toggle() { return this; },
        prop() { return true; },
        empty() { this.children = []; return this; },
        append(child) { this.children.push(child); return this; },
        on(event, handler) { this.handlers.push(handler); return this; },
        change(value) { this.value = value; this.handlers.forEach(handler => handler()); },
    });
    const $ = selector => {
        if (selector.startsWith('<')) return makeElement();
        const matches = selector.split(', ').map(id => {
            if (!elements.has(id)) elements.set(id, makeElement());
            return elements.get(id);
        });
        if (matches.length === 1) return matches[0];
        return {on: (event, handler) => matches.forEach(match => match.on(event, handler))};
    };
    const start = source.indexOf('function updateCloudinessIndexVisibility()');
    const end = source.indexOf('function updateWindSpeedSensorVisibility()', start);
    assert.ok(start >= 0 && end > start);

    const sensorClass = letter => $(`#TEMP_SENSOR__${letter}_CLASSNAME`);
    const slot = letter => $(`#TEMP_SENSOR__${letter}_USER_VAR_SLOT`);
    const choice = $('#TEMP_SENSOR__CLOUDINESS_INDEX_SENSOR');
    const options = () => choice.children.flatMap(group => group.children.map(option => option.value));
    sensorClass('A').value = 'mlx-sensor';
    slot('A').value = 'sensor_user_10';
    sensorClass('B').value = 'mlx-sensor';
    slot('B').value = 'sensor_user_20';
    choice.value = 'sensor_user_20';
    vm.runInNewContext(
        source.slice(start, end).replaceAll('{{ form_config.sensor_letters|tojson }}', JSON.stringify('ABC')), {$});
    assert.deepEqual(options(), ['', 'sensor_user_10', 'sensor_user_20']);

    // The chosen sensor stays chosen when it moves, even through a slot in use.
    slot('B').change('sensor_user_10');
    slot('A').change('sensor_user_30');
    assert.deepEqual(options(), ['', 'sensor_user_30', 'sensor_user_10']);
    assert.equal(choice.value, 'sensor_user_10');
    slot('B').change('sensor_user_40');
    assert.equal(choice.value, 'sensor_user_40');

    // A new choice is followed instead, and Auto stays Auto.
    choice.change('sensor_user_30');
    slot('A').change('sensor_user_50');
    assert.equal(choice.value, 'sensor_user_50');
    choice.change('');
    slot('A').change('sensor_user_10');
    assert.equal(choice.value, '');

    choice.change('sensor_user_10');
    sensorClass('A').change('other-sensor');
    assert.equal(choice.value, 'sensor_user_40', 'the only remaining MLX sensor is selected');
});
