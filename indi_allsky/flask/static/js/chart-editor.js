(() => {
    function initEditor(root) {
        const field = document.getElementById('CHARTS__CONFIG');
        const settings = JSON.parse(field.value); // Server-normalized configuration; this object owns editor state.
        const options = JSON.parse(document.getElementById('chart-editor-options').textContent);
        const list = root.querySelector('[data-chart-list]');
        const error = document.getElementById('CHARTS__CONFIG-error');
        const inputClasses = 'tw:input tw:input-bordered tw:input-sm tw:bg-base-100';
        const selectClasses = 'tw:select tw:select-bordered tw:select-sm tw:bg-base-100';
        const checkboxClasses = 'tw:checkbox tw:checkbox-sm tw:checkbox-primary';
        function syncConfigurationField() {
            field.value = JSON.stringify(settings);
            root.querySelector('[data-chart-count]').textContent = settings.CUSTOM.length + ' custom charts';
            root.querySelector('[data-chart-add]').disabled = settings.CUSTOM.length >= options.maximum;
            field.dispatchEvent(new Event('change', {bubbles: true}));
        }
        function selection(key, identifier, checked) {
            const selectedIds = settings[key];
            if (
                checked && key !== 'VISIBLE_IDS' &&
                !selectedIds.includes(identifier) && selectedIds.length >= options.imageMaximum
            ) {
                const destination = key === 'OVERLAY_IDS' ? 'Browser' : 'Saved image';
                error.textContent = 'Only ' + options.imageMaximum + ' charts are allowed for ' + destination + '.';
                error.dataset.selectionLimit = 'true';
                error.style.display = 'block';
                error.scrollIntoView({block: 'nearest'});
                return false;
            }
            if (error.dataset.selectionLimit) {
                error.style.display = 'none';
                delete error.dataset.selectionLimit;
            }
            settings[key] = selectedIds.filter(value => value !== identifier);
            if (checked) settings[key].push(identifier);
            syncConfigurationField();
            return true;
        }
        function label(text, input, className = '') {
            const wrapper = document.createElement('label');
            wrapper.className = className;
            const caption = document.createElement('span');
            caption.textContent = text;
            wrapper.append(caption, input);
            return wrapper;
        }
        function check(text, key, identifier) {
            const input = document.createElement('input');
            input.type = 'checkbox';
            input.className = checkboxClasses;
            input.checked = settings[key].includes(identifier);
            input.addEventListener('change', () => {
                if (!selection(key, identifier, input.checked)) input.checked = false;
            });
            return label(text, input, 'chart-check');
        }
        function button(title, icon, callback, disabled = false) {
            const element = document.createElement('button');
            element.type = 'button';
            element.className = 'chart-icon-button';
            element.title = title;
            element.setAttribute('aria-label', title);
            element.disabled = disabled;
            const glyph = document.createElement('i');
            glyph.className = 'tw:icon-[lucide--' + icon + '] tw:w-4 tw:h-4';
            element.append(glyph);
            element.addEventListener('click', callback);
            return element;
        }
        function axisControl(identifier, name) {
            const details = document.createElement('details');
            details.className = 'chart-axis-control';
            details.dataset.axisId = identifier;
            const summary = document.createElement('summary');
            summary.className = 'chart-icon-button';
            summary.title = 'Y-axis limits';
            summary.setAttribute('aria-label', 'Y-axis limits for ' + name);
            const icon = document.createElement('i');
            icon.className = 'tw:icon-[lucide--sliders] tw:w-4 tw:h-4';
            summary.append(icon);
            const popup = document.createElement('div');
            popup.className = 'chart-axis-popup';
            const heading = document.createElement('strong');
            heading.textContent = 'Y-axis limits';
            popup.append(heading);
            const inputs = document.createElement('div');
            inputs.className = 'chart-axis-inputs';
            ['min', 'max'].forEach(key => {
                const input = document.createElement('input');
                input.type = 'number';
                input.step = 'any';
                input.className = inputClasses;
                input.placeholder = 'Auto';
                input.dataset.axisLimit = key;
                input.value = settings.AXIS_LIMITS[identifier]?.[key] ?? '';
                input.addEventListener('input', () => {
                    if (input.validity.badInput) return;
                    const bounds = settings.AXIS_LIMITS[identifier] || {min: null, max: null};
                    const value = input.value === '' ? null : input.valueAsNumber;
                    if (value !== null && !Number.isFinite(value)) return;
                    bounds[key] = value;
                    if (bounds.min === null && bounds.max === null) {
                        delete settings.AXIS_LIMITS[identifier];
                    } else {
                        settings.AXIS_LIMITS[identifier] = bounds;
                    }
                    summary.dataset.custom = String(Boolean(settings.AXIS_LIMITS[identifier]));
                    syncConfigurationField();
                });
                inputs.append(label(key === 'min' ? 'Minimum' : 'Maximum', input));
            });
            popup.append(inputs);
            details.append(summary, popup);
            summary.dataset.custom = String(Boolean(settings.AXIS_LIMITS[identifier]));
            details.addEventListener('toggle', () => {
                if (!details.open) return;
                root.querySelectorAll('.chart-axis-control[open]').forEach(other => {
                    if (other !== details) other.open = false;
                });
                const anchor = summary.getBoundingClientRect();
                popup.style.left = Math.max(16, Math.min(anchor.left, innerWidth - popup.offsetWidth - 16)) + 'px';
                popup.style.top = Math.max(16, Math.min(anchor.bottom + 6, innerHeight - popup.offsetHeight - 16)) + 'px';
            });
            details.addEventListener('keydown', event => {
                if (event.key === 'Escape') {
                    details.open = false;
                    summary.focus();
                }
            });
            return details;
        }
        root.addEventListener('click', event => {
            root.querySelectorAll('.chart-axis-control[open]').forEach(details => {
                if (!details.contains(event.target)) details.open = false;
            });
        });
        root.closest('form')?.addEventListener('submit', event => {
            const invalid = [...root.querySelectorAll('[data-axis-limit]')].find(input => input.validity.badInput);
            if (invalid) {
                event.preventDefault();
                event.stopImmediatePropagation();
                invalid.closest('details').open = true;
                invalid.focus();
                error.textContent = 'Enter a numeric chart axis limit or leave it automatic.';
                error.style.display = 'block';
            }
        }, true);
        const form = root.closest('form');
        if (form?.dataset.chartSaveUrl) {
            const manage = document.querySelector('[data-chart-manage]');
            const closeSettings = () => {
                form.hidden = true;
                manage?.setAttribute('aria-expanded', 'false');
                if (window.location.hash === '#chart-settings') {
                    window.history.replaceState(window.history.state, '', window.location.pathname + window.location.search);
                }
            };
            if (window.location.hash === '#chart-settings') {
                form.hidden = false;
                manage?.setAttribute('aria-expanded', 'true');
            } else {
                closeSettings();
            }
            manage?.addEventListener('click', () => {
                form.hidden = !form.hidden;
                manage.setAttribute('aria-expanded', String(!form.hidden));
                if (!form.hidden) form.scrollIntoView({block: 'start'});
            });
            window.addEventListener('pagehide', closeSettings);
            window.addEventListener('pageshow', event => {
                if (event.persisted) closeSettings();
            });
            async function saveConfiguration(event) {
                event.preventDefault();
                const submit = form.querySelector('[type="submit"]');
                submit.disabled = true;
                error.style.display = 'none';
                try {
                    const csrfToken = form.querySelector('[name="csrf_token"]')?.value || '';
                    const response = await fetch(form.dataset.chartSaveUrl, {
                        method: 'POST', headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrfToken},
                        body: JSON.stringify({CHARTS__CONFIG: field.value, csrf_token: csrfToken,
                            RELOAD_ON_SAVE: form.querySelector('[name="RELOAD_ON_SAVE"]').checked})
                    });
                    if (response.redirected) {
                        window.location.assign(response.url);
                        return;
                    }
                    const result = await response.json().catch(() => null);
                    if (!response.ok) {
                        const messages = result && typeof result === 'object' ? Object.values(result).flat() : [];
                        throw new Error(messages.join(' ') || 'Chart settings save failed (HTTP ' + response.status + ').');
                    }
                    if (!result || typeof result !== 'object') throw new Error('The server returned an invalid chart settings response.');
                    window.location.reload();
                } catch (failure) {
                    error.textContent = failure.message || 'Unable to save chart settings.';
                    error.style.display = 'block';
                } finally {
                    submit.disabled = false;
                }
            }
            form.addEventListener('submit', saveConfiguration);
        }
        function renderCustomCharts() {
            list.replaceChildren();
            settings.CUSTOM.forEach((definition, index) => {
                const row = document.createElement('div');
                row.className = 'chart-editor-row';
                row.dataset.chartId = definition.id;
                const name = document.createElement('input');
                name.type = 'text';
                name.className = inputClasses;
                name.maxLength = 80;
                name.value = definition.label;
                name.placeholder = 'Sensor name';
                name.addEventListener('input', () => {
                    definition.label = name.value;
                    syncConfigurationField();
                });
                const source = document.createElement('select');
                source.className = selectClasses;
                Object.entries(options.sources).forEach(([group, choices]) => {
                    const optgroup = document.createElement('optgroup');
                    optgroup.label = group;
                    choices.forEach(([value, text]) => {
                        const choice = document.createElement('option');
                        choice.value = value;
                        choice.textContent = text;
                        optgroup.append(choice);
                    });
                    source.append(optgroup);
                });
                source.value = definition.source;
                source.addEventListener('change', () => {
                    definition.source = source.value;
                    syncConfigurationField();
                });
                const actions = document.createElement('div');
                actions.className = 'chart-row-actions';
                function move(direction) {
                    const destination = index + direction;
                    [settings.CUSTOM[index], settings.CUSTOM[destination]] = [
                        settings.CUSTOM[destination], settings.CUSTOM[index],
                    ];
                    renderCustomCharts();
                    syncConfigurationField();
                    list.querySelector('[data-chart-id="' + definition.id + '"] input').focus();
                }
                actions.append(button('Move chart up', 'arrow-up-circle', () => move(-1), index === 0),
                    button('Move chart down', 'chevron-down', () => move(1), index === settings.CUSTOM.length - 1),
                    button('Remove chart', 'trash-2', () => {
                        settings.CUSTOM.splice(index, 1);
                        settings.VISIBLE_IDS = settings.VISIBLE_IDS.filter(value => value !== definition.id);
                        settings.OVERLAY_IDS = settings.OVERLAY_IDS.filter(value => value !== definition.id);
                        settings.SAVED_IMAGE_IDS = settings.SAVED_IMAGE_IDS.filter(value => value !== definition.id);
                        delete settings.AXIS_LIMITS[definition.id];
                        renderCustomCharts();
                        syncConfigurationField();
                    }));
                row.append(label('Name', name), label('Source', source, 'chart-source'), axisControl(definition.id, definition.label || definition.source),
                    check('History', 'VISIBLE_IDS', definition.id), check('Browser', 'OVERLAY_IDS', definition.id),
                    check('Saved image', 'SAVED_IMAGE_IDS', definition.id), actions);
                list.append(row);
            });
        }
        function renderBuiltinCharts() {
            const builtinList = root.querySelector('[data-builtin-charts]');
            [...options.builtins, {id: 'histogram', label: 'Image histogram'}].forEach(definition => {
                const row = document.createElement('div');
                row.className = 'chart-builtin-row';
                const name = document.createElement('span');
                name.textContent = definition.label;
                row.append(name, check('History', 'VISIBLE_IDS', definition.id));
                if (definition.id !== 'histogram') row.append(check('Browser', 'OVERLAY_IDS', definition.id),
                    check('Saved image', 'SAVED_IMAGE_IDS', definition.id), axisControl(definition.id, definition.label));
                builtinList.append(row);
            });
        }
        function addCustomChart() {
            if (settings.CUSTOM.length >= options.maximum) return;
            const randomValues = crypto.getRandomValues(new Uint32Array(4));
            const identifier = 'custom_' + Array.from(
                randomValues, value => value.toString(16).padStart(8, '0'),
            ).join('_');
            settings.CUSTOM.push({id: identifier, source: 'sensor_user_10', label: '', min: null});
            settings.VISIBLE_IDS.push(identifier);
            renderCustomCharts();
            syncConfigurationField();
            list.lastElementChild.querySelector('input').focus();
        }
        function setupPreferences() {
            root.querySelectorAll('[data-chart-preference]').forEach(input => {
                const key = input.dataset.chartPreference;
                input.value = settings[key];
                if (input.tagName === 'SELECT' && input.value === '') {
                    const choice = new Option(settings[key] + ' seconds', settings[key], true, true);
                    input.append(choice);
                }
                const displayValue = () => {
                    if (key !== 'OVERLAY_OPACITY') return;
                    const value = input.value + '%';
                    root.querySelector('[data-chart-opacity-value]').value = value;
                    input.title = value;
                    input.setAttribute('aria-valuetext', value);
                };
                const change = () => {
                    settings[key] = Number(input.value);
                    displayValue();
                    syncConfigurationField();
                };
                input.addEventListener('change', change);
                if (input.type === 'range') input.addEventListener('input', change);
                displayValue();
            });
        }
        renderBuiltinCharts();
        root.querySelector('[data-chart-add]').addEventListener('click', addCustomChart);
        setupPreferences();
        renderCustomCharts();
        syncConfigurationField();
    }
    function init() {
        document.querySelectorAll('[data-chart-editor]').forEach(initEditor);
    }
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
    else init();
})();
