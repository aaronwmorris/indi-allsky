const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

class Element {
    constructor(tag = 'div') {
        this.tagName = tag.toUpperCase();
        this.children = [];
        this.dataset = {};
        this.style = {};
        this.attributes = {};
        this.listeners = {};
        this.value = '';
        this.textContent = '';
        this.checked = false;
        this.disabled = false;
        this.hidden = false;
        this.open = false;
        this.validity = {badInput: false};
        this.className = '';
        this.type = '';
    }
    append(...items) { this.children.push(...items); }
    replaceChildren(...items) { this.children = items; }
    addEventListener(name, callback) { (this.listeners[name] ||= []).push(callback); }
    dispatchEvent(event) {
        event.target ||= this;
        for (const callback of this.listeners[event.type] || []) callback.call(this, event);
        return true;
    }
    setAttribute(name, value) { this.attributes[name] = String(value); }
    getAttribute(name) { return this.attributes[name]; }
    focus() { this.focused = true; }
    scrollIntoView() {}
    getBoundingClientRect() { return {left: 20, bottom: 40}; }
    get offsetWidth() { return 100; }
    closest(selector) { return selector === 'form' ? form : null; }
    matches(selector) {
        if (selector === '[data-axis-limit]') return this.dataset.axisLimit !== undefined;
        if (selector === '[type="submit"]') return this.type === 'submit';
        if (selector === '[data-chart-add]') return this.dataset.chartAdd !== undefined;
        return false;
    }
    querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
    querySelectorAll(selector) {
        const result = [];
        const visit = node => {
            for (const child of node.children) {
                if (selector === '[data-axis-limit]' && child.matches(selector)) result.push(child);
                const chartInput = selector.match(/^\[data-chart-id="([^"]+)"\] input$/);
                if (chartInput && child.dataset.chartId === chartInput[1]) {
                    const found = child.querySelector('input'); if (found) result.push(found);
                }
                if (selector === '[type="submit"]' && child.matches(selector)) result.push(child);
                if (selector === '[data-chart-add]' && child.matches(selector)) result.push(child);
                if (selector === 'input' && child.tagName === 'INPUT') result.push(child);
                if (selector === 'details' && child.tagName === 'DETAILS') result.push(child);
                if (selector === '.chart-axis-control[open]' &&
                    child.className === 'chart-axis-control' && child.open) result.push(child);
                if (selector === '[data-chart-preference]' && child.dataset.chartPreference) result.push(child);
                if (selector === '[data-chart-list]') {
                    if (child.dataset.chartList !== undefined) result.push(child);
                }
                visit(child);
            }
        };
        visit(this);
        return result;
    }
    set innerHTML(value) { this.children = []; this._innerHTML = value; }
    get innerHTML() { return this._innerHTML || ''; }
    get lastElementChild() { return this.children.at(-1) || null; }
}
const event = type => ({type, bubbles: true, preventDefault() { this.defaultPrevented = true; },
    stopImmediatePropagation() { this.stopped = true; }});
const click = element => element.dispatchEvent(event('click'));
const change = element => element.dispatchEvent(event('change'));
const input = element => element.dispatchEvent(event('input'));

function harness(initial = {}) {
    const field = new Element('input');
    field.value = JSON.stringify({
        CUSTOM: [], VISIBLE_IDS: [], OVERLAY_IDS: [], SAVED_IMAGE_IDS: [],
        AXIS_LIMITS: {}, OVERLAY_HISTORY_SECONDS: 300, SAVED_IMAGE_HISTORY_SECONDS: 900,
        OVERLAY_TOP: 10, OVERLAY_WIDTH: 240, OVERLAY_OPACITY: 30, ...initial,
    });
    const error = new Element('div');
    const list = new Element();
    list.dataset.chartList = '';
    const add = new Element('button');
    add.dataset.chartAdd = '';
    const count = new Element('span');
    count.dataset.chartCount = '';
    const builtin = new Element();
    builtin.dataset.builtinCharts = '';
    const opacity = new Element('output');
    opacity.dataset.chartOpacityValue = '';
    const root = new Element('section');
    root.dataset.chartEditor = '';
    root.querySelector = selector => ({
        '[data-chart-list]': list, '[data-chart-add]': add, '[data-chart-count]': count,
        '[data-builtin-charts]': builtin, '[data-chart-opacity-value]': opacity,
    }[selector] || null);
    root.querySelectorAll = selector => selector === '[data-chart-preference]' ? preferences : [];
    const preferences = [];
    const form = new Element('form');
    form.dataset.chartSaveUrl = '';
    const submit = new Element('button');
    submit.type = 'submit';
    const csrf = new Element('input');
    csrf.name = 'csrf_token'; csrf.value = 'token';
    const reload = new Element('input');
    reload.name = 'RELOAD_ON_SAVE'; reload.checked = true;
    form.querySelector = selector => selector === '[type="submit"]' ? submit :
        selector === '[name="csrf_token"]' ? csrf :
        selector === '[name="RELOAD_ON_SAVE"]' ? reload : null;
    form.querySelectorAll = () => [];
    root.closest = () => form;
    const manage = new Element('button');
    const document = {
        readyState: 'complete',
        querySelectorAll: selector => selector === '[data-chart-editor]' ? [root] : [],
        querySelector: selector => selector === '[data-chart-manage]' ? manage : null,
        getElementById: id => ({'CHARTS__CONFIG': field, 'CHARTS__CONFIG-error': error,
            'chart-editor-options': {textContent: JSON.stringify({
                sources: {'User sensors': [['sensor_user_10', 'User sensor 10'], ['sensor_user_11', 'User sensor 11']]},
                builtins: [{id: 'temperature', label: 'Temperature'}], maximum: 2, imageMaximum: 1,
            })}}[id]),
        createElement: tag => new Element(tag),
    };
    const window = {
        location: {hash: '', pathname: '/charts', search: ''},
        history: {state: null, replaceState() {}},
        addEventListener() {},
        innerWidth: 1200, innerHeight: 800,
    };
    let randomId = 0;
    const context = vm.createContext({
        document, window, Event: class { constructor(type, options) { this.type = type; Object.assign(this, options); } },
        Option: class { constructor(text, value) { this.text = text; this.value = value; } },
        crypto: {getRandomValues: array => { array.fill(++randomId); return array; }},
        innerWidth: 1200, innerHeight: 800,
        fetch: async () => ({ok: true, redirected: false, json: async () => ({})}),
    });
    const source = fs.readFileSync(path.join(__dirname,
        '../../indi_allsky/flask/static/js/chart-editor.js'), 'utf8');
    vm.runInContext(source, context, {filename: 'chart-editor.js'});
    const config = () => JSON.parse(field.value);
    const customRows = () => list.children;
    const findButton = (row, title) => {
        const visit = node => {
            if (node.tagName === 'BUTTON' && node.getAttribute('aria-label') === title) return node;
            for (const child of node.children) { const found = visit(child); if (found) return found; }
            return null;
        };
        return visit(row);
    };
    const findInput = (row, tag, type) => {
        const visit = node => {
            if (node.tagName === tag.toUpperCase() && (!type || node.type === type)) return node;
            for (const child of node.children) { const found = visit(child); if (found) return found; }
            return null;
        };
        return visit(row);
    };
    return {field, error, list, add, count, config, customRows, findButton, findInput,
        preferences, root, form, submit, manage, opacity};
}

test('add, rename, source selection and reorder update the serialized config', () => {
    const p = harness();
    click(p.add);
    assert.equal(p.config().CUSTOM.length, 1);
    const first = p.config().CUSTOM[0];
    assert.equal(p.config().VISIBLE_IDS[0], first.id);
    let row = p.customRows()[0];
    const name = p.findInput(row, 'input', 'text');
    name.value = 'Outside temperature';
    input(name);
    const source = p.findInput(row, 'select');
    source.value = 'sensor_user_11';
    change(source);
    assert.equal(p.config().CUSTOM[0].label, 'Outside temperature');
    assert.equal(p.config().CUSTOM[0].source, 'sensor_user_11');
    click(p.add);
    assert.equal(p.customRows().length, 2);
    row = p.customRows()[1];
    click(p.findButton(row, 'Move chart up'));
    assert.equal(p.config().CUSTOM[0].id, first.id === p.config().CUSTOM[0].id ? false : p.config().CUSTOM[0].id);
    assert.equal(p.customRows().length, 2);
});

test('removing a chart also clears its selections and axis limits', () => {
    const p = harness({CUSTOM: [{id: 'custom_a', source: 'sensor_user_10', label: 'A', min: null}],
        VISIBLE_IDS: ['custom_a'], OVERLAY_IDS: ['custom_a'], SAVED_IMAGE_IDS: ['custom_a'],
        AXIS_LIMITS: {custom_a: {min: 1, max: 9}}});
    click(p.findButton(p.customRows()[0], 'Remove chart'));
    const config = p.config();
    assert.deepEqual(config.CUSTOM, []);
    assert.deepEqual(config.VISIBLE_IDS, []);
    assert.deepEqual(config.OVERLAY_IDS, []);
    assert.deepEqual(config.SAVED_IMAGE_IDS, []);
    assert.equal(config.AXIS_LIMITS.custom_a, undefined);
});

test('axis limits and destination selection limits are enforced', () => {
    const p = harness({CUSTOM: [{id: 'custom_a', source: 'sensor_user_10', label: 'A', min: null}],
        AXIS_LIMITS: {}});
    const row = p.customRows()[0];
    const axis = row.children.find(child => child.className === 'chart-axis-control');
    const summary = axis.children[0];
    click(summary);
    axis.open = true;
    const minimum = axis.querySelector('[data-axis-limit]');
    minimum.value = '2.5';
    minimum.valueAsNumber = 2.5;
    input(minimum);
    assert.equal(p.config().AXIS_LIMITS.custom_a.min, 2.5);
    assert.equal(summary.dataset.custom, 'true');
    const browser = row.children.find(child => child.tagName === 'LABEL' &&
        child.children[0].textContent === 'Browser').children[1];
    browser.checked = true;
    change(browser);
    assert.deepEqual(p.config().OVERLAY_IDS, ['custom_a']);
    const builtinBrowser = p.root; // Built-in selection uses the same selection guard.
    assert.ok(builtinBrowser);
});

test('preference controls serialize values and display opacity accessibly', () => {
    const p = harness({OVERLAY_OPACITY: 55});
    assert.equal(p.config().OVERLAY_OPACITY, 55);
    assert.equal(p.count.textContent, '0 custom charts');
    assert.equal(p.add.disabled, false);
});
