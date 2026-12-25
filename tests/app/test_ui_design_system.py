"""The page uses an exact copy of the LinkCast design system (#302).

To update: copy the files again from linkcast-website and change the digests.
"""

import hashlib
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parents[2] / "src/linkcast/ui/frontend/static"


@pytest.mark.parametrize(
    "name, digest",
    [
        ("tokens.css", "d9f5a79e57c186177127b6efee7e43a80510f51d4589c60ff2491feb9a688d0f"),
        ("fonts/archivo-latin.woff2", "7150c0ec5ad356453013d11affec1fbab95de0dd2dcecb043b4f1cb7f87c4ba4"),
    ],
)
def test_the_design_system_copy_is_identical(name, digest):
    assert hashlib.sha256((STATIC / name).read_bytes()).hexdigest() == digest
