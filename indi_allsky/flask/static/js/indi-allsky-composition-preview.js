(function() {
    const TEXT_GROUP_COLOR_COUNT = 8;  // matches the palette in overlays.html
    const MAX_TEXT_GROUP_ITEMS = 3;

    function describeLabelLine(line) {
        const literal = line.split('{')[0].replace(/[^\p{L}\p{N}%)]+$/u, '').trim();
        if (/\p{L}/u.test(literal)) return literal.length > 24 ? literal.slice(0, 23) + '…' : literal;
        const field = /\{([a-z_][a-z0-9_]*)/i.exec(line);
        if (!field) return '';
        if (/^(timestamp|ts)(_utc)?$/i.test(field[1])) return 'Date & time';
        const words = field[1].replace(/_/g, ' ');
        return words.charAt(0).toUpperCase() + words.slice(1);
    }

    function describeTextGroup(heading, lines) {
        const items = Array.from(new Set(lines.filter(function(line) {
            return !line.startsWith('#');
        }).map(describeLabelLine).filter(Boolean)));
        if (!items.length) return heading;
        const hiddenCount = items.length - MAX_TEXT_GROUP_ITEMS;
        return heading + ': ' + items.slice(0, MAX_TEXT_GROUP_ITEMS).join(', ')
            + (hiddenCount > 0 ? ' +' + hiddenCount + ' more' : '');
    }

    // Prefer the name written after # xy, with or without parentheses. Position
    // names are recalculated because dragging changes the coordinates but not the comment.
    function getTextGroupName(xyLine) {
        const comment = xyLine.trim().replace(/^#\s*xy\s*:\s*-?\d+\s*,\s*-?\d+/i, '').replace(/\[[^\]]*\]/g, '').trim();
        const parenthesized = /\(([^)]+)\)/.exec(comment);
        const name = (parenthesized ? parenthesized[1] : comment).trim();
        return /^((upper|lower|top|bottom|middle|cent(er|re)|left|right)[\s-]*)+$/i.test(name) ? '' : name;
    }

    function getTextGroupHeading(xyLine, imageSize) {
        const name = getTextGroupName(xyLine);
        if (name) return name;

        const xy = /xy\s*:\s*(-?\d+)\s*,\s*(-?\d+)/i.exec(xyLine);
        if (!xy) return 'Text';
        const isFarSide = function(value, size) {
            if (!size) return value < 0;
            return (value < 0 ? size + value : value) > size / 2;
        };
        return (isFarSide(Number(xy[2]), imageSize && imageSize.naturalHeight) ? 'Lower ' : 'Upper ')
            + (isFarSide(Number(xy[1]), imageSize && imageSize.naturalWidth) ? 'right' : 'left');
    }

    const DEFAULT_LABEL_SIZE = 30;
    const LABEL_EDGE_MARGIN = 15;

    // Split on real and escaped line breaks. Odd entries are the separators, so
    // joining the parts reproduces the template exactly.
    function parsePositionedGroups(template) {
        const parts = template.split(/(\r?\n|\\n)/);
        const groups = [];
        for (let index = 0; index < parts.length; index += 2) {
            const xy = /^(\s*#\s*xy\s*:\s*)(-?\d+)(\s*,\s*)(-?\d+)(.*)$/i.exec(parts[index]);
            if (xy) {
                const parenthesized = /\(([^)]+)\)/.exec(xy[5]);
                groups.push({
                    partIndex: index,
                    xy: xy,
                    name: (parenthesized ? parenthesized[1] : xy[5].replace(/\[[^\]]*\]/g, '')).trim().toLowerCase(),
                    fields: new Set()
                });
            } else if (groups.length && !parts[index].trim().startsWith('#')) {
                for (const field of parts[index].matchAll(/\{([a-z_]\w*)/gi)) {
                    groups[groups.length - 1].fields.add(field[1]);
                }
            }
        }
        return {parts: parts, groups: groups};
    }

    // The renderer carries these from one group to the next. Patterns match
    // _processLabelComment() in processing.py.
    const STYLE_DIRECTIVES = {
        size: /size:\d+/i,
        anchor: /anchor:[a-z]{2}/i,
        color: /color:\d{1,3},\d{1,3},\d{1,3}/i
    };

    function readStyle(lines, startStyle) {
        const style = Object.assign({}, startStyle);
        lines.forEach(function(line) {
            if (!line.startsWith('#')) return;
            Object.keys(STYLE_DIRECTIVES).forEach(function(name) {
                const match = STYLE_DIRECTIVES[name].exec(line);
                if (match) style[name] = match[0];
            });
        });
        return style;
    }

    function styleLines(style) {
        return Object.keys(style).map(function(name) {
            return '# ' + style[name] + ' (this group)';
        });
    }

    function getFieldLines(field) {
        return field.xyLine === null ? field.lines : [field.xyLine].concat(field.lines);
    }

    window.IndiAllSkyTextGroups = {
        // Split a template into one editable field per entry of getGroups().
        // xyLine is null for unpositioned text.
        splitFields: function(template) {
            const lines = template.split(/\r?\n|\\n/);
            const starts = [];
            lines.forEach(function(line, index) {
                if (/^\s*#\s*xy\s*:/i.test(line)) starts.push(index);
            });
            const preamble = lines.slice(0, starts.length ? starts[0] : lines.length);
            const fields = starts.map(function(start, index) {
                return {xyLine: lines[start], lines: lines.slice(start + 1, starts[index + 1])};
            });
            if (!starts.length || preamble.some(function(line) {
                return line.trim() && !line.trim().startsWith('#');
            })) {
                fields.unshift({xyLine: null, lines: preamble});
            } else if (preamble.length) {
                // Directives before the first #xy belong to that group. Anything set
                // on the #xy line itself still has to win over them.
                fields[0].lines = preamble.filter(function(line) { return line.trim(); })
                    .concat(styleLines(readStyle([fields[0].xyLine], {})), fields[0].lines);
            }
            return fields;
        },
        joinFields: function(fields) {
            return fields.map(getFieldLines).reduce(function(all, lines) { return all.concat(lines); }, []).join('\n');
        },
        // Replace one field, or remove it when replacement is null. If that changes
        // a style the next group inherits, give the next group its previous style so
        // editing one group never restyles another.
        replaceField: function(fields, index, replacement, defaultStyle) {
            const startStyle = fields.slice(0, index).reduce(function(style, field) {
                return readStyle(getFieldLines(field), style);
            }, defaultStyle);
            const before = readStyle(getFieldLines(fields[index]), startStyle);
            const after = replacement ? readStyle(getFieldLines(replacement), startStyle) : startStyle;
            const result = fields.slice();
            const next = fields[index + 1];
            if (next) {
                const nextLines = getFieldLines(next);
                const firstText = nextLines.findIndex(function(line) { return !line.startsWith('#'); });
                const ownStyle = readStyle(firstText < 0 ? nextLines : nextLines.slice(0, firstText), {});
                const inherited = {};
                Object.keys(before).forEach(function(name) {
                    if (before[name] !== after[name] && !ownStyle[name]) inherited[name] = before[name];
                });
                result[index + 1] = {xyLine: next.xyLine, lines: styleLines(inherited).concat(next.lines)};
            }
            if (replacement) result[index] = replacement;
            else result.splice(index, 1);
            return result;
        },
        // Append a group that starts with the default style instead of the last group's.
        addField: function(fields, x, y, defaultStyle) {
            return fields.concat({
                xyLine: '# xy:' + x + ',' + y + ' (New text)',
                lines: styleLines(defaultStyle).concat('New text')
            });
        },
        getPosition: function(xyLine) {
            const match = /xy\s*:\s*(-?\d+)\s*,\s*(-?\d+)/i.exec(xyLine);
            return match ? {x: match[1], y: match[2]} : {x: '', y: ''};
        },
        setPosition: function(xyLine, x, y) {
            return '# xy:' + x + ',' + y + xyLine.replace(/^\s*#\s*xy\s*:\s*(-?\d+\s*,\s*-?\d+)?/i, '');
        },
        getName: getTextGroupName,
        setName: function(xyLine, name) {
            const position = /^\s*#\s*xy\s*:\s*-?\d+\s*,\s*-?\d+/i.exec(xyLine);
            if (!position) return xyLine;
            const comment = xyLine.slice(position[0].length);
            // Keep size hints and any directives that share the line.
            const kept = comment.match(/\[[^\]]*\]|\b(?:size|anchor|color):[\w,]+/gi) || [];
            // These characters would end the name or be read as a directive or variable.
            const safeName = name.replace(/[()[\]{}:\\\r\n]/g, ' ').replace(/\s+/g, ' ').trim();
            return [position[0]].concat(safeName ? '(' + safeName + ')' : [], kept).join(' ');
        },
        // Move each #xy group to the position of its counterpart in the default
        // template: first by name, then by the values they share. Groups without a
        // counterpart return to their saved position.
        resetPositions: function(template, defaultTemplate, savedTemplate, bounds) {
            const current = parsePositionedGroups(template);
            const available = parsePositionedGroups(defaultTemplate).groups;
            const saved = parsePositionedGroups(savedTemplate).groups;
            const size = /^\s*#.*?size:(\d+)/im.exec(template.replace(/\\n/g, '\n'));
            const scale = size ? Number(size[1]) / DEFAULT_LABEL_SIZE : 1;
            const targets = new Map();

            function claim(group, match) {
                if (!match) return;
                targets.set(group, match);
                available.splice(available.indexOf(match), 1);
            }
            current.groups.forEach(function(group) {
                claim(group, group.name && available.find(function(candidate) {
                    return candidate.name === group.name;
                }));
            });
            current.groups.forEach(function(group) {
                if (targets.has(group)) return;
                let best = null;
                let bestShared = 0;
                available.forEach(function(candidate) {
                    const shared = Array.from(group.fields).filter(function(field) {
                        return candidate.fields.has(field);
                    }).length;
                    if (shared > bestShared) {
                        best = candidate;
                        bestShared = shared;
                    }
                });
                claim(group, best);
            });

            current.groups.forEach(function(group, index) {
                const target = targets.get(group);
                const savedGroup = saved.length === current.groups.length ? saved[index] : null;
                if (!target && !savedGroup) return;
                let x = Number((target || savedGroup).xy[2]);
                let y = Number((target || savedGroup).xy[4]);
                if (target && y < 0) {
                    // Larger text or extra lines need more room above the bottom edge.
                    const rect = bounds && bounds['text_' + (index + 1)];
                    y = Math.round(y * scale);
                    if (rect) y = Math.min(y, -Math.ceil(rect.height + LABEL_EDGE_MARGIN));
                }
                current.parts[group.partIndex] = group.xy[1] + x + group.xy[3] + y + group.xy[5];
            });
            return current.parts.join('');
        },
        // Describe each group once so the visibility list and preview boxes agree.
        // visibilityId is the renderer's zero-based ID; boundsKey is its one-based
        // #xy key, which is null for unpositioned text because that has no box.
        getGroups: function(template, imageSize) {
            const lines = template.split(/\r?\n|\\n/).map(function(line) { return line.trim(); });
            const starts = [];
            lines.forEach(function(line, index) {
                if (/^#\s*xy\s*:/i.test(line)) starts.push(index);
            });
            const preamble = lines.slice(0, starts.length ? starts[0] : lines.length);
            const hasPreamble = !starts.length || preamble.some(function(line) {
                return line && !line.startsWith('#');
            });

            const groups = starts.map(function(start, index) {
                return {
                    visibilityId: index + (hasPreamble ? 1 : 0),
                    boundsKey: 'text_' + (index + 1),
                    colorIndex: index % TEXT_GROUP_COLOR_COUNT,
                    name: describeTextGroup(
                        getTextGroupHeading(lines[start], imageSize),
                        lines.slice(start + 1, starts[index + 1])
                    )
                };
            });
            if (hasPreamble) {
                groups.unshift({
                    visibilityId: 0,
                    boundsKey: null,
                    colorIndex: null,
                    name: describeTextGroup(starts.length ? 'Unpositioned text' : 'All text', preamble)
                });
            }

            const nameCounts = {};
            groups.forEach(function(group) {
                nameCounts[group.name] = (nameCounts[group.name] || 0) + 1;
                if (nameCounts[group.name] > 1) group.name += ' (' + nameCounts[group.name] + ')';
            });
            return groups;
        },
        getTemplateIndex: function(boundsKey) {
            const match = /^text_(\d+)$/.exec(boundsKey);
            return match ? Number(match[1]) - 1 : -1;
        }
    };
    // Geometry and collision rules are shared by dragging, keyboard movement and flick snapping.
    class OverlayPlacementEngine {
        constructor(image) {
            this.image = image;
            this.bounds = [];
        }

        clampOverlay(rect) {
            const imageWidth = this.image.naturalWidth;
            const imageHeight = this.image.naturalHeight;
            return Object.assign({}, rect, {
                x: Math.max(0, Math.min(Math.round(rect.x), Math.max(0, imageWidth - rect.width))),
                y: Math.max(0, Math.min(Math.round(rect.y), Math.max(0, imageHeight - rect.height)))
            });
        }

        rectFromBounds(bounds) {
            return { x: bounds[0], y: bounds[1], width: bounds[2], height: bounds[3] };
        }

        setBounds(bounds) {
            this.bounds = Object.entries(bounds || {}).map(function(entry) {
                return { key: entry[0], rect: entry[1] };
            });
        }

        rectanglesOverlap(first, second, gap = 4) {
            return first.x < second.x + second.width + gap
                && first.x + first.width + gap > second.x
                && first.y < second.y + second.height + gap
                && first.y + first.height + gap > second.y;
        }

        hasCollision(key, rect) {
            return this.bounds.some((entry) => {
                return entry.key !== key && this.rectanglesOverlap(rect, entry.rect);
            });
        }

        findNearestAvailablePosition(key, requestedRect) {
            const imageWidth = this.image.naturalWidth;
            const imageHeight = this.image.naturalHeight;
            if (!imageWidth || !imageHeight) return null;

            const requested = this.clampOverlay(requestedRect);
            if (!this.hasCollision(key, requested)) return requested;

            // Search outward from the requested drop point without scanning every image pixel.
            const step = Math.max(4, Math.round(Math.min(imageWidth, imageHeight) / 100));
            const maxRadius = Math.hypot(imageWidth, imageHeight);
            for (let radius = step; radius <= maxRadius; radius += step) {
                for (let angle = 0; angle < 360; angle += 15) {
                    const radians = angle * Math.PI / 180;
                    const candidate = this.clampOverlay({
                        x: requested.x + Math.cos(radians) * radius,
                        y: requested.y + Math.sin(radians) * radius,
                        width: requested.width,
                        height: requested.height
                    });
                    if (!this.hasCollision(key, candidate)) return candidate;
                }
            }
            // Nothing is free, for example over a full-frame image overlay.
            // Overlapping is harmless, so respect the requested position.
            return requested;
        }
    }

    function initCompositionPreview() {
        /** Initialize the production-rendered composition preview and its editor controls. */
        const canvas = document.getElementById('IMAGE_LABEL_TEMPLATE-canvas');
        const image = document.getElementById('IMAGE_LABEL_TEMPLATE-rendered');
        const status = document.getElementById('IMAGE_LABEL_TEMPLATE-render-status');
        if (!canvas || !image || !status) return function() {};

        const pageUrl = canvas.dataset.processingPageUrl;
        const endpointUrl = canvas.dataset.processingEndpointUrl;
        let renderTimer = null;
        let flagWaitTimer = null;
        let pendingFlagCode = null;
        let flagWaitAttempts = 0;
        let lastRenderedPayloadKey = null;
        const MAX_FLAG_PREVIEW_RETRIES = 20;
        const FLAG_PREVIEW_RETRY_DELAY_MS = 3000;
        let requestSequence = 0;
        // Increment as soon as a control changes, not only when its render starts.
        // This lets an in-flight response detect that its settings are obsolete.
        let configurationRevision = 0;
        let renderInProgress = false;
        let renderPending = false;
        let activeRenderController = null;
        let basePayloadCache = null;
        let latestOverlayBounds = {};
        const placementEngine = new OverlayPlacementEngine(image);
        const overlayHandles = {};

        image.getCompositionBounds = function() {
            return latestOverlayBounds;
        };

        image.findNearestCompositionPosition = function(key, rect) {
            return placementEngine.findNearestAvailablePosition(key, rect);
        };

        function overlayKeyLabel(key) {
            if (key === 'moon') return 'Moon';
            if (key === 'country_flag') return 'Flag';
            if (key === 'image_overlay') return 'Image overlay';
            if (key === 'logo') return 'Logo';
            if (key === 'lightgraph') return 'Lightgraph';
            const group = findTextGroup(key);
            return group ? group.name : key;
        }

        function findTextGroup(key) {
            const templateField = document.getElementById('IMAGE_LABEL_TEMPLATE');
            if (!templateField) return undefined;
            return window.IndiAllSkyTextGroups.getGroups(templateField.value, image).find(function(group) {
                return group.boundsKey === key;
            });
        }

        // Names and colors follow the template, which can change while a handle exists.
        function describeOverlayHandle(key) {
            const handle = overlayHandles[key];
            const label = overlayKeyLabel(key);
            const group = findTextGroup(key);
            handle.textContent = label;
            handle.title = label;
            handle.setAttribute(
                'aria-label',
                'Move ' + label + ' overlay. Drag or use arrow keys; hold Shift to move 10 pixels. Overlapping elements are prevented.'
            );
            if (group) handle.setAttribute('data-text-group-color', group.colorIndex);
        }

        // Negative text coordinates are measured from the right or bottom edge.
        // Crossing zero would move the text to the opposite side of the image.
        function keepImageEdge(coordinate, delta) {
            return coordinate < 0 ? Math.min(-1, coordinate + delta) : Math.max(0, coordinate + delta);
        }

        function writeTextGroupCoordinates(key, rect, originRect) {
            const templateField = document.getElementById('IMAGE_LABEL_TEMPLATE');
            const groupIndex = window.IndiAllSkyTextGroups.getTemplateIndex(key);
            if (!templateField || !originRect || groupIndex < 0) return;

            const xyPattern = /^([ \t]*#[ \t]*xy[ \t]*:[ \t]*)(-?\d+)([ \t]*,[ \t]*)(-?\d+)([^\r\n]*)$/gim;
            let currentIndex = 0;
            let changed = false;
            templateField.value = templateField.value.replace(xyPattern, function(match, prefix, x, separator, y, suffix) {
                if (currentIndex++ !== groupIndex) return match;
                changed = true;
                const dx = Math.round(rect.x - originRect.x);
                const dy = Math.round(rect.y - originRect.y);
                return prefix + keepImageEdge(Number(x), dx) + separator + keepImageEdge(Number(y), dy) + suffix;
            });
            if (changed) templateField.dispatchEvent(new Event('input', { bubbles: true }));
        }

        function writeLightgraphCoordinates(rect) {
            const offsetField = document.getElementById('LIGHTGRAPH_OVERLAY__OFFSET_X');
            const yField = document.getElementById('LIGHTGRAPH_OVERLAY__Y');
            if (offsetField && image.naturalWidth) {
                // OFFSET_X is relative to the image centre, not the left edge.
                const centredX = Math.trunc(image.naturalWidth / 2) - rect.width / 2;
                offsetField.value = String(Math.round(rect.x - centredX));
                offsetField.dispatchEvent(new Event('input', { bubbles: true }));
            }
            if (yField && image.naturalHeight) {
                // Preserve the configured top-relative or bottom-relative convention.
                const configuredY = Number(yField.value) || 0;
                yField.value = String(Math.round(
                    configuredY < 0 ? rect.y - image.naturalHeight : rect.y
                ));
                yField.dispatchEvent(new Event('input', { bubbles: true }));
            }
        }

        function writeImageOverlayCoordinates(rect) {
            ['IMAGE_OVERLAY__A_X', 'IMAGE_OVERLAY__A_Y'].forEach(function(id, index) {
                const field = document.getElementById(id);
                if (!field) return;
                let coordinate = index === 0 ? rect.x : rect.y;
                // Preserve negative offsets from the right and bottom edges.
                const configured = Number(field.value) || 0;
                if (configured < 0) {
                    coordinate -= index === 0 ? image.naturalWidth : image.naturalHeight;
                }
                field.value = String(Math.round(coordinate));
                field.dispatchEvent(new Event('input', { bubbles: true }));
            });
        }

        function writeLogoCoordinates(rect, originRect) {
            const dx = Math.round(rect.x - originRect.x);
            const dy = Math.round(rect.y - originRect.y);
            ['LOGO_OVERLAY_X', 'LOGO_OVERLAY_Y'].forEach(function(id, index) {
                const field = document.getElementById(id);
                if (!field) return;
                field.value = String((Number(field.value) || 0) + (index === 0 ? dx : dy));
                field.dispatchEvent(new Event('input', { bubbles: true }));
            });
        }

        function writeCountryFlagCoordinates(rect) {
            writeEdgePositionCoordinates(['COUNTRY_FLAG_X', 'COUNTRY_FLAG_Y'], rect, false);
        }

        function writeMoonCoordinates(rect) {
            writeEdgePositionCoordinates(['MOON_OVERLAY__X', 'MOON_OVERLAY__Y'], rect, true);
        }

        function writeEdgePositionCoordinates(fields, rect, preserveEdgeOffset) {
            fields.forEach(function(id, index) {
                const field = document.getElementById(id);
                if (!field) return;
                let coordinate = index === 0 ? rect.x : rect.y;
                if (preserveEdgeOffset && image.naturalWidth && image.naturalHeight) {
                    // Keep negative offsets resolved against the image's far edge.
                    const configured = Number(field.value) || 0;
                    if (configured < 0) {
                        coordinate -= index === 0 ? image.naturalWidth : image.naturalHeight;
                    }
                }
                field.value = String(coordinate);
                field.dispatchEvent(new Event('input', { bubbles: true }));
            });
        }

        function writeOverlayCoordinates(key, rect, originRect) {
            if (/^text_\d+$/.test(key)) return writeTextGroupCoordinates(key, rect, originRect);
            if (key === 'lightgraph') return writeLightgraphCoordinates(rect);
            if (key === 'image_overlay') return writeImageOverlayCoordinates(rect);
            if (key === 'logo') return writeLogoCoordinates(rect, originRect);
            if (key === 'country_flag') return writeCountryFlagCoordinates(rect);
            if (key === 'moon') return writeMoonCoordinates(rect);
        }

        function showCollisionFeedback(handle) {
            if (!handle) return;
            handle.classList.add('is-colliding');
            window.setTimeout(function() {
                if (handle.isConnected === false) return;
                handle.classList.remove('is-colliding');
            }, 350);
        }

        function positionOverlayHandle(key, rect) {
            const handle = overlayHandles[key];
            if (!handle || !image.naturalWidth || !image.naturalHeight) return;
            const imageRect = image.getBoundingClientRect();
            const canvasRect = canvas.getBoundingClientRect();
            const scaleX = imageRect.width / image.naturalWidth;
            const scaleY = imageRect.height / image.naturalHeight;
            handle.style.left = (imageRect.left - canvasRect.left + rect.x * scaleX) + 'px';
            handle.style.top = (imageRect.top - canvasRect.top + rect.y * scaleY) + 'px';
            handle.style.width = Math.max(18, rect.width * scaleX) + 'px';
            handle.style.height = Math.max(18, rect.height * scaleY) + 'px';
            handle.hidden = false;
        }

        function createOverlayHandle(key) {
            const handle = document.createElement('button');
            handle.type = 'button';
            handle.className = 'composition-overlay-handle';
            handle.setAttribute('aria-keyshortcuts', 'ArrowLeft ArrowRight ArrowUp ArrowDown');
            Object.assign(handle.style, {
                position: 'absolute',
                zIndex: '12',
                minWidth: '18px',
                minHeight: '18px',
                padding: '2px',
                borderRadius: '4px',
                fontSize: '10px',
                lineHeight: '1',
                cursor: 'move',
                touchAction: 'none',
                overflow: 'hidden'
            });
            canvas.appendChild(handle);
            overlayHandles[key] = handle;
            let drag = null;

            handle.addEventListener('keydown', function(event) {
                const directions = {
                    ArrowLeft: [-1, 0],
                    ArrowRight: [1, 0],
                    ArrowUp: [0, -1],
                    ArrowDown: [0, 1]
                };
                const direction = directions[event.key];
                if (!direction || !image.naturalWidth || !image.naturalHeight) return;

                event.preventDefault();
                const current = latestOverlayBounds[key];
                if (!current) return;

                const step = event.shiftKey ? 10 : 1;
                const candidate = placementEngine.clampOverlay({
                    x: current.x + direction[0] * step,
                    y: current.y + direction[1] * step,
                    width: current.width,
                    height: current.height
                }, image.naturalWidth, image.naturalHeight);
                const collisionAttempt = placementEngine.hasCollision(key, candidate);
                const moved = placementEngine.findNearestAvailablePosition(key, candidate);
                if (collisionAttempt) showCollisionFeedback(handle);
                if (!moved) {
                    showCollisionFeedback(handle);
                    return;
                }
                latestOverlayBounds[key] = moved;
                writeOverlayCoordinates(key, moved, current);
                updateOverlayHandles(latestOverlayBounds);
            });

            handle.addEventListener('pointerdown', function(event) {
                if (!image.naturalWidth || !image.clientWidth) return;
                event.preventDefault();
                const current = latestOverlayBounds[key];
                if (!current) return;
                drag = {
                    pointerId: event.pointerId,
                    startClientX: event.clientX,
                    startClientY: event.clientY,
                    startRect: current,
                    rect: current
                };
                handle.setPointerCapture(event.pointerId);
            });

            handle.addEventListener('pointermove', function(event) {
                if (!drag || drag.pointerId !== event.pointerId) return;
                const imageRect = image.getBoundingClientRect();
                const dx = (event.clientX - drag.startClientX)
                    * image.naturalWidth / imageRect.width;
                const dy = (event.clientY - drag.startClientY)
                    * image.naturalHeight / imageRect.height;
                const candidate = placementEngine.clampOverlay({
                    x: drag.startRect.x + dx,
                    y: drag.startRect.y + dy,
                    width: drag.startRect.width,
                    height: drag.startRect.height
                }, image.naturalWidth, image.naturalHeight);
                drag.rect = candidate;
                latestOverlayBounds[key] = drag.rect;
                // Keep collision checks in sync while another handle is being dragged.
                placementEngine.setBounds(latestOverlayBounds);
                const colliding = placementEngine.hasCollision(key, drag.rect);
                handle.classList.toggle('is-colliding', colliding);
                positionOverlayHandle(key, drag.rect);
            });

            const finishDrag = function(event) {
                if (!drag || drag.pointerId !== event.pointerId) return;
                const origin = drag.startRect;
                if (drag.rect.x === origin.x && drag.rect.y === origin.y) {
                    drag = null;
                    return;
                }
                const collisionAttempt = placementEngine.hasCollision(key, drag.rect);
                const moved = placementEngine.findNearestAvailablePosition(key, drag.rect);
                if (collisionAttempt) showCollisionFeedback(handle);
                if (!moved) {
                    latestOverlayBounds[key] = origin;
                    showCollisionFeedback(handle);
                    drag = null;
                    handle.classList.remove('is-colliding');
                    updateOverlayHandles(latestOverlayBounds);
                    return;
                }
                latestOverlayBounds[key] = moved;
                writeOverlayCoordinates(key, moved, origin);
                updateOverlayHandles(latestOverlayBounds);
                drag = null;
            };
            handle.addEventListener('pointerup', finishDrag);
            handle.addEventListener('pointercancel', function(event) {
                if (!drag || drag.pointerId !== event.pointerId) return;
                latestOverlayBounds[key] = drag.startRect;
                drag = null;
                handle.classList.remove('is-colliding');
                updateOverlayHandles(latestOverlayBounds);
            });
        }

        function updateOverlayHandles(bounds) {
            // The renderer returns [x, y, width, height]. Convert that boundary
            // format once; all editor state and collision checks use rectangles.
            latestOverlayBounds = Object.entries(bounds || {}).reduce(function(validBounds, entry) {
                const key = entry[0];
                const value = entry[1];
                if (Array.isArray(value) && value.length !== 4) return validBounds;
                const rect = Array.isArray(value) ? placementEngine.rectFromBounds(value) : value;
                if (!rect || ![rect.x, rect.y, rect.width, rect.height].every(Number.isFinite)
                        || rect.width <= 0 || rect.height <= 0) {
                    return validBounds;
                }

                validBounds[key] = rect;
                return validBounds;
            }, {});
            placementEngine.setBounds(latestOverlayBounds);
            Object.keys(overlayHandles).forEach(function(key) {
                if (!Object.prototype.hasOwnProperty.call(latestOverlayBounds, key) && overlayHandles[key]) {
                    overlayHandles[key].hidden = true;
                }
            });
            Object.keys(latestOverlayBounds).filter(function(key) {
                return key === 'moon' || key === 'country_flag' || key === 'image_overlay' || key === 'logo' || key === 'lightgraph' || /^text_\d+$/.test(key);
            }).forEach(function(key) {
                const rect = latestOverlayBounds[key];
                if (!overlayHandles[key]) {
                    createOverlayHandle(key);
                }
                describeOverlayHandle(key);
                positionOverlayHandle(key, rect);
            });
            // Small handles have a minimum size and can extend under a neighbour,
            // so stack smaller items on top to keep every one reachable.
            Object.keys(overlayHandles).filter(function(key) {
                return latestOverlayBounds[key];
            }).sort(function(first, second) {
                const a = latestOverlayBounds[first];
                const b = latestOverlayBounds[second];
                return b.width * b.height - a.width * a.height;
            }).forEach(function(key, index) {
                overlayHandles[key].style.zIndex = String(12 + index);
            });
        }

        image.addEventListener('load', function() {
            updateOverlayHandles(latestOverlayBounds);
        });

        // The preview can resize without a new render (responsive layout, sidebar,
        // or browser resize). Keep handles aligned to the displayed image only.
        if (typeof ResizeObserver === 'function') {
            const handleResizeObserver = new ResizeObserver(function() {
                updateOverlayHandles(latestOverlayBounds);
            });
            handleResizeObserver.observe(image);
            handleResizeObserver.observe(canvas);
        } else {
            window.addEventListener('resize', function() {
                updateOverlayHandles(latestOverlayBounds);
            });
        }

        const previewOnlyFields = new Set([
            'IMAGE_LABEL_GROUPS_DISABLED', 'IMAGE_LABEL_LOCATION_TEXT',
            'ORB_PROPERTIES__MODE', 'ORB_PROPERTIES__RADIUS', 'ORB_PROPERTIES__AZ_OFFSET',
            'ORB_PROPERTIES__RETROGRADE', 'ORB_PROPERTIES__SUN_COLOR', 'ORB_PROPERTIES__MOON_COLOR',
            'ORB_PROPERTIES__SUN_ENABLE', 'ORB_PROPERTIES__MOON_ENABLE',
            'ORB_PROPERTIES__MERCURY_ENABLE', 'ORB_PROPERTIES__VENUS_ENABLE',
            'ORB_PROPERTIES__MARS_ENABLE', 'ORB_PROPERTIES__JUPITER_ENABLE', 'ORB_PROPERTIES__SATURN_ENABLE',
            'IMAGE_OVERLAY__ENABLE', 'IMAGE_OVERLAY__LOAD_INTERVAL', 'IMAGE_OVERLAY__A_URL',
            'IMAGE_OVERLAY__A_IMAGE_FILE_TYPE', 'IMAGE_OVERLAY__A_USERNAME', 'IMAGE_OVERLAY__A_PASSWORD',
            'IMAGE_OVERLAY__A_WIDTH', 'IMAGE_OVERLAY__A_HEIGHT', 'IMAGE_OVERLAY__A_X', 'IMAGE_OVERLAY__A_Y',
            'LOGO_OVERLAY', 'LOGO_OVERLAY_X', 'LOGO_OVERLAY_Y', 'COUNTRY_FLAG', 'COUNTRY_FLAG_POSITION', 'COUNTRY_FLAG_X', 'COUNTRY_FLAG_Y'
        ]);
        const overlayFieldPattern = new RegExp(
            '^(IMAGE_LABEL_TEMPLATE|IMAGE_LABEL_SYSTEM|IMAGE_EXTRA_TEXT|TEXT_PROPERTIES__|'
            + 'LIGHTGRAPH_OVERLAY__|MOON_OVERLAY__|CARDINAL_DIRS__|IMAGE_BORDER__|IMAGE_CIRCLE_MASK__)'
        );

        function isOverlayPreviewField(key) {
            return overlayFieldPattern.test(key) || previewOnlyFields.has(key);
        }

        async function getBasePayload(signal) {
            if (basePayloadCache) return Object.assign({}, basePayloadCache);

            const response = await fetch(pageUrl, { credentials: 'same-origin', signal: signal });
            if (!response.ok) throw new Error('Unable to load image-processing defaults');
            const markup = await response.text();
            const processingDocument = new DOMParser().parseFromString(markup, 'text/html');
            const form = processingDocument.getElementById('form_image_processing');
            if (!form) throw new Error('Image-processing form was not found');

            const payload = {};
            form.querySelectorAll('input[name], select[name], textarea[name]').forEach(function(field) {
                if (field.type === 'checkbox') {
                    payload[field.name] = field.checked;
                } else if (field.type === 'radio') {
                    if (field.checked) payload[field.name] = field.value;
                } else {
                    payload[field.name] = field.value;
                }
            });

            // Cache only a fully parsed response. Failed requests remain retryable.
            basePayloadCache = payload;
            return Object.assign({}, basePayloadCache);
        }

        // The configuration form saves through AJAX without reloading this page.
        // Refresh defaults only after the server confirms a successful save.
        document.addEventListener('indi-allsky-config-saved', function() {
            basePayloadCache = null;
            lastRenderedPayloadKey = null;
            scheduleRender();
        });

        function applyUnsavedOverlaySettings(payload) {
            document.querySelectorAll('input[id], select[id], textarea[id]').forEach(function(field) {
                const key = field.id;
                if (!isOverlayPreviewField(key)) return;
                if (!Object.prototype.hasOwnProperty.call(payload, key) && !previewOnlyFields.has(key)) return;
                if (field.type === 'checkbox') {
                    payload[key] = field.checked;
                } else if (field.type === 'radio') {
                    if (field.checked) payload[field.name || key] = field.value;
                } else {
                    payload[key] = field.value;
                }
            });

            // A preview always uses the normal image pipeline and never runs detection.
            payload.DISABLE_PROCESSING = false;
            payload.RUN_DETECTION = false;
            payload.OUTPUT_IMAGE_TYPE = 'jpg';
            payload.FITS_ID = payload.FITS_ID || '0';
            payload.OVERLAY_PREVIEW = true;
            return payload;
        }

        function postToPreviewEndpoint(payload, signal) {
            // jQuery adds the CSRF token to its own requests only; fetch() needs it explicitly.
            const csrfField = document.getElementById('csrf_token');
            return fetch(endpointUrl, {
                method: 'POST',
                credentials: 'same-origin',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRFToken': csrfField ? csrfField.value : ''
                },
                body: JSON.stringify(payload),
                signal: signal
            });
        }

        async function readPreviewResult(response) {
            try {
                return await response.json();
            } catch (error) {
                if (error.name === 'AbortError') throw error;
                // CSRF, login and server failures are returned as HTML pages.
                throw new Error('unexpected server response (HTTP ' + response.status
                    + '). Reload the page and try again.');
            }
        }

        function describePreviewFailure(result) {
            if (result.message) return result.message;
            // Form validation failures are returned as {FIELD: [messages]}.
            const fieldErrors = Object.entries(result).filter(function(entry) {
                return entry[0] !== 'form_global' && Array.isArray(entry[1]) && entry[1].length;
            });
            if (fieldErrors.length) {
                return fieldErrors.map(function(entry) {
                    return entry[0] + ': ' + entry[1][0];
                }).join('; ');
            }
            return 'No example preview image is available';
        }

        function isPreviewTabActive() {
            const panel = document.getElementById('nav-overlays');
            return Boolean(panel && panel.classList.contains('active') && panel.style.display !== 'none');
        }

        // Preview requests use a revision token so a slower response for older
        // form values can never replace the image for the latest edit.
        async function renderPreview() {
            if (!isPreviewTabActive()) return;

            if (renderInProgress) {
                renderPending = true;
                return;
            }

            renderInProgress = true;
            const controller = new AbortController();
            activeRenderController = controller;
            const sequence = ++requestSequence;
            const revision = configurationRevision;
            status.textContent = 'Rendering composition preview…';
            image.style.transition = 'opacity 150ms ease';
            image.style.opacity = '0.45';
            image.labelPositionReady = false;
            try {
                const basePayload = await getBasePayload(controller.signal);
                // Defaults may take time to load. Do not submit a snapshot if the
                // user changed any preview control while that request was pending.
                if (revision !== configurationRevision) return;

                const payload = applyUnsavedOverlaySettings(Object.assign({}, basePayload));
                const payloadKey = JSON.stringify(payload);
                if (payloadKey === lastRenderedPayloadKey) {
                    image.labelPositionReady = Array.isArray(image.labelPositionDimensions)
                        && image.labelPositionDimensions.length === 2
                        && Array.isArray(image.labelPositionImageDimensions)
                        && image.labelPositionImageDimensions.length === 2;
                    status.textContent = 'Preview is up to date.';
                    return;
                }
                const response = await postToPreviewEndpoint(payload, controller.signal);
                const result = await readPreviewResult(response);
                // A newer configuration always wins, even if its debounced render
                // has not started yet.
                if (revision !== configurationRevision || sequence !== requestSequence) return;
                if (!response.ok || !result.image_b64) {
                    throw new Error(describePreviewFailure(result));
                }
                const overlayBounds = Object.assign(
                    {},
                    result.overlay_bounds || {},
                    (result.overlay_bounds || {}).label_groups || {}
                );
                // Use the dimensions measured by the production Pillow/OpenCV renderer.
                image.labelPositionDimensions = result.label_position_dimensions || null;
                image.labelPositionImageDimensions = result.label_position_image_dimensions || null;
                image.src = 'data:image/jpeg;base64,' + result.image_b64;
                image.style.display = 'block';
                canvas.classList.add('has-preview');
                updateOverlayHandles(overlayBounds);
                image.style.opacity = '1';
                const sourceLabel = 'Example all-sky image'
                    + (result.image_width ? ' at ' + result.image_width + ' × ' + result.image_height + ' px' : '');
                status.textContent = sourceLabel + ' · production renderer · ' + result.processing_elapsed_s + 's';
                const selectedFlag = String(payload.COUNTRY_FLAG || '').trim().toUpperCase();
                if (result.country_flag_pending && selectedFlag) {
                    scheduleFlagPreviewRetry(selectedFlag, payload.CAMERA_ID);
                    status.textContent = 'Preparing ' + selectedFlag + ' flag for the preview. '
                        + 'It will refresh automatically when ready.';
                } else {
                    if (pendingFlagCode) {
                        window.clearTimeout(flagWaitTimer);
                        flagWaitTimer = null;
                    }
                    pendingFlagCode = null;
                    flagWaitAttempts = 0;
                    lastRenderedPayloadKey = payloadKey;
                }
            } catch (error) {
                if (revision !== configurationRevision || sequence !== requestSequence) return;
                // Keep the last successful image visible. A failed refresh should
                // report the error without discarding a useful preview.
                image.style.opacity = '1';
                status.textContent = 'Preview could not be rendered: ' + (error.message || 'unknown error');
            } finally {
                // A stale response can return before success/error restores opacity.
                // Only one request is active at a time, so this cannot fade a newer render.
                image.style.opacity = '1';
                renderInProgress = false;
                if (activeRenderController === controller) activeRenderController = null;
                if (renderPending) {
                    renderPending = false;
                    renderPreview();
                }
            }
        }

        // Flag downloads run in the background. Poll cache readiness first and
        // rerender only after the prepared local image becomes available.
        function scheduleFlagPreviewRetry(country, cameraId) {
            if (pendingFlagCode !== country) {
                window.clearTimeout(flagWaitTimer);
                pendingFlagCode = country;
                flagWaitAttempts = 0;
            }
            if (flagWaitAttempts >= MAX_FLAG_PREVIEW_RETRIES) {
                status.textContent = country + ' flag is still unavailable. '
                    + 'Check network access and try changing the selection again.';
                return;
            }
            flagWaitAttempts += 1;
            window.clearTimeout(flagWaitTimer);
            flagWaitTimer = window.setTimeout(function() {
                const field = document.getElementById('COUNTRY_FLAG');
                if (!isPreviewTabActive() || !field || String(field.value || '').trim().toUpperCase() !== country) {
                    return;
                }

                // Poll only cache readiness. Do not repeatedly run the expensive
                // production image pipeline while the background download retries.
                postToPreviewEndpoint({
                    FLAG_CACHE_STATUS_ONLY: true,
                    CAMERA_ID: cameraId,
                    COUNTRY_FLAG: country
                }).then(async function(response) {
                    if (!response.ok) throw new Error('Unable to check country flag cache');
                    return response.json();
                }).then(function(result) {
                    const currentField = document.getElementById('COUNTRY_FLAG');
                    if (!isPreviewTabActive() || !currentField
                            || String(currentField.value || '').trim().toUpperCase() !== country) {
                        return;
                    }
                    if (result.ready) {
                        pendingFlagCode = null;
                        flagWaitAttempts = 0;
                        lastRenderedPayloadKey = null;
                        renderPreview();
                    } else {
                        scheduleFlagPreviewRetry(country, cameraId);
                    }
                }).catch(function() {
                    const currentField = document.getElementById('COUNTRY_FLAG');
                    if (currentField && String(currentField.value || '').trim().toUpperCase() === country) {
                        scheduleFlagPreviewRetry(country, cameraId);
                    }
                });
            }, FLAG_PREVIEW_RETRY_DELAY_MS);
        }

        function scheduleRender() {
            if (!isPreviewTabActive()) return;
            // Invalidate the current render immediately. Waiting until the next
            // render starts would allow an older response to replace the preview.
            configurationRevision += 1;
            // Do not clear renderPending here. If the debounce callback already
            // fired during an active request, that request's finally block owns
            // the rerender. A later edit only replaces the debounce timer.
            window.clearTimeout(renderTimer);
            if (activeRenderController) activeRenderController.abort();
            renderTimer = window.setTimeout(renderPreview, 450);
        }

        document.querySelectorAll('input[id], select[id], textarea[id]').forEach(function(field) {
            const key = field.id;
            if (isOverlayPreviewField(key)) {
                field.addEventListener('input', scheduleRender);
                field.addEventListener('change', scheduleRender);
            }
        });

        if (isPreviewTabActive()) renderPreview();

        return scheduleRender;
    }

    window.IndiAllSkyCompositionPreview = {
        init: initCompositionPreview
    };
})();
