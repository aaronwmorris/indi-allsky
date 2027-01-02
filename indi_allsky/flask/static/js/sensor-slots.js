(() => {
    'use strict';
    const list = document.getElementById('sensor-slot-list');
    if (!list) return;
    const cards = [...list.querySelectorAll('[data-sensor-slot]')];
    const add = document.getElementById('add-sensor-slot');
    const status = document.getElementById('sensor-slot-status');
    const counts = JSON.parse(list.dataset.sensorCounts);
    const defaults = JSON.parse(list.dataset.sensorDefaults);
    const sensorField = (card, name) => card.querySelector('[id="TEMP_SENSOR__' + card.dataset.sensorSlot + '_' + name + '"]');
    // Removed cards are still submitted, so restore the letter defaults instead of keeping the old device's values.
    const resetSensorCard = card => {
        Object.entries(defaults[card.dataset.sensorSlot]).forEach(([name, value]) => {
            const field = sensorField(card, name);
            if (!field) return;
            field.value = value;
            field.classList.remove('tw:input-error', 'tw:select-error', 'tw:toggle-error', 'is-invalid');
        });
        card.querySelectorAll('[id^="TEMP_SENSOR__"][id$="-error"]').forEach(error => {
            error.textContent = '';
            error.style.display = 'none';
        });
        card.querySelectorAll('.allsky-dyn-error').forEach(error => error.remove());
    };
    const chartSelects = [...document.querySelectorAll('select[id^="CHARTS__CUSTOM_SLOT_"]')];
    // Camera temperature always exists and is never an A-Z device reading slot.
    const fallbackChartSource = 'sensor_user_0';
    // Chart slots cannot be cleared, so drop the removed device's names and move its charts to the fallback source.
    const releaseChartSources = card => {
        const start = Number(sensorField(card, 'USER_VAR_SLOT').value.replace('sensor_user_', ''));
        const count = counts[sensorField(card, 'CLASSNAME').value];
        if (!Number.isInteger(start) || !Number.isInteger(count) || count < 1) return [];
        const sources = new Set(Array.from({length: count}, (_, offset) => 'sensor_user_' + (start + offset)));
        const affected = [];
        chartSelects.forEach(select => {
            [...select.options].filter(option => sources.has(option.value)).forEach(option => {
                option.textContent = 'User Slot ' + option.value.replace('sensor_user_', '');
            });
            if (!sources.has(select.value)) return;
            const fallback = [...select.options].find(option => option.value === fallbackChartSource) ||
                [...select.options].find(option => !sources.has(option.value));
            if (!fallback) return;
            select.value = fallback.value;
            select.dispatchEvent(new Event('change', {bubbles: true}));
            const chart = select.id.replace('CHARTS__CUSTOM_SLOT_', '');
            affected.push(chart);
            const hint = document.getElementById(select.id + '-error');
            if (hint) {
                hint.textContent = 'Sensor ' + card.dataset.sensorSlot + ' was removed; switched to ' +
                    fallback.textContent.trim() + '. Choose another source if needed.';
                hint.style.display = 'block';
                select.addEventListener('change', () => {
                    hint.textContent = '';
                    hint.style.display = 'none';
                }, {once: true});
            }
        });
        return affected;
    };
    const updateAddButton = () => {
        add.disabled = cards.every(card => !card.hidden);
        add.textContent = add.disabled ? 'All 26 sensor slots added' : 'Add sensor';
    };
    list.addEventListener('sensor-errors', updateAddButton);
    const findAvailableReadingSlot = (card, count) => {
        const used = new Set();
        cards.filter(other => other !== card && !other.hidden).forEach(other => {
            const start = Number(sensorField(other, 'USER_VAR_SLOT').value.replace('sensor_user_', ''));
            const size = counts[sensorField(other, 'CLASSNAME').value] ?? 1;
            for (let offset = 0; offset < size; offset++) used.add(start + offset);
        });
        const fits = start => start >= 10 && start + count <= 60 &&
            Array.from({length: count}, (_, offset) => start + offset).every(index => !used.has(index));
        const current = Number(sensorField(card, 'USER_VAR_SLOT').value.replace('sensor_user_', ''));
        if (fits(current)) return 'sensor_user_' + current;
        for (let start = 10; start + count <= 60; start++) {
            if (fits(start)) {
                return 'sensor_user_' + start;
            }
        }
        return null;
    };
    function addSensorCard() {
        const card = cards.find(candidate => candidate.hidden);
        if (!card) return;
        card.hidden = false;
        card.querySelector('input[type="checkbox"]').checked = true;
        const slot = findAvailableReadingSlot(card, 1);
        if (slot) sensorField(card, 'USER_VAR_SLOT').value = slot;
        status.textContent = 'Sensor ' + card.dataset.sensorSlot + ' added. Select a driver and save to enable it.';
        sensorField(card, 'CLASSNAME').focus();
        updateAddButton();
    }
    function removeSensorCard(event) {
        const remove = event.target.closest('[data-remove-sensor]');
        if (!remove) return;
        event.stopPropagation();
        const card = remove.closest('[data-sensor-slot]');
        const charts = releaseChartSources(card);
        resetSensorCard(card);
        sensorField(card, 'CLASSNAME').dispatchEvent(new Event('change', {bubbles: true}));
        card.hidden = true;
        status.textContent = 'Sensor ' + card.dataset.sensorSlot + ' removed. Save to apply the change.' +
            (charts.length ? ' Chart slot' + (charts.length > 1 ? 's ' : ' ') + charts.join(', ') +
                (charts.length > 1 ? ' were' : ' was') + ' using its readings and now use' + (charts.length > 1 ? '' : 's') +
                ' the camera temperature; review on the Admin tab.' : '');
        updateAddButton();
        add.focus();
    }
    function assignReadingSlotForDriver(event) {
        const card = event.target.closest('[data-sensor-slot]');
        if (!card || event.target !== sensorField(card, 'CLASSNAME') || !event.target.value) return;
        // Drivers with invalid metadata have no count; the server reports that error on save.
        if (!Number.isInteger(counts[event.target.value])) return;
        const slot = findAvailableReadingSlot(card, counts[event.target.value]);
        const slotField = sensorField(card, 'USER_VAR_SLOT');
        if (slot && slot !== slotField.value) {
            slotField.value = slot;
            // Other controls list sensors by slot and refresh on this event.
            slotField.dispatchEvent(new Event('change', {bubbles: true}));
        } else if (!slot) {
            status.textContent = 'Not enough free reading slots for this driver. Adjust initial slots or remove another sensor before saving.';
        }
    }
    add.addEventListener('click', addSensorCard);
    list.addEventListener('click', removeSensorCard);
    list.addEventListener('change', assignReadingSlotForDriver);
    cards.filter(card => !card.hidden).forEach(card => {
        card.querySelector('input[type="checkbox"]').checked = false;
    });
    updateAddButton();
})();
