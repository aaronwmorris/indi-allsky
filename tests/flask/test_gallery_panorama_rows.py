"""Gallery rows stay unique when panoramas share an image timestamp."""
import ast
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock


SOURCE = Path(__file__).resolve().parents[2] / 'indi_allsky' / 'flask' / 'forms.py'


def get_images_method(rows):
    tree = ast.parse(SOURCE.read_text(encoding='utf-8'))
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'IndiAllskyGalleryViewer')
    method = next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == 'getImages')
    query = MagicMock()
    for name in ('join', 'outerjoin', 'filter', 'order_by'):
        getattr(query, name).return_value = query
    query.all.return_value = rows
    namespace = {name: MagicMock() for name in (
        'IndiAllSkyDbImageTable', 'IndiAllSkyDbThumbnailTable', 'IndiAllSkyDbPanoramaImageTable',
        'and_', 'or_', 'sa_null', 'app')}
    namespace['db'] = SimpleNamespace(session=SimpleNamespace(query=lambda *args: query))
    exec(compile(ast.Module(body=[method], type_ignores=[]), str(SOURCE), 'exec'), namespace)
    return namespace['getImages']


class Comparable:
    """A query value that accepts the SQL comparisons the builder makes."""
    def __le__(self, other):
        return True

    __ge__ = __lt__ = __gt__ = __le__


def asset(identifier, url):
    return SimpleNamespace(id=identifier, width=10, height=10, exclude=False, data={},
                           createDate=datetime(2026, 12, 1, 20, 0, 0),
                           getUrl=lambda **kwargs: url)


def test_duplicate_panorama_matches_do_not_repeat_an_image():
    image = asset(1, 'image.jpg')
    thumb = asset(2, 'thumb.jpg')
    newest, older = asset(9, 'newest.jpg'), asset(8, 'older.jpg')
    get_images = get_images_method([(image, thumb, newest), (image, thumb, older)])
    viewer = SimpleNamespace(camera_id=1, detections_count=Comparable(), local=True, s3_prefix='',
                             _apply_asi676mc_status_filter=lambda query: query)

    images = get_images(viewer, 2026, 12, 1, 20)

    assert [entry['id'] for entry in images] == [1]
    assert images[0]['panorama_url'] == 'newest.jpg'
