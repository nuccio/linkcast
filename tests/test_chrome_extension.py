"""The Chrome extension of #243: its JavaScript tests, its package and its runbook."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
EXTENSION = ROOT / "chrome-extension"
JS_TESTS = ROOT / "tests" / "chrome_extension"


def test_javascript_tests():
    node = shutil.which("node")
    if node is None:
        # Never skipped silently in CI.
        assert not os.environ.get("CI"), "node is required to test the Chrome extension"
        pytest.skip("node is not installed")
    files = sorted(str(path) for path in JS_TESTS.glob("*.test.mjs"))
    assert files
    result = subprocess.run([node, "--test", *files], cwd=ROOT, capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr
