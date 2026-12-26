// Also run by test_notification_polling.py as part of the pytest suite.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

function page() {
    let now = 0;
    let timerId = 0;
    let ready;
    const timers = new Map();
    const elements = new Map();
    const handlers = new Map();
    const requests = [];
    const schedule = (callback, delay, repeat = false) => {
        const id = ++timerId;
        timers.set(id, { callback, delay, repeat, at: now + delay });
        return id;
    };
    const document = {
        body: {},
        querySelectorAll: () => [],
        getElementById(id) {
            if (!elements.has(id)) elements.set(id, {
                open: false, textContent: '', style: {}, shown: 0,
                classList: { toggle() {}, contains: () => false },
                addEventListener() {},
                showModal() { this.open = true; this.shown++; },
            });
            return elements.get(id);
        },
    };
    const $ = (selector) => ({
        ready(callback) { ready = callback; },
        on(event, callback) { handlers.set(`${selector}:${event}`, callback); return this; },
        off() { handlers.delete(`${selector}:click`); return this; },
        attr() {}, prop() {}, html() {},
    });
    $.ajaxSetup = () => {};
    $.ajax = (settings) => {
        let finished = false;
        let timeout;
        const finish = (data, error) => {
            assert.equal(finished, false, 'request must complete only once');
            finished = true;
            timers.delete(timeout);
            if (error) settings.error?.({}, error);
            else settings.success?.(data);
            settings.complete?.({}, error || 'success');
        };
        if (settings.timeout) timeout = schedule(() => finish(null, 'timeout'), settings.timeout);
        requests.push({ ...settings, respond: (data) => finish(data), fail: (error) => finish(null, error) });
    };
    const context = vm.createContext({
        $, document, window: { innerWidth: 1200 },
        ResizeObserver: class { observe() {} },
        localStorage: { getItem() { return null; }, setItem() {} },
        setTimeout: (callback, delay) => schedule(callback, delay),
        setInterval: (callback, delay) => schedule(callback, delay, true),
    });
    const template = fs.readFileSync(path.join(__dirname, '../../indi_allsky/flask/templates/base.html'), 'utf8');
    const script = [...template.matchAll(/<script>([\s\S]*?)<\/script>/g)].at(-1)[1]
        .replace(/\{\{ url_for\('indi_allsky\.([^']+)'\) \}\}/g, '/$1')
        .replace(/\{\{[\s\S]*?\}\}/g, '0');
    vm.runInContext(script, context, { filename: 'base.html' });
    ready();

    function advance(milliseconds) {
        const target = now + milliseconds;
        while (true) {
            const next = [...timers.entries()].sort((a, b) => a[1].at - b[1].at)[0];
            if (!next || next[1].at > target) break;
            const [id, timer] = next;
            now = timer.at;
            if (timer.repeat) timer.at += timer.delay;
            else timers.delete(id);
            timer.callback();
        }
        now = target;
    }
    // The sidebar and live view now share a fetch poll. Keep notification
    // checks on the same simulated clock to catch timer interference.
    function startStatus() {
        const statuses = [];
        const sidebar = document.getElementById('sidebar-live-status');
        sidebar.dataset = {endpoint: '/latest?camera_id=1'};
        document.baseURI = 'https://camera.test/';
        document.addEventListener = () => {};
        const get = document.getElementById;
        document.getElementById = id => ['live-view', 'station-extra-toggle', 'sidebar-worker-activity'].includes(id) ? null : get(id);
        get('status_text').querySelectorAll = () => [];
        get('sidebar-status-fallback').append = () => {};
        Object.assign(context.window, {addEventListener() {}, setInterval: context.setInterval});
        Object.assign(context, {
            URL, AbortController, performance: {now: () => now}, clearTimeout: id => timers.delete(id),
            fetch: (url, {signal}) => new Promise((resolve, reject) => {
                signal.addEventListener('abort', () => reject(new Error('timeout')));
                statuses.push({
                    url: new URL(url),
                    fail: () => reject(new Error('network')),
                    respond: body => resolve({
                        ok: true, headers: {get: () => 'application/json'},
                        json: async () => JSON.parse(body),
                    }),
                });
            }),
        });
        for (const file of ['live_frames.js', 'latest_view.js']) {
            const src = fs.readFileSync(path.join(__dirname, '../../indi_allsky/flask/static/js', file), 'utf8');
            vm.runInContext(src, context, {filename: file});
        }
        return statuses;
    }
    const modal = document.getElementById('notificationModal');
    return {
        advance, modal, requests, startStatus,
        notices: () => requests.filter(r => r.url === '/ajax_notification_view'),
        text: () => document.getElementById('notification_body').textContent,
        acknowledge() {
            handlers.get('#ack_button:click')();
            modal.open = false; // Native <form method="dialog"> default action.
        },
    };
}

const notice = (id) => ({ id, category: 'general', createDate: '2026-09-25 00:00:00', notification: `Failure ${id}` });

test('polling and acknowledgement require JSON responses', () => {
    const p = page();
    assert.equal(p.notices()[0].dataType, 'json');
    p.notices()[0].respond(notice(1));
    p.acknowledge();
    assert.equal(p.notices()[1].dataType, 'json');
});

const invalidResponses = {
    'HTML page': '<!doctype html><title>Session expired</title>',
    'empty object': {},
    'array': [],
    'null': null,
    'missing ID': { ...notice(1), id: undefined },
    'zero ID': notice(0),
    'negative ID': notice(-1),
    'fractional ID': notice(1.5),
    'string ID': notice('1'),
    'missing category': { ...notice(1), category: undefined },
    'missing date': { ...notice(1), createDate: undefined },
    'missing message': { ...notice(1), notification: undefined },
    'invalid category': { ...notice(1), category: {} },
    'invalid date': { ...notice(1), createDate: 123 },
    'invalid message': { ...notice(1), notification: null },
};

for (const [name, response] of Object.entries(invalidResponses)) {
    for (const acknowledge of [false, true]) {
        test(`${acknowledge ? 'acknowledgement' : 'polling'} ignores ${name} and polling recovers`, () => {
            const p = page();
            if (acknowledge) {
                p.notices()[0].respond(notice(1));
                p.acknowledge();
            }
            p.notices().at(-1).respond(response);
            assert.equal(p.modal.open, false);
            assert.equal(p.modal.shown, acknowledge ? 1 : 0);
            p.advance(60000);
            assert.equal(p.notices().length, acknowledge ? 3 : 2);
            p.notices().at(-1).respond(notice(2));
            assert.equal(p.modal.open, true);
            assert.equal(p.text(), 'Failure 2');
        });
    }
}

test('an alert created after 35 minutes appears without reloading the page', () => {
    const p = page();
    assert.equal(p.notices().length, 1);
    p.notices()[0].respond({ id: 0 });
    assert.equal(p.modal.open, false);
    for (let minute = 1; minute <= 35; minute++) {
        p.advance(59999);
        assert.equal(p.notices().length, minute);
        p.advance(1);
        assert.equal(p.notices().length, minute + 1);
        p.notices().at(-1).respond(minute === 35 ? notice(7) : { id: 0 });
    }
    assert.equal(p.modal.open, true);
    assert.equal(p.text(), 'Failure 7');
    assert.equal(p.modal.shown, 1);
});

for (const error of ['error', 'parsererror']) {
    test(`notification polling recovers after ${error}`, () => {
        const p = page();
        p.notices()[0].fail(error);
        p.advance(60000);
        assert.equal(p.notices().length, 2);
        p.notices()[1].respond(notice(8));
        assert.equal(p.text(), 'Failure 8');
        assert.equal(p.modal.open, true);
    });
}

test('a hung notification request times out and polling resumes', () => {
    const p = page();
    p.advance(60000);
    assert.equal(p.notices().length, 2);
    p.notices()[1].respond(notice(9));
    assert.equal(p.modal.open, true);
    assert.equal(p.text(), 'Failure 9');
});

const flush = () => new Promise(resolve => setImmediate(resolve));
const running = JSON.stringify({
    latest_image: {url: null, message: ''}, status_text: 'RUNNING',
    live_status: {station: {label: 'RUNNING', code: 'running'}},
});

test('status polling failure does not stop notification checks', async () => {
    const p = page();
    p.notices()[0].respond({ id: 0 });
    p.startStatus()[0].fail();
    await flush();
    p.advance(60000);
    assert.equal(p.notices().length, 2);
    p.notices()[1].respond(notice(10));
    assert.equal(p.modal.open, true);
});

for (const outcome of ['success', 'error', 'parsererror', 'timeout']) {
    test(`status polling continues after ${outcome} without duplicate timers`, async () => {
        const p = page();
        const statuses = p.startStatus();
        assert.equal(statuses.length, 1);
        assert.equal(statuses[0].url.searchParams.get('status_details'), '1');
        if (outcome === 'timeout') p.advance(16000);
        else if (outcome === 'success') statuses[0].respond(running);
        else if (outcome === 'parsererror') statuses[0].respond('bad JSON');
        else statuses[0].fail();
        await flush();

        p.advance(14999);
        assert.equal(statuses.length, 1, 'wait for the sidebar interval after completion');
        p.advance(1);
        assert.equal(statuses.length, 2);
        assert.equal(statuses[1].url.searchParams.has('status_details'), outcome !== 'success');
        for (let i = 1; i <= 4; i++) {
            statuses[i].respond(running);
            await flush();
            p.advance(15000);
            assert.equal(statuses.length, i + 2, 'resume exactly one polling chain');
        }
        const nextDetails = outcome === 'success' ? 4 : 5;
        assert.equal(statuses[nextDetails - 1].url.searchParams.has('status_details'), false);
        assert.equal(statuses[nextDetails].url.searchParams.get('status_details'), '1');
    });
}

test('polling does not replace a notification while it is being read', () => {
    const p = page();
    p.notices()[0].respond(notice(11));
    p.advance(180000);
    assert.equal(p.notices().length, 1);
    assert.equal(p.text(), 'Failure 11');
    assert.equal(p.modal.shown, 1);
});

test('polling waits for acknowledgement and preserves the next-notification flow', () => {
    const p = page();
    p.notices()[0].respond(notice(12));
    p.advance(59000);
    p.acknowledge();
    const ack = p.notices()[1];
    assert.equal(ack.type, 'POST');
    assert.equal(JSON.parse(ack.data).ack_id, 12);
    p.advance(1000);
    assert.equal(p.notices().length, 2, 'must not fetch a stale alert during acknowledgement');
    ack.respond(notice(13));
    assert.equal(p.modal.open, true);
    assert.equal(p.text(), 'Failure 13');
    p.acknowledge();
    assert.equal(JSON.parse(p.notices()[2].data).ack_id, 13);
    p.notices()[2].respond({ id: 0 });
    p.advance(60000);
    assert.equal(p.notices().length, 4);
    p.notices()[3].respond(notice(14));
    assert.equal(p.modal.open, true);
    assert.equal(p.text(), 'Failure 14');
});

for (const timeout of [false, true]) {
    test(`polling recovers after acknowledgement ${timeout ? 'timeout' : 'failure'}`, () => {
        const p = page();
        p.notices()[0].respond(notice(15));
        p.advance(59000);
        p.acknowledge();
        if (timeout) p.advance(10000);
        else p.notices()[1].fail('error');
        p.advance(timeout ? 51000 : 1000);
        assert.equal(p.notices().length, 3);
        p.notices()[2].respond(notice(15));
        assert.equal(p.modal.open, true);
        assert.equal(p.text(), 'Failure 15');
    });
}
