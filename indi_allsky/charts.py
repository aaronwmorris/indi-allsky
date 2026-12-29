"""Shared chart definitions for history pages and latest-image overlays."""

import math
import re
import logging
from collections import OrderedDict, deque
from threading import RLock

from .sensor_health import EXTERNAL_SLOT_BITS, custom_chart_values


logger = logging.getLogger('indi_allsky')
_reported_layout_warnings = set()


class _CaptureChartHistoryCache:
    """Keep each camera's complete configured chart window between captures.

    The cache is bounded by camera count and history age, not point count: high
    cadence captures remain available to the charts rather than being sampled out.
    """
    def __init__(self, max_cameras=4):
        self._entries = OrderedDict()
        self._max_cameras = max_cameras
        self._lock = RLock()

    def get(self, camera_id, signature, history_start, capture_date):
        with self._lock:
            entry = self._entries.get(camera_id)
            if entry is None or entry['signature'] != signature:
                return None

            readings = entry['readings']
            if readings and capture_date <= readings[-1].createDate:
                # A camera clock reset or out-of-order capture invalidates the
                # incremental cursor; rebuild from the database on the next call.
                del self._entries[camera_id]
                return None

            while readings and readings[0].createDate <= history_start:
                readings.popleft()
            if not readings:
                del self._entries[camera_id]
                return None

            self._entries.move_to_end(camera_id)
            return {
                # The live capture is cached before its image row is necessarily
                # committed. Keep its timestamp out of the database query cursor.
                'last_date': readings[-1].createDate,
                'database_cursor': entry.get('database_cursor'),
                'recent_stars': [reading.stars for reading in list(readings)[-5:]],
                'point_count': len(readings),
            }

    def update(self, camera_id, signature, history_start, new_readings, current_reading,
               last_database_date=None):
        with self._lock:
            entry = self._entries.get(camera_id)
            if entry is None or entry['signature'] != signature:
                readings = deque()
                database_cursor = None
            else:
                readings = entry['readings']
                database_cursor = entry.get('database_cursor')

            last_date = readings[-1].createDate if readings else None
            for reading in new_readings:
                if database_cursor is None or reading.createDate > database_cursor:
                    database_cursor = reading.createDate
                if last_date is None or reading.createDate > last_date:
                    readings.append(reading)
                    last_date = reading.createDate

            if last_database_date is not None and (
                database_cursor is None or last_database_date > database_cursor
            ):
                database_cursor = last_database_date

            if last_date is None or current_reading.createDate > last_date:
                readings.append(current_reading)
            elif current_reading.createDate == last_date and readings:
                # A repeated capture timestamp replaces its cached representation.
                readings[-1] = current_reading

            while readings and readings[0].createDate <= history_start:
                readings.popleft()

            self._entries[camera_id] = {
                'signature': signature,
                'readings': readings,
                'database_cursor': database_cursor,
            }
            self._entries.move_to_end(camera_id)
            while len(self._entries) > self._max_cameras:
                self._entries.popitem(last=False)
            return list(readings)


_capture_chart_history_cache = _CaptureChartHistoryCache()


MAX_CUSTOM_CHARTS = 64
MAX_IMAGE_CHARTS = 4
BUILTIN_CHARTS = (
    {'id': 'jsqm', 'source': 'jsqm', 'label': 'jSQM', 'min': None},
    {'id': 'stars', 'source': 'stars', 'label': 'Stars', 'min': 0.0},
    {'id': 'temp', 'source': 'temp', 'label': 'Camera temperature', 'min': None},
    {'id': 'exp', 'source': 'exp', 'label': 'Exposure', 'min': 0.0},
    {'id': 'gain', 'source': 'gain', 'label': 'Gain', 'min': 0.0},
    {'id': 'detection', 'source': 'detection', 'label': 'Detection', 'min': 0.0},
)
SENSOR_SOURCES = tuple('sensor_user_{0}'.format(index) for index in (*range(60), *range(100, 110))) + tuple(
    'sensor_temp_{0}'.format(index) for index in range(60))
METADATA_SOURCES = ('kpindex', 'ovation_max', 'aurora_mag_bt', 'aurora_mag_gsm_bz',
                    'aurora_plasma_density', 'aurora_plasma_speed', 'aurora_plasma_temp',
                    'aurora_n_hemi_gw', 'aurora_s_hemi_gw', 'camera_sqm_raw_mag')


def validate_custom_charts(definitions):
    """Validate and normalize user-defined chart sources before they are used.

    Keeping identifiers, source names and limits constrained here means both the
    browser views and capture process work from the same safe chart definitions.
    """
    if not isinstance(definitions, list) or len(definitions) > MAX_CUSTOM_CHARTS:
        raise ValueError('Configure no more than {0} custom charts'.format(MAX_CUSTOM_CHARTS))
    result = []
    identifiers = {definition['id'] for definition in BUILTIN_CHARTS}
    for definition in definitions:
        if not isinstance(definition, dict):
            raise ValueError('Invalid chart definition')
        identifier = definition.get('id', '')
        if not isinstance(identifier, str) or not re.fullmatch(r'[a-z][a-z0-9_]{0,63}', identifier):
            raise ValueError('Invalid chart identifier')
        if identifier in identifiers or identifier == 'histogram':
            raise ValueError('Chart identifiers must be unique')
        identifiers.add(identifier)
        source = definition.get('source')
        if source not in SENSOR_SOURCES + METADATA_SOURCES:
            raise ValueError('Select an available sensor source')
        label = definition.get('label', '')
        if not isinstance(label, str) or len(label) > 80:
            raise ValueError('Chart names must be 80 characters or fewer')
        minimum = definition.get('min')
        if minimum is not None:
            if isinstance(minimum, bool) or not isinstance(minimum, (int, float)) or not math.isfinite(minimum):
                raise ValueError('Chart minimum must be a finite number or automatic')
            minimum = float(minimum)
        result.append({'id': identifier, 'source': source, 'label': label.strip(), 'min': minimum})
    return result


def custom_charts(config, camera_data=None):
    settings = config.get('CHARTS', {})
    metadata = camera_data or {}
    if 'chart_definitions' in metadata:
        definitions = _normalize_structured_chart_definitions(metadata['chart_definitions'])
        if definitions is not None:
            return definitions
        # Older camera records may still have the nine legacy slots. Without
        # those keys, an unusable structured payload means there are no custom charts.
        if not any('custom_chart_{0}_key'.format(index) in metadata for index in range(1, 10)):
            return []
    else:
        has_legacy_metadata = any(
            'custom_chart_{0}_key'.format(index) in metadata for index in range(1, 10)
        )
        definitions = None if has_legacy_metadata else settings.get('CUSTOM')
        if definitions is not None:
            definitions = _normalize_structured_chart_definitions(definitions)
            if definitions is not None:
                return definitions

    definitions = []
    for index in range(1, 10):
        source_key = 'custom_chart_{0}_key'.format(index)
        default_source = settings.get('CUSTOM_SLOT_{0}'.format(index), 'sensor_user_{0}'.format(index + 9))
        minimum_key = 'custom_chart_{0}_min'.format(index)
        default_minimum = settings.get('CUSTOM_SLOT_{0}_MIN'.format(index), 0.0)
        definitions.append(_legacy_chart_definition(index, {
            'id': 'custom_{0}'.format(index),
            'source': metadata.get(source_key, default_source),
            'label': '',
            'min': metadata.get(minimum_key, default_minimum),
        }))
    return definitions


def _normalize_structured_chart_definitions(published, renames=None):
    """Normalize structured definitions without letting bad stored data break page views.

    Repair legacy-compatible fields where possible. If the structured payload itself
    is unusable, let custom_charts() rebuild the older nine-slot representation.
    """
    if not isinstance(published, list):
        _warn_once('Ignoring structured chart definitions because the value is not a list')
        return None

    result = []
    rejected = False
    identifiers = {definition['id'] for definition in BUILTIN_CHARTS}
    for index, definition in enumerate(published, start=1):
        if not isinstance(definition, dict):
            _warn_once('Skipping non-object chart definition at position %d', index)
            continue

        source = definition.get('source')
        minimum = definition.get('min')
        if isinstance(minimum, (int, float)) and not isinstance(minimum, bool) and not math.isfinite(minimum):
            _warn_once('Ignoring structured chart definitions because a minimum is non-finite')
            return None

        # A removed sensor slot cannot be mapped safely to another sensor.
        # Other unknown legacy source names are repaired by _legacy_chart_definition().
        if isinstance(source, str) and (
            source.startswith('sensor_user_') or source.startswith('sensor_temp_')
        ) and source not in SENSOR_SOURCES + METADATA_SOURCES:
            _warn_once('Skipping chart definition with unavailable source %r', source)
            continue

        identifier = definition.get('id')
        if not isinstance(identifier, str) or not re.fullmatch(r'[a-z][a-z0-9_]{0,63}', identifier) or identifier == 'histogram':
            identifier = 'custom_{0}'.format(index)
            suffix = 2
            while identifier in identifiers:
                identifier = 'custom_{0}_{1}'.format(index, suffix)
                suffix += 1
            _warn_once('Replacing invalid camera chart id at position %d with %s', index, identifier)
            original = definition.get('id')
            if renames is not None and isinstance(original, str) and original != 'histogram':
                renames.setdefault(original, identifier)
        elif identifier in identifiers:
            _warn_once('Skipping duplicate chart id %r at position %d', identifier, index)
            continue
        identifiers.add(identifier)

        label = definition.get('label', '')
        if isinstance(label, str) and len(label) > 80:
            _warn_once('Shortening the chart name at position %d to 80 characters', index)
            label = label[:80]

        try:
            repaired = _legacy_chart_definition(index, {
                'id': identifier,
                'source': source if source is not None else 'sensor_user_{0}'.format(index + 9),
                'label': label,
                'min': definition.get('min', 0.0),
            })
            validate_custom_charts([repaired])
        except (TypeError, ValueError) as error:
            _warn_once('Skipping unusable chart definition at position %d: %s', index, str(error))
            rejected = True
            continue
        result.append(repaired)

    if rejected and not result:
        return None

    try:
        return validate_custom_charts(result)
    except ValueError as error:
        _warn_once('Ignoring invalid structured chart definitions: %s', str(error))
        return None

_reported_legacy_problems = set()


def _warn_once(message, *args):
    # The web server reloads configuration on every request; the stored legacy value
    # stays until the next configuration save, so report each problem once per process.
    key = (message,) + tuple(repr(arg) for arg in args)
    if key in _reported_legacy_problems:
        return
    _reported_legacy_problems.add(key)
    logger.warning(message, *args)


def _warn_legacy_once(message, *args):
    _warn_once(message + '; save the configuration to store the replacement', *args)


def _legacy_chart_definition(index, definition):
    """Replace unusable legacy slot values so one bad entry cannot block loading the configuration."""
    definition = dict(definition)
    if definition['source'] not in SENSOR_SOURCES + METADATA_SOURCES:
        default_source = 'sensor_user_{0}'.format(index + 9)
        _warn_legacy_once('Legacy chart slot %d uses unknown source %r; using %s',
                          index, definition['source'], default_source)
        definition['source'] = default_source
    minimum = definition['min']
    if minimum is not None:
        try:
            if isinstance(minimum, bool):
                raise TypeError(minimum)
            minimum = float(minimum)
            if not math.isfinite(minimum):
                raise ValueError(minimum)
        except (TypeError, ValueError):
            _warn_legacy_once('Legacy chart slot %d has invalid minimum %r; using 0', index, definition['min'])
            minimum = 0.0
        definition['min'] = minimum
    return definition


def _apply_chart_renames(settings):
    """Point stored selections and axis limits at any chart IDs repaired on load."""
    renames = {}
    if isinstance(settings.get('CUSTOM'), list):
        _normalize_structured_chart_definitions(settings['CUSTOM'], renames)
    if not renames:
        return
    for key in ('VISIBLE_IDS', 'OVERLAY_IDS', 'SAVED_IMAGE_IDS'):
        if isinstance(settings.get(key), list):
            settings[key] = [
                renames.get(identifier, identifier) if isinstance(identifier, str) else identifier
                for identifier in settings[key]
            ]
    if isinstance(settings.get('AXIS_LIMITS'), dict):
        settings['AXIS_LIMITS'] = {
            renames.get(identifier, identifier): bounds
            for identifier, bounds in settings['AXIS_LIMITS'].items()
        }


def migrate_chart_configuration(config):
    """Convert legacy per-slot chart settings into the current definition list.

    Old keys are removed from the returned settings only after their values have
    been carried forward, allowing existing installations to retain their choices.
    """
    settings = dict(config.get('CHARTS', {}))
    # Normalize structured definitions on load as well as at runtime so invalid
    # stored values are replaced before the configuration is saved again.
    _apply_chart_renames(settings)
    settings['CUSTOM'] = custom_charts(config)
    if settings.get('SAVED_IMAGE_HISTORY_SECONDS') is None:
        settings['SAVED_IMAGE_HISTORY_SECONDS'] = settings.get('OVERLAY_HISTORY_SECONDS', 900)
    for index in range(1, 10):
        settings.pop('CUSTOM_SLOT_{0}'.format(index), None)
        settings.pop('CUSTOM_SLOT_{0}_MIN'.format(index), None)
    return settings


def chart_metadata(config):
    """Build the camera metadata keys used to retain chart choices.

    The structured definition list is stored alongside legacy slot keys so older
    camera records and configuration readers can continue to resolve chart sources.
    """
    definitions = custom_charts(config)
    metadata = {'chart_definitions': definitions}
    for index in range(1, 10):
        definition = definitions[index - 1] if index <= len(definitions) else {}
        metadata['custom_chart_{0}_key'.format(index)] = definition.get('source')
        minimum = definition.get('min')
        metadata['custom_chart_{0}_min'.format(index)] = minimum if minimum is not None else 0.0
    return metadata


def chart_definitions(config, camera_data=None, is_local=False):
    """Combine built-in and custom charts with labels suitable for the current view.

    Local views use the shared configuration, while camera views can use their saved
    chart choices; this keeps per-camera selections from leaking into other cameras.
    """
    metadata = camera_data or {}
    definitions = [dict(definition) for definition in BUILTIN_CHARTS]
    for definition in custom_charts(config, None if is_local else metadata):
        definition = dict(definition)
        definition['label'] = definition['label'] or metadata.get(definition['source'], definition['source'])
        definitions.append(definition)
    return definitions


def chart_value(value):
    """Return finite numeric chart data, treating invalid values as gaps.

    A missing point should break the plotted line rather than introduce misleading
    zeroes or non-finite values into the chart renderer.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return value


def validate_chart_configuration(settings):
    """Validate chart definitions and per-chart axis limits as one configuration.

    Axis limits are accepted only for known chart identifiers, preventing stale or
    misspelled settings from silently attaching limits to a different series.
    """
    if not isinstance(settings, dict):
        raise ValueError('Invalid chart configuration')
    definitions = validate_custom_charts(settings.get('CUSTOM', []))
    identifiers = [definition['id'] for definition in BUILTIN_CHARTS + tuple(definitions)]
    result = {'CUSTOM': definitions}
    limits = settings.get('AXIS_LIMITS', {})
    if not isinstance(limits, dict) or any(identifier not in identifiers for identifier in limits):
        raise ValueError('Invalid chart axis selection')
    result['AXIS_LIMITS'] = {}
    for identifier, bounds in limits.items():
        if not isinstance(bounds, dict):
            raise ValueError('Invalid chart axis limits')
        normalized = {}
        for key in ('min', 'max'):
            value = bounds.get(key)
            if value is not None:
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    raise ValueError('Chart axis limits must be finite numbers or automatic')
                try:
                    value = float(value)
                except OverflowError:
                    raise ValueError('Chart axis limits must be finite numbers or automatic')
                if not math.isfinite(value):
                    raise ValueError('Chart axis limits must be finite numbers or automatic')
            normalized[key] = value
        if (
            normalized['min'] is not None
            and normalized['max'] is not None
            and normalized['min'] >= normalized['max']
        ):
            raise ValueError('Chart axis minimum must be below its maximum')
        if any(value is not None for value in normalized.values()):
            result['AXIS_LIMITS'][identifier] = normalized
    for key, available, default in (
        ('VISIBLE_IDS', identifiers + ['histogram'], identifiers + ['histogram']),
        ('OVERLAY_IDS', identifiers, []),
        ('SAVED_IMAGE_IDS', identifiers, []),
    ):
        selected = settings.get(key, default)
        if selected is None and key == 'VISIBLE_IDS':
            selected = default
        if not isinstance(selected, list) or any(
            not isinstance(identifier, str) or identifier not in available
            for identifier in selected
        ):
            raise ValueError('Invalid chart selection')
        if len(selected) != len(set(selected)):
            raise ValueError('Select each chart only once')
        if key != 'VISIBLE_IDS' and len(selected) > MAX_IMAGE_CHARTS:
            destination = 'Browser' if key == 'OVERLAY_IDS' else 'Saved image'
            raise ValueError('Only {0} charts are allowed for {1}.'.format(MAX_IMAGE_CHARTS, destination))
        result[key] = selected
    for key, default, minimum, maximum in (
        ('OVERLAY_HISTORY_SECONDS', 900, 60, 86400),
        ('SAVED_IMAGE_HISTORY_SECONDS', settings.get('OVERLAY_HISTORY_SECONDS', 900), 60, 86400),
        ('OVERLAY_TOP', 120, 0, 600),
        ('OVERLAY_WIDTH', 260, 180, 400),
        ('OVERLAY_OPACITY', 30, 20, 100),
    ):
        value = settings.get(key, default)
        if key == 'SAVED_IMAGE_HISTORY_SECONDS' and value is None:
            value = default
        if (
            isinstance(value, bool) or not isinstance(value, int)
            or not minimum <= value <= maximum
        ):
            raise ValueError('Invalid {0}'.format(key.lower().replace('_', ' ')))
        result[key] = value
    return result


def chart_configuration(config, camera_data=None, is_local=True):
    """Return validated chart settings for a local or remote camera.

    Remote cameras may have different custom-chart IDs from the local configuration.
    Map local selections to remote definitions by stable ID first, then by source;
    discard selections with no remote equivalent rather than displaying the wrong
    sensor under a familiar chart name. All renderers receive the same validated
    structure after this mapping.
    """
    settings = dict(config.get('CHARTS', {}))
    _apply_chart_renames(settings)
    local_definitions = custom_charts(config)
    settings['CUSTOM'] = custom_charts(config, None if is_local else camera_data)
    if not is_local:
        remote_ids = {definition['id'] for definition in settings['CUSTOM']}
        identifiers = {definition['id']: definition['id'] for definition in BUILTIN_CHARTS}
        identifiers['histogram'] = 'histogram'
        for definition in local_definitions:
            match = next(
                (remote for remote in settings['CUSTOM'] if remote['source'] == definition['source']),
                None,
            )
            if definition['id'] in remote_ids:
                identifiers[definition['id']] = definition['id']
            elif match:
                identifiers[definition['id']] = match['id']
        for key in ('VISIBLE_IDS', 'OVERLAY_IDS', 'SAVED_IMAGE_IDS'):
            if settings.get(key) is not None:
                mapped_ids = (
                    identifiers[identifier] for identifier in settings[key] if identifier in identifiers
                )
                settings[key] = list(dict.fromkeys(mapped_ids))
        settings['AXIS_LIMITS'] = {
            identifiers[identifier]: bounds
            for identifier, bounds in settings.get('AXIS_LIMITS', {}).items()
            if identifier in identifiers
        }
    return validate_chart_configuration(settings)


def chart_page_context(config, camera_data=None, is_local=True):
    """Return the selected camera's normalized settings and display definitions.

    Keeping the pair together prevents page handlers from independently resolving
    selections and labels against different local or remote camera metadata.
    """
    settings = chart_configuration(config, camera_data, is_local=is_local)
    return settings, chart_definitions(config, camera_data, is_local=is_local)


def chart_overlay_context(config, camera_data=None, is_local=True, browser_overlays=True):
    """Latest-image overlay options; browser overlays need the JSON latest-image view."""
    settings, definitions = chart_page_context(config, camera_data, is_local=is_local)
    settings['definitions'] = definitions
    if not browser_overlays:
        settings['OVERLAY_IDS'] = []
    return settings


def chart_editor_context(config, camera_data, source_choices):
    """Build editor data from the local configuration and available source labels.

    The editor always saves local settings; camera metadata is used only to make
    sensor source choices understandable in the UI.
    """
    metadata = camera_data or {}
    return {
        'chart_editor_settings': chart_configuration(config),
        'chart_source_choices': {
            group: [(source, metadata.get(source, label)) for source, label in sources]
            for group, sources in source_choices.items()
        },
        'chart_builtin_definitions': BUILTIN_CHARTS,
        'chart_maximum': MAX_CUSTOM_CHARTS,
        'chart_image_maximum': MAX_IMAGE_CHARTS,
    }


def chart_data_columns(image_model, sources):
    """Fetch validity only for charts that include external sensor channels."""
    columns = []
    if any(source in EXTERNAL_SLOT_BITS for source in sources):
        sources = (*sources, 'sensor_valid_mask')
    for index, source in enumerate(sources):
        label = 'chart_data_{0}'.format(index)
        value = image_model.data[source]
        column = value.as_integer() if source == 'sensor_valid_mask' else value.as_float()
        columns.append((source, label, column.label(label)))
    return columns


def _iter_chart_source_values(reading, sources, temperature_display):
    """Yield shared source values for browser and saved-image chart renderers.

    Resolve each requested source once per reading so both renderers use identical
    built-in conversions while retaining their own lightweight output formats.
    Built-in sources take precedence over same-named metadata, matching the
    historical browser-chart lookup behaviour.
    """
    metadata = reading.data or {}
    for source, value in zip(sources, custom_chart_values(metadata, sources)):
        if source == 'jsqm':
            value = reading.jsqm
        elif source == 'stars':
            value = chart_value(reading.stars_rolling)
            if value is not None:
                value = int(value)
        elif source == 'temp':
            value = chart_value(reading.temp)
            if value is not None:
                if temperature_display == 'f':
                    value = value * 9.0 / 5.0 + 32
                elif temperature_display == 'k':
                    value += 273.15
        elif source == 'exp':
            value = reading.exposure
        elif source == 'gain':
            value = reading.gain
        elif source == 'detection':
            value = int(reading.detections > 0) if reading.detections is not None else None
        yield source, value


def build_chart_data(readings, definitions, temperature_display='c', selected_ids=None, include_timestamp=False):
    """Build renderer-ready series from database readings and selected definitions.

    Source identifiers stay attached to their series so the same definitions can
    drive both the history page and image overlays without separate data mappings.
    """
    definitions = [
        definition for definition in definitions
        if selected_ids is None or definition['id'] in selected_ids
    ]
    result = {definition['id']: [] for definition in definitions}
    sources = tuple(dict.fromkeys(definition['source'] for definition in definitions))
    for reading in readings:
        timestamp = reading.createDate.timestamp()
        values = dict(_iter_chart_source_values(reading, sources, temperature_display))
        for definition in definitions:
            value = values[definition['source']]
            point = {'x': timestamp, 'y': chart_value(value)}
            if include_timestamp:
                point['timestamp'] = timestamp
            result[definition['id']].append(point)
    return result



def _build_saved_chart_values(readings, definitions, temperature_display='c'):
    """Build Y values for saved-image charts without unused timestamps or point dictionaries."""
    # Saved-image rendering consumes only Y values; avoid allocating the timestamp
    # strings and per-point dictionaries required by the browser/history chart API.
    # Source conversion is shared; only the renderer-specific output differs.
    sources = tuple(dict.fromkeys(definition['source'] for definition in definitions))
    result = {definition['id']: [] for definition in definitions}
    for reading in readings:
        values = dict(_iter_chart_source_values(reading, sources, temperature_display))
        for definition in definitions:
            # Preserve invalid/missing readings as None; the renderer turns them into NaN
            # so Matplotlib leaves a visible gap instead of implying an interpolated value.
            result[definition['id']].append(chart_value(values[definition['source']]))
    return result

def capture_chart_metadata(config, i_ref, camera_sqm_raw_mag, sensors_temp, sensors_user):
    """Expose the current capture's values using the same keys as history data.

    The final point on a saved-image chart must use the same source names and display
    units as earlier database points to avoid a discontinuity at the live edge.
    """
    metadata = {source: getattr(i_ref, source) for source in METADATA_SOURCES if source != 'camera_sqm_raw_mag'}
    metadata.update(uptime=i_ref.uptime, camera_sqm_raw_mag=camera_sqm_raw_mag)
    for index, temperature in enumerate(sensors_temp):
        if config.get('TEMP_DISPLAY') == 'f':
            temperature = temperature * 9.0 / 5.0 + 32
        elif config.get('TEMP_DISPLAY') == 'k':
            temperature += 273.15
        metadata['sensor_temp_{0}'.format(index)] = temperature
    metadata.update(('sensor_user_{0}'.format(index), sensors_user[index]) for index in (*range(60), *range(100, 110)))
    return metadata


def render_capture_charts(image_processor, config, i_ref, camera_data, sensors_temp, sensors_user,
                          image_model, label_bounds=(), sensor_health=None):
    """Overlay configured history charts on the current capture when enabled.

    A per-camera rolling cache avoids rereading the full history window for every
    capture. Cache misses still load the complete configured window; no chart
    readings are dropped or downsampled.
    """
    if not config.get('CHARTS', {}).get('SAVED_IMAGE_IDS') or config.get('FOCUS_MODE', False):
        return image_processor.image
    from datetime import timedelta
    from types import SimpleNamespace
    from . import constants

    try:
        settings = chart_configuration(config)
        history_start = i_ref.exp_date - timedelta(seconds=settings['SAVED_IMAGE_HISTORY_SECONDS'])
        builtin_sources = {definition['source'] for definition in BUILTIN_CHARTS}
        data_sources = tuple(dict.fromkeys(
            definition['source']
            for definition in chart_definitions(config, camera_data, is_local=True)
            if definition['id'] in settings['SAVED_IMAGE_IDS']
            and definition['source'] not in builtin_sources
        ))
        # A changed window or sensor selection needs a fresh projection. Camera IDs
        # are the cache keys so one camera's history can never leak into another's.
        cache_signature = (settings['SAVED_IMAGE_HISTORY_SECONDS'], data_sources)
        cached_readings = _capture_chart_history_cache.get(
            i_ref.camera_id, cache_signature, history_start, i_ref.exp_date,
        )
        # Only advance from rows confirmed in the database. The current capture
        # is cached immediately but may not be committed until after this query.
        query_start = max(
            history_start,
            cached_readings['database_cursor'],
        ) if cached_readings and cached_readings['database_cursor'] else history_start

        data_columns = chart_data_columns(image_model, data_sources)
        history_query = image_model.query.with_entities(
            image_model.createDate,
            image_model.sqm.label('jsqm'),
            image_model.stars,
            image_model.temp,
            image_model.gain,
            image_model.exposure,
            image_model.detections,
            *(column for _, _, column in data_columns),
        ).filter(
            image_model.camera_id == i_ref.camera_id,
            image_model.createDate > query_start,
            image_model.createDate < i_ref.exp_date,
        ).order_by(image_model.createDate.asc())

        # Carry the last five star counts forward and calculate the same six-reading
        # average only for rows fetched since the cache cursor.
        star_window = deque(
            (cached_readings['recent_stars'] if cached_readings else ()),
            maxlen=5,
        )
        new_readings = []
        last_database_date = cached_readings['database_cursor'] if cached_readings else None
        for reading in history_query:
            if last_database_date is None or reading.createDate > last_database_date:
                last_database_date = reading.createDate
            # A previously cached live capture may now be visible in the database.
            # Advance the database cursor, but do not count that same reading twice.
            if cached_readings and reading.createDate <= cached_readings['last_date']:
                continue

            star_values = [value for value in (*star_window, reading.stars) if value is not None]
            new_readings.append(SimpleNamespace(
                createDate=reading.createDate,
                jsqm=reading.jsqm,
                stars_rolling=sum(star_values) / len(star_values) if star_values else None,
                stars=reading.stars,
                temp=reading.temp,
                gain=reading.gain,
                exposure=reading.exposure,
                detections=reading.detections,
                data={source: getattr(reading, label) for source, label, _ in data_columns},
            ))
            star_window.append(reading.stars)

        recent_stars = (
            (cached_readings['recent_stars'] if cached_readings else [])
            + [reading.stars for reading in new_readings[-5:]]
        )[-5:]
        recent_stars = [value for value in recent_stars if value is not None]
        current_stars = len(i_ref.stars)
        current_star_values = recent_stars + [current_stars]
        current_reading = SimpleNamespace(
            createDate=i_ref.exp_date,
            jsqm=i_ref.sqm_value,
            stars=current_stars,
            stars_rolling=sum(current_star_values) / len(current_star_values),
            temp=sensors_temp[constants.SENSOR_TEMP_CCD_TEMP],
            gain=i_ref.gain,
            exposure=i_ref.exposure,
            detections=len(i_ref.lines),
            data=capture_chart_metadata(
                config, i_ref, image_processor.camera_sqm_raw_mag, sensors_temp, sensors_user,
            ),
        )
        if sensor_health is not None:
            import time
            with sensors_user.get_lock():
                current_reading.data.update(sensor_health.metadata(time.monotonic()))
        readings = _capture_chart_history_cache.update(
            i_ref.camera_id, cache_signature, history_start, new_readings, current_reading,
            last_database_date,
        )

        # Render into a working copy: a later chart can fail after earlier charts
        # have been composited, and the capture must remain untouched on that path.
        image = render_saved_charts(
            image_processor.image.copy(), config, readings, camera_data, label_bounds=label_bounds,
        )
        image_processor._chart_render_error_logged = False
        return image
    except Exception:
        if not getattr(image_processor, '_chart_render_error_logged', False):
            logger.exception('Unable to render saved-image charts; retaining the capture image '
                             '(further errors suppressed until rendering recovers)')
            image_processor._chart_render_error_logged = True
        return image_processor.image


def _saved_chart_layout(image_shape, settings, chart_count, label_bounds):
    """Calculate the chart grid and its vertical space around image labels."""
    image_height, image_width = image_shape[:2]
    width = min(int(settings['OVERLAY_WIDTH'] * 2.25), image_width - 32)
    height = 336
    columns = 2 if chart_count != 1 and width * 2 <= image_width - 32 else 1
    chart_right = 16 + columns * width
    labels = sorted(
        (bounds for bounds in label_bounds if bounds[0] < chart_right and bounds[2] > 16),
        key=lambda bounds: bounds[1],
    )
    top = max(16, settings['OVERLAY_TOP'])
    for bounds in labels:
        if bounds[1] < max(top, image_height // 2):
            top = max(top, bounds[3] + 8)
    label_top_limits = [bounds[1] - 8 for bounds in labels if bounds[1] >= top]
    bottom = min([image_height - 16] + label_top_limits)
    return width, height, columns, top, bottom


def _fit_saved_chart_title(title_text, value_text, label, renderer, width):
    """Fit up to two title lines beside the latest value."""
    import textwrap

    title_right = value_text.get_window_extent(renderer).x0 - 12
    for caption_width in range(max(1, int(width / 8)), 0, -1):
        lines = textwrap.wrap(label, width=caption_width)
        caption = '\n'.join(lines[:2])
        if len(lines) > 2:
            remainder = textwrap.shorten(
                ' '.join(lines[1:]), width=max(3, caption_width), placeholder='...',
            )
            caption = lines[0] + '\n' + remainder
        title_text.set_text(caption)
        if title_text.get_window_extent(renderer).x1 <= title_right:
            break


def _format_saved_chart_y_axis(axes, chart_id, bounds):
    """Apply the chart's vertical scale, limits, and tick styling."""
    from matplotlib.ticker import LinearLocator

    axes.yaxis.set_major_locator(LinearLocator(numticks=5))
    axes.ticklabel_format(axis='y', style='sci', scilimits=(-3, 4), useOffset=False)
    axes.yaxis.get_offset_text().set_fontsize(11)
    axes.yaxis.get_offset_text().set_color('#b9c4c4')
    axes.yaxis.get_offset_text().set_horizontalalignment('right')
    axes.yaxis.get_offset_text().set_x(1)
    lower, upper = axes.get_ylim()
    if chart_id == 'detection':
        lower = 0
        upper = max(upper, 1.05)
    if bounds.get('min') is not None:
        lower = bounds['min']
        if bounds.get('max') is None and upper <= lower:
            upper = lower + max(abs(lower) * .05, 1)
    if bounds.get('max') is not None:
        upper = bounds['max']
        if bounds.get('min') is None and lower >= upper:
            lower = upper - max(abs(upper) * .05, 1)
    axes.set_ylim(lower, upper)
    axes.tick_params(colors='#b9c4c4', labelsize=11, length=3, width=.6, pad=3)


def render_saved_charts(image, config, readings, camera_data=None, label_bounds=()):
    """Render selected chart series into an image without changing its source data.

    Chart layout is bounded by the available image area and supplied label regions
    so overlays remain readable without covering important image annotations.
    """
    if not config.get('CHARTS', {}).get('SAVED_IMAGE_IDS'):
        return image

    import os
    import tempfile
    import numpy
    from datetime import datetime, timedelta
    os.environ.setdefault('MPLCONFIGDIR', os.path.join(tempfile.gettempdir(), 'indi-allsky-matplotlib'))
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.collections import PolyCollection
    from matplotlib.figure import Figure

    settings = chart_configuration(config)
    available_definitions = {
        definition['id']: definition
        for definition in chart_definitions(config, camera_data, is_local=True)
    }
    definitions = [
        available_definitions[identifier]
        for identifier in settings['SAVED_IMAGE_IDS']
        if identifier in available_definitions
    ]
    if not isinstance(readings, list):
        readings = list(readings)
    # X positions still come from the original reading timestamps below; only the
    # unused timestamp strings and point wrappers are omitted from the Y-series data.
    data = _build_saved_chart_values(readings, definitions, config.get('TEMP_DISPLAY'))
    history = settings['SAVED_IMAGE_HISTORY_SECONDS']
    end = readings[-1].createDate if readings else datetime.now()
    start = end - timedelta(seconds=history)
    positions = [(reading.createDate - start).total_seconds() for reading in readings]
    if image.ndim == 2:
        image = numpy.repeat(image[:, :, None], 3, axis=2)
    width, height, columns, top, bottom = _saved_chart_layout(
        image.shape, settings, len(definitions), label_bounds,
    )
    remaining = iter(definitions)
    definition = next(remaining, None)
    chart_right = 16 + columns * width
    if width >= 160:
        for row in range(2 if columns == 2 else 4):
            if top + height > bottom:
                break
            for left in range(16, chart_right, width):
                if definition is None:
                    break
                background = (12 / 255, 18 / 255, 20 / 255, settings['OVERLAY_OPACITY'] / 100)
                figure = Figure(figsize=(width / 100, height / 100), dpi=100, facecolor=background)
                canvas = FigureCanvasAgg(figure)
                try:
                    values = numpy.asarray(data[definition['id']], dtype=float)
                    has_data = numpy.isfinite(values).any()
                    latest = data[definition['id']][-1] if data[definition['id']] else None
                    latest_text = format(latest, '.4g') if latest is not None else '---'
                    value_text = figure.text(
                        .96, .95, latest_text, color='#f4f7f6', fontsize=16, ha='right', va='top',
                    )
                    title_text = figure.text(
                        .04, .95, '', color='#f4f7f6', fontsize=14,
                        fontweight='bold', va='top', parse_math=False, linespacing=1.1,
                    )
                    renderer = canvas.get_renderer()
                    _fit_saved_chart_title(title_text, value_text, definition['label'], renderer, width)
                    plot_left = max(.17, 66 / width)
                    axes = figure.add_axes((plot_left, .17, .96 - plot_left, .55), facecolor='none')
                    if definition['id'] == 'detection':
                        intervals = [
                            second - first for first, second in zip(positions, positions[1:])
                            if second > first
                        ]
                        # The median ignores a single unusually close or distant pair.
                        interval = float(numpy.median(intervals)) if intervals else 1
                        # One collection draws far faster than a patch per frame with axes.bar.
                        half_width = interval * .4
                        axes.add_collection(PolyCollection([
                            ((x - half_width, 0), (x - half_width, y), (x + half_width, y), (x + half_width, 0))
                            for x, y in zip(positions, values) if numpy.isfinite(y) and y > 0
                        ], facecolors='#38bdf8', edgecolors='#38bdf8',
                            # A one pixel outline (0.72pt at 100 dpi) keeps brief detections visible
                            # without widening them across many minutes of history.
                            linewidths=.72))
                        axes.autoscale_view()
                    else:
                        axes.plot(positions, values, color='#38bdf8', linewidth=1.8,
                                  marker='o', markersize=2.7)
                    bounds = settings['AXIS_LIMITS'].get(definition['id'], {})
                    _format_saved_chart_y_axis(axes, definition['id'], bounds)
                    axis_label_width = max(
                        (text.get_window_extent(renderer).width for text in axes.get_yticklabels()),
                        default=0,
                    )
                    plot_left = max(plot_left, (axis_label_width + 14) / width)
                    axes.set_xlim(0, history)
                    tick_count = max(2, int(width * (.96 - plot_left) // 72))
                    ticks = numpy.linspace(0, history, tick_count).tolist()
                    axes.set_xticks(ticks)
                    tick_labels = [
                        (start + timedelta(seconds=offset)).strftime('%H:%M') for offset in ticks
                    ]
                    axes.set_xticklabels(tick_labels, rotation=0, ha='center')
                    if len(ticks) > 1:
                        axes.get_xticklabels()[0].set_horizontalalignment('left')
                        axes.get_xticklabels()[-1].set_horizontalalignment('right')
                    label_depth = max((text.get_window_extent(renderer).height for text in axes.get_xticklabels()),
                                      default=0)
                    plot_bottom = min(max(.17, (label_depth + 14) / height), .80)
                    header_bottom = min(title_text.get_window_extent(renderer).y0,
                                        value_text.get_window_extent(renderer).y0)
                    plot_top = min(.92, max((header_bottom - 26) / height, plot_bottom + .08))
                    axes.set_position((plot_left, plot_bottom, .96 - plot_left, plot_top - plot_bottom))
                    axes.set_axisbelow(True)
                    axes.grid(axis='y', color='#cbd5d3', alpha=.17, linewidth=.5)
                    for name, spine in axes.spines.items():
                        spine.set_visible(name in ('left', 'bottom'))
                        spine.set_color('#536564')
                        spine.set_linewidth(.4)
                    if not has_data:
                        axes.text(.5, .5, 'No data', transform=axes.transAxes, ha='center', va='center',
                                  fontsize=12, color='#b9c4c4')
                    canvas.draw()
                    rgba = numpy.asarray(canvas.buffer_rgba())
                    alpha = rgba[:, :, 3:4].astype(numpy.float32) / 255
                    region = image[top:top + height, left:left + width]
                    chart_pixels = rgba[:, :, :3][:, :, ::-1]
                    blended = chart_pixels * alpha + region * (1 - alpha)
                    region[:] = numpy.rint(blended).astype(numpy.uint8)
                finally:
                    figure.clear()
                definition = next(remaining, None)
            top += height
            if definition is None:
                break
    if definition is not None:
        warning_key = (
            image.shape[:2], width, height, settings['OVERLAY_TOP'],
            tuple(definition['id'] for definition in definitions),
        )
        if warning_key not in _reported_layout_warnings:
            _reported_layout_warnings.add(warning_key)
            logger.warning('Not all saved-image charts fit; reduce chart width or top offset')
    return image