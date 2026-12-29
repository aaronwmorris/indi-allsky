const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs');
const test = require('node:test');
const { chromium } = require('playwright');

const editorScript = path.resolve(__dirname, '../../indi_allsky/flask/static/js/chart-editor.js');
let browser;
let page;
const configuration = (overrides = {}) => ({
    CUSTOM: [], VISIBLE_IDS: [], OVERLAY_IDS: [], SAVED_IMAGE_IDS: [], AXIS_LIMITS: {},
    OVERLAY_HISTORY_SECONDS: 300, SAVED_IMAGE_HISTORY_SECONDS: 900,
    OVERLAY_TOP: 10, OVERLAY_WIDTH: 240, OVERLAY_OPACITY: 30, ...overrides,
});

async function openEditor(config = configuration(), {saveWorkflow = false} = {}) {
    page = await browser.newPage();
    const markup = (saveWorkflow ? '<button type="button" data-chart-manage aria-expanded="true">Manage charts</button>' : '') +
        '<form' + (saveWorkflow ? ' data-chart-save-url="http://127.0.0.1:4173/config/charts"' : '') + '>' +
        (saveWorkflow ? '<input type="hidden" name="csrf_token" value="test-csrf"><input type="checkbox" name="RELOAD_ON_SAVE" checked><button type="submit">Save chart settings</button>' : '') +
        '<section data-chart-editor>' +
        '<span data-chart-count></span><button type="button" data-chart-add>Add chart</button>' +
        '<input id="CHARTS__CONFIG" value="' + JSON.stringify(config).replace(/"/g, '&quot;') + '">' +
        '<div id="CHARTS__CONFIG-error" role="alert" style="display:none"></div>' +
        '<div data-chart-list></div><div data-builtin-charts></div>' +
        '<output data-chart-opacity-value></output>' +
        '<input type="range" data-chart-preference="OVERLAY_OPACITY" min="20" max="100" value="30">' +
        '<select data-chart-preference="OVERLAY_HISTORY_SECONDS">' +
        '<option value="60">1 minute</option><option value="300">5 minutes</option>' +
        '<option value="900">15 minutes</option></select></section>' +
        '<script type="application/json" id="chart-editor-options">' +
        '{"sources":{"User sensors":[["sensor_user_10","User sensor 10"],["sensor_user_11","User sensor 11"]]},' +
        '"builtins":[{"id":"temperature","label":"Temperature"}],"maximum":3,"imageMaximum":1}' +
        '</script></form>';
    await page.setContent(markup);
    await page.addScriptTag({path: editorScript});
    await page.locator('[data-chart-add]').waitFor({state: 'attached'});
}
async function savedConfig() {
    return JSON.parse(await page.locator('#CHARTS__CONFIG').inputValue());
}

test.before(async () => { browser = await chromium.launch({headless: true}); });
test.after(async () => { await browser?.close(); });
test.beforeEach(async () => { await openEditor(); });
test.afterEach(async () => { await page?.close(); });

test('add, rename, change source and reorder custom charts', async () => {
    await page.getByRole('button', {name: 'Add chart'}).click();
    await page.getByRole('button', {name: 'Add chart'}).click();
    const rows = page.locator('[data-chart-list] [data-chart-id]');
    assert.equal(await rows.count(), 2);
    await rows.nth(0).locator('input[type="text"]').fill('Outside temperature');
    await rows.nth(0).locator('select').selectOption('sensor_user_11');
    let config = await savedConfig();
    assert.equal(config.CUSTOM[0].label, 'Outside temperature');
    assert.equal(config.CUSTOM[0].source, 'sensor_user_11');
    const firstId = config.CUSTOM[0].id;
    await rows.nth(0).getByRole('button', {name: 'Move chart down'}).click();
    config = await savedConfig();
    assert.notEqual(config.CUSTOM[0].id, firstId);
    assert.equal(config.CUSTOM[1].id, firstId);
});

test('removing a chart clears its visibility, destination and axis settings', async () => {
    const id = 'custom_existing';
    await page.close();
    await openEditor(configuration({
        CUSTOM: [{id, source: 'sensor_user_10', label: 'Existing', min: null}],
        VISIBLE_IDS: [id], OVERLAY_IDS: [id], SAVED_IMAGE_IDS: [id],
        AXIS_LIMITS: {[id]: {min: 1, max: 9}},
    }));
    await page.getByRole('button', {name: 'Remove chart'}).click();
    const config = await savedConfig();
    assert.deepEqual(config.CUSTOM, []);
    assert.deepEqual(config.VISIBLE_IDS, []);
    assert.deepEqual(config.OVERLAY_IDS, []);
    assert.deepEqual(config.SAVED_IMAGE_IDS, []);
    assert.equal(config.AXIS_LIMITS[id], undefined);
});

test('axis limits serialize and browser chart selection cap is enforced', async () => {
    await page.getByRole('button', {name: 'Add chart'}).click();
    const row = page.locator('[data-chart-list] [data-chart-id]').first();
    const axisToggle = row.locator('details.chart-axis-control > summary');
    await axisToggle.click();
    await row.locator('[data-axis-limit="min"]').waitFor({state: 'visible'});
    await row.locator('[data-axis-limit="min"]').fill('2.5');
    const config = await savedConfig();
    assert.equal(config.AXIS_LIMITS[config.CUSTOM[0].id].min, 2.5);
    await row.getByLabel('Browser').check();
    assert.equal((await savedConfig()).OVERLAY_IDS.length, 1);
    const builtinBrowser = page.locator('[data-builtin-charts]').getByLabel('Browser');
    await builtinBrowser.click();
    assert.equal(await builtinBrowser.isChecked(), false);
    assert.match(await page.locator('#CHARTS__CONFIG-error').textContent(), /Only 1 charts/);
    assert.equal((await savedConfig()).OVERLAY_IDS.length, 1);
});

test('chart preferences update serialized values and opacity accessibility text', async () => {
    await page.locator('[data-chart-preference="OVERLAY_OPACITY"]').evaluate(element => {
        element.value = '55';
        element.dispatchEvent(new Event('input', {bubbles: true}));
    });
    let config = await savedConfig();
    assert.equal(config.OVERLAY_OPACITY, 55);
    assert.equal(await page.locator('[data-chart-opacity-value]').evaluate(element => element.value), '55%');
    await page.locator('[data-chart-preference="OVERLAY_HISTORY_SECONDS"]').selectOption('900');
    config = await savedConfig();
    assert.equal(config.OVERLAY_HISTORY_SECONDS, 900);
});


test('detection bars keep a visible width when timestamps are closely spaced', async () => {
    const chartsScript = path.resolve(__dirname, '../../indi_allsky/flask/static/js/allsky-charts.js');
    const chartJs = path.resolve(__dirname, '../../indi_allsky/flask/static/js/chart.umd.js');
    const source = fs.readFileSync(chartsScript, 'utf8').replace(
        '    function init() {',
        '    globalThis.ChartStream = ChartStream;\n    function init() {',
    );

    await page.setContent('<canvas id="detection" width="900" height="300"></canvas>');
    await page.addScriptTag({path: chartJs});
    await page.addScriptTag({content: source});

    const widths = await page.evaluate(() => {
        const stream = Object.create(ChartStream.prototype);
        stream.options = {compact: false, axisLimits: {}};
        const options = stream.chartOptions({id: 'detection', label: 'Detection', min: 0}, 0);
        options.options.responsive = false;
        options.options.maintainAspectRatio = false;
        const chart = new Chart(document.getElementById('detection'), options);
        const start = 1_800_000_000;
        chart.data.datasets[0].data = [
            {x: start, y: 1},
            {x: start + 3600, y: 1},
            {x: start + 3601, y: 1},
        ];
        chart.update();
        const widths = chart.getDatasetMeta(0).data.map(bar => bar.width);
        chart.destroy();
        return widths;
    });

    assert.equal(widths.length, 3);
    assert.ok(widths.every(width => width >= 2),
        `Expected every detection bar to be at least 2px wide, got: ${widths.join(', ')}`);
});

test('complete chart configuration workflow posts edited settings and reports save errors', async () => {
    await page.close();
    await openEditor(configuration(), {saveWorkflow: true});

    await page.getByRole('button', {name: 'Manage charts'}).click();
    await page.getByRole('button', {name: 'Add chart'}).click();
    const row = page.locator('[data-chart-list] [data-chart-id]').first();
    await row.locator('input[type="text"]').fill('Outside temperature');
    await row.locator('select').selectOption('sensor_user_11');
    await row.getByLabel('Browser').check();

    let submittedRequest;
    await page.route('http://127.0.0.1:4173/config/charts', async route => {
        submittedRequest = route.request();
        await route.fulfill({
            status: 400,
            contentType: 'application/json',
            body: JSON.stringify({CHARTS__CONFIG: ['Chart configuration rejected by test server']}),
        });
    });

    await page.getByRole('button', {name: 'Save chart settings'}).click();
    await page.waitForFunction(() => {
        const error = document.querySelector('#CHARTS__CONFIG-error');
        return error && error.textContent.includes('Chart configuration rejected by test server');
    });

    assert.equal(submittedRequest.method(), 'POST');
    assert.equal(submittedRequest.headers()['content-type'], 'application/json');
    assert.equal(submittedRequest.headers()['x-csrftoken'], 'test-csrf');
    const payload = submittedRequest.postDataJSON();
    assert.equal(payload.csrf_token, 'test-csrf');
    assert.equal(payload.RELOAD_ON_SAVE, true);
    const saved = JSON.parse(payload.CHARTS__CONFIG);
    assert.equal(saved.CUSTOM.length, 1);
    assert.equal(saved.CUSTOM[0].label, 'Outside temperature');
    assert.equal(saved.CUSTOM[0].source, 'sensor_user_11');
    assert.equal(saved.OVERLAY_IDS.includes(saved.CUSTOM[0].id), true);
    assert.match(await page.locator('#CHARTS__CONFIG-error').textContent(),
        /Chart configuration rejected by test server/);
    assert.equal(await page.getByRole('button', {name: 'Save chart settings'}).isEnabled(), true);
});
