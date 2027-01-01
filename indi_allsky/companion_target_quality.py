"""Estimate local star visibility in a saved, astrometrically aligned exposure."""
from datetime import datetime, timezone
from functools import lru_cache
import math
from pathlib import Path
from typing import NamedTuple, Optional

import cv2
import ephem
import numpy as np
from PIL import Image

from .companion_targets import projection_values
from .lens_solver.catalog import loadCatalog
from .lens_solver.projection import cameraAltAz, precessCatalog, predictAltAz, projectToPixels


FIELD_RADIUS = 12.0  # degrees around the target
CORE_RADIUS = 7.0
MAX_FRAME_GAP = 75.0  # seconds
MIN_ALTITUDE = 18.0
THUMBNAIL_SIZE = 1400


class Reference(NamedTuple):
    path: Path
    model: dict
    stars: int
    gap: Optional[float]  # air minus sky in Celsius


class _Evidence(NamedTuple):
    vectors: np.ndarray
    altitudes: np.ndarray
    magnitudes: np.ndarray
    hits: np.ndarray
    controls: np.ndarray
    background: np.ndarray
    indices: np.ndarray
    contrast: np.ndarray  # indexed by catalog row, including stars missing in this exposure
    sky: np.ndarray  # coarse, smoothed sky levels for the optical interference check


class _ClearFrame(NamedTuple):
    source: Reference
    catalog: _Evidence
    visibility: float
    directions: np.ndarray
    visible: np.ndarray


class _Field(NamedTuple):
    relative: float
    matched: int
    count: int
    contrast: Optional[float]


class _Reading(NamedTuple):
    state: str
    reason: str
    matched: int = 0
    expected: int = 0
    field: Optional[_Field] = None
    core: Optional[_Field] = None
    profile: Optional[tuple] = None

    def public(self):
        reason = self.reason
        if self.field and self.field.contrast is not None and self.state != 'unknown':
            reason += f' Median star contrast is {self.field.contrast:.0%} of the clear reference.'
        return dict(state=self.state, reason=reason, matched=int(self.matched), expected=int(self.expected))


def _unit_vectors(alt, az):
    return np.column_stack((np.cos(alt)*np.cos(az), np.cos(alt)*np.sin(az), np.sin(alt)))


def _sky_positions(catalog, latitude, longitude, timestamp, precession, params, size):
    dated = precessCatalog(catalog, timestamp) if precession else catalog
    alt, az = predictAltAz(dated, latitude, longitude, timestamp)
    x, y = projectToPixels(alt, az, params[:7], *size,
                           lens_altitude=params[7], pointing_azimuth=params[8])
    lens_alt, _ = cameraAltAz(alt, az, params[7], params[8])
    visible = ((lens_alt > 0) & (x >= 0) & (x < size[0]) & (y >= 0) & (y < size[1]))
    return alt, _unit_vectors(alt, az), x, y, visible


def _lights(location, timestamp):
    observer = ephem.Observer()
    observer.lat, observer.lon = map(math.radians, location)
    observer.date = datetime.fromtimestamp(timestamp, timezone.utc).replace(tzinfo=None)
    observer.pressure = 0
    moon = ephem.Moon(observer)
    direction = _unit_vectors(moon.alt, moon.az)[0] if moon.alt > 0 else None
    return math.degrees(ephem.Sun(observer).alt), direction


@lru_cache(maxsize=8)
def _frame_stars(path, revision, size, latitude, longitude, stamp, precession, params, moon_vector):
    # Keep only catalog measurements and a coarse background grid, never full images.
    with Image.open(path) as image:
        if image.size != size:
            raise ValueError('Image dimensions do not match alignment.')
        image.draft('L', (THUMBNAIL_SIZE, THUMBNAIL_SIZE))
        image.thumbnail((THUMBNAIL_SIZE, THUMBNAIL_SIZE), getattr(Image, 'Resampling', Image).BILINEAR)
        gray = np.asarray(image.convert('L'))
    height, width = gray.shape
    # Project more stars than the solver fits. Here the geometry is fixed;
    # the same exposure determines which magnitudes this camera can see.
    stars = loadCatalog(mag_limit=5.5)
    alt, vectors, x, y, visible = _sky_positions(stars, latitude, longitude, stamp, precession, params, size)
    x = np.rint(x * width / size[0]).astype(int)
    y = np.rint(y * height / size[1]).astype(int)
    radius = max(2, min(7, round(params[3] * width / size[0] * 0.004)))
    shift = 3 * radius + 2
    margin = shift + radius + 2
    valid = (visible & (alt > np.radians(8)) & (x >= margin) & (x < width-margin)
             & (y >= margin) & (y < height-margin))
    if moon_vector is not None:
        valid &= np.dot(vectors, moon_vector) < math.cos(math.radians(16))
    x, y = x[valid], y[valid]

    # Smooth small noise spikes, then look for compact positive sources near the
    # predicted pixels. Offset apertures measure accidental matches on branches,
    # captions, dense star fields, bright cloud edges and noisy frames.
    smoothed = cv2.GaussianBlur(gray.astype(np.float32), (0, 0), 0.8)
    background = cv2.GaussianBlur(smoothed, (0, 0), 4.5)
    signal = smoothed - background
    noise = cv2.GaussianBlur(np.abs(signal), (0, 0), 6.)
    detected = (signal > np.maximum(3.5, 4.5 * noise)).astype(np.uint8)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2*radius + 1, 2*radius + 1))
    hits = cv2.dilate(detected, kernel)
    controls = (hits[y, x-shift] + hits[y, x+shift] + hits[y-shift, x] + hits[y+shift, x]) / 4.
    # Retain signal even when a star drops below the detection threshold. Measuring
    # just the surviving stars would systematically underestimate extinction.
    peak = cv2.dilate(signal, kernel)
    offsets = np.median([peak[y, x-shift], peak[y, x+shift], peak[y-shift, x], peak[y+shift, x]], axis=0)
    contrast = np.full(len(stars), np.nan, dtype=np.float32)
    contrast[valid] = np.maximum(0., peak[y, x] - offsets)
    grid = cv2.resize(background, (max(1, width//4), max(1, height//4)), interpolation=cv2.INTER_AREA)
    return _Evidence(vectors[valid], np.degrees(alt[valid]), stars[valid, 2], hits[y, x], controls,
                     background[y, x], np.flatnonzero(valid), contrast, grid)


def frame_star_evidence(path, model, *, max_sun_altitude=None):
    """Catalogue positions, matches and chance controls in this aligned photograph."""
    path = Path(path)
    stat = path.stat()
    lat, lon = model['location']
    values = model['values']
    stamp = model['observed_at']
    solar_altitude, moon = _lights((lat, lon), stamp)
    if max_sun_altitude is not None and solar_altitude > max_sun_altitude:
        return None
    return _frame_stars(str(path), (stat.st_mtime_ns, stat.st_size), tuple(model['image_size']),
                        lat + values['LATITUDE_OFFSET'], lon + values['LONGITUDE_OFFSET'], stamp,
                        values['PRECESSION'], projection_values(model), None if moon is None else tuple(moon))


def _visibility(catalog, mask, minimum):
    """Fraction of catalog stars detected above the local false-match rate."""
    hits, controls, background = catalog.hits, catalog.controls, catalog.background
    count = int(mask.sum())
    if count < minimum:
        return None
    chance = float(controls[mask].mean())
    matched = int(hits[mask].sum())
    sky = float(np.median(background[mask]))
    if chance >= .35 or sky >= 220 or (sky <= 2 and matched < 3):
        return None
    return max(0., (matched / count - chance) / (1 - chance)), matched, count


def _wide_sky(catalog):
    # Use a fixed brightness limit and stay clear of trees near the horizon.
    _, altitudes, magnitudes, *_ = catalog
    return _visibility(catalog, (altitudes >= 30.) & (magnitudes <= 5.), 40)


def _target_positions(model, coordinates):
    latitude, longitude = model['location']
    values = model['values']
    return _sky_positions(np.asarray(coordinates, dtype=float), latitude + values['LATITUDE_OFFSET'],
                          longitude + values['LONGITUDE_OFFSET'], model['observed_at'], values['PRECESSION'],
                          projection_values(model), tuple(model['image_size']))


def _clear_references(references, coordinates):
    """Check the archived star counts against actual catalog matches."""
    clear = []
    for ref in references:
        try:
            catalog = frame_star_evidence(ref.path, ref.model, max_sun_altitude=-12.)
            wide = _wide_sky(catalog) if catalog is not None else None
            if wide is None or wide[0] < .65:
                continue
            alt, vectors, _, _, visible = _target_positions(ref.model, coordinates)
        except (OSError, ValueError, KeyError, TypeError, Image.DecompressionBombError, cv2.error):
            continue
        clear.append(_ClearFrame(ref, catalog, wide[0], vectors, visible & (np.degrees(alt) >= MIN_ALTITUDE)))
        if len(clear) == 2:
            break
    return clear


def _cover(catalog, references, stars, gap):
    """Return an overcast reason, an empty string for local comparison, or None if unusable."""
    if not references:
        return None
    wide = _wide_sky(catalog)
    if wide is None:
        return None
    visible = wide[0] / np.median([r.visibility for r in references])
    total = stars / np.median([r.source.stars for r in references]) if stars is not None else None
    gaps = [r.source.gap for r in references if r.source.gap is not None]
    warmed = None
    if gap is not None and gaps:
        normal = np.median(gaps)
        warmed = normal - gap >= max(6., .25 * normal)
    # A flat image or unexplained loss of all stars may be a camera fault.
    if np.ptp(catalog[5]) < 1. or (wide[1] < 4 and not warmed):
        return None
    if total is not None and total <= .25 and visible <= .30:
        if warmed:
            return 'Most stars have disappeared across the sky and the sky has warmed relative to the air.'
        if warmed is None and visible <= .15 and total <= .15:
            return 'Both the whole-image star count and catalog matches are far below the clear reference.'
    return ''


def _field(catalog, direction, index, references, radius, limit):
    """Compare local detections and signal at matching catalog positions."""
    cosine = math.cos(math.radians(radius))
    mask = (catalog.vectors @ direction >= cosine) & (catalog.magnitudes <= limit)
    sample = _visibility(catalog, mask, 6)
    if sample is None:
        return None
    fraction, found, count = sample
    rates, signals = [], []
    ids = catalog.indices[mask]
    for ref in references:
        if not ref.visible[index]:
            continue
        other = ref.catalog
        local = (other.vectors @ ref.directions[index] >= cosine) & (other.magnitudes <= limit)
        earlier = _visibility(other, local, 6)
        # Reject cropped fields and clouds in an otherwise clear reference.
        if earlier and earlier[0] >= .55 and earlier[1] >= 5 and abs(earlier[2] - count) <= .2 * count:
            rates.append(earlier[0])
            signals.append(other.contrast[ids])
    if not rates:
        return None

    # Compare the same stars, avoiding weak or saturated reference peaks.
    # A missing detection is still a measurement if its aperture is on the image.
    base = np.median(signals, axis=0)
    current = catalog.contrast[ids]
    use = (base > 6.) & (base < 125.) & np.isfinite(current)
    contrast = float(np.median(current[use] / base[use])) if use.sum() >= 6 else None
    return _Field(float(fraction / np.median(rates)), found, count, contrast)


def _historical_field(catalog, direction, index, references, cover):
    """Preserve local openings and local losses even when the wider sky differs."""
    for limit in (5.5, 5., 4.5, 4.):
        field = _field(catalog, direction, index, references, FIELD_RADIUS, limit)
        if field is None:
            continue
        core = _field(catalog, direction, index, references, CORE_RADIUS, limit)
        relative = field.relative
        evidence = f'{field.matched} of {field.count} catalog stars detected near the target. '
        if relative >= .82 and field.matched >= 5:
            state, reason = 'clear', 'Visibility is close to earlier clear images.'
        elif relative >= .55:
            state, reason = 'thin_cloud', 'Some stars have faded since the clear reference.'
        elif cover and relative <= .30:
            state, reason = 'obscured', cover
        elif limit == 5.5 and core and (
                (field.count >= 12 and relative <= .12 and core.relative <= .20)
                or (relative <= .30 and core.contrast is not None and core.contrast < .20)):
            state, reason = 'obscured', 'Very little starlight remains around the target and in its inner field.'
        else:
            state, reason = 'cloudy', 'Far fewer stars are visible than in earlier clear images.'
        return _Reading(state, evidence + reason, field.matched, field.count, field, core)
    return None


def _classify(catalog, direction, altitude):
    vectors, altitudes, mags, hits, controls, background = catalog[:6]
    cosine = np.dot(vectors, direction)
    around = cosine >= math.cos(math.radians(FIELD_RADIUS))
    # Compare to the same image at similar airmass, outside the target area.
    reference = (cosine < math.cos(math.radians(FIELD_RADIUS + 4))) & (np.abs(altitudes - altitude) < 22)
    for limit in (5.5, 5., 4.5, 4., 3.5):
        comparison = reference & (mags <= limit)
        if comparison.sum() < 20:
            continue
        chance = controls[comparison].mean()
        if chance >= .35:
            continue
        # A faint unrelated star can land inside the match radius in crowded
        # parts of the Milky Way. Subtract the offset-aperture coincidence rate.
        efficiency = (hits[comparison].mean() - chance) / (1 - chance)
        if efficiency >= .60:
            break
    else:
        return _Reading('unknown', 'Too few reliable star matches elsewhere in this exposure.')

    local = around & (mags <= limit)
    count, found = local.sum(), hits[local].sum()
    if count < 6:
        return _Reading('unknown', 'Too few reference stars near this target.', found, count)
    local_chance = controls[local].mean()
    if local_chance >= .35:
        return _Reading('unknown', 'Too much structure or noise around the expected stars.', found, count)
    sky = np.median(background[local])
    if sky >= 220 or (sky <= 2 and found < 3):
        return _Reading('unknown', 'Target field is clipped, masked or too dark to measure.', found, count)
    fraction = max(0., (found / count - local_chance) / (1 - local_chance))
    if fraction >= max(.60, .80 * efficiency) and found >= 5:
        return _Reading('clear', 'Most expected stars are visible in the target field.', found, count)
    if fraction <= .25 * efficiency and count * efficiency >= 5:
        return _Reading('cloudy', 'Few expected stars are visible compared with other fields at this altitude.',
                       found, count)
    reference_sky = np.median(background[comparison])
    if (found >= 2 and fraction < .75 * efficiency and count * efficiency - found >= 2.5
            and sky > max(reference_sky * 1.20, reference_sky + 4)):
        return _Reading('thin_cloud', 'Fewer stars and a brighter background than comparable sky in this frame.',
                       found, count)
    return _Reading('unknown', 'The local star count and background are inconclusive.', found, count)


def _assess_frame(path, model, coordinates, *, night, exposure, gain, stars=None, gap=None, references=()):
    """Estimate star visibility at each target, falling back to this image at startup."""
    def unknown(reason):
        return [_Reading('unknown', reason) for _ in coordinates]

    if not coordinates:
        return []
    if not night:
        return unknown('Daytime exposure.')
    if not model or not model.get('location') or model.get('observed_at') is None:
        return unknown('A frame-specific star alignment is required.')
    if path is None:
        return unknown('The local exposure is unavailable.')
    if (exposure is None or gain is None or not math.isfinite(exposure)
            or exposure <= 0 or not math.isfinite(gain)):
        return unknown('Exposure or gain is unavailable.')

    try:
        stamp = model['observed_at']
        sun_alt, moon = _lights(model['location'], stamp)
        if sun_alt > -12:
            return unknown('The sky is too bright for a reliable star comparison during twilight.')
        size = model['image_size']
        alt, vectors, x, y, visible = _target_positions(model, coordinates)
        margin = .025 * projection_values(model)[3]
        near_edge = (x < margin) | (y < margin) | (x >= size[0]-margin) | (y >= size[1]-margin)
        catalog = frame_star_evidence(path, model)
    except (OSError, ValueError, KeyError, TypeError, Image.DecompressionBombError, cv2.error):
        return unknown('The saved image or its frame geometry could not be read.')
    clear = _clear_references(references, coordinates)
    cover = _cover(catalog, clear, stars, gap)
    result = []
    for i, (direction, altitude, in_image, edge) in enumerate(zip(vectors, np.degrees(alt), visible, near_edge)):
        if not in_image or altitude <= 0:
            result.append(_Reading('unknown', 'Target is outside the visible sky in this frame.'))
        elif altitude < MIN_ALTITUDE:
            result.append(_Reading('unknown', 'Target is too close to the horizon.'))
        elif edge:
            result.append(_Reading('unknown', 'Target is too close to the edge of the image.'))
        elif moon is not None and np.dot(direction, moon) > math.cos(math.radians(18)):
            result.append(_Reading('unknown', 'Moon glare may affect the target field.'))
        else:
            measured = _historical_field(catalog, direction, i, clear, cover) if cover is not None else None
            reading = measured or _classify(catalog, direction, altitude)
            profile = _profile(catalog.sky, x[i], y[i], size, projection_values(model)[3])
            result.append(reading._replace(profile=profile))
    return result


def _profile(grid, x, y, size, diameter):
    # A patch of roughly 12 degrees around the projected, moving target.
    scale = grid.shape[1] / size[0]
    px, py = round(x * scale), round(y * grid.shape[0] / size[1])
    radius = max(4, round(diameter * scale / 15))
    roi = grid[max(0, py-radius):py+radius, max(0, px-radius):px+radius]
    if min(roi.shape) < 8:
        return None
    median, peak = np.percentile(roi, [50., 99.9])
    blurred = cv2.GaussianBlur(roi, (0, 0), 1.25)
    gradient = cv2.magnitude(cv2.Sobel(blurred, cv2.CV_32F, 1, 0),
                             cv2.Sobel(blurred, cv2.CV_32F, 0, 1))
    return median, peak - median, np.percentile(gradient, 99.5)


def _faded(reading):
    return all(f and f.contrast is not None and f.contrast < .70 for f in (reading.field, reading.core))


def _stabilize(current, previous):
    if current.profile and previous.profile:
        sky, peak, gradient = current.profile
        old_sky, old_peak, old_gradient = previous.profile
        if sky > old_sky + 10 and peak > max(12., old_peak * 2) and gradient > old_gradient * 2:
            return current._replace(state='unknown', reason='Possible optical interference. '
                                    'Sudden brightening and strong edges near the target.')
    # Deterioration and strong recoveries are immediate. For marginal improvements
    # compare the previous raw reading, so the delay can never accumulate.
    if not current.field or previous.state == 'unknown':
        return current
    if current.state == 'clear' and current.field.relative < .90:
        if _faded(current) and _faded(previous):
            return current._replace(state='thin_cloud', reason='Star contrast is low in both fields '
                                    'for two consecutive exposures.')
        if previous.state != 'clear':
            return current._replace(state='thin_cloud', reason='Waiting for a second clear exposure '
                                    'to confirm the improvement.')
    if (current.state == 'thin_cloud' and current.field.relative < .60
            and previous.state in ('cloudy', 'obscured')):
        return current._replace(state='cloudy', reason='Waiting for a second exposure to confirm '
                                'the improvement in star visibility.')
    return current


def assess_targets(path, model, coordinates, *, night, exposure, gain, stars=None, gap=None, references=(),
                   previous=None, previous_references=()):
    """Use at most one preceding exposure, independent of browser and request order."""
    readings = _assess_frame(path, model, coordinates, night=night, exposure=exposure, gain=gain,
                             stars=stars, gap=gap, references=references)
    if previous and any(r.profile for r in readings):
        prior_stamp = previous.model.get('observed_at')
        if prior_stamp is not None and 0 < model['observed_at'] - prior_stamp <= MAX_FRAME_GAP:
            prior = _assess_frame(previous.path, previous.model, coordinates, night=True, exposure=exposure,
                                  gain=gain, stars=previous.stars, gap=previous.gap, references=previous_references)
            readings = [_stabilize(now, before) for now, before in zip(readings, prior)]
    return [r.public() for r in readings]
