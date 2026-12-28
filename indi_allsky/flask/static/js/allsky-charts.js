(() => {
    const colors = ['#27baa5', '#e2ac52', '#df827b', '#84b96b', '#69addb', '#d283ac'];
    const pixelsPerPoint = 100 / 72;
    function prepareOverlaySeries(points, historySeconds) {
        const clock = value => {
            if (typeof value !== 'string' || !/^\d{2}:\d{2}:\d{2}$/.test(value)) return NaN;
            const parts = value.split(':').map(Number);
            if (parts[0] > 23 || parts[1] > 59 || parts[2] > 59) return NaN;
            return parts.reduce((seconds, part) => seconds * 60 + part, 0);
        };
        // New history data uses epoch seconds for x; retain clock-string support
        // for cached/older responses while both formats may be in circulation.
        const timestamp = point => Number.isFinite(point?.timestamp)
            ? point.timestamp
            : Number.isFinite(point?.x) ? point.x : NaN;
        const validPoints = points.filter(point =>
            Number.isFinite(timestamp(point))
            && (Number.isFinite(point?.x) || Number.isFinite(clock(point?.x))));
        const latest = validPoints.at(-1);
        if (!latest) return {historyClock: 0, points: []};
        const latestTimestamp = timestamp(latest);
        return {
            historyClock: latestTimestamp * 1000,
            points: validPoints.map(point => ({
                x: historySeconds - (latestTimestamp - timestamp(point)),
                y: point.y,
            })),
        };
    }
    function needsSelectedSeriesRefresh(previousIds, selectedIds, chartData) {
        return selectedIds.some(identifier =>
            !previousIds.includes(identifier)
            && (identifier === 'histogram' || !Object.prototype.hasOwnProperty.call(chartData, identifier)));
    }
    function formatChartTimestamp(value, chart, compact) {
        const timestamp = compact
            ? chart.$historyClock / 1000 - (chart.scales.x.max - value)
            : value;
        return Number.isFinite(timestamp)
            ? new Date(timestamp * 1000).toLocaleTimeString([], {
                hour: '2-digit', minute: '2-digit', second: '2-digit',
            })
            : '';
    }
    function formatAxisClock(milliseconds) {
        return new Date(milliseconds).toLocaleTimeString([], {hour: '2-digit', minute: '2-digit', hourCycle: 'h23'});
    }
    class ChartStream {
        constructor(root, options) {
            this.root = root;
            this.options = options;
            this.panels = new Map();
            this.generation = 0;
            this.status = root.querySelector('[data-chart-status]');
            this.grid = root.querySelector('[data-chart-grid]');
            this.history = document.getElementById(options.historySelect || '');
            if (this.history) {
                try {
                    const saved = JSON.parse(localStorage.getItem('chart_settings') || '{}');
                    if ([...this.history.options].some(option => Number(option.value) === Number(saved.history_seconds))) this.history.value = saved.history_seconds;
                } catch (error) {}
                this.history.addEventListener('change', () => {
                    try {
                        localStorage.setItem('chart_settings', JSON.stringify({history_seconds: Number(this.history.value)}));
                    } catch (error) {}
                    this.refresh();
                });
            }
            this.reconcile(options.definitions);
            if (options.compact) this.positionOverlay();
            document.addEventListener('visibilitychange', () => {
                if (document.hidden) {
                    clearTimeout(this.timer);
                    this.controller?.abort();
                } else {
                    this.refresh();
                }
            });
            window.addEventListener('pagehide', () => {
                clearTimeout(this.timer);
                this.controller?.abort();
            });
            window.addEventListener('pageshow', event => {
                if (event.persisted) this.refresh();
            });
            this.refresh();
        }
        positionOverlay() {
            const root = this.root;
            const close = document.createElement('button');
            close.type = 'button';
            close.className = 'chart-overlay-close';
            close.title = 'Dismiss charts';
            close.setAttribute('aria-label', 'Dismiss browser chart block');
            const icon = document.createElement('i');
            icon.className = 'tw:icon-[lucide--x] tw:w-4 tw:h-4';
            icon.setAttribute('aria-hidden', 'true');
            close.append(icon);
            close.addEventListener('click', () => {
                this.dismissed = true;
                root.hidden = true;
                clearTimeout(this.timer);
                this.controller?.abort();
                ++this.generation;
                this.resizeObservers?.forEach(observer => observer.disconnect());
                this.mutationObserver?.disconnect();
                this.panels.forEach(panel => {
                    panel.chart.destroy();
                    panel.element.remove();
                });
                this.panels.clear();
                root.setAttribute('aria-busy', 'false');
            });
            root.prepend(close);
            const stage = document.getElementById('latest-image-stage');
            if (!stage) return;
            const message = document.getElementById('status-overlay');
            let media = stage.querySelector('#latest-image, #canvas');
            const requestedTop = parseFloat(root.style.getPropertyValue('--chart-overlay-top')) || 0;
            const storageKey = 'chart-overlay-position:' + this.options.cameraId;
            let manual = null;
            let drag = null;
            let image = null;
            try {
                const saved = JSON.parse(localStorage.getItem(storageKey));
                if (saved && ['left', 'top'].every(key => Number.isFinite(saved[key]) && saved[key] >= 0 && saved[key] <= 1)) manual = saved;
            } catch (error) {}
            const limits = () => ({left: Math.max(0, stage.clientWidth - root.offsetWidth - 16), top: Math.max(0, stage.clientHeight - (root.querySelector('.chart-panel')?.offsetHeight || 110) - 16)});
            const position = () => {
                if (image && image.width > 0 && image.height > 0 && media) {
                    const rect = media.getBoundingClientRect();
                    const scale = Math.min(rect.width / image.width, rect.height / image.height);
                    const width = Math.min((parseFloat(root.style.getPropertyValue('--chart-overlay-width')) || 260) * 2.25, image.width - 32);
                    if (scale > 0 && (root.style.getPropertyValue('--chart-overlay-scale') !== String(scale) || root.style.getPropertyValue('--chart-overlay-cell-width') !== width + 'px')) {
                        root.style.setProperty('--chart-overlay-scale', scale);
                        root.style.setProperty('--chart-overlay-cell-width', width + 'px');
                        this.panels.forEach(panel => panel.chart.resize());
                    }
                }
                if (manual) {
                    const space = limits();
                    root.style.left = manual.left * space.left + 'px';
                    root.style.right = 'auto';
                    root.style.setProperty('--chart-overlay-top', manual.top * space.top + 'px');
                    return;
                }
                const messageBottom = message && getComputedStyle(message).display !== 'none' ? message.offsetTop + message.offsetHeight + 8 : 0;
                let labelBottom = 0;
                if (image && image.width > 0 && image.height > 0 && media) {
                    const rect = media.getBoundingClientRect();
                    const stageRect = stage.getBoundingClientRect();
                    const scale = Math.min(rect.width / image.width, rect.height / image.height);
                    const bounds = (image.label_bounds || []).filter(bound => Array.isArray(bound) && bound.length === 4 && bound.every(Number.isFinite));
                    if (bounds.length) labelBottom = rect.top - stageRect.top - stage.clientTop + (rect.height - image.height * scale) / 2 + Math.max(...bounds.map(bound => bound[3])) * scale + 8;
                }
                root.style.setProperty('--chart-overlay-top', Math.min(Math.max(requestedTop, messageBottom, labelBottom), Math.max(0, stage.clientHeight - 48)) + 'px');
            };
            const move = (left, top) => {
                const space = limits();
                manual = {left: space.left ? Math.max(0, Math.min(left, space.left)) / space.left : 0, top: space.top ? Math.max(0, Math.min(top, space.top)) / space.top : 0};
                position();
            };
            const remember = () => {
                try {
                    localStorage.setItem(storageKey, JSON.stringify(manual));
                } catch (error) {}
            };
            root.addEventListener('pointerdown', event => {
                const handle = event.target.closest('.chart-panel-header');
                if (event.button !== 0 || !handle || event.target.closest('button')) return;
                event.preventDefault();
                drag = {id: event.pointerId, handle, x: event.clientX, y: event.clientY, left: root.offsetLeft, top: root.offsetTop};
                handle.setPointerCapture(event.pointerId);
                root.classList.add('is-dragging');
            });
            root.addEventListener('pointermove', event => {
                if (drag && event.pointerId === drag.id) move(drag.left + event.clientX - drag.x, drag.top + event.clientY - drag.y);
            });
            const finish = event => {
                if (!drag || event.pointerId !== drag.id) return;
                const handle = drag.handle;
                drag = null;
                root.classList.remove('is-dragging');
                if (handle.hasPointerCapture(event.pointerId)) handle.releasePointerCapture(event.pointerId);
                if (manual) remember();
            };
            ['pointerup', 'pointercancel', 'lostpointercapture'].forEach(name => root.addEventListener(name, finish));
            root.addEventListener('dblclick', event => {
                if (!event.target.closest('.chart-panel-header') || event.target.closest('button')) return;
                manual = null;
                root.style.removeProperty('left');
                root.style.removeProperty('right');
                try {
                    localStorage.removeItem(storageKey);
                } catch (error) {}
                position();
            });
            root.addEventListener('keydown', event => {
                if (!event.target.closest('.chart-panel-header') || event.target.closest('button') || !['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown'].includes(event.key)) return;
                event.preventDefault();
                const step = event.shiftKey ? 1 : 10;
                move(root.offsetLeft + (event.key === 'ArrowRight' ? step : event.key === 'ArrowLeft' ? -step : 0), root.offsetTop + (event.key === 'ArrowDown' ? step : event.key === 'ArrowUp' ? -step : 0));
                remember();
            });
            const stageObserver = new ResizeObserver(position);
            const mediaObserver = new ResizeObserver(position);
            stageObserver.observe(stage);
            if (media) mediaObserver.observe(media);
            this.resizeObservers = [stageObserver, mediaObserver];
            stage.addEventListener('chart-image-loaded', event => {
                if (this.dismissed) return;
                const currentMedia = stage.querySelector('#latest-image, #canvas');
                if (media !== currentMedia) {
                    if (media) mediaObserver.unobserve(media);
                    media = currentMedia;
                    if (media) mediaObserver.observe(media);
                }
                image = event.detail;
                position();
            });
            if (message) {
                this.mutationObserver = new MutationObserver(position);
                this.mutationObserver.observe(message, {attributes: true, childList: true, subtree: true});
            }
            position();
        }
        createPanel(definition, index) {
            const element = document.createElement('article');
            element.className = 'chart-panel';
            element.dataset.chartId = definition.id;
            const header = document.createElement('div');
            header.className = 'chart-panel-header';
            if (this.options.compact) {
                header.tabIndex = 0;
                header.title = 'Drag to move charts; double-click to reset';
            }
            const title = document.createElement('h2');
            const value = document.createElement('span');
            value.className = 'chart-value';
            value.textContent = '--';
            header.append(title, value);
            const plot = document.createElement('div');
            plot.className = 'chart-plot';
            const canvas = document.createElement('canvas');
            canvas.setAttribute('role', 'img');
            const empty = document.createElement('span');
            empty.className = 'chart-no-data';
            empty.textContent = this.options.compact ? 'No data' : 'No readings';
            plot.append(canvas, empty);
            element.append(header, plot);
            this.grid.append(element);
            const chart = new Chart(canvas, this.chartOptions(definition, index));
            return {element, title, value, chart, canvas};
        }
        chartOptions(definition, index) {
            const identifier = definition.id;
            const compact = this.options.compact;
            const bounds = this.options.axisLimits?.[identifier] || {};
            const suggestedMin = ['detection', 'histogram'].includes(identifier) ? definition.min ?? 0 : undefined;
            const color = compact ? '#38bdf8' : colors[index % colors.length];
            const datasets = identifier === 'histogram'
                ? ['red', 'green', 'blue', 'gray'].map((label, colorIndex) => ({
                    label,
                    data: [],
                    borderColor: ['#df827b', '#84b96b', '#69addb', '#a6b1b6'][colorIndex],
                    pointRadius: 0,
                }))
                : [{
                    label: definition.label,
                    data: [],
                    borderColor: color,
                    backgroundColor: color,
                    fill: false,
                    pointRadius: compact ? 2.7 * pixelsPerPoint / 2 : 3,
                    pointBorderWidth: compact ? 1.8 * pixelsPerPoint : undefined,
                    pointHitRadius: 8,
                    // Detection events can be closely spaced; automatic bar sizing
                    // would otherwise make every bar nearly invisible.
                    barThickness: identifier === 'detection' ? 2 : undefined,
                    borderWidth: compact ? 1.8 * pixelsPerPoint : undefined,
                    tension: compact ? 0 : .1,
                    spanGaps: false,
                }];
            const foreground = compact ? '#b9c4c4' : getComputedStyle(document.body).color;
            const temporal = identifier !== 'histogram';
            const axisFont = compact ? {size: 11 * pixelsPerPoint} : undefined;
            return {
                type: identifier === 'detection' ? 'bar' : 'line',
                data: {datasets},
                plugins: compact ? [{
                    id: 'imageChartScale',
                    beforeUpdate: chart => {
                        const scale = parseFloat(this.root.style.getPropertyValue('--chart-overlay-scale')) || 1;
                        chart.options.scales.x.ticks.font.size = chart.options.scales.y.ticks.font.size = 11 * pixelsPerPoint * scale;
                        chart.options.scales.x.border.width = chart.options.scales.y.border.width = .4 * pixelsPerPoint * scale;
                        chart.options.scales.y.grid.lineWidth = .5 * pixelsPerPoint * scale;
                        if (identifier !== 'histogram') chart.data.datasets.forEach(dataset => {
                            dataset.borderWidth = dataset.pointBorderWidth = 1.8 * pixelsPerPoint * scale;
                            dataset.pointRadius = 2.7 * pixelsPerPoint / 2 * scale;
                        });
                    },
                }] : [],
                options: {
                    responsive: true,
                    maintainAspectRatio: false,
                    animation: false,
                    interaction: {mode: 'index', intersect: false},
                    plugins: {
                        legend: {
                            display: identifier === 'histogram',
                            labels: {color: foreground, boxWidth: 10},
                        },
                        tooltip: {
                            callbacks: {
                                // Linear X values are epoch seconds, not display labels.
                                title: items => {
                                    const item = items[0];
                                    return item ? formatChartTimestamp(item.parsed.x, item.chart, compact) : '';
                                },
                            },
                        },
                    },
                    scales: {
                        x: {
                            display: true,
                            type: temporal ? 'linear' : 'category',
                            min: temporal && compact ? 0 : undefined,
                            max: temporal && compact ? (this.options.historySeconds || 900) : undefined,
                            afterBuildTicks: temporal ? axis => {
                                const scale = compact
                                    ? (parseFloat(this.root.style.getPropertyValue('--chart-overlay-scale')) || 1)
                                    : 1;
                                const count = Math.max(2, Math.floor(axis.width / (80 * scale)) + 1);
                                const minimum = compact ? 0 : axis.min;
                                const maximum = compact ? axis.max : axis.max;
                                axis.ticks = Array.from({length: count}, (_, index) => ({
                                    value: minimum + (maximum - minimum) * index / (count - 1),
                                }));
                            } : undefined,
                            border: compact ? {color: '#536564', width: .4 * pixelsPerPoint} : undefined,
                            grid: {
                                display: !compact,
                                drawTicks: false,
                                color: 'rgba(128,128,128,.12)',
                            },
                            ticks: {
                                color: foreground,
                                autoSkip: !compact,
                                minRotation: compact ? 0 : undefined,
                                maxRotation: compact ? 0 : undefined,
                                callback: temporal ? function(value) {
                                    if (compact) {
                                        if (!this.chart.$historyClock) return '';
                                        return formatAxisClock(this.chart.$historyClock - (this.max - value) * 1000);
                                    }
                                    return new Date(value * 1000).toLocaleTimeString([], {
                                        hour: '2-digit', minute: '2-digit', second: '2-digit',
                                    });
                                } : function(value) {
                                    const label = this.getLabelForValue(value);
                                    return identifier === 'histogram' ? label : String(label).slice(0, 5);
                                },
                                font: axisFont,
                            },
                        },
                        y: {
                            display: true,
                            beginAtZero: ['detection', 'histogram'].includes(identifier),
                            suggestedMin,
                            suggestedMax: identifier === 'detection' ? 1 : undefined,
                            min: bounds.min ?? undefined,
                            max: bounds.max ?? undefined,
                            bounds: identifier !== 'histogram' ? 'data' : undefined,
                            afterDataLimits: identifier !== 'histogram' ? axis => {
                                let lower = Infinity, upper = -Infinity;
                                axis.chart.data.datasets.forEach(dataset => dataset.data.forEach(point => {
                                    if (Number.isFinite(point?.y)) {
                                        lower = Math.min(lower, point.y);
                                        upper = Math.max(upper, point.y);
                                    }
                                }));
                                if (!Number.isFinite(lower)) {
                                    if (!Number.isFinite(axis.options.min) && !Number.isFinite(axis.options.max)) return;
                                    // Match the saved-image renderer's empty 0-1 range before applying fixed limits.
                                    lower = 0;
                                    upper = 1;
                                } else {
                                    if (identifier === 'detection') {
                                        lower = Math.min(lower, 0);
                                        upper = Math.max(upper, 1);
                                    }
                                    const stickyZero = identifier === 'detection' && lower === 0 && upper > 0;
                                    if (lower === upper) {
                                        const span = Math.abs(lower) * .05 || .05;
                                        lower -= span;
                                        upper += span;
                                    }
                                    const padding = (upper - lower) * .05;
                                    lower -= padding;
                                    upper += padding;
                                    if (stickyZero) lower = 0;
                                    if (Number.isFinite(axis.options.suggestedMin)) lower = Math.min(lower, axis.options.suggestedMin);
                                }
                                if (Number.isFinite(axis.options.min)) {
                                    lower = axis.options.min;
                                    if (!Number.isFinite(axis.options.max) && upper <= lower) upper = lower + Math.max(Math.abs(lower) * .05, 1);
                                }
                                if (Number.isFinite(axis.options.max)) {
                                    upper = axis.options.max;
                                    if (!Number.isFinite(axis.options.min) && lower >= upper) lower = upper - Math.max(Math.abs(upper) * .05, 1);
                                }
                                axis.min = lower;
                                axis.max = upper;
                            } : undefined,
                            afterBuildTicks: compact ? axis => {
                                axis.ticks = Array.from({length: 5}, (_, index) => ({value: axis.min + (axis.max - axis.min) * index / 4}));
                            } : undefined,
                            border: compact ? {color: '#536564', width: .4 * pixelsPerPoint} : undefined,
                            grid: {
                                color: compact ? 'rgba(203,213,211,.17)' : 'rgba(128,128,128,.12)',
                                lineWidth: compact ? .5 * pixelsPerPoint : undefined,
                            },
                            ticks: {
                                color: foreground,
                                autoSkip: !compact,
                                maxTicksLimit: compact ? 5 : undefined,
                                font: axisFont,
                            },
                        },
                    },
                },
            };
        }
        reconcile(definitions) {
            this.options.definitions = definitions;
            const availableIds = new Set(definitions.map(definition => definition.id));
            const wanted = this.options.ids.filter(identifier =>
                identifier === 'histogram' || availableIds.has(identifier)
            );
            if (this.options.compact) this.root.style.setProperty('--chart-overlay-columns', wanted.length > 1 ? '2' : '1');
            this.panels.forEach((panel, identifier) => {
                if (!wanted.includes(identifier)) {
                    panel.chart.destroy();
                    panel.element.remove();
                    this.panels.delete(identifier);
                }
            });
            wanted.forEach((identifier, index) => {
                const definition = definitions.find(item => item.id === identifier) || {id: 'histogram', label: 'Image histogram', min: 0};
                const bounds = this.options.axisLimits?.[identifier] || {};
                const suggestedMin = ['detection', 'histogram'].includes(identifier) ? definition.min ?? 0 : undefined;
                let panel = this.panels.get(identifier);
                if (!panel) {
                    panel = this.createPanel(definition, index);
                    this.panels.set(identifier, panel);
                }
                panel.title.textContent = definition.label;
                panel.title.title = definition.label;
                panel.canvas.setAttribute('aria-label', definition.label + ' history');
                if (identifier !== 'histogram') panel.chart.data.datasets[0].label = definition.label;
                panel.chart.options.scales.y.suggestedMin = suggestedMin;
                panel.chart.options.scales.y.min = bounds.min ?? undefined;
                panel.chart.options.scales.y.max = bounds.max ?? undefined;
                this.grid.append(panel.element);
            });
            let empty = this.root.querySelector('.chart-stream-empty');
            if (!wanted.length && !empty) {
                empty = document.createElement('p');
                empty.className = 'chart-stream-empty';
                empty.textContent = 'No charts selected';
                this.grid.append(empty);
            }
            if (wanted.length) empty?.remove();
        }
        requestParameters() {
            const parameters = new URLSearchParams({
                camera_id: this.options.cameraId,
                limit_s: this.history?.value || this.options.historySeconds || 900,
                timestamp: this.options.timestamp || 0,
                series: this.options.ids.filter(identifier => identifier !== 'histogram').join(','),
                histogram: this.options.ids.includes('histogram') ? '1' : '0',
            });
            if (this.options.compact) parameters.set('image_chart', '1');
            return parameters;
        }
        async fetchChartData(parameters, signal) {
            const response = await fetch(this.options.url + '?' + parameters, {signal, headers: {Accept: 'application/json'}});
            if (!response.ok) throw new Error('Chart request failed');
            return response.json();
        }
        updatePanel(panel, identifier, chartData, historySeconds) {
            const points = chartData[identifier] || [];
            if (identifier === 'histogram') {
                panel.chart.data.datasets.forEach(dataset => {
                    dataset.data = chartData.histogram?.[dataset.label] || [];
                });
                panel.element.dataset.empty = String(!panel.chart.data.datasets.some(dataset => dataset.data.length));
                panel.value.textContent = '';
            } else {
                if (this.options.compact) {
                    const series = prepareOverlaySeries(points, historySeconds);
                    panel.chart.$historyClock = series.historyClock;
                    panel.chart.options.scales.x.max = historySeconds;
                    panel.chart.data.datasets[0].data = series.points;
                } else {
                    panel.chart.data.datasets[0].data = points;
                }
                const reading = points.at(-1)?.y;
                panel.value.textContent = Number.isFinite(reading) ? new Intl.NumberFormat(undefined, this.options.compact ? {maximumSignificantDigits: 4, useGrouping: false} : {maximumFractionDigits: 1}).format(reading) : this.options.compact ? '---' : '--';
                panel.element.dataset.empty = String(!points.some(point => Number.isFinite(point.y)));
            }
            panel.chart.update('none');
        }
        renderChartData(data, historySeconds) {
            // Selections can change while this page remains open, including from
            // an empty state where there are no panels to drive normal refreshes.
            const selectedIds = this.options.compact
                ? data.chart_settings?.OVERLAY_IDS
                : data.chart_settings?.VISIBLE_IDS;
            const previousIds = this.options.ids;
            const selectionChanged = Array.isArray(selectedIds)
                && needsSelectedSeriesRefresh(previousIds, selectedIds, data.chart_data || {});
            if (Array.isArray(selectedIds)) this.options.ids = [...selectedIds];
            if (data.chart_settings?.AXIS_LIMITS) {
                this.options.axisLimits = data.chart_settings.AXIS_LIMITS;
            }
            this.reconcile(data.chart_definitions || this.options.definitions);
            this.panels.forEach((panel, identifier) => this.updatePanel(panel, identifier, data.chart_data, historySeconds));
            return selectionChanged;
        }
        async refresh() {
            clearTimeout(this.timer);
            this.controller?.abort();
            if (document.hidden || this.dismissed) return;
            const generation = ++this.generation;
            this.controller = new AbortController();
            this.status.textContent = this.options.compact ? '' : 'Updating';
            this.root.setAttribute('aria-busy', 'true');
            const parameters = this.requestParameters();
            try {
                const data = await this.fetchChartData(parameters, this.controller.signal);
                if (generation !== this.generation) return;
                const selectionNeedsRefresh = this.renderChartData(data, Number(parameters.get('limit_s')));
                this.status.textContent = data.message || (this.options.compact ? '' : 'Updated ' + new Date().toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'}));
                this.root.dataset.state = 'ready';
                // The response may predate a newly selected series. Fetch it now
                // rather than leaving the panel empty until the next polling cycle.
                if (selectionNeedsRefresh) {
                    this.refresh();
                    return;
                }
            } catch (error) {
                if (error.name !== 'AbortError') {
                    this.status.textContent = 'Charts unavailable';
                    this.root.dataset.state = 'error';
                }
            } finally {
                if (generation === this.generation) {
                    this.root.setAttribute('aria-busy', 'false');
                    if (!this.options.timestamp && !document.hidden) this.timer = setTimeout(() => this.refresh(), Math.max(5000, this.options.refreshInterval || 15000));
                }
            }
        }
    }
    function init() {
        document.querySelectorAll('[data-chart-stream]').forEach(root => {
            const options = JSON.parse(document.getElementById(root.dataset.chartOptions).textContent);
            new ChartStream(root, options);
        });
    }
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
    else init();
})();
