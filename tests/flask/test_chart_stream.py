"""Run browser chart data regressions through Node's built-in test runner."""

import shutil
import subprocess
from pathlib import Path


def test_chart_stream_javascript():
    node = shutil.which("node")
    assert node is not None, "Node.js is required to run the chart stream tests"

    result = subprocess.run(
        [node, "--test", str(Path(__file__).with_name("chart_stream.test.cjs"))],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
