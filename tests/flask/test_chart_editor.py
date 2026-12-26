"""Run chart editor JavaScript DOM regressions through pytest."""

import shutil
import subprocess
from pathlib import Path


def test_chart_editor_javascript():
    node = shutil.which("node")
    assert node is not None, "Node.js is required to run the chart editor tests"

    result = subprocess.run(
        [node, "--test", str(Path(__file__).with_name("chart_editor.test.cjs"))],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
