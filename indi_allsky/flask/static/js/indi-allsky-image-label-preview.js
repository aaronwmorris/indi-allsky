// Image-label template preview and composition controls.
// Isolate pointer and preview state from the shared configuration-tab navigation.
// Bound parsing work so a pasted one-line template cannot stall the Config page.
//
// Coordinate model:
// - Free #position coordinates (0–1000) are normalized to the space remaining
//   after the rendered label block is subtracted from the production image.
// - The renderer converts those values to source-image pixels; the browser scales
//   the measured dimensions to the displayed preview size.
// - Legacy #xy / #anchor directives retain their existing renderer semantics and
//   are not interpreted as normalized #position coordinates.
// - Other draggable objects use production-image pixel bounds. Their config
//   fields retain each overlay's existing origin and offset conventions.
(function() {
    // --- Editor layout and free-position label controls ---
    function initImageLabelPreview() {
        const templateField = document.getElementById('IMAGE_LABEL_TEMPLATE');
        const status = document.getElementById('IMAGE_LABEL_TEMPLATE-validation');
        const canvas = document.getElementById('IMAGE_LABEL_TEMPLATE-canvas');
        const positionGuide = document.getElementById('IMAGE_LABEL_TEMPLATE-position-guide');
        const renderedImage = document.getElementById('IMAGE_LABEL_TEMPLATE-rendered');
        if (!templateField || !status || !canvas || !positionGuide || !renderedImage) return;

        const positionStatus = document.getElementById('IMAGE_LABEL_TEMPLATE-position-status');
        const MAX_PREVIEW_TEMPLATE_LENGTH = 8192;
        const positions = JSON.parse(canvas.dataset.labelPositions || '[]');
        const defaultPosition = canvas.dataset.labelDefaultPosition;
        if (!positions.length || !positions.includes(defaultPosition)) return;
        const positionDirective = canvas.dataset.labelPositionDirective;
        const legacyDirectivePattern = canvas.dataset.labelLegacyDirectivePattern;
        if (!positionDirective || !legacyDirectivePattern) return;
        const legacyPositionPattern = new RegExp(
            '^[ \\t]*#[ \\t]*' + legacyDirectivePattern + '[ \\t]*$', 'im'
        );
        const positionPattern = new RegExp(
            '^[ \\t]*#[ \\t]*' + positionDirective + '[ \\t]*:[ \\t]*('
            + positions.join('|') + '|\\d{1,4}[ \\t]*,[ \\t]*\\d{1,4})[ \\t]*$', 'im'
        );
        const allPositionDirectivesPattern = new RegExp(positionPattern.source, 'gim');
        let selectedPosition = defaultPosition;
        let selectedCoordinates = null;
        let dragStart = null;

        function hasLegacyPositioning() {
            return legacyPositionPattern.test(templateField.value);
        }

        const defaultButton = document.getElementById('IMAGE_LABEL_TEMPLATE-default-position');

        function updatePositionAvailability() {
            const legacy = hasLegacyPositioning();
            canvas.setAttribute('aria-disabled', legacy ? 'true' : 'false');
            canvas.style.cursor = legacy ? 'not-allowed' : 'crosshair';
            // The marker has no meaning when #xy / #anchor place the label.
            if (legacy) positionGuide.style.display = 'none';
            if (positionStatus) {
                positionStatus.textContent = legacy
                    ? 'Free positioning is unavailable while legacy #xy / #anchor directives are present.'
                    : selectedCoordinates
                        ? 'Position: ' + (selectedCoordinates.x / 10) + '% across, ' + (selectedCoordinates.y / 10) + '% down'
                        : 'Position: ' + selectedPosition.replace('-', ' ');
            }
            return !legacy;
        }

        function hasProductionLabelDimensions() {
            const labelDimensions = renderedImage.labelPositionDimensions;
            const sourceDimensions = renderedImage.labelPositionImageDimensions;
            return Array.isArray(labelDimensions) && labelDimensions.length === 2
                && labelDimensions.every(Number.isFinite)
                && Array.isArray(sourceDimensions) && sourceDimensions.length === 2
                && sourceDimensions.every(value => Number.isFinite(value) && value > 0);
        }

        function hasProductionPositionMeasurements() {
            return renderedImage.labelPositionReady === true && hasProductionLabelDimensions();
        }

        function getAvailablePositionArea(imageRect) {
            if (!hasProductionPositionMeasurements()) return null;
            imageRect = imageRect || renderedImage.getBoundingClientRect();
            const labelDimensions = renderedImage.labelPositionDimensions;
            const sourceDimensions = renderedImage.labelPositionImageDimensions;

            // These dimensions come from _applyLabelPosition(), using the same
            // Pillow/OpenCV font metrics as the production image renderer.
            const scaleX = imageRect.width / sourceDimensions[0];
            const scaleY = imageRect.height / sourceDimensions[1];
            return {
                width: Math.max(0, imageRect.width - labelDimensions[0] * scaleX),
                height: Math.max(0, imageRect.height - labelDimensions[1] * scaleY)
            };
        }

        function applyPreviewCoordinates(x, y, imageRect, area) {
            selectedCoordinates = { x: x, y: y };
            imageRect = imageRect || renderedImage.getBoundingClientRect();
            area = area || getAvailablePositionArea(imageRect);
            if (!area) {
                positionGuide.style.display = 'none';
                return;
            }
            // The renderer normalizes against the space remaining after the
            // complete label block is subtracted, not the full image dimensions.
            const displayX = x / 10;
            const displayY = y / 10;
            positionGuide.style.left = (imageRect.width ? area.width / imageRect.width * displayX : 0) + '%';
            positionGuide.style.top = (imageRect.height ? area.height / imageRect.height * displayY : 0) + '%';
            positionGuide.style.display = 'block';
            if (positionStatus) {
                positionStatus.textContent = 'Position: ' + displayX + '% across, ' + displayY + '% down';
            }
        }

        renderedImage.addEventListener('load', function() {
            renderedImage.labelPositionReady = hasProductionLabelDimensions();
            if (selectedCoordinates && renderedImage.labelPositionReady) {
                applyPreviewCoordinates(selectedCoordinates.x, selectedCoordinates.y);
            }
        });

        function applyPreviewAnchor(position) {
            selectedPosition = position;
            selectedCoordinates = null;
            const parts = position.split('-');
            const vertical = parts[0];
            const horizontal = parts[1];
            const x = horizontal === 'left' ? 2 : horizontal === 'center' ? 50 : 98;
            const y = vertical === 'top' ? 2 : vertical === 'middle' ? 50 : 98;
            positionGuide.style.left = x + '%';
            positionGuide.style.top = y + '%';
            positionGuide.style.display = 'block';
            if (positionStatus) positionStatus.textContent = 'Preset: ' + position.replace('-', ' ');
        }

        function saveDirective(value) {
            if (!updatePositionAvailability()) return;
            const directive = '#' + positionDirective + ':' + value;
            const matches = templateField.value.match(allPositionDirectivesPattern) || [];
            if (matches.length > 1) {
                const remainingTemplate = templateField.value
                    .replace(allPositionDirectivesPattern, '')
                    .replace(/^\s*\n/, '');
                templateField.value = directive + (remainingTemplate ? '\n' + remainingTemplate : '');
            } else if (matches.length === 1) {
                templateField.value = templateField.value.replace(positionPattern, directive);
            } else {
                templateField.value = directive + (templateField.value ? '\n' + templateField.value : '');
            }
            templateField.dispatchEvent(new Event('input', { bubbles: true }));
        }

        function saveAnchor(position) {
            if (!positions.includes(position) || !updatePositionAvailability()) return;
            saveDirective(position);
            applyPreviewAnchor(position);
        }

        function coordinatesFromPointer(event, rect, area) {
            rect = rect || renderedImage.getBoundingClientRect();
            if (!rect.width || !rect.height) return null;
            area = area || getAvailablePositionArea(rect);
            if (!area) return null;
            return {
                x: area.width ? Math.max(0, Math.min(1000, ((event.clientX - rect.left) / area.width) * 1000)) : 0,
                y: area.height ? Math.max(0, Math.min(1000, ((event.clientY - rect.top) / area.height) * 1000)) : 0
            };
        }

        // The label block is the only object moved by this resolver; other
        // rendered elements retain their production-measured positions.
        function resolveLabelCollision(x, y) {
            if (!hasProductionPositionMeasurements() || typeof renderedImage.findNearestCompositionPosition !== 'function') {
                return {x: x, y: y, collided: false};
            }
            const dimensions = renderedImage.labelPositionDimensions;
            const sourceDimensions = renderedImage.labelPositionImageDimensions;
            const maxX = Math.max(0, sourceDimensions[0] - dimensions[0]);
            const maxY = Math.max(0, sourceDimensions[1] - dimensions[1]);
            const requested = {
                x: maxX * x / 1000,
                y: maxY * y / 1000,
                width: dimensions[0],
                height: dimensions[1]
            };
            const resolved = renderedImage.findNearestCompositionPosition('label_position', requested);
            if (!resolved) return {x: x, y: y, collided: false};
            const nextX = maxX ? Math.max(0, Math.min(1000, resolved.x / maxX * 1000)) : 0;
            const nextY = maxY ? Math.max(0, Math.min(1000, resolved.y / maxY * 1000)) : 0;
            return {
                x: nextX,
                y: nextY,
                collided: Math.abs(nextX - x) > 0.5 || Math.abs(nextY - y) > 0.5
            };
        }

        function showPositionCollisionFeedback() {
            positionGuide.classList.add('is-colliding');
            window.setTimeout(function() {
                positionGuide.classList.remove('is-colliding');
            }, 350);
        }

        function saveCoordinates(event, imageRect, availableArea) {
            const coordinates = coordinatesFromPointer(event, imageRect, availableArea);
            if (!coordinates) return;
            let x = coordinates.x;
            let y = coordinates.y;
            const resolved = resolveLabelCollision(x, y);
            x = resolved.x;
            y = resolved.y;
            if (resolved.collided) showPositionCollisionFeedback();
            saveDirective(Math.round(x) + ',' + Math.round(y));
            applyPreviewCoordinates(x, y);
        }

        if (defaultButton) {
            defaultButton.addEventListener('click', function() {
                // Text groups use #xy; other templates use one #position block.
                const hasTextGroups = window.IndiAllSkyTextGroups.getGroups(templateField.value).some(function(group) {
                    return group.boundsKey;
                });
                if (hasTextGroups) {
                    const resetTemplate = window.IndiAllSkyTextGroups.resetPositions(
                        templateField.value,
                        defaultButton.dataset.defaultTemplate,
                        templateField.defaultValue,
                        renderedImage.getCompositionBounds ? renderedImage.getCompositionBounds() : null
                    );
                    if (resetTemplate !== templateField.value) {
                        templateField.value = resetTemplate;
                        templateField.dispatchEvent(new Event('input', { bubbles: true }));
                    }
                } else {
                    saveAnchor(defaultPosition);
                }

                Object.entries(JSON.parse(defaultButton.dataset.overlayDefaults)).forEach(function(entry) {
                    const field = document.getElementById(entry[0]);
                    if (!field) return;
                    field.value = String(entry[1]);
                    field.dispatchEvent(new Event('input', { bubbles: true }));
                    field.dispatchEvent(new Event('change', { bubbles: true }));
                });
            });
        }

        canvas.addEventListener('pointerdown', function(event) {
            if (event.target.closest && event.target.closest('.composition-overlay-handle')) return;
            if (!updatePositionAvailability() || !hasProductionPositionMeasurements()) return;
            const imageRect = renderedImage.getBoundingClientRect();
            const availableArea = getAvailablePositionArea(imageRect);
            if (!availableArea) return;
            dragStart = { pointerId: event.pointerId, imageRect: imageRect, availableArea: availableArea };
            canvas.setPointerCapture(event.pointerId);
            const initialCoordinates = coordinatesFromPointer(event, imageRect, availableArea);
            if (initialCoordinates) applyPreviewCoordinates(initialCoordinates.x, initialCoordinates.y, imageRect, availableArea);
            event.preventDefault();
        });
        canvas.addEventListener('pointermove', function(event) {
            if (dragStart && dragStart.pointerId === event.pointerId) {
                const coordinates = coordinatesFromPointer(event, dragStart.imageRect, dragStart.availableArea);
                if (coordinates) applyPreviewCoordinates(coordinates.x, coordinates.y, dragStart.imageRect, dragStart.availableArea);
            }
        });
        canvas.addEventListener('pointerup', function(event) {
            if (!dragStart || dragStart.pointerId !== event.pointerId) return;
            const drag = dragStart;
            dragStart = null;
            saveCoordinates(event, drag.imageRect, drag.availableArea);
        });
        canvas.addEventListener('pointercancel', function(event) {
            if (!dragStart || dragStart.pointerId !== event.pointerId) return;
            dragStart = null;
            const match = getPositionDirective();
            if (match) {
                const value = match[1].toLowerCase();
                if (value.includes(',')) {
                    const coords = value.split(',').map(Number);
                    applyPreviewCoordinates(coords[0], coords[1]);
                } else applyPreviewAnchor(value);
            }
        });
        canvas.addEventListener('keydown', function(event) {
            if (event.target.closest && event.target.closest('.composition-overlay-handle')) return;
            if (!selectedCoordinates) return;
            const step = event.shiftKey ? 100 : 10;
            let x = selectedCoordinates.x;
            let y = selectedCoordinates.y;
            if (event.key === 'ArrowLeft') x = Math.max(0, x - step);
            else if (event.key === 'ArrowRight') x = Math.min(1000, x + step);
            else if (event.key === 'ArrowUp') y = Math.max(0, y - step);
            else if (event.key === 'ArrowDown') y = Math.min(1000, y + step);
            else return;
            event.preventDefault();
            const resolved = resolveLabelCollision(x, y);
            x = resolved.x;
            y = resolved.y;
            if (resolved.collided) showPositionCollisionFeedback();
            saveDirective(Math.round(x) + ',' + Math.round(y));
            applyPreviewCoordinates(x, y);
        });

        function getPositionDirective() {
            return templateField.value.match(positionPattern);
        }
        const initialPositionMatch = getPositionDirective();
        if (initialPositionMatch) {
            const initialValue = initialPositionMatch[1].toLowerCase();
            if (initialValue.includes(',')) {
                const coordinates = initialValue.split(',').map(Number);
                applyPreviewCoordinates(coordinates[0], coordinates[1]);
            } else applyPreviewAnchor(initialValue);
        } else applyPreviewAnchor(defaultPosition);
        updatePositionAvailability();

        // Variable names and format specifiers are validated by the server. Check
        // only brace and placeholder structure here so valid templates stay quiet.
        // --- Template placeholder preview and validation ---
        function validateAndRender() {
            const template = templateField.value || '';
            const warnings = [];
            if (template.length > MAX_PREVIEW_TEMPLATE_LENGTH) {
                status.className = 'tw:text-xs tw:text-warning tw:mt-1';
                status.textContent = 'Template syntax check paused: this template exceeds the 8,192-character browser syntax-check limit. '
                    + 'The full template is retained; the server remains authoritative when saving.';
                return;
            }
            let cursor = 0;
            let line = 1;
            const fieldPattern = /^[a-zA-Z_][a-zA-Z0-9_]*$/;

            // Parse fields rather than using a broad replacement regex so escaped
            // braces and malformed/unclosed fields can be reported accurately.
            while (cursor < template.length) {
                const char = template[cursor];
                if (char === '{' && template[cursor + 1] === '{') {
                    cursor += 2;
                    continue;
                }
                if (char === '}' && template[cursor + 1] === '}') {
                    cursor += 2;
                    continue;
                }
                if (char === '}') {
                    warnings.push('Line ' + line + ': unmatched closing brace.');
                    cursor += 1;
                    continue;
                }
                if (char !== '{') {
                    if (char === '\n') line += 1;
                    cursor += 1;
                    continue;
                }

                const close = template.indexOf('}', cursor + 1);
                if (close === -1) {
                    warnings.push('Line ' + line + ': opening brace has no matching closing brace.');
                    break;
                }

                const fieldLine = line;
                line += (template.slice(cursor, close + 1).match(/\n/g) || []).length;
                const token = template.slice(cursor + 1, close);
                const colon = token.indexOf(':');
                const fieldPart = colon === -1 ? token : token.slice(0, colon);
                const conversionIndex = fieldPart.indexOf('!');
                const name = conversionIndex === -1 ? fieldPart : fieldPart.slice(0, conversionIndex);
                const conversion = conversionIndex === -1 ? '' : fieldPart.slice(conversionIndex + 1);

                if (!fieldPattern.test(name) || (conversion && !['s', 'r', 'a'].includes(conversion))) {
                    warnings.push(
                        'Line ' + fieldLine + ': malformed placeholder {' + token +
                        '}. Use {field_name[:format]}.'
                    );
                }
                cursor = close + 1;
            }

            status.className = warnings.length
                ? 'tw:text-xs tw:text-warning tw:mt-1'
                : 'tw:text-xs tw:text-base-content/60 tw:mt-1';
            status.textContent = warnings.length
                ? 'Preview note (not a save error): ' + warnings.join(' ') + ' Line numbers refer to the full template. The server is authoritative when saving.'
                : (template.trim()
                    ? 'Template syntax check only. The server validates it when saved.'
                    : 'Enter a template to check its syntax.');
            status.setAttribute('role', 'status');

        }

        templateField.addEventListener('input', function() {
            // Keep the controls in sync when users edit #position directly.
            const positionMatch = getPositionDirective();
            if (positionMatch) {
                const value = positionMatch[1].toLowerCase();
                if (value.includes(',')) {
                    const coordinates = value.split(',').map(Number);
                    applyPreviewCoordinates(
                        coordinates[0],
                        coordinates[1]
                    );
                } else {
                    applyPreviewAnchor(value);
                }
            } else {
                applyPreviewAnchor(defaultPosition);
            }
            updatePositionAvailability();
            validateAndRender();
        });
        validateAndRender();
    }



    // --- Composition editor tools: zoom, visibility, and logo upload ---
    function init() {
        initImageLabelPreview();
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init);
    } else {
        init();
    }
})();
