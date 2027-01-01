"""Exercise image-label preview interactions and render-request races in Node."""

import re
import shutil
import subprocess
from pathlib import Path

from indi_allsky.overlay.imageLabelPositions import IMAGE_LABEL_LEGACY_DIRECTIVE_PATTERN


def test_image_label_preview_javascript():
    node = shutil.which('node')
    assert node is not None, 'Node.js is required to run the image-label preview tests'
    test_file = Path(__file__).with_name('image_label_preview.test.cjs')
    result = subprocess.run(
        [node, '--test', str(test_file)],
        capture_output=True,
        text=True,
        encoding='utf-8',
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_legacy_image_label_directives_allow_descriptive_suffixes():
    directive_pattern = re.compile(
        r'^#\s*' + IMAGE_LABEL_LEGACY_DIRECTIVE_PATTERN + r'\s*$',
        re.IGNORECASE,
    )

    for directive in (
        '#xy:15,15 Exposure label',
        '#xy:-15,15 Right group label',
        '#anchor:la Main label',
    ):
        assert directive_pattern.fullmatch(directive), directive
