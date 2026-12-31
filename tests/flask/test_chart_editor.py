"""Run chart editor JavaScript DOM regressions through pytest."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest


def test_chart_editor_javascript():
    if os.environ.get("SKIP_CHART_EDITOR_TESTS") == "1":
        pytest.skip("Browser regressions run once in the Python 3.11 CI job")

    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is required for chart-editor browser tests")

    browser = subprocess.run(
        [node, "-e", "const fs = require('fs'); try { const p = require('playwright'); process.exit(fs.existsSync(p.chromium.executablePath()) ? 0 : 2); } catch (error) { process.exit(1); }"],
        capture_output=True,
        text=True,
        timeout=10,
    )
    if browser.returncode == 1:
        pytest.skip("Playwright is not installed; run `npm ci`")
    if browser.returncode == 2:
        pytest.skip("Chromium is missing; install it with `npx playwright install chromium`")

    result = subprocess.run(
        [node, "--test", str(Path(__file__).with_name("chart_editor.test.cjs"))],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
