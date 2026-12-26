from datetime import datetime, time

import pytest


@pytest.fixture
def keogram_source(tmp_path):
    """Provide one usable exposure for tests that exercise overwrite handling."""
    from PIL import Image
    from indi_allsky.flask import db
    from indi_allsky.flask.models import IndiAllSkyDbImageTable, IndiAllSkyDbPanoramaImageTable

    def add_source(worker, camera, day, panorama=False):
        worker.config['TIMELAPSE_SKIP_FRAMES'] = 0
        path = tmp_path / 'source.jpg'
        Image.new('RGB', (100, 100)).save(path)
        model = IndiAllSkyDbPanoramaImageTable if panorama else IndiAllSkyDbImageTable
        extra = {'width': 100, 'height': 100} if panorama else {'binmode': 1, 'adu': 100, 'stars': 10}
        db.session.add(model(
            camera_id=camera.id, filename=str(path), dayDate=day,
            createDate=datetime.combine(day, time(22)), night=True, exclude=False,
            exposure=1.0, gain=100, **extra,
        ))
        db.session.commit()

    return add_source
