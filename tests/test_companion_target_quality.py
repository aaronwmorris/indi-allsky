import math
from pathlib import Path

import cv2
import numpy as np
from PIL import Image
import pytest

from indi_allsky import companion_target_quality as quality


TARGETS = [(66.75, 55.466667), (317.95075, 59.985833)]


@pytest.fixture
def model():
    return dict(image_size=[1000, 1000], observed_at=1794685508, location=[52., 12.], values=dict(
        AZIMUTH_ANGLE=0., OFFSET_X=0., OFFSET_Y=0., IMAGE_CIRCLE_DIAMETER=1000.,
        LATITUDE_OFFSET=0., LONGITUDE_OFFSET=0., RADIAL_DISTORTION=0.,
        LENS_ALTITUDE=90., POINTING_AZIMUTH=0., PRECESSION=True))


def artificial_frame(path, model, state):
    size = model['image_size']
    geometry = (*model['location'], model['observed_at'], True, quality.projection_values(model), size)
    _, target, tx, ty, _ = quality._sky_positions(np.array(TARGETS), *geometry)
    stars = quality.loadCatalog(mag_limit=5.5)
    alt, vectors, x, y, visible = quality._sky_positions(stars, *geometry)
    local = vectors @ target[0] >= math.cos(math.radians(quality.FIELD_RADIUS))
    gray = np.full((size[1], size[0]), 35, np.uint8)
    if state == 'thin_cloud':
        cv2.circle(gray, (round(tx[0]), round(ty[0])), 93, 58, -1)
    local_count = 0
    for xx, yy, above, in_image, near in zip(x, y, alt, visible, local):
        if not in_image or above <= 0:
            continue
        if near:
            local_count += 1
            if state == 'cloudy' or (state == 'thin_cloud' and local_count % 3):
                continue
        cv2.circle(gray, (round(xx), round(yy)), 1, 220, -1)
    Image.fromarray(gray).save(path)


@pytest.mark.parametrize('state', ['clear', 'thin_cloud', 'cloudy'])
def test_conditions_are_local_to_the_target(tmp_path, model, state):
    path = tmp_path / 'test.png'
    artificial_frame(path, model, state)
    result = quality.assess_targets(path, model, TARGETS, night=True, exposure=30, gain=16)
    assert [item['state'] for item in result] == [state, 'clear']
    assert all(item['expected'] >= 6 for item in result)


def test_historical_visibility_distinguishes_overcast_from_a_local_opening(tmp_path, model):
    earlier = dict(model, observed_at=model['observed_at'] - 300)
    ref = tmp_path / 'clear.png'
    artificial_frame(ref, earlier, 'clear')
    original = tmp_path / 'open.png'
    artificial_frame(original, model, 'clear')
    y, x = np.indices((1000, 1000))
    # A softly varying cloud deck with no visible stars.
    deck = (38 + x // 80 + y // 100).astype('uint8')
    def assess(name, gray, *, gap=7., stars=2):
        path = tmp_path / (name + '.png')
        Image.fromarray(gray).save(path)
        history = [quality.Reference(ref, earlier, 410, 31.)]
        result = quality.assess_targets(path, model, TARGETS, night=True, exposure=30, gain=16,
                                        stars=stars, gap=gap, references=history)
        return [r['state'] for r in result]
    assert assess('warm', deck) == ['obscured'] * 2
    assert assess('missing', deck, gap=None) == ['unknown'] * 2
    assert assess('cold', deck, gap=31.) == ['unknown'] * 2
    assert assess('flat', np.full_like(deck, 40)) == ['unknown'] * 2
    assert assess('clipped', np.zeros_like(deck)) == ['unknown'] * 2
    _, _, tx, ty, _ = quality._sky_positions(np.array(TARGETS), *model['location'],
        model['observed_at'], True, quality.projection_values(model), tuple(model['image_size']))
    patch = np.hypot(x - tx[0], y - ty[0]) < 95
    deck[patch] = np.asarray(Image.open(original))[patch]
    result = assess('opening', deck, stars=40)
    assert result[0] == 'clear'
    assert result[1] in ('cloudy', 'obscured')


def test_reference_does_not_override_invalid_input_or_a_missing_archive(tmp_path, model):
    path = tmp_path / 'frame.png'
    artificial_frame(path, model, 'clear')
    ref = quality.Reference(tmp_path / 'removed.jpg', model, 400, 30.)
    def assess(source, night):
        return quality.assess_targets(source, model, TARGETS, night=night, exposure=30, gain=16,
                                      stars=0, gap=0, references=[ref])
    assert all(r['state'] == 'clear' for r in assess(path, True))
    assert all(r['state'] == 'unknown' for r in assess(path, False) + assess(None, True))


def test_historical_bands_use_previous_visibility_and_independent_overcast_evidence(model, monkeypatch):
    earlier = dict(model, observed_at=model['observed_at'] - 300)
    history = [quality.Reference(Path('earlier'), earlier, 400, 30.)]
    monkeypatch.setattr(quality, '_lights', lambda *args: (-25, None))
    # One 20-star field and 80 comparison stars well away from it.
    direction = np.array([[1., 0., 0.]])
    monkeypatch.setattr(quality, '_target_positions', lambda *args: (
        np.array([1.]), direction, np.array([500]), np.array([500]), np.array([True])))
    vectors = np.repeat([[1., 0., 0.], [0., 1., 0.]], [20, 80], axis=0)

    def assess(local, other, stars=400, gap=30., contrast=20.):
        def catalog(path, *args, **kwargs):
            hits = np.ones(100) if path == history[0].path else np.r_[np.arange(20) < local, np.arange(80) < other]
            signal = 20. if path == history[0].path else contrast
            return quality._Evidence(vectors, np.full(100, 50.), np.full(100, 4.), hits,
                                     np.zeros(100), np.linspace(20, 30, 100), np.arange(100),
                                     np.full(100, signal), np.full((250, 250), 25., np.float32))
        monkeypatch.setattr(quality, 'frame_star_evidence', catalog)
        return quality.assess_targets('current', model, TARGETS[:1], night=True, exposure=30, gain=16,
                                      stars=stars, gap=gap, references=history)[0]['state']

    assert assess(19, 0, stars=50, gap=6.) == 'clear'
    assert assess(14, 80) == 'thin_cloud'
    assert assess(3, 80) == 'cloudy'
    assert assess(3, 80, contrast=3.) == 'obscured'
    assert assess(1, 80) == 'obscured'
    assert assess(1, 16, stars=75, gap=8.) == 'obscured'
    assert assess(1, 16, stars=75, gap=None) == 'obscured'
    assert assess(1, 8, stars=25, gap=None) == 'obscured'
    assert assess(0, 0, stars=0, gap=None) == 'unknown'


def test_starless_frame_and_missing_evidence_are_unknown(tmp_path, model):
    path = tmp_path / 'blank.jpg'
    Image.new('L', (1000, 1000), 40).save(path)
    def assess(**overrides):
        inputs = dict(path=path, model=model, coordinates=TARGETS, night=True, exposure=20, gain=0)
        inputs.update(overrides)
        return quality.assess_targets(**inputs)
    for changes in ({}, {'model': None}, {'night': False}, {'path': None}, {'exposure': 0},
                    {'gain': None}, {'model': dict(model, image_size=[800, 600])}):
        result = assess(**changes)
        assert len(result) == 2 and all(item['state'] == 'unknown' for item in result)
    assert 'elsewhere' in assess()[0]['reason']


def test_image_measurements_reused_across_target_requests(tmp_path, model):
    path = tmp_path / 'test.png'
    artificial_frame(path, model, 'clear')
    first = quality._frame_stars.cache_info()
    for target in TARGETS:
        quality.assess_targets(path, model, [target], night=True, exposure=30, gain=16)
    last = quality._frame_stars.cache_info()
    assert last.misses == first.misses + 1 and last.hits == first.hits + 1


def test_moon_glare_and_twilight_are_unknown(tmp_path, model, monkeypatch):
    path = tmp_path / 'test.png'
    artificial_frame(path, model, 'clear')
    _, vectors, _, _, _ = quality._sky_positions(
        np.array(TARGETS), *model['location'], model['observed_at'], True,
        quality.projection_values(model), model['image_size'])
    monkeypatch.setattr(quality, '_lights', lambda location, stamp: (-35., vectors[0]))
    near_moon, away = quality.assess_targets(path, model, TARGETS, night=True, exposure=30, gain=16)
    assert near_moon['state'] == 'unknown' and 'Moon' in near_moon['reason']
    assert away['state'] == 'clear'
    monkeypatch.setattr(quality, '_lights', lambda location, stamp: (-8., None))
    assert all('twilight' in q['reason'] for q in quality.assess_targets(
        path, model, TARGETS, night=True, exposure=30, gain=16))


def test_only_marginal_recoveries_wait_for_a_second_exposure():
    def reading(state, relative, contrast=.95):
        field = quality._Field(relative, 16, 20, contrast)
        return quality._Reading(state, 'test', 16, 20, field, field)

    clear = reading('clear', .95)
    marginal = reading('clear', .84)
    faded = reading('clear', .84, .65)
    thin = reading('thin_cloud', .58)
    cloudy = reading('cloudy', .35)
    blocked = reading('obscured', .1)
    assert quality._stabilize(cloudy, clear) == cloudy
    assert quality._stabilize(blocked, clear) == blocked
    assert quality._stabilize(clear, blocked) == clear
    assert quality._stabilize(marginal, cloudy).state == 'thin_cloud'
    assert quality._stabilize(marginal, marginal) == marginal
    assert quality._stabilize(thin, blocked).state == 'cloudy'
    assert quality._stabilize(thin, thin) == thin
    assert quality._stabilize(faded, clear) == faded
    assert quality._stabilize(faded, faded).state == 'thin_cloud'
    assert quality._stabilize(faded, faded._replace(core=None)) == faded
    assert quality._stabilize(marginal, quality._Reading('unknown', 'test')) == marginal


def test_interference_is_local_and_needs_a_recent_frame(tmp_path, model):
    earlier = dict(model, observed_at=model['observed_at'] - 30)
    ref = tmp_path / 'previous.png'
    artificial_frame(ref, earlier, 'clear')
    path = tmp_path / 'current.png'
    artificial_frame(path, model, 'clear')
    gray = np.array(Image.open(path))
    _, _, tx, ty, _ = quality._target_positions(model, TARGETS)
    center = (round(tx[0]), round(ty[0]))
    cv2.circle(gray, center, 90, 62, -1)
    cv2.circle(gray, (center[0]+30, center[1]), 20, 200, -1)
    Image.fromarray(gray).save(path)

    def evaluate(seconds):
        prior = dict(model, observed_at=model['observed_at'] - seconds)
        previous = quality.Reference(ref, prior, 410, 31.)
        return quality.assess_targets(path, model, TARGETS, night=True, exposure=30, gain=16, previous=previous)

    first, second = evaluate(30)
    assert first['state'] == 'unknown' and 'optical interference' in first['reason']
    assert second['state'] == 'clear'
    for seconds in (76, 0, -30):
        assert evaluate(seconds)[0]['state'] == 'cloudy'


def test_contrast_uses_same_stars_including_nondetections(tmp_path, model):
    earlier = dict(model, observed_at=model['observed_at'] - 300)
    ref = tmp_path / 'clear.png'
    artificial_frame(ref, earlier, 'clear')
    path = tmp_path / 'now.png'
    artificial_frame(path, model, 'cloudy')
    catalog = quality.frame_star_evidence(path, model)
    history = [quality.Reference(ref, earlier, 410, 31.)]
    clear = quality._clear_references(history, TARGETS)
    _, vectors, *_ = quality._target_positions(model, TARGETS)
    dark, bright = [quality._field(catalog, d, i, clear, quality.FIELD_RADIUS, 5.5)
                    for i, d in enumerate(vectors)]
    assert dark.contrast < .2
    assert .8 < bright.contrast < 1.2
    assert 'Median star contrast' in quality.assess_targets(
        path, model, TARGETS, night=True, exposure=30, gain=16, references=history)[1]['reason']
