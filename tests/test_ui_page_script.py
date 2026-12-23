"""The JavaScript tests of the script of "Connections" (#262)."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def test_javascript_tests():
    node = shutil.which("node")
    if node is None:
        # Never skipped silently in CI.
        assert not os.environ.get("CI"), "node is required to test the script of the page"
        pytest.skip("node is not installed")
    files = sorted(str(path) for path in (ROOT / "tests" / "ui_page").glob("*.test.mjs"))
    assert files
    result = subprocess.run([node, "--test", *files], cwd=ROOT, capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr
