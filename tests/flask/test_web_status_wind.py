from types import SimpleNamespace

import pytest

from indi_allsky.flask.base_views import BaseView
from indi_allsky.flask.forms import WEB_STATUS_TEMPLATE_validator


@pytest.mark.parametrize('metadata,expected', [
    ({'sensor_user_101': 12.34}, '12.3'),
    ({'sensor_user_101': 0.0}, '0.0'),
    ({}, '0.0'),
    (None, '0.0'),
])
def test_web_status_wind_speed_template(metadata, expected):
    template = 'Wind: {wind_speed:0.1f}'
    WEB_STATUS_TEMPLATE_validator(None, SimpleNamespace(data=template))

    view = BaseView.__new__(BaseView)
    view.indi_allsky_config = {'WEB_STATUS_TEMPLATE': template}
    view.latest_image_entry = (
        SimpleNamespace(data=metadata, exposure=0.0, exp_elapsed=0.0, gain=0.0,
                        binmode=1, temp=0.0, adu=0.0, sqm=0.0, stars=0,
                        detections=0, process_elapsed=0.0)
        if metadata is not None else None
    )
    assert view.get_status_text(view.get_image_data()) == f'<div>Wind: {expected}</div>'


@pytest.mark.parametrize('metadata,expected', [
    ({'sensor_user_103': 1.2, 'sensor_user_104': 4.5}, '1.2 / 4.5'),
    ({}, '0.0 / 0.0'),
    (None, '0.0 / 0.0'),
])
def test_web_status_rain_gauge_template(metadata, expected):
    template = '{rain_rate:0.1f} / {rain_24h:0.1f}'
    WEB_STATUS_TEMPLATE_validator(None, SimpleNamespace(data=template))
    view = BaseView.__new__(BaseView)
    view.indi_allsky_config = {'WEB_STATUS_TEMPLATE': template}
    view.latest_image_entry = (
        SimpleNamespace(data=metadata, exposure=0.0, exp_elapsed=0.0, gain=0.0,
                        binmode=1, temp=0.0, adu=0.0, sqm=0.0, stars=0,
                        detections=0, process_elapsed=0.0)
        if metadata is not None else None
    )
    assert view.get_status_text(view.get_image_data()) == f'<div>{expected}</div>'


def test_web_status_renders_wind_and_cloudiness_together():
    template = 'Wind: {wind_speed:0.1f} Cloud: {cloudiness_index:s}'
    WEB_STATUS_TEMPLATE_validator(None, SimpleNamespace(data=template))
    view = BaseView.__new__(BaseView)
    view.indi_allsky_config = {'WEB_STATUS_TEMPLATE': template}
    view.latest_image_entry = SimpleNamespace(
        data={'sensor_user_101': 12.34, 'cloudiness_index': 37.0},
        exposure=0.0, exp_elapsed=0.0, gain=0.0, binmode=1, temp=0.0,
        adu=0.0, sqm=0.0, stars=0, detections=0, process_elapsed=0.0,
    )

    assert view.get_status_text(view.get_image_data()) == '<div>Wind: 12.3 Cloud: 37</div>'
