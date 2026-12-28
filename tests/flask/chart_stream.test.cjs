// Also run by pytest. Exercise the chart data adapters without a DOM or Chart.js.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

// A zone ahead of UTC, so a UTC-formatted axis label cannot pass by accident.
process.env.TZ = 'Australia/Brisbane';

const source = fs.readFileSync(
    path.resolve(__dirname, '../../indi_allsky/flask/static/js/allsky-charts.js'), 'utf8',
).replace('    class ChartStream {',
    '    globalThis.chartTestHelpers = {prepareOverlaySeries, needsSelectedSeriesRefresh, formatChartTimestamp, formatAxisClock};\n    class ChartStream {');

const context = vm.createContext({Date, Intl, document: {readyState: 'loading', addEventListener() {}}});
vm.runInContext(source, context, {filename: 'allsky-charts.js'});
const {prepareOverlaySeries, needsSelectedSeriesRefresh, formatChartTimestamp, formatAxisClock} = context.chartTestHelpers;

test('compact overlays accept epoch timestamps across midnight', () => {
    const beforeMidnight = Date.UTC(2026, 9, 4, 23, 59, 10) / 1000;
    const afterMidnight = Date.UTC(2026, 9, 5, 0, 0, 5) / 1000;
    const series = prepareOverlaySeries([
        {x: beforeMidnight, timestamp: beforeMidnight, y: 12},
        {x: afterMidnight, timestamp: afterMidnight, y: 14},
    ], 900);

    assert.equal(series.historyClock, afterMidnight * 1000);
    assert.deepEqual(Array.from(series.points, point => ({x: point.x, y: point.y})), [
        {x: 845, y: 12},
        {x: 900, y: 14},
    ]);
});

test('compact overlays continue accepting legacy clock-string points', () => {
    const series = prepareOverlaySeries([
        {x: '23:59:10', timestamp: 1000, y: 12},
        {x: '00:00:05', timestamp: 1055, y: 14},
    ], 900);
    assert.equal(series.historyClock, 1055000);
    assert.deepEqual(Array.from(series.points, point => point.x), [845, 900]);
});

test('newly selected series trigger an immediate follow-up request only when absent', () => {
    assert.equal(needsSelectedSeriesRefresh(['temp'], ['temp', 'sky'], {temp: []}), true);
    assert.equal(needsSelectedSeriesRefresh(['temp'], ['temp', 'sky'], {temp: [], sky: []}), false);
    assert.equal(needsSelectedSeriesRefresh(['temp'], ['temp', 'histogram'], {temp: [], histogram: {}}), true);
    assert.equal(needsSelectedSeriesRefresh(['temp', 'sky'], ['temp'], {temp: []}), false);
});

test('history tooltip formats epoch timestamps as local clock time', () => {
    const timestamp = Date.UTC(2026, 9, 5, 0, 0, 5) / 1000;
    const chart = {scales: {x: {max: 900}}};
    const expected = new Date(timestamp * 1000).toLocaleTimeString([], {
        hour: '2-digit', minute: '2-digit', second: '2-digit',
    });
    assert.equal(formatChartTimestamp(timestamp, chart, false), expected);
});

test('compact axis labels use local time rather than UTC', () => {
    assert.equal(formatAxisClock(Date.UTC(2026, 11, 28, 6, 30)), '16:30');
});
