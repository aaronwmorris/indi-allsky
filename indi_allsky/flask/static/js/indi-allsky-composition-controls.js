// Layout, zoom, visibility and logo-upload controls for the composition editor.
(function() {
    function initCompositionEditorLayout() {
        const tab = document.getElementById('nav-overlays');
        const root = tab && tab.firstElementChild;
        if (!root || root.dataset.compositionEditorLayout === 'true') return;

        const previewSection = root.querySelector('[aria-labelledby="image-label-preview-heading"]');
        const heading = root.firstElementChild;
        if (!previewSection || !heading) return;

        const layout = document.createElement('div');
        layout.className = 'indi-composition-editor-grid';

        const previewPane = document.createElement('div');
        previewPane.className = 'indi-composition-preview-pane';

        const controlsPane = document.createElement('div');
        controlsPane.className = 'indi-composition-controls-pane';

        root.insertBefore(layout, heading.nextSibling);
        previewPane.appendChild(previewSection);

        // Keep the existing WTForms controls and their original DOM IDs intact.
        // Moving their containing cards changes only the presentation, not how
        // configuration values are submitted or validated.
        while (layout.nextSibling) {
            controlsPane.appendChild(layout.nextSibling);
        }

        layout.append(previewPane, controlsPane);
        root.dataset.compositionEditorLayout = 'true';
    }

    function initCompositionEditorTools() {
        if (typeof document.querySelector !== 'function' || typeof document.createElement !== 'function') return;
        const section = document.querySelector('#nav-overlays [aria-labelledby="image-label-preview-heading"]');
        const canvas = document.getElementById('IMAGE_LABEL_TEMPLATE-canvas');
        const renderedImage = document.getElementById('IMAGE_LABEL_TEMPLATE-rendered');
        if (!section || !canvas || !renderedImage || section.dataset.editorToolsReady === 'true') return;
        section.dataset.editorToolsReady = 'true';

        const toolbar = document.createElement('div');
        toolbar.className = 'indi-composition-toolbar';
        toolbar.setAttribute('role', 'toolbar');
        toolbar.setAttribute('aria-label', 'Composition preview tools');

        function makeButton(parent, label, title, action) {
            const button = document.createElement('button');
            button.type = 'button';
            button.className = 'tw:btn tw:btn-sm tw:btn-outline';
            button.textContent = label;
            button.title = title;
            button.setAttribute('aria-label', title);
            button.addEventListener('click', action);
            parent.appendChild(button);
            return button;
        }

        const form = section.closest('form') || document.querySelector('#nav-overlays form');
        const viewport = document.getElementById('IMAGE_LABEL_TEMPLATE-viewport');

        const MIN_ZOOM = 0.5;
        const MAX_ZOOM = 3;
        const ZOOM_STEP = 0.25;
        let zoom = 1;

        const zoomGroup = document.createElement('div');
        zoomGroup.className = 'tw:join';
        toolbar.appendChild(zoomGroup);
        const zoomOut = makeButton(zoomGroup, '−', 'Zoom preview out', function() {
            setZoom(zoom - ZOOM_STEP);
        });
        const zoomReset = makeButton(zoomGroup, '100%', 'Reset preview zoom', function() {
            setZoom(1);
        });
        const zoomIn = makeButton(zoomGroup, '+', 'Zoom preview in', function() {
            setZoom(zoom + ZOOM_STEP);
        });
        [zoomOut, zoomReset, zoomIn].forEach(function(button) {
            button.classList.add('tw:join-item');
        });
        const previewFullSize = makeButton(toolbar, 'Preview at full size', 'Preview the rendered image at full size in a new tab (view only)', async function() {
            // Browsers block top-level navigation to data: URLs, so open a Blob URL.
            const image = await fetch(renderedImage.src);
            const url = URL.createObjectURL(await image.blob());
            window.open(url, '_blank', 'noopener');
            window.setTimeout(function() { URL.revokeObjectURL(url); }, 60000);
        });

        const resetButton = document.getElementById('IMAGE_LABEL_TEMPLATE-default-position');
        if (resetButton) toolbar.appendChild(resetButton);

        // Zoom inside a fixed-size viewport so an enlarged image scrolls instead
        // of covering the neighbouring controls.
        function setZoom(value) {
            const previousZoom = zoom;
            zoom = Math.max(MIN_ZOOM, Math.min(MAX_ZOOM, value));
            canvas.style.width = (zoom * 100) + '%';
            if (viewport) {
                const centreX = viewport.scrollLeft + viewport.clientWidth / 2;
                const centreY = viewport.scrollTop + viewport.clientHeight / 2;
                viewport.style.aspectRatio = zoom > 1 && renderedImage.naturalWidth
                    ? renderedImage.naturalWidth + ' / ' + renderedImage.naturalHeight
                    : '';
                viewport.scrollLeft = centreX * zoom / previousZoom - viewport.clientWidth / 2;
                viewport.scrollTop = centreY * zoom / previousZoom - viewport.clientHeight / 2;
            }
            updateToolbar();
        }

        function updateToolbar() {
            const ready = renderedImage.naturalWidth > 0;
            const percent = Math.round(zoom * 100) + '%';
            zoomReset.textContent = percent;
            zoomReset.setAttribute('aria-label', 'Preview zoom ' + percent + '. Reset to 100%');
            zoomOut.disabled = !ready || zoom <= MIN_ZOOM;
            zoomReset.disabled = !ready;
            zoomIn.disabled = !ready || zoom >= MAX_ZOOM;
            previewFullSize.disabled = !ready;
        }
        renderedImage.addEventListener('load', updateToolbar);
        updateToolbar();

        const previewHeader = section.querySelector(':scope > div');
        if (previewHeader) previewHeader.insertAdjacentElement('afterend', toolbar);
        else section.insertBefore(toolbar, section.firstChild);

        const previewPane = canvas.parentElement;

        // Clicking the preview opens the composition itself in browser full-screen.
        // Escape or the in-preview control returns to the editor.
        if (previewPane && typeof canvas.requestFullscreen === 'function') {
            const fullscreenButton = document.createElement('button');
            fullscreenButton.type = 'button';
            fullscreenButton.className = 'tw:btn tw:btn-sm tw:btn-neutral indi-composition-fullscreen-exit';
            fullscreenButton.textContent = 'Exit full screen';
            fullscreenButton.setAttribute('aria-label', 'Exit full-screen preview');
            canvas.appendChild(fullscreenButton);

            function updatePreviewFullscreen() {
                const active = document.fullscreenElement === canvas;
                fullscreenButton.style.display = active ? 'block' : 'none';
                canvas.style.cursor = active ? 'default' : 'zoom-in';
            }

            let previewPointerStart = null;
            canvas.addEventListener('pointerdown', function(event) {
                previewPointerStart = {x: event.clientX, y: event.clientY};
            }, true);
            canvas.addEventListener('pointercancel', function() {
                previewPointerStart = null;
            }, true);
            canvas.addEventListener('click', function(event) {
                const start = previewPointerStart;
                previewPointerStart = null;
                if (start && Math.hypot(event.clientX - start.x, event.clientY - start.y) > 5) return;
                if (event.target.closest && event.target.closest('.composition-overlay-handle, button, input, select, textarea')) return;
                if (document.fullscreenElement === canvas) return;
                canvas.requestFullscreen().catch(function(error) {
                    console.warn('Unable to open composition preview full-screen:', error);
                });
            });
            fullscreenButton.addEventListener('click', function(event) {
                event.stopPropagation();
                if (document.fullscreenElement === canvas && document.exitFullscreen) {
                    document.exitFullscreen();
                }
            });
            document.addEventListener('fullscreenchange', updatePreviewFullscreen);

            updatePreviewFullscreen();
        }

        const previewControls = document.getElementById('IMAGE_LABEL_TEMPLATE-preview-controls');

        // Text-group visibility controls.
        // Expose each existing # xy text block as an independent visibility switch.
        const templateField = form && form.querySelector('[name="IMAGE_LABEL_TEMPLATE"]');
        const disabledField = form && form.querySelector('[name="IMAGE_LABEL_GROUPS_DISABLED"]');
        if (templateField && disabledField && previewControls) {
            const groupPanel = document.createElement('div');
            groupPanel.className = 'tw:rounded-[var(--radius-box)] tw:border tw:border-base-300 tw:p-3 tw:flex tw:flex-col tw:gap-2';
            const groupHeading = document.createElement('span');
            groupHeading.className = 'tw:text-xs tw:font-semibold tw:text-base-content';
            groupHeading.textContent = 'Text group visibility';
            groupPanel.appendChild(groupHeading);
            const groupHelp = document.createElement('span');
            groupHelp.className = 'tw:text-[0.7rem] tw:text-base-content/60';
            groupHelp.textContent = 'Each color matches the group\'s box in the preview. Hidden groups keep their saved text and position. To rename a group, use its Name box under Label content.';
            groupPanel.appendChild(groupHelp);

            let renderedGroupsKey = null;
            function renderGroupControls() {
                const groups = window.IndiAllSkyTextGroups.getGroups(templateField.value, renderedImage);
                // Rebuild only when a group changes so toggles keep keyboard focus.
                const groupsKey = JSON.stringify(groups);
                if (groupsKey === renderedGroupsKey) return;
                renderedGroupsKey = groupsKey;
                groupPanel.querySelectorAll('[data-label-group-control]').forEach(function(node) {
                    node.remove();
                });
                const disabled = new Set(disabledField.value.split(',').map(function(value) {
                    return value.trim();
                }).filter(Boolean));
                groups.forEach(function(group) {
                    const groupId = group.visibilityId;
                    const label = document.createElement('label');
                    label.dataset.labelGroupControl = 'true';
                    label.className = 'indi-text-group-control tw:flex tw:items-center tw:justify-between tw:gap-3 tw:text-xs';
                    if (group.colorIndex !== null) label.setAttribute('data-text-group-color', group.colorIndex);
                    const text = document.createElement('span');
                    text.textContent = group.name;
                    const checkbox = document.createElement('input');
                    checkbox.type = 'checkbox';
                    checkbox.className = 'tw:toggle tw:toggle-primary tw:toggle-sm';
                    checkbox.checked = !disabled.has(String(groupId));
                    checkbox.setAttribute('aria-label', 'Show ' + group.name);
                    checkbox.addEventListener('change', function() {
                        if (checkbox.checked) disabled.delete(String(groupId));
                        else disabled.add(String(groupId));
                        disabledField.value = Array.from(disabled).filter(function(value) {
                            return /^\d+$/.test(value);
                        }).sort(function(a, b) {
                            return Number(a) - Number(b);
                        }).join(',');
                        disabledField.dispatchEvent(new Event('input', {bubbles: true}));
                        disabledField.dispatchEvent(new Event('change', {bubbles: true}));
                        templateField.dispatchEvent(new Event('input', {bubbles: true}));
                    });
                    label.appendChild(text);
                    label.appendChild(checkbox);
                    groupPanel.appendChild(label);
                });
            }
            renderGroupControls();
            templateField.addEventListener('input', renderGroupControls);
            // Position names depend on the image size, known once the preview loads.
            renderedImage.addEventListener('load', renderGroupControls);
            previewControls.insertAdjacentElement('afterbegin', groupPanel);
        }

        // Logo upload.
        // Uploads are validated server-side; only the returned server path is
        // written into the existing LOGO_OVERLAY configuration field.
        const logoInput = document.getElementById('LOGO_OVERLAY-upload');
        const logoButton = document.getElementById('LOGO_OVERLAY-upload-button');
        const logoStatus = document.getElementById('LOGO_OVERLAY-upload-status');
        const logoPathField = form && form.querySelector('[name="LOGO_OVERLAY"]');
        const logoUploadConfigElement = document.getElementById('IMAGE_LABEL_GROUPS_DISABLED-field');
        if (logoInput && logoButton && logoStatus && logoPathField && logoUploadConfigElement) {
            logoButton.addEventListener('click', async function() {
                const file = logoInput.files && logoInput.files[0];
                if (!file) {
                    logoStatus.textContent = 'Choose a transparent PNG first.';
                    return;
                }
                if (file.size > 5 * 1024 * 1024) {
                    logoStatus.textContent = 'Logo files must be 5 MB or smaller.';
                    return;
                }
                const csrfField = form.querySelector('[name="csrf_token"]');
                const data = new FormData();
                data.append('logo', file);
                if (csrfField) data.append('csrf_token', csrfField.value);
                logoButton.disabled = true;
                logoStatus.textContent = 'Uploading and validating logo…';
                try {
                    const response = await fetch(logoUploadConfigElement.dataset.logoUploadUrl, {
                        method: 'POST',
                        body: data,
                        credentials: 'same-origin'
                    });
                    const result = await response.json();
                    if (!response.ok || !result.path) {
                        throw new Error(result.error || 'Logo upload failed.');
                    }
                    logoPathField.value = result.path;
                    logoPathField.dispatchEvent(new Event('input', {bubbles: true}));
                    logoPathField.dispatchEvent(new Event('change', {bubbles: true}));
                    logoStatus.textContent = 'Logo uploaded. Save Config to use it for captured images.';
                    logoInput.value = '';
                } catch (error) {
                    logoStatus.textContent = error.message || 'Logo upload failed.';
                } finally {
                    logoButton.disabled = false;
                }
            });
        }

        initTextGroupFields(templateField, disabledField, renderedImage);
    }

    // Give each text group its own name, position and text fields. The template
    // field stays the only saved value; these fields read from it and write to it.
    function initTextGroupFields(templateField, disabledField, renderedImage) {
        const container = document.getElementById('IMAGE_LABEL_TEMPLATE-groups');
        const addButton = document.getElementById('IMAGE_LABEL_TEMPLATE-add-group');
        const fullTemplate = document.getElementById('IMAGE_LABEL_TEMPLATE-full');
        if (!templateField || !disabledField || !container || !addButton || !fullTemplate) return;

        const textGroups = window.IndiAllSkyTextGroups;
        const MIN_TEXT_ROWS = 4;
        const MAX_TEXT_ROWS = 16;
        let fields = [];
        let cards = [];
        let savedGroupCount = 0;

        function getDefaultStyle() {
            const size = document.getElementById('TEXT_PROPERTIES__PIL_FONT_SIZE');
            const color = document.getElementById('TEXT_PROPERTIES__FONT_COLOR');
            return {
                size: 'size:' + (size && size.value || 30),
                anchor: 'anchor:la',
                color: 'color:' + (color && color.value || '200,200,200').replace(/\s/g, '')
            };
        }

        // Hidden groups are saved by number, so renumber them when groups are
        // added, removed or split by typing a # xy line into a text field.
        function renumberHiddenGroups(index, previousSpan, change) {
            const end = index + previousSpan;
            disabledField.value = disabledField.value.split(',').map(function(value) {
                return value.trim();
            }).filter(function(value) {
                return /^\d+$/.test(value)
                    && (Number(value) < index + Math.min(previousSpan, previousSpan + change) || Number(value) >= end);
            }).map(function(value) {
                return Number(value) >= end ? Number(value) + change : Number(value);
            }).join(',');
            disabledField.dispatchEvent(new Event('input', {bubbles: true}));
            disabledField.dispatchEvent(new Event('change', {bubbles: true}));
        }

        function saveFields(nextFields, index) {
            const template = textGroups.joinFields(nextFields);
            const groupCount = textGroups.splitFields(template).length;
            const change = groupCount - savedGroupCount;
            if (change) renumberHiddenGroups(index, savedGroupCount - fields.length + 1, change);
            savedGroupCount = groupCount;
            fields = nextFields;
            templateField.value = template;
            templateField.dispatchEvent(new Event('input', {bubbles: true}));
        }

        function saveField(index, replacement) {
            saveFields(textGroups.replaceField(fields, index, replacement, getDefaultStyle()), index);
        }

        function makeElement(tagName, className, text) {
            const element = document.createElement(tagName);
            element.className = className;
            if (text) element.textContent = text;
            return element;
        }

        function makeInput(parent, labelText, type, className) {
            const label = makeElement('label', 'tw:flex tw:flex-col tw:gap-1 ' + className);
            label.appendChild(makeElement('span', 'tw:text-xs tw:text-base-content/60', labelText));
            const input = makeElement('input', 'tw:input tw:input-bordered tw:input-sm tw:bg-base-100 tw:text-base-content tw:w-full');
            input.type = type;
            if (type === 'number') input.step = '1';
            label.appendChild(input);
            parent.appendChild(label);
            return input;
        }

        function makeCard(index) {
            const card = {root: makeElement('div', 'indi-text-group-control tw:flex tw:flex-col tw:gap-2')};
            const header = makeElement('div', 'tw:flex tw:items-center tw:justify-between tw:gap-2');
            card.heading = makeElement('span', 'tw:text-xs tw:font-semibold tw:text-base-content');
            card.remove = makeElement('button', 'tw:btn tw:btn-ghost tw:btn-xs', 'Remove');
            card.remove.type = 'button';
            card.remove.addEventListener('click', function() {
                saveField(index, null);
                addButton.focus();
            });
            header.appendChild(card.heading);
            header.appendChild(card.remove);
            card.root.appendChild(header);

            if (fields[index].xyLine !== null) {
                const settings = makeElement('div', 'indi-text-group-settings');
                card.name = makeInput(settings, 'Name', 'text', '');
                card.x = makeInput(settings, 'X', 'number', '');
                card.y = makeInput(settings, 'Y', 'number', '');
                card.root.appendChild(settings);
                card.name.addEventListener('input', function() {
                    saveField(index, {
                        xyLine: textGroups.setName(fields[index].xyLine, card.name.value),
                        lines: fields[index].lines
                    });
                });
                [card.x, card.y].forEach(function(input) {
                    input.addEventListener('input', function() {
                        if (!/^-?\d+$/.test(card.x.value) || !/^-?\d+$/.test(card.y.value)) return;
                        saveField(index, {
                            xyLine: textGroups.setPosition(fields[index].xyLine, card.x.value, card.y.value),
                            lines: fields[index].lines
                        });
                    });
                });
                [card.name, card.x, card.y].forEach(function(input) { input.addEventListener('blur', render); });
            }

            card.text = makeElement('textarea', 'tw:textarea tw:textarea-bordered tw:bg-base-100 tw:text-base-content tw:w-full tw:text-xs tw:font-mono');
            card.text.spellcheck = false;
            card.text.setAttribute('autocapitalize', 'off');
            card.text.addEventListener('input', function() {
                saveField(index, {xyLine: fields[index].xyLine, lines: card.text.value.split('\n')});
            });
            card.text.addEventListener('blur', render);
            card.root.appendChild(card.text);
            return card;
        }

        function setValue(input, value) {
            // Never move the cursor while someone is typing in the field.
            if (input !== document.activeElement && input.value !== value) input.value = value;
        }

        function render() {
            const nextFields = textGroups.splitFields(templateField.value);
            const groups = textGroups.getGroups(templateField.value, renderedImage);
            const isSameLayout = nextFields.length === cards.length && nextFields.every(function(field, index) {
                return (field.xyLine === null) === !cards[index].x;
            });
            if (!isSameLayout) {
                // A # xy line typed into a text field starts a new group. Wait until
                // the field loses focus before splitting it.
                if (cards.some(function(card) { return card.text === document.activeElement; })) return;
                fields = nextFields;
                cards = nextFields.map(function(field, index) { return makeCard(index); });
                container.replaceChildren.apply(container, cards.map(function(card) { return card.root; }));
            }
            fields = nextFields;
            savedGroupCount = fields.length;
            // The renderer ignores #position once any #xy group exists, so adding
            // one would move the existing text.
            addButton.disabled = /^\s*#\s*position\s*:/im.test(templateField.value);
            addButton.title = addButton.disabled ? 'Remove the #position line to use separate text groups.' : '';
            cards.forEach(function(card, index) {
                const field = fields[index];
                const group = groups[index];
                card.heading.textContent = group.name;
                if (group.colorIndex !== null) card.root.setAttribute('data-text-group-color', group.colorIndex);
                card.remove.disabled = cards.length === 1;
                card.remove.setAttribute('aria-label', 'Remove ' + group.name);
                card.text.setAttribute('aria-label', 'Text for ' + group.name);
                setValue(card.text, field.lines.join('\n'));
                card.text.rows = Math.max(MIN_TEXT_ROWS, Math.min(MAX_TEXT_ROWS, field.lines.length + 1));
                if (!card.x) return;
                const position = textGroups.getPosition(field.xyLine);
                setValue(card.name, textGroups.getName(field.xyLine));
                setValue(card.x, position.x);
                setValue(card.y, position.y);
                card.name.placeholder = group.name.split(':')[0];
            });
        }

        addButton.addEventListener('click', function() {
            const y = renderedImage.naturalHeight ? Math.round(renderedImage.naturalHeight / 2) : 300;
            saveFields(textGroups.addField(fields, 15, y, getDefaultStyle()), fields.length - 1);
            cards[cards.length - 1].text.focus();
        });
        templateField.addEventListener('input', render);
        renderedImage.addEventListener('load', render);
        render();
        addButton.hidden = false;
        fullTemplate.open = false;
    }

    function init() {
        initCompositionEditorLayout();
        initCompositionEditorTools();
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init);
    } else {
        init();
    }
})();
