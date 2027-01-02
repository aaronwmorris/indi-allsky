const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const previewSource = fs.readFileSync(
    path.join(__dirname, '../../indi_allsky/flask/static/js/indi-allsky-image-label-preview.js'),
    'utf8',
);
const compositionSource = fs.readFileSync(
    path.join(__dirname, '../../indi_allsky/flask/static/js/indi-allsky-composition-preview.js'),
    'utf8',
);
const controlsSource = fs.readFileSync(
    path.join(__dirname, '../../indi_allsky/flask/static/js/indi-allsky-composition-controls.js'),
    'utf8',
);
const tabsSource = fs.readFileSync(
    path.join(__dirname, '../../indi_allsky/flask/static/js/indi-allsky-tabs.js'),
    'utf8',
);

const textGroupSource = compositionSource.slice(
    compositionSource.indexOf('    const TEXT_GROUP_COLOR_COUNT'),
    compositionSource.indexOf('    function initCompositionPreview()'),
);

class FakeElement {
    constructor(attributes = {}) {
        this.attributes = {...attributes};
        this.listeners = {};
        this.style = {};
        this.className = '';
        this.textContent = '';
        this.value = '';
        this.disabled = false;
        this.hidden = false;
        this.children = [];
        this.classList = {
            values: new Set(),
            add: name => this.classList.values.add(name),
            remove: name => this.classList.values.delete(name),
            toggle: (name, force) => {
                const enabled = force === undefined ? !this.classList.values.has(name) : force;
                if (enabled) this.classList.values.add(name);
                else this.classList.values.delete(name);
                return enabled;
            },
            contains: name => this.classList.values.has(name),
        };
    }

    addEventListener(type, callback) {
        (this.listeners[type] ||= []).push(callback);
    }

    dispatch(type, values = {}) {
        const event = {
            type,
            target: this,
            pointerId: 1,
            preventDefault() {},
            ...values,
        };
        for (const callback of this.listeners[type] || []) callback(event);
        return event;
    }

    dispatchEvent(event) {
        return this.dispatch(event.type, event);
    }

    getBoundingClientRect() { return {left: 0, top: 0, width: 0, height: 0}; }

    getAttribute(name) {
        return this.attributes[name] ?? null;
    }

    setAttribute(name, value) {
        this.attributes[name] = String(value);
    }

    removeAttribute(name) {
        delete this.attributes[name];
    }

    closest(selector) {
        return selector === '.composition-overlay-handle'
            && this.classList.contains('composition-overlay-handle') ? this : null;
    }

    setPointerCapture() {}

    appendChild(child) {
        this.children.push(child);
        return child;
    }
}

class FakeEvent {
    constructor(type, options = {}) {
        this.type = type;
        Object.assign(this, options);
    }
}

function createLabelPage(template) {
    const ids = new Map();
    const get = id => {
        if (!ids.has(id)) ids.set(id, new FakeElement());
        return ids.get(id);
    };
    const field = get('IMAGE_LABEL_TEMPLATE');
    field.value = template;
    const canvas = get('IMAGE_LABEL_TEMPLATE-canvas');
    canvas.dataset = {
        labelPositions: JSON.stringify([
            'top-left', 'top-center', 'top-right',
            'middle-left', 'middle-center', 'middle-right',
            'bottom-left', 'bottom-center', 'bottom-right',
        ]),
        labelDefaultPosition: 'bottom-left',
        labelGridDivisions: '3',
        labelPositionDirective: 'position',
        labelLegacyDirectivePattern: String.raw`(?:xy\s*:\s*-?\d+\s*,\s*-?\d+|anchor\s*:\s*[a-z]{2})`,
    };
    canvas.getBoundingClientRect = () => ({left: 0, top: 0, width: 300, height: 300});
    const guide = get('IMAGE_LABEL_TEMPLATE-position-guide');
    const renderedImage = get('IMAGE_LABEL_TEMPLATE-rendered');
    renderedImage.getBoundingClientRect = () => ({left: 0, top: 0, width: 300, height: 300});
    renderedImage.labelPositionDimensions = [30, 30];
    renderedImage.labelPositionImageDimensions = [300, 300];
    renderedImage.labelPositionReady = true;
    const document = {
        readyState: 'complete',
        getElementById: get,
        addEventListener() {},
    };
    const timers = [];
    const window = {
        setTimeout(callback, delay) {
            const timer = {callback, delay};
            timers.push(timer);
            return timer;
        },
    };
    vm.runInNewContext(previewSource, {document, Event: FakeEvent, window});
    return {
        field, canvas, guide, renderedImage, get, timers, window,
        hasElement: id => ids.has(id),
        runTimerWithDelay(delay) {
            const index = timers.findIndex(timer => timer.delay === delay);
            assert.notEqual(index, -1, 'Expected a timer with delay ' + delay);
            timers.splice(index, 1)[0].callback();
        },
    };
}

// -----------------------------------------------------------------------------
// Free-position label editor tests
// -----------------------------------------------------------------------------

test('image-label editor initializes without the removed hidden preview element', () => {
    const page = createLabelPage('Example {temp}');

    assert.equal(page.hasElement('IMAGE_LABEL_TEMPLATE-preview'), false);
    assert.equal(page.field.listeners.input.length, 1);
    assert.match(page.get('IMAGE_LABEL_TEMPLATE-validation').textContent, /Template syntax check only/);
});


test('free positioning waits for production label measurements before saving coordinates', () => {
    const page = createLabelPage('Example {temp}');
    page.renderedImage.labelPositionDimensions = null;
    page.renderedImage.labelPositionImageDimensions = null;
    page.renderedImage.labelPositionReady = false;

    page.canvas.dispatch('pointerdown', {pointerId: 1, clientX: 120, clientY: 120});
    page.canvas.dispatch('pointerup', {pointerId: 1, clientX: 120, clientY: 120});
    assert.equal(page.field.value, 'Example {temp}', 'must not save coordinates using the full-image fallback');

    page.renderedImage.labelPositionDimensions = [60, 30];
    page.renderedImage.labelPositionImageDimensions = [300, 300];
    page.renderedImage.dispatch('load');

    page.canvas.dispatch('pointerdown', {pointerId: 2, clientX: 120, clientY: 120});
    page.canvas.dispatch('pointerup', {pointerId: 2, clientX: 120, clientY: 120});
    assert.equal(page.field.value, '#position:500,444\nExample {temp}');
});

test('reset moves every overlay and text group to its default position', () => {
    const page = createLabelPage('# xy:400,500 (Upper Right)\nDate {timestamp:%Y}');
    const {get, field, renderedImage, window} = page;
    const resetButton = get('IMAGE_LABEL_TEMPLATE-default-position');
    assert.equal(resetButton.disabled, false, 'templates with #xy groups must be resettable');
    resetButton.dataset = {
        defaultTemplate: '# xy:-15,15 (Upper Right)\n{timestamp:%Y}',
        overlayDefaults: JSON.stringify({MOON_OVERLAY__X: -500, COUNTRY_FLAG_X: '', LIGHTGRAPH_OVERLAY__Y: 10}),
    };
    vm.runInNewContext(textGroupSource, {window});
    field.defaultValue = field.value;
    renderedImage.getCompositionBounds = () => ({});
    get('MOON_OVERLAY__X').value = '42';
    get('COUNTRY_FLAG_X').value = '600';
    const changed = [];
    get('MOON_OVERLAY__X').addEventListener('change', () => changed.push('moon'));
    field.addEventListener('input', () => changed.push('template'));

    resetButton.dispatch('click');

    assert.equal(field.value, '# xy:-15,15 (Upper Right)\nDate {timestamp:%Y}');
    assert.equal(get('MOON_OVERLAY__X').value, '-500');
    assert.equal(get('COUNTRY_FLAG_X').value, '', 'an empty flag coordinate returns it to its corner');
    assert.equal(get('LIGHTGRAPH_OVERLAY__Y').value, '10');
    assert.deepEqual(changed, ['template', 'moon']);
});

test('reset matches text groups by name, then content, then saved position', () => {
    const window = {};
    vm.runInNewContext(textGroupSource, {window});
    const reset = window.IndiAllSkyTextGroups.resetPositions;
    const defaults = [
        '# size:30', '# xy:-15,15 (Upper Right)', '{timestamp:%Y}', '{latitude:0.0f}',
        '# xy:-15,-240 (Lower Right) [Use -15,-450 for size 60]', '{sun_alt:0.0f}',
        '# xy:15,15 (Upper Left)', '{exposure:0.1f}', '{gain_f:0.1f}',
    ].join('\n');
    const template = place => [
        '# size:30', place('700,300', '(Upper Left)'), 'My {sensor_user_10:0.0f}',
        place('5,5', 'Moved'), '{sun_alt:0.0f}',
        place('900,900', '(My sensors)'), '{sensor_user_11:0.0f}',
    ].join('\n');
    const current = template((xy, name) => `# xy:${xy} ${name}`);
    const savedPositions = ['1,1', '2,2', '333,444'];
    const saved = template((_, name) => `# xy:${savedPositions.shift()} ${name}`);

    assert.deepEqual(reset(current, defaults, saved, {}).split('\n').filter(line => line.includes('xy')), [
        '# xy:15,15 (Upper Left)', '# xy:-15,-240 Moved', '# xy:333,444 (My sensors)',
    ]);
    // A taller group is raised so its last line stays inside the image.
    assert.match(reset(current, defaults, saved, {text_2: {height: 600}}), /# xy:-15,-615 Moved/);
    assert.match(reset(current.replace('size:30', 'size:60'), defaults, saved, {}), /# xy:-15,-480 Moved/);
    // Line endings and escaped line breaks are kept.
    assert.equal(reset('# xy:1,1\\n{gain_f}\r\nEnd', defaults, '', {}), '# xy:15,15\\n{gain_f}\r\nEnd');
});

test('a template containing only the position directive passes the syntax check', () => {
    const {get} = createLabelPage('#position:bottom-left');

    assert.match(get('IMAGE_LABEL_TEMPLATE-validation').textContent, /Template syntax check only/);
    assert.doesNotMatch(get('IMAGE_LABEL_TEMPLATE-validation').textContent, /unmatched|malformed|opening brace/);
});

test('valid format specifiers stay quiet while malformed placeholders are still reported', () => {
    const page = createLabelPage(
        '{timestamp:%Y.%m.%d %H:%M:%S}\n{latitude:+0.0f}\n{cloudiness_index:s}\n{sensor_user_51:0.1f}'
    );
    const validation = page.get('IMAGE_LABEL_TEMPLATE-validation');
    assert.match(validation.textContent, /^Template syntax check only/);

    page.field.value = 'Good {temp:0.1f}\nBad {temp';
    page.field.dispatch('input');
    assert.match(validation.textContent, /Line 2: opening brace has no matching closing brace/);
});

test('extremely long single-line templates pause syntax checking without truncating the saved field', () => {
    const longTemplate = 'Weather '.repeat(2000);
    const {field, get} = createLabelPage(longTemplate);

    assert.equal(field.value, longTemplate);
    assert.match(get('IMAGE_LABEL_TEMPLATE-validation').textContent, /8,192-character browser syntax-check limit/);
});

test('manual template edits synchronize the free-position marker', () => {
    const page = createLabelPage('#position:top-left\nWeather');
    const {field, guide, get} = page;

    assert.equal(guide.style.left, '2%');
    assert.equal(guide.style.top, '2%');
    field.value = '#position:bottom-right\nWeather';
    field.dispatch('input');

    assert.equal(guide.style.left, '98%');
    assert.equal(guide.style.top, '98%');
    assert.match(get('IMAGE_LABEL_TEMPLATE-position-status').textContent, /bottom right/);

    field.value = '#position:250,750\nWeather';
    field.dispatch('input');
    // The marker is placed in image coordinates, so its CSS percentage
    // includes the space reserved for the measured label block.
    assert.equal(guide.style.left, '22.5%');
    assert.equal(guide.style.top, '67.5%');
    assert.match(get('IMAGE_LABEL_TEMPLATE-position-status').textContent, /25% across, 75% down/);

    field.value = 'Weather without an explicit position';
    field.dispatch('input');
    assert.equal(guide.style.left, '2%');
    assert.equal(guide.style.top, '98%');
});


test('overlay-handle pointer events do not start image-label positioning', () => {
    const {field, canvas, guide} = createLabelPage('#position:bottom-left\nWeather');
    const overlayHandle = new FakeElement();
    overlayHandle.classList.add('composition-overlay-handle');

    canvas.dispatch('pointerdown', {target: overlayHandle, pointerId: 7, clientX: 20, clientY: 280});
    canvas.dispatch('pointermove', {target: overlayHandle, pointerId: 7, clientX: 280, clientY: 20});
    canvas.dispatch('pointerup', {target: overlayHandle, pointerId: 7, clientX: 280, clientY: 20});

    assert.equal(field.value, '#position:bottom-left\nWeather');
    assert.equal(guide.style.left, '2%');
    assert.equal(guide.style.top, '98%');
});

test('dragging moves the anchor marker immediately and pointer cancellation restores it', () => {
    const {field, canvas, guide} = createLabelPage('#position:bottom-left\nWeather');

    canvas.dispatch('pointerdown', {pointerId: 3, clientX: 20, clientY: 280});
    // Pointerdown positions the marker immediately; a move from another
    // pointer must not change that initial drag position.
    canvas.dispatch('pointermove', {pointerId: 4, clientX: 280, clientY: 20});
    assert.equal(guide.style.left, '6.666666666666667%');
    assert.equal(guide.style.top, '90%');
    canvas.dispatch('pointermove', {pointerId: 3, clientX: 280, clientY: 20});
    assert.equal(guide.style.left, '90%');
    assert.equal(guide.style.top, '6.666666666666667%');
    assert.equal(field.value, '#position:bottom-left\nWeather');

    canvas.dispatch('pointerup', {pointerId: 4, clientX: 280, clientY: 20});
    assert.equal(field.value, '#position:bottom-left\nWeather');
    canvas.dispatch('pointerup', {pointerId: 3, clientX: 280, clientY: 20});
    assert.equal(field.value, '#position:1000,74\nWeather');

    canvas.dispatch('pointerdown', {clientX: 280, clientY: 20});
    canvas.dispatch('pointermove', {clientX: 20, clientY: 280});
    assert.equal(guide.style.left, '6.666666666666667%');
    assert.equal(guide.style.top, '90%');
    canvas.dispatch('pointercancel');

    assert.equal(guide.style.left, '90%');
    assert.equal(guide.style.top, '6.66%');
    assert.equal(field.value, '#position:1000,74\nWeather');
});

test('free-position dragging normalizes against the remaining label positioning area', () => {
    const {field, canvas, guide, renderedImage, runTimerWithDelay} = createLabelPage('#position:bottom-left\nWeather');
    renderedImage.labelPositionDimensions = [60, 30];
    renderedImage.labelPositionImageDimensions = [300, 300];
    renderedImage.getBoundingClientRect = () => ({left: 0, top: 0, width: 150, height: 150});

    canvas.dispatch('pointerdown', {pointerId: 9, clientX: 60, clientY: 67.5});
    canvas.dispatch('pointerup', {pointerId: 9, clientX: 60, clientY: 67.5});

    assert.equal(field.value, '#position:500,500\nWeather');
    assert.equal(guide.style.left, '40%');
    assert.equal(guide.style.top, '45%');
});

test('free-position dragging rounds normalized coordinates only when saving', () => {
    const {field, canvas, guide} = createLabelPage('Weather');

    canvas.dispatch('pointerdown', {pointerId: 10, clientX: 123.456, clientY: 111.111});
    canvas.dispatch('pointerup', {pointerId: 10, clientX: 123.456, clientY: 111.111});

    assert.equal(field.value, '#position:457,412\nWeather');
    assert.ok(Math.abs(Number.parseFloat(guide.style.left) - 41.152) < 0.001);
    assert.ok(Math.abs(Number.parseFloat(guide.style.top) - 37.037) < 0.001);
});

test('numeric label marker refreshes when production measurements arrive', () => {
    const {guide, renderedImage} = createLabelPage('#position:500,500\nWeather');
    renderedImage.labelPositionDimensions = [60, 30];
    renderedImage.labelPositionImageDimensions = [300, 300];
    renderedImage.getBoundingClientRect = () => ({left: 0, top: 0, width: 150, height: 150});

    renderedImage.dispatch('load');

    assert.equal(guide.style.left, '40%');
    assert.equal(guide.style.top, '45%');
});

test('keyboard navigation nudges a free-position label', () => {
    const {field, canvas, guide} = createLabelPage('#position:500,500\nWeather');
    canvas.dispatch('keydown', {key: 'ArrowRight'});

    assert.equal(field.value, '#position:510,500\nWeather');
    assert.equal(guide.style.left, '45.9%');
    assert.equal(guide.style.top, '45%');
});

test('overlay-handle keyboard events do not reposition the image label', () => {
    const {field, canvas, guide} = createLabelPage('#position:500,500\nWeather');
    const moonHandle = new FakeElement();
    moonHandle.classList.add('composition-overlay-handle');

    canvas.dispatch('keydown', {target: moonHandle, key: 'ArrowRight'});

    assert.equal(field.value, '#position:500,500\nWeather');
    assert.equal(guide.style.left, '45%');
    assert.equal(guide.style.top, '45%');
});

test('placement engine clamps oversized overlay handles to the image origin', () => {
    const start = compositionSource.indexOf('class OverlayPlacementEngine {');
    const end = compositionSource.indexOf('\n    function initCompositionPreview()', start);
    assert.ok(start >= 0 && end > start, 'Expected the production OverlayPlacementEngine');
    const source = compositionSource.slice(start, end).trim();
    const PlacementEngine = vm.runInNewContext('(' + source + ')');
    const engine = new PlacementEngine({naturalWidth: 100, naturalHeight: 100});

    assert.deepEqual(
        JSON.parse(JSON.stringify(engine.clampOverlay({x: 40, y: 50, width: 150, height: 130}))),
        {x: 0, y: 0, width: 150, height: 130},
    );
});

// -----------------------------------------------------------------------------
// Production composition preview and overlay interaction tests
// -----------------------------------------------------------------------------

function deferred() {
    let resolve;
    const promise = new Promise(done => { resolve = done; });
    return {promise, resolve};
}

async function flushPromises(turns = 8) {
    for (let i = 0; i < turns; i++) await Promise.resolve();
}

function createPreviewPage() {
    const field = new FakeElement();
    field.id = 'IMAGE_LABEL_TEMPLATE';
    field.name = 'IMAGE_LABEL_TEMPLATE';
    field.type = 'textarea';
    field.value = '#position:bottom-left\nWeather';
    const flagField = new FakeElement();
    flagField.id = 'COUNTRY_FLAG';
    flagField.type = 'select-one';
    flagField.value = 'AU';
    const flagPositionField = new FakeElement();
    flagPositionField.id = 'COUNTRY_FLAG_POSITION';
    flagPositionField.type = 'select-one';
    flagPositionField.value = 'top-right';
    const logoXField = new FakeElement();
    logoXField.id = 'LOGO_OVERLAY_X';
    logoXField.value = '0';
    const logoYField = new FakeElement();
    logoYField.id = 'LOGO_OVERLAY_Y';
    logoYField.value = '0';
    const groupsDisabledField = new FakeElement();
    groupsDisabledField.id = 'IMAGE_LABEL_GROUPS_DISABLED';
    const canvas = new FakeElement();
    canvas.dataset = {
        processingPageUrl: '/processing',
        processingEndpointUrl: '/preview',
    };
    const image = new FakeElement();
    image.naturalWidth = 100;
    image.naturalHeight = 100;
    image.clientWidth = 100;
    image.getBoundingClientRect = () => ({left: 0, top: 0, width: 100, height: 100});
    canvas.getBoundingClientRect = () => ({left: 0, top: 0, width: 100, height: 100});
    const status = new FakeElement();
    const panel = new FakeElement();
    panel.classList.add('active');
    panel.style.display = 'block';
    const ids = new Map([
        ['IMAGE_LABEL_TEMPLATE', field],
        ['IMAGE_LABEL_TEMPLATE-canvas', canvas],
        ['IMAGE_LABEL_TEMPLATE-rendered', image],
        ['IMAGE_LABEL_TEMPLATE-render-status', status],
        ['COUNTRY_FLAG', flagField],
        ['nav-overlays', panel],
        ['csrf_token', Object.assign(new FakeElement(), {value: 'test-token'})],
        ['IMAGE_LABEL_GROUPS_DISABLED', groupsDisabledField],
        ['COUNTRY_FLAG_X', Object.assign(new FakeElement(), {value: '60'})],
        ['COUNTRY_FLAG_Y', Object.assign(new FakeElement(), {value: '10'})],
        ['LOGO_OVERLAY_X', logoXField],
        ['LOGO_OVERLAY_Y', logoYField],
        ['MOON_OVERLAY__X', new FakeElement()],
        ['MOON_OVERLAY__Y', new FakeElement()],
        ['LIGHTGRAPH_OVERLAY__OFFSET_X', Object.assign(new FakeElement(), {value: '0'})],
        ['LIGHTGRAPH_OVERLAY__Y', Object.assign(new FakeElement(), {value: '10'})],
    ]);
    const timers = new Map();
    let nextTimer = 1;
    const pageResponse = deferred();
    const firstPost = deferred();
    let postCount = 0;
    let statusCheckCount = 0;
    let statusCheckPayload = null;
    let lastPayload = null;
    let failNextPost = false;

    const document = {
        readyState: 'complete',
        getElementById: id => ids.get(id) || null,
        createElement: () => new FakeElement(),
        querySelectorAll: selector => (
            selector === 'input[id], select[id], textarea[id]'
                ? [field, groupsDisabledField, flagField, flagPositionField, logoXField, logoYField,
                    ids.get('LIGHTGRAPH_OVERLAY__OFFSET_X'), ids.get('LIGHTGRAPH_OVERLAY__Y')]
                : []
        ),
        addEventListener() {},
    };
    const window = {
        setTimeout(callback, delay) {
            const id = nextTimer++;
            timers.set(id, {callback, delay});
            return id;
        },
        clearTimeout(id) { timers.delete(id); },
        addEventListener() {},
        location: {hash: ''},
    };
    const fetch = (url, options = {}) => {
        if (url === '/processing') return pageResponse.promise;
        assert.equal(url, '/preview');
        assert.equal(options.method, 'POST');
        assert.equal(options.headers['X-CSRFToken'], 'test-token', 'the server rejects POSTs without the token');
        const requestPayload = JSON.parse(options.body);
        if (requestPayload.FLAG_CACHE_STATUS_ONLY) {
            statusCheckCount += 1;
            statusCheckPayload = requestPayload;
            return Promise.resolve({ok: true, json: async () => ({ready: true})});
        }
        postCount += 1;
        lastPayload = requestPayload;
        if (postCount === 1) return firstPost.promise;
        if (failNextPost) {
            const failure = failNextPost;
            failNextPost = false;
            return Promise.resolve(failure);
        }
        return Promise.resolve({
            ok: true,
            json: async () => ({
                image_b64: 'new-image',
                processing_elapsed_s: 0.2,
                overlay_bounds: {moon: [10, 10, 40, 40], country_flag: [60, 10, 30, 15]},
                label_position_dimensions: [60, 30],
                label_position_image_dimensions: [300, 300],
            }),
        });
    };
    const cameraField = new FakeElement();
    cameraField.name = 'CAMERA_ID';
    cameraField.value = '1';
    cameraField.type = 'hidden';
    class DOMParser {
        parseFromString() {
            return {getElementById: () => ({querySelectorAll: () => [cameraField, field]})};
        }
    }

    const context = {
        document, window, fetch, DOMParser, Event: FakeEvent, AbortController, history: {replaceState() {}},
    };
    vm.runInNewContext(compositionSource, context);
    vm.runInNewContext(tabsSource, context);

    return {
        field, groupsDisabledField, flagField, flagPositionField, canvas, image, status, timers, pageResponse, firstPost,
        get lastPayload() { return lastPayload; },
        get postCount() { return postCount; },
        get statusCheckCount() { return statusCheckCount; },
        get statusCheckPayload() { return statusCheckPayload; },
        failNextPost(response = {ok: false, json: async () => ({message: 'test render failure'})}) {
            failNextPost = response;
        },
        getFieldValue(id) { return ids.get(id)?.value; },
        setFieldValue(id, value) { const target = ids.get(id); if (target) target.value = String(value); },
        runPendingTimer() {
            const entry = [...timers.entries()].at(-1);
            assert.ok(entry, 'Expected a pending debounced preview render');
            timers.delete(entry[0]);
            entry[1].callback();
        },
        runTimerWithDelay(delay) {
            const entry = [...timers.entries()].reverse().find(([, timer]) => timer.delay === delay);
            assert.ok(entry, 'Expected a timer with delay ' + delay);
            timers.delete(entry[0]);
            entry[1].callback();
        },
    };
}



test('a failed refresh keeps the last successful composition preview visible', async () => {
    const page = createPreviewPage();
    page.field.dispatch('input');
    page.pageResponse.resolve({ok: true, text: async () => '<form></form>'});
    await flushPromises();
    page.runPendingTimer();
    await flushPromises();
    page.firstPost.resolve({
        ok: true,
        json: async () => ({
            image_b64: 'last-good-image',
            processing_elapsed_s: 0.1,
            overlay_bounds: {moon: [10, 10, 40, 40]},
            label_position_dimensions: [60, 30],
            label_position_image_dimensions: [300, 300],
        }),
    });
    await flushPromises();
    assert.deepEqual(Array.from(page.image.labelPositionDimensions), [60, 30]);
    assert.deepEqual(Array.from(page.image.labelPositionImageDimensions), [300, 300]);
    assert.equal(page.image.src, 'data:image/jpeg;base64,last-good-image');
    assert.equal(page.image.style.display, 'block');

    page.failNextPost();
    page.field.value += '\nUpdated';
    page.field.dispatch('input');
    page.runPendingTimer();
    await flushPromises();

    assert.equal(page.image.src, 'data:image/jpeg;base64,last-good-image');
    assert.equal(page.image.style.display, 'block');
    assert.match(page.status.textContent, /test render failure/);
});

test('preview failures explain HTML error pages and field validation errors', async () => {
    const page = createPreviewPage();
    page.field.dispatch('input');
    page.pageResponse.resolve({ok: true, text: async () => '<form></form>'});
    await flushPromises();
    page.runPendingTimer();
    await flushPromises();
    page.firstPost.resolve({
        ok: false,
        status: 400,
        json: async () => JSON.parse('<!doctype html>'),
    });
    await flushPromises();
    assert.match(page.status.textContent, /unexpected server response \(HTTP 400\)/);

    page.failNextPost({
        ok: false,
        status: 400,
        json: async () => ({IMAGE_ROTATE_ANGLE: ['Invalid angle'], form_global: ['Please fix the errors above']}),
    });
    page.field.dispatch('input');
    page.runPendingTimer();
    await flushPromises();
    assert.match(page.status.textContent, /IMAGE_ROTATE_ANGLE: Invalid angle$/);
});

test('hiding a text group rerenders the preview with the unsaved selection', async () => {
    const page = createPreviewPage();
    page.pageResponse.resolve({ok: true, text: async () => '<form></form>'});
    page.setFieldValue('IMAGE_LABEL_GROUPS_DISABLED', '1');
    page.groupsDisabledField.dispatch('change');
    page.runPendingTimer();
    await flushPromises();
    assert.equal(page.lastPayload.IMAGE_LABEL_GROUPS_DISABLED, '1');
});

test('dragging an overlay cannot overlap another and shows visual collision feedback', async () => {
    const page = createPreviewPage();
    page.field.dispatch('input');
    page.pageResponse.resolve({ok: true, text: async () => '<form></form>'});
    await flushPromises();
    page.runPendingTimer();
    await flushPromises();
    page.firstPost.resolve({
        ok: true,
        json: async () => ({
            image_b64: 'overlay-image',
            processing_elapsed_s: 0.1,
            overlay_bounds: {moon: [10, 10, 40, 40], country_flag: [60, 10, 30, 15]},
        }),
    });
    await flushPromises();
    page.image.dispatch('load');

    const moonHandle = page.canvas.children.find(child => child.textContent === 'Moon');
    assert.ok(moonHandle, 'Expected a draggable Moon handle');

    moonHandle.dispatch('pointerdown', {clientX: 10, clientY: 10});
    moonHandle.dispatch('pointermove', {clientX: 60, clientY: 10});
    assert.equal(moonHandle.classList.contains('is-colliding'), true, 'Collision state should be exposed as a class');
    moonHandle.dispatch('pointerup', {clientX: 60, clientY: 10});
    assert.equal(moonHandle.classList.contains('is-colliding'), true, 'Collision feedback remains visible briefly after resolving the drop');
    page.runTimerWithDelay(350);
    assert.equal(moonHandle.classList.contains('is-colliding'), false, 'Collision feedback class should be removed');

    const moonX = Number(page.getFieldValue('MOON_OVERLAY__X'));
    const moonY = Number(page.getFieldValue('MOON_OVERLAY__Y'));
    assert.equal(moonX, 60);
    assert.ok(moonY >= 29, 'Moon should snap below the flag rather than overlap it');
    assert.equal(Number(page.getFieldValue('COUNTRY_FLAG_X')), 60);
    assert.equal(Number(page.getFieldValue('COUNTRY_FLAG_Y')), 10);
});


test('dropping an overlay on another element moves it to the nearest free position', async () => {
    const page = createPreviewPage();
    page.field.dispatch('input');
    page.pageResponse.resolve({ok: true, text: async () => '<form></form>'});
    await flushPromises();
    page.runPendingTimer();
    await flushPromises();
    page.firstPost.resolve({
        ok: true,
        json: async () => ({
            image_b64: 'collision-image',
            processing_elapsed_s: 0.1,
            overlay_bounds: {moon: [10, 10, 40, 40], country_flag: [60, 10, 30, 15]},
        }),
    });
    await flushPromises();
    page.image.dispatch('load');

    const moonHandle = page.canvas.children.find(child => child.textContent === 'Moon');
    assert.ok(moonHandle, 'Expected a draggable Moon handle');
    moonHandle.dispatch('pointerdown', {clientX: 10, clientY: 10});
    moonHandle.dispatch('pointermove', {clientX: 60, clientY: 10});
    moonHandle.dispatch('pointerup', {clientX: 60, clientY: 10});

    const moonX = Number(page.getFieldValue('MOON_OVERLAY__X'));
    const moonY = Number(page.getFieldValue('MOON_OVERLAY__Y'));
    assert.equal(moonX, 60);
    assert.ok(moonY >= 29, 'Moon should move below the flag with clearance');
    assert.equal(Number(page.getFieldValue('COUNTRY_FLAG_X')), 60);
    assert.equal(Number(page.getFieldValue('COUNTRY_FLAG_Y')), 10);
});

test('dragging an overlay clamps it to the image edges without moving other overlays', async () => {
    const page = createPreviewPage();
    page.setFieldValue('COUNTRY_FLAG_X', 50);
    page.setFieldValue('COUNTRY_FLAG_Y', 50);
    page.field.dispatch('input');
    page.pageResponse.resolve({ok: true, text: async () => '<form></form>'});
    await flushPromises();
    page.runPendingTimer();
    await flushPromises();
    page.firstPost.resolve({
        ok: true,
        json: async () => ({
            image_b64: 'edge-image',
            processing_elapsed_s: 0.1,
            overlay_bounds: {moon: [10, 10, 40, 40], country_flag: [50, 50, 30, 15]},
        }),
    });
    await flushPromises();
    page.image.dispatch('load');

    const moonHandle = page.canvas.children.find(child => child.textContent === 'Moon');
    assert.ok(moonHandle, 'Expected a draggable Moon handle');
    moonHandle.dispatch('pointerdown', {clientX: 10, clientY: 10});
    moonHandle.dispatch('pointermove', {clientX: 200, clientY: 200});
    moonHandle.dispatch('pointerup', {clientX: 200, clientY: 200});

    assert.ok(Number(page.getFieldValue('MOON_OVERLAY__X')) <= 6);
    assert.equal(Number(page.getFieldValue('MOON_OVERLAY__Y')), 60);
    assert.equal(Number(page.getFieldValue('COUNTRY_FLAG_X')), 50);
    assert.equal(Number(page.getFieldValue('COUNTRY_FLAG_Y')), 50);
});

test('composition overlays can be repositioned with the keyboard without moving others', async () => {
    const page = createPreviewPage();
    page.field.dispatch('input');
    page.pageResponse.resolve({ok: true, text: async () => '<form></form>'});
    await flushPromises();
    page.runPendingTimer();
    await flushPromises();
    page.firstPost.resolve({
        ok: true,
        json: async () => ({
            image_b64: 'overlay-image',
            processing_elapsed_s: 0.1,
            overlay_bounds: {moon: [10, 10, 40, 40], country_flag: [60, 10, 30, 15]},
        }),
    });
    await flushPromises();
    page.image.dispatch('load');

    const moonHandle = page.canvas.children.find(child => child.textContent === 'Moon');
    assert.ok(moonHandle, 'Expected a keyboard-operable Moon handle');
    for (let i = 0; i < 5; i++) {
        moonHandle.dispatch('keydown', {key: 'ArrowRight', shiftKey: true});
    }

    // The requested rightward move would overlap the flag. The editor
    // instead places the Moon below it while leaving the flag untouched.
    assert.equal(Number(page.getFieldValue('MOON_OVERLAY__X')), 49);
    assert.equal(Number(page.getFieldValue('MOON_OVERLAY__Y')), 29);
    assert.equal(Number(page.getFieldValue('COUNTRY_FLAG_X')), 60);
    assert.equal(Number(page.getFieldValue('COUNTRY_FLAG_Y')), 10);
    assert.match(page.status.textContent, /production renderer/i);
    assert.equal(moonHandle.getAttribute('aria-keyshortcuts'), 'ArrowLeft ArrowRight ArrowUp ArrowDown');
});

test('preview skips a render when effective settings have not changed', async () => {
    const page = createPreviewPage();
    page.field.dispatch('input');
    page.pageResponse.resolve({ok: true, text: async () => '<form></form>'});
    await flushPromises();
    page.runPendingTimer();
    await flushPromises();
    page.firstPost.resolve({
        ok: true,
        json: async () => ({
            image_b64: 'same-image',
            processing_elapsed_s: 0.1,
            country_flag_pending: false,
        }),
    });
    await flushPromises();

    page.field.dispatch('input');
    page.runPendingTimer();
    await flushPromises();

    assert.equal(page.postCount, 1);
    assert.match(page.status.textContent, /up to date/);
});

test('preview retries automatically while an unsaved country flag is being prepared', async () => {
    const page = createPreviewPage();
    page.field.dispatch('input');
    page.pageResponse.resolve({ok: true, text: async () => '<form></form>'});
    await flushPromises();
    page.runPendingTimer();
    await flushPromises();
    page.firstPost.resolve({
        ok: true,
        json: async () => ({
            image_b64: 'preview-without-flag',
            processing_elapsed_s: 0.1,
            country_flag_pending: true,
        }),
    });
    await flushPromises();

    assert.match(page.status.textContent, /Preparing AU flag/);
    page.runPendingTimer();
    await flushPromises(20);

    assert.equal(page.statusCheckCount, 1);
    assert.equal(page.statusCheckPayload.CAMERA_ID, '1');
    assert.equal(page.statusCheckPayload.COUNTRY_FLAG, 'AU');
    assert.equal(page.postCount, 2);
    assert.equal(page.image.src, 'data:image/jpeg;base64,new-image');
    assert.doesNotMatch(page.status.textContent, /Preparing AU flag/);
});

test('preview discards stale defaults and stale image responses after configuration edits', async () => {
    const page = createPreviewPage();

    // The initial render is waiting for the processing defaults. An edit must
    // invalidate it before it can submit an obsolete payload.
    page.field.dispatch('input');
    page.pageResponse.resolve({
        ok: true,
        text: async () => '<form></form>',
    });
    await flushPromises();
    assert.equal(page.postCount, 0);

    // The debounced render starts, then another edit occurs while its POST is
    // in flight. Its response must not replace the current preview.
    page.runPendingTimer();
    await flushPromises();
    assert.equal(page.postCount, 1);
    assert.equal(page.lastPayload.COUNTRY_FLAG, 'AU');
    assert.equal(page.lastPayload.COUNTRY_FLAG_POSITION, 'top-right');
    page.field.dispatch('input');
    page.firstPost.resolve({
        ok: true,
        json: async () => ({image_b64: 'stale-image', processing_elapsed_s: 0.1}),
    });
    await flushPromises();
    assert.equal(page.image.src, undefined);

    // The latest debounced render is allowed to update the image.
    page.runPendingTimer();
    await flushPromises();
    assert.equal(page.postCount, 2);
    assert.equal(page.image.src, 'data:image/jpeg;base64,new-image');
    assert.match(page.status.textContent, /production renderer/);
});


test('preview rerenders after an edit whose debounce fires during an active request', async () => {
    const page = createPreviewPage();
    page.field.dispatch('input');
    page.pageResponse.resolve({ok: true, text: async () => '<form></form>'});
    await flushPromises();
    page.runPendingTimer();
    await flushPromises();
    assert.equal(page.postCount, 1);

    // The debounce fires while the first POST is still active. The pending
    // rerender must survive until that request settles.
    page.field.dispatch('input');
    page.runPendingTimer();
    page.firstPost.resolve({
        ok: true,
        json: async () => ({image_b64: 'stale-image', processing_elapsed_s: 0.1}),
    });
    // The stale response settles, its finally block starts the queued render,
    // and that render must complete both fetch and response parsing before the
    // preview assertion is made.
    await flushPromises(20);

    assert.equal(page.postCount, 2);
    assert.equal(page.image.src, 'data:image/jpeg;base64,new-image');
});

test('rendered legacy text groups get independent handles and update only their own #xy directive', async () => {
    const page = createPreviewPage();
    page.field.value = '#xy:15,15 Exposure label\n#anchor:la\nExposure\n#xy:-15,15 Right group label\n#anchor:ra\nDatetime\n#xy:30,30 Third group label\nThird group';
    page.field.dispatch('input');
    page.pageResponse.resolve({ok: true, text: async () => '<form></form>'});
    await flushPromises();
    page.runPendingTimer();
    await flushPromises();
    page.firstPost.resolve({
        ok: true,
        json: async () => ({
            image_b64: 'overlay-image',
            processing_elapsed_s: 0.1,
            overlay_bounds: {
                moon: [10, 10, 20, 20],
                country_flag: [70, 10, 20, 10],
                label_groups: {
                    text_1: [10, 10, 30, 12],
                    text_2: [60, 10, 30, 12],
                    text_3: [20, 40, 30, 12],
                },
            },
        }),
    });
    await flushPromises();
    page.image.dispatch('load');

    const firstGroup = page.canvas.children.find(child => child.textContent === 'Exposure label: Exposure');
    const secondGroup = page.canvas.children.find(child => child.textContent === 'Right group label: Datetime');
    const thirdGroup = page.canvas.children.find(child => child.textContent === 'Third group label: Third group');
    assert.ok(firstGroup, 'Expected first text group handle');
    assert.ok(secondGroup, 'Expected second text group handle');
    assert.ok(thirdGroup, 'Expected third text group handle');
    assert.deepEqual(
        [firstGroup, secondGroup, thirdGroup].map(handle => handle.getAttribute('data-text-group-color')),
        ['0', '1', '2'],
    );

    secondGroup.dispatch('pointerdown', {clientX: 60, clientY: 10});
    secondGroup.dispatch('pointermove', {clientX: 80, clientY: 20});
    secondGroup.dispatch('pointerup', {clientX: 80, clientY: 20});

    const updatedTemplateLines = page.field.value.split('\n');
    assert.equal(updatedTemplateLines[0], '#xy:15,15 Exposure label', 'The first group must remain unchanged');
    assert.notEqual(updatedTemplateLines[3], '#xy:-15,15 Right group label', 'The dragged group coordinates must change');
    assert.match(updatedTemplateLines[3], /^#xy:-?\d+,-?\d+ Right group label$/, 'The existing descriptive suffix must be preserved');
    assert.equal(updatedTemplateLines[6], '#xy:30,30 Third group label', 'The third group must remain unchanged');
});

test('logo handle moves the visible PNG bounds and updates only logo offsets', async () => {
    const page = createPreviewPage();
    page.field.dispatch('input');
    page.pageResponse.resolve({ok: true, text: async () => '<form></form>'});
    await flushPromises();
    page.runPendingTimer();
    await flushPromises();
    page.firstPost.resolve({
        ok: true,
        json: async () => ({
            image_b64: 'logo-image',
            processing_elapsed_s: 0.1,
            overlay_bounds: {logo: [20, 30, 15, 10]},
        }),
    });
    await flushPromises();
    page.image.dispatch('load');

    const logoHandle = page.canvas.children.find(child => child.textContent === 'Logo');
    assert.ok(logoHandle, 'Expected a draggable Logo handle');

    logoHandle.dispatch('pointerdown', {clientX: 20, clientY: 30});
    logoHandle.dispatch('pointermove', {clientX: 45, clientY: 50});
    logoHandle.dispatch('pointerup', {clientX: 45, clientY: 50});

    assert.equal(Number(page.getFieldValue('LOGO_OVERLAY_X')), 25);
    assert.equal(Number(page.getFieldValue('LOGO_OVERLAY_Y')), 20);
    assert.equal(page.getFieldValue('COUNTRY_FLAG_X'), '60');
    assert.equal(page.getFieldValue('COUNTRY_FLAG_Y'), '10');
});

test('flag handle moves independently and preserves the logo coordinates', async () => {
    const page = createPreviewPage();
    const logoX = page.getFieldValue('LOGO_OVERLAY_X');
    const logoY = page.getFieldValue('LOGO_OVERLAY_Y');
    page.field.dispatch('input');
    page.pageResponse.resolve({ok: true, text: async () => '<form></form>'});
    await flushPromises();
    page.runPendingTimer();
    await flushPromises();
    page.firstPost.resolve({
        ok: true,
        json: async () => ({
            image_b64: 'independent-flag-image',
            processing_elapsed_s: 0.1,
            overlay_bounds: {
                country_flag: [60, 10, 30, 15],
                logo: [20, 30, 15, 10],
            },
        }),
    });
    await flushPromises();
    page.image.dispatch('load');

    const flagHandle = page.canvas.children.find(child => child.textContent === 'Flag');
    assert.ok(flagHandle, 'Expected a draggable Flag handle');

    flagHandle.dispatch('pointerdown', {clientX: 60, clientY: 10});
    flagHandle.dispatch('pointermove', {clientX: 75, clientY: 25});
    flagHandle.dispatch('pointerup', {clientX: 75, clientY: 25});

    assert.equal(Number(page.getFieldValue('COUNTRY_FLAG_X')), 70);
    assert.equal(Number(page.getFieldValue('COUNTRY_FLAG_Y')), 25);
    assert.equal(page.getFieldValue('LOGO_OVERLAY_X'), logoX);
    assert.equal(page.getFieldValue('LOGO_OVERLAY_Y'), logoY);
});


test('Moon dragging preserves negative right- and bottom-relative offsets', async () => {
    const page = createPreviewPage();
    page.setFieldValue('MOON_OVERLAY__X', -30);
    page.setFieldValue('MOON_OVERLAY__Y', -40);
    page.field.dispatch('input');
    page.pageResponse.resolve({ok: true, text: async () => '<form></form>'});
    await flushPromises();
    page.runPendingTimer();
    await flushPromises();
    page.firstPost.resolve({
        ok: true,
        json: async () => ({
            image_b64: 'negative-moon-offsets',
            processing_elapsed_s: 0.1,
            overlay_bounds: {moon: [50, 40, 20, 20]},
        }),
    });
    await flushPromises();
    page.image.dispatch('load');

    const moonHandle = page.canvas.children.find(child => child.textContent === 'Moon');
    assert.ok(moonHandle, 'Expected a draggable Moon handle');
    moonHandle.dispatch('pointerdown', {clientX: 50, clientY: 40, timeStamp: 0});
    moonHandle.dispatch('pointermove', {clientX: 60, clientY: 50, timeStamp: 100});
    moonHandle.dispatch('pointerup', {clientX: 60, clientY: 50, timeStamp: 110});

    assert.equal(Number(page.getFieldValue('MOON_OVERLAY__X')), -40);
    assert.equal(Number(page.getFieldValue('MOON_OVERLAY__Y')), -50);
});

async function renderPreviewBounds(page, overlayBounds) {
    page.field.dispatch('input');
    page.pageResponse.resolve({ok: true, text: async () => '<form></form>'});
    await flushPromises();
    page.runPendingTimer();
    await flushPromises();
    page.firstPost.resolve({
        ok: true,
        json: async () => ({image_b64: 'overlay-image', processing_elapsed_s: 0.1, overlay_bounds: overlayBounds}),
    });
    await flushPromises();
    page.image.dispatch('load');
    return label => page.canvas.children.find(child => child.textContent.startsWith(label));
}

test('a quick release leaves the overlay where it was dropped', async () => {
    const page = createPreviewPage();
    const findHandle = await renderPreviewBounds(page, {moon: [10, 10, 40, 40]});
    const moon = findHandle('Moon');
    moon.dispatch('pointerdown', {clientX: 10, clientY: 10, timeStamp: 0});
    moon.dispatch('pointermove', {clientX: 20, clientY: 15, timeStamp: 10});
    moon.dispatch('pointerup', {clientX: 20, clientY: 15, timeStamp: 15});

    assert.equal(page.getFieldValue('MOON_OVERLAY__X'), '20');
    assert.equal(page.getFieldValue('MOON_OVERLAY__Y'), '15');
});

test('an overlay stays where it was dropped when another covers the whole image', async () => {
    const page = createPreviewPage();
    const findHandle = await renderPreviewBounds(page, {moon: [10, 10, 40, 40], image_overlay: [0, 0, 100, 100]});
    const moon = findHandle('Moon');
    moon.dispatch('pointerdown', {clientX: 10, clientY: 10});
    moon.dispatch('pointermove', {clientX: 30, clientY: 25});
    moon.dispatch('pointerup', {clientX: 30, clientY: 25});

    assert.equal(page.getFieldValue('MOON_OVERLAY__X'), '30');
    assert.equal(page.getFieldValue('MOON_OVERLAY__Y'), '25');
    // The smaller item must stay reachable above the full-frame one.
    assert.ok(Number(moon.style.zIndex) > Number(findHandle('Image overlay').style.zIndex));
});

test('clicking an overlay that touches its neighbour does not move it', async () => {
    const page = createPreviewPage();
    page.setFieldValue('MOON_OVERLAY__X', 'unchanged');
    const findHandle = await renderPreviewBounds(page, {moon: [10, 10, 40, 40], country_flag: [50, 10, 30, 15]});
    findHandle('Moon').dispatch('pointerdown', {clientX: 10, clientY: 10});
    findHandle('Moon').dispatch('pointerup', {clientX: 10, clientY: 10});

    assert.equal(page.getFieldValue('MOON_OVERLAY__X'), 'unchanged');
});

test('text dragged to an image edge keeps the edge its coordinates are measured from', async () => {
    const page = createPreviewPage();
    page.field.value = '#xy:-5,15\nRight\n#xy:3,2\nLeft';
    const findHandle = await renderPreviewBounds(page, {label_groups: {text_1: [70, 40, 20, 10], text_2: [10, 70, 20, 10]}});
    const right = findHandle('Upper right');
    right.dispatch('pointerdown', {clientX: 75, clientY: 45});
    right.dispatch('pointermove', {clientX: 99, clientY: 45});
    right.dispatch('pointerup', {clientX: 99, clientY: 45});
    const left = findHandle('Upper left');
    left.dispatch('pointerdown', {clientX: 15, clientY: 75});
    left.dispatch('pointermove', {clientX: 0, clientY: 75});
    left.dispatch('pointerup', {clientX: 0, clientY: 75});

    assert.equal(page.field.value, '#xy:-1,15\nRight\n#xy:0,2\nLeft');
});

test('the Lightgraph handle uses production bounds and updates its existing X/Y settings', async () => {
    const page = createPreviewPage();
    page.field.dispatch('input');
    page.pageResponse.resolve({ok: true, text: async () => '<form></form>'});
    await flushPromises();
    page.runPendingTimer();
    await flushPromises();
    page.firstPost.resolve({
        ok: true,
        json: async () => ({
            image_b64: 'production-chart-image',
            processing_elapsed_s: 0.1,
            overlay_bounds: {lightgraph: [40, 40, 20, 20]},
        }),
    });
    await flushPromises();
    page.image.dispatch('load');

    const chartHandle = page.canvas.children.find(child => child.textContent === 'Lightgraph');
    assert.ok(chartHandle, 'Expected a draggable Lightgraph handle');
    chartHandle.dispatch('pointerdown', {clientX: 40, clientY: 40, timeStamp: 0});
    chartHandle.dispatch('pointermove', {clientX: 50, clientY: 55, timeStamp: 100});
    chartHandle.dispatch('pointerup', {clientX: 50, clientY: 55, timeStamp: 110});

    assert.equal(Number(page.getFieldValue('LIGHTGRAPH_OVERLAY__OFFSET_X')), 10);
    assert.equal(Number(page.getFieldValue('LIGHTGRAPH_OVERLAY__Y')), 55);
});


test('Lightgraph dragging preserves a negative bottom-relative Y setting', async () => {
    const page = createPreviewPage();
    page.setFieldValue('LIGHTGRAPH_OVERLAY__Y', -10);
    page.field.dispatch('input');
    page.pageResponse.resolve({ok: true, text: async () => '<form></form>'});
    await flushPromises();
    page.runPendingTimer();
    await flushPromises();
    page.firstPost.resolve({
        ok: true,
        json: async () => ({
            image_b64: 'bottom-relative-chart',
            processing_elapsed_s: 0.1,
            overlay_bounds: {lightgraph: [40, 80, 20, 20]},
        }),
    });
    await flushPromises();
    page.image.dispatch('load');

    const chartHandle = page.canvas.children.find(child => child.textContent === 'Lightgraph');
    assert.ok(chartHandle, 'Expected a draggable Lightgraph handle');
    chartHandle.dispatch('pointerdown', {clientX: 40, clientY: 80, timeStamp: 0});
    chartHandle.dispatch('pointermove', {clientX: 40, clientY: 70, timeStamp: 100});
    chartHandle.dispatch('pointerup', {clientX: 40, clientY: 70, timeStamp: 110});

    assert.equal(Number(page.getFieldValue('LIGHTGRAPH_OVERLAY__Y')), -30);
});


test('Lightgraph can be moved repeatedly from a bottom-clamped rendered position', async () => {
    const page = createPreviewPage();
    page.setFieldValue('LIGHTGRAPH_OVERLAY__Y', -20);
    page.field.dispatch('input');
    page.pageResponse.resolve({ok: true, text: async () => '<form></form>'});
    await flushPromises();
    page.runPendingTimer();
    await flushPromises();
    page.firstPost.resolve({
        ok: true,
        json: async () => ({
            image_b64: 'clamped-chart',
            processing_elapsed_s: 0.1,
            overlay_bounds: {lightgraph: [0, 80, 100, 20]},
        }),
    });
    await flushPromises();
    page.image.dispatch('load');

    const chartHandle = page.canvas.children.find(child => child.textContent === 'Lightgraph');
    assert.ok(chartHandle, 'Expected a draggable Lightgraph handle');
    chartHandle.dispatch('pointerdown', {clientX: 0, clientY: 80, timeStamp: 0});
    chartHandle.dispatch('pointermove', {clientX: 0, clientY: 70, timeStamp: 100});
    chartHandle.dispatch('pointerup', {clientX: 0, clientY: 70, timeStamp: 110});
    assert.equal(Number(page.getFieldValue('LIGHTGRAPH_OVERLAY__Y')), -30);

    chartHandle.dispatch('keydown', {key: 'ArrowDown'});
    assert.equal(Number(page.getFieldValue('LIGHTGRAPH_OVERLAY__Y')), -29);
});

test('collision checks include another overlay while its drag is still active', async () => {
    const page = createPreviewPage();
    page.field.dispatch('input');
    page.pageResponse.resolve({ok: true, text: async () => '<form></form>'});
    await flushPromises();
    page.runPendingTimer();
    await flushPromises();
    page.firstPost.resolve({
        ok: true,
        json: async () => ({
            image_b64: 'concurrent-overlay-image',
            processing_elapsed_s: 0.1,
            overlay_bounds: {
                moon: [0, 0, 20, 20],
                country_flag: [80, 0, 10, 10],
            },
        }),
    });
    await flushPromises();
    page.image.dispatch('load');

    const moonHandle = page.canvas.children.find(child => child.textContent === 'Moon');
    const flagHandle = page.canvas.children.find(child => child.textContent === 'Flag');
    assert.ok(moonHandle, 'Expected a draggable Moon handle');
    assert.ok(flagHandle, 'Expected a draggable Flag handle');

    // Keep the Moon drag active at its new position while starting the Flag drag.
    moonHandle.dispatch('pointerdown', {pointerId: 1, clientX: 0, clientY: 0, timeStamp: 0});
    moonHandle.dispatch('pointermove', {pointerId: 1, clientX: 40, clientY: 0, timeStamp: 100});

    flagHandle.dispatch('pointerdown', {pointerId: 2, clientX: 80, clientY: 0, timeStamp: 110});
    flagHandle.dispatch('pointermove', {pointerId: 2, clientX: 40, clientY: 0, timeStamp: 120});

    assert.equal(
        flagHandle.classList.contains('is-colliding'),
        true,
        'The Flag must detect the Moon at its live dragged position',
    );
});

test('overlay dragging avoids collisions with the Lightgraph footprint', async () => {
    const page = createPreviewPage();
    page.field.dispatch('input');
    page.pageResponse.resolve({ok: true, text: async () => '<form></form>'});
    await flushPromises();
    page.runPendingTimer();
    await flushPromises();
    page.firstPost.resolve({
        ok: true,
        json: async () => ({
            image_b64: 'overlap-image',
            processing_elapsed_s: 0.1,
            overlay_bounds: {moon: [0, 0, 20, 20], lightgraph: [40, 40, 20, 20]},
        }),
    });
    await flushPromises();
    page.image.dispatch('load');

    const moonHandle = page.canvas.children.find(child => child.textContent === 'Moon');
    assert.ok(moonHandle, 'Expected a draggable Moon handle');
    moonHandle.dispatch('pointerdown', {clientX: 0, clientY: 0, timeStamp: 0});
    moonHandle.dispatch('pointermove', {clientX: 50, clientY: 50, timeStamp: 100});
    moonHandle.dispatch('pointerup', {clientX: 50, clientY: 50, timeStamp: 110});

    const moonX = Number(page.getFieldValue('MOON_OVERLAY__X'));
    const moonY = Number(page.getFieldValue('MOON_OVERLAY__Y'));
    assert.ok(moonX >= 64 || moonY >= 64 || moonX + 20 <= 36 || moonY + 20 <= 36,
        'Moon must settle outside the Lightgraph bounds with clearance');
});




test('free-position label snaps away from a collision and gives visual feedback', () => {
    const {field, canvas, guide, renderedImage, runTimerWithDelay} = createLabelPage('#position:bottom-left\nWeather');
    renderedImage.findNearestCompositionPosition = (key, rect) => {
        assert.equal(key, 'label_position');
        assert.equal(rect.width, 30);
        assert.equal(rect.height, 30);
        return {...rect, x: 150, y: 90};
    };

    canvas.dispatch('pointerdown', {pointerId: 11, clientX: 120, clientY: 120});
    canvas.dispatch('pointerup', {pointerId: 11, clientX: 120, clientY: 120});

    assert.equal(field.value, '#position:556,333\nWeather');
    assert.equal(guide.classList.contains('is-colliding'), true);
    runTimerWithDelay(350);
    assert.equal(guide.classList.contains('is-colliding'), false);
});


// -----------------------------------------------------------------------------
// Text-group visibility controls
// -----------------------------------------------------------------------------

function createLabelGroupVisibilityControls(template, disabled = '') {
    const sourceStart = controlsSource.indexOf('        // Expose each existing # xy text block as an independent visibility switch.');
    const sourceEnd = controlsSource.indexOf('        // Uploads are validated server-side;', sourceStart);
    assert.ok(sourceStart >= 0 && sourceEnd > sourceStart, 'Expected production visibility-control code');

    class GroupElement extends FakeElement {
        constructor(tagName = 'div') {
            super();
            this.tagName = tagName;
            this.dataset = {};
            this.parentNode = null;
        }
        appendChild(child) {
            child.parentNode = this;
            this.children.push(child);
            return child;
        }
        insertAdjacentElement(position, child) {
            child.parentNode = this;
            this.children.push(child);
            return child;
        }
        querySelectorAll(selector) {
            return selector === '[data-label-group-control]'
                ? this.children.filter(child => child.dataset.labelGroupControl)
                : [];
        }
        remove() {
            if (this.parentNode) {
                this.parentNode.children = this.parentNode.children.filter(child => child !== this);
            }
        }
    }

    const templateField = new GroupElement('textarea');
    templateField.value = template;
    const disabledField = new GroupElement('input');
    disabledField.value = disabled;
    const previewControls = new GroupElement('div');
    const renderedImage = new GroupElement('img');
    const form = {
        querySelector(selector) {
            if (selector === '[name="IMAGE_LABEL_TEMPLATE"]') return templateField;
            if (selector === '[name="IMAGE_LABEL_GROUPS_DISABLED"]') return disabledField;
            return null;
        },
    };
    const document = {createElement: tagName => new GroupElement(tagName)};
    const window = {};
    const groupHelpersStart = compositionSource.indexOf('    const TEXT_GROUP_COLOR_COUNT');
    const groupHelpersEnd = compositionSource.indexOf('    function initCompositionPreview()', groupHelpersStart);
    assert.ok(groupHelpersStart >= 0 && groupHelpersEnd > groupHelpersStart, 'Expected shared text-group mapping');
    vm.runInNewContext(compositionSource.slice(groupHelpersStart, groupHelpersEnd), {window});
    vm.runInNewContext(controlsSource.slice(sourceStart, sourceEnd), {
        document, form, previewControls, renderedImage, Event: FakeEvent, window,
    });

    const panel = previewControls.children[0];
    const controls = () => panel.children.filter(child => child.dataset.labelGroupControl);
    const checkboxes = () => controls().map(label => label.children[1]);
    return {disabledField, controls, checkboxes, renderedImage, templateField};
}

test('text-group visibility saves numeric renderer IDs for templates beginning with #xy', () => {
    const page = createLabelGroupVisibilityControls('# size:30\n# xy:15,15\nFirst\n# xy:-15,15\nSecond');
    assert.deepEqual(page.controls().map(label => label.children[0].textContent), ['Upper left: First', 'Upper right: Second']);

    page.checkboxes()[0].checked = false;
    page.checkboxes()[0].dispatch('change');
    assert.equal(page.disabledField.value, '0', 'first template group is ID 0');

    page.checkboxes()[1].checked = false;
    page.checkboxes()[1].dispatch('change');
    assert.equal(page.disabledField.value, '0,1');
});

test('text groups get descriptive unique names and the color of their preview box', () => {
    const page = createLabelGroupVisibilityControls([
        'Site {location}',
        '# xy:-15,15 (Upper Right)', '# color:150,0,0', '{timestamp:%Y.%m.%d}', 'Lat {latitude:+0.0f}', 'ISS {iss_up:s}', 'Hubble {hst_up:s}',
        '# xy:-15,-210 (Planet altitudes) [Use -15,-420 for size 60]', 'Mercury {mercury_alt:0.0f}',
        '# xy:15,-120', '{sensor_user_10:0.1f}',
        '# xy:15,-60', '{sensor_user_10:0.1f}',
    ].join('\n'));
    const names = () => page.controls().map(label => label.children[0].textContent);
    assert.deepEqual(names(), [
        'Unpositioned text: Site',
        'Upper right: Date & time, Lat, ISS +1 more',
        'Planet altitudes: Mercury',
        'Lower left: Sensor user 10',
        'Lower left: Sensor user 10 (2)',
    ]);
    // Unpositioned text has no preview box, so positioned groups start the palette.
    assert.deepEqual(page.controls().map(label => label.getAttribute('data-text-group-color')), [null, '0', '1', '2', '3']);
    assert.equal(page.checkboxes()[2].getAttribute('aria-label'), 'Show Planet altitudes: Mercury');

    // Dragging left changes the coordinates but not the "(Upper Right)" comment.
    page.renderedImage.naturalWidth = 1000;
    page.renderedImage.naturalHeight = 800;
    page.templateField.value = page.templateField.value.replace('xy:-15,15', 'xy:-900,15');
    page.templateField.dispatch('input');
    assert.match(names()[1], /^Upper left: Date & time/);
});

test('text-group visibility adds a preamble only when it contains visible label text', () => {
    const visiblePreamble = createLabelGroupVisibilityControls('Preamble\n# size:30\n# xy:15,15\nPositioned');
    assert.equal(visiblePreamble.controls().length, 2);
    visiblePreamble.checkboxes()[0].checked = false;
    visiblePreamble.checkboxes()[0].dispatch('change');
    assert.equal(visiblePreamble.disabledField.value, '0');

    const directivesOnly = createLabelGroupVisibilityControls('# size:30\n# color:1,2,3\n# xy:15,15\nPositioned');
    assert.equal(directivesOnly.controls().length, 1);
    directivesOnly.checkboxes()[0].checked = false;
    directivesOnly.checkboxes()[0].dispatch('change');
    assert.equal(directivesOnly.disabledField.value, '0');
});

test('text-group visibility preserves the single unpositioned group and existing numeric selections', () => {
    const page = createLabelGroupVisibilityControls('Unpositioned label', '0');
    assert.equal(page.checkboxes().length, 1);
    assert.equal(page.checkboxes()[0].checked, false);
    page.checkboxes()[0].checked = true;
    page.checkboxes()[0].dispatch('change');
    assert.equal(page.disabledField.value, '');
});

// -----------------------------------------------------------------------------
// Separate fields for each text group
// -----------------------------------------------------------------------------

const FOUR_GROUPS = [
    '# size:30', '# xy:-15,15 (Upper Right)', '# anchor:ra', '# color:150,0,0', 'Date',
    '# xy:-15,-240 (Lower Right) [Use -15,-450 for size 60]', 'Sun',
    '# xy:15,-120 (Lower Left)', '# anchor:la', 'Stars',
    '# xy:15,15 (Upper Left)', '# color:0,150,0', 'Exposure',
].join('\n');

function createTextGroupFields(template, disabled = '') {
    const document = {activeElement: null, createElement: () => new FieldElement()};
    class FieldElement extends FakeElement {
        replaceChildren(...children) { this.children = children; }
        focus() {
            const previous = document.activeElement;
            document.activeElement = this;
            if (previous && previous !== this) previous.dispatch('blur');
        }
        blur() {
            document.activeElement = null;
            this.dispatch('blur');
        }
        enter(value) {
            this.focus();
            this.value = value;
            this.dispatch('input');
        }
    }
    const ids = {
        'IMAGE_LABEL_TEMPLATE-groups': new FieldElement(),
        'IMAGE_LABEL_TEMPLATE-add-group': new FieldElement(),
        'IMAGE_LABEL_TEMPLATE-full': Object.assign(new FieldElement(), {open: true}),
        TEXT_PROPERTIES__PIL_FONT_SIZE: Object.assign(new FieldElement(), {value: '24'}),
        TEXT_PROPERTIES__FONT_COLOR: Object.assign(new FieldElement(), {value: '200, 200, 200'}),
    };
    document.getElementById = id => ids[id] || null;
    const templateField = Object.assign(new FieldElement(), {value: template});
    const disabledField = Object.assign(new FieldElement(), {value: disabled});
    const window = {};
    vm.runInNewContext(textGroupSource, {window});
    const start = controlsSource.indexOf('    function initTextGroupFields(');
    const end = controlsSource.indexOf('    function init() {', start);
    assert.ok(start >= 0 && end > start, 'Expected production text-group fields');
    vm.runInNewContext(
        controlsSource.slice(start, end) + '\ninitTextGroupFields(templateField, disabledField, renderedImage);',
        {document, window, Event: FakeEvent, templateField, disabledField, renderedImage: new FieldElement()},
    );
    const cards = () => ids['IMAGE_LABEL_TEMPLATE-groups'].children.map(root => {
        const [header, settings, text] = root.children.length === 3 ? root.children : [root.children[0], null, root.children[1]];
        const [name, x, y] = settings ? settings.children.map(label => label.children[1]) : [];
        return {root, heading: header.children[0].textContent, remove: header.children[1], name, x, y, text};
    });
    return {templateField, disabledField, cards, ids, groups: window.IndiAllSkyTextGroups};
}

// The style each text line is drawn with, following the renderer's carry-over rules.
function drawnStyles(template) {
    const style = {size: 'size:24', anchor: 'anchor:la', color: 'color:200,200,200'};
    const drawn = {};
    for (const line of template.split('\n')) {
        if (!line.startsWith('#')) {
            drawn[line] = Object.values(style).join(' ');
            continue;
        }
        for (const name of Object.keys(style)) {
            const match = new RegExp(name + ':[\\w,]+').exec(line);
            if (match) style[name] = match[0];
        }
    }
    return drawn;
}

test('each text group gets its own name, position and text fields', () => {
    const {cards, templateField, ids} = createTextGroupFields(FOUR_GROUPS);

    assert.deepEqual(cards().map(card => card.heading), [
        'Upper right: Date', 'Lower right: Sun', 'Lower left: Stars', 'Upper left: Exposure',
    ]);
    assert.deepEqual(cards().map(card => card.root.getAttribute('data-text-group-color')), ['0', '1', '2', '3']);
    assert.deepEqual(cards().map(card => [card.x.value, card.y.value].join()), ['-15,15', '-15,-240', '15,-120', '15,15']);
    // Directives above the first #xy line belong to the first group.
    assert.equal(cards()[0].text.value, '# size:30\n# anchor:ra\n# color:150,0,0\nDate');
    assert.equal(cards()[1].text.value, 'Sun');
    assert.equal(templateField.value, FOUR_GROUPS, 'opening the editor must not change the template');
    assert.equal(ids['IMAGE_LABEL_TEMPLATE-full'].open, false);
});

test('styling one text group leaves every other group unchanged', () => {
    const {cards, templateField} = createTextGroupFields(FOUR_GROUPS);
    const before = drawnStyles(FOUR_GROUPS);

    cards()[0].text.enter('# size:60\n# anchor:ma\n# color:1,2,3\nDate');
    assert.deepEqual(drawnStyles(templateField.value), {...before, Date: 'size:60 anchor:ma color:1,2,3'});

    // The last group inherits its size through the groups between them.
    cards()[2].text.enter('# size:12\nStars');
    assert.deepEqual(drawnStyles(templateField.value), {
        ...before, Date: 'size:60 anchor:ma color:1,2,3', Stars: 'size:12 anchor:ra color:150,0,0',
    });

    cards()[1].remove.dispatch('click');
    const {Sun, ...remaining} = drawnStyles(templateField.value);
    assert.equal(Sun, undefined);
    assert.deepEqual(remaining, {
        Date: 'size:60 anchor:ma color:1,2,3', Stars: 'size:12 anchor:ra color:150,0,0', Exposure: before.Exposure,
    });
});

test('text group name and position fields update only their own #xy line', () => {
    const {cards, templateField} = createTextGroupFields(FOUR_GROUPS);

    cards()[1].name.enter('Sky: {objects} (mine)');
    cards()[1].x.enter('-40');
    cards()[1].y.enter('');
    assert.match(templateField.value, /^# xy:-40,-240 \(Sky objects mine\) \[Use -15,-450 for size 60\]$/m);
    cards()[1].y.blur();
    assert.equal(cards()[1].y.value, '-240', 'an unfinished position returns to the saved one');
    assert.equal(cards()[1].heading, 'Sky objects mine: Sun');

    // Dragging in the preview rewrites the template.
    templateField.value = templateField.value.replace('xy:-40,-240', 'xy:-90,-300');
    templateField.dispatch('input');
    assert.deepEqual([cards()[1].x.value, cards()[1].y.value], ['-90', '-300']);
    assert.equal(
        templateField.value.replace(/^# xy:-90.*$/m, '# xy:-15,-240 (Lower Right) [Use -15,-450 for size 60]').split('\n').slice(-8).join('\n'),
        FOUR_GROUPS.split('\n').slice(-8).join('\n'),
    );
});

test('hidden text groups stay hidden when groups are removed, added or split', () => {
    const {cards, disabledField, ids, templateField} = createTextGroupFields(FOUR_GROUPS, '1,3');

    cards()[0].remove.dispatch('click');
    assert.equal(disabledField.value, '0,2');
    ids['IMAGE_LABEL_TEMPLATE-add-group'].dispatch('click');
    assert.equal(disabledField.value, '0,2');
    assert.equal(cards().length, 4);
    assert.equal(drawnStyles(templateField.value)['New text'], 'size:24 anchor:la color:200,200,200');

    // A # xy line typed into a field starts a group once the field loses focus.
    const text = cards()[1].text;
    text.enter('Stars\n# xy:5');
    text.enter('Stars\n# xy:5,5 (Extra)\nMore');
    assert.equal(cards().length, 4);
    assert.equal(disabledField.value, '0,3');
    text.blur();
    assert.deepEqual(cards().map(card => card.heading.split(':')[0]), ['Lower right', 'Lower left', 'Extra', 'Upper left', 'New text']);

    cards()[0].remove.dispatch('click');
    assert.equal(disabledField.value, '2', 'removing a hidden group must not hide another one');
});

test('unpositioned text is edited as a single field without position settings', () => {
    const page = createTextGroupFields('#position:bottom-left\nTemp {temp}');
    assert.equal(page.cards().length, 1);
    assert.equal(page.cards()[0].x, undefined);
    assert.equal(page.cards()[0].remove.disabled, true, 'an empty template cannot be saved');
    assert.equal(page.ids['IMAGE_LABEL_TEMPLATE-add-group'].disabled, true, 'an #xy group would cancel #position');
    page.cards()[0].text.enter('#position:bottom-left\nTemperature {temp}');
    assert.equal(page.templateField.value, '#position:bottom-left\nTemperature {temp}');
    page.cards()[0].text.enter('Temperature {temp}');
    assert.equal(page.ids['IMAGE_LABEL_TEMPLATE-add-group'].disabled, false);

    const mixed = createTextGroupFields('Title\n# xy:1,1\nBody', '1');
    mixed.cards()[0].text.enter('');
    mixed.cards()[0].text.blur();
    assert.deepEqual(mixed.cards().map(card => card.heading), ['Upper left: Body']);
    assert.equal(mixed.disabledField.value, '0');
});

test('a directive on the #xy line still wins over directives above it', () => {
    const {cards, templateField} = createTextGroupFields('# color:1,1,1\n# xy:5,5 color:2,2,2\nText');
    cards()[0].name.enter('Renamed');
    assert.equal(drawnStyles(templateField.value).Text, 'size:24 anchor:la color:2,2,2');
    assert.match(templateField.value, /^# xy:5,5 \(Renamed\) color:2,2,2$/m);
});
