"""The cover art in ``assets/cover-art`` is complete and fit for a podcast feed.

Podcast apps want a square cover in RGB without transparency, from
1400 to 3000 pixels a side. The check reads the PNG header directly, so it
needs no image library.
"""

import struct
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

COVER_DIR = Path(__file__).resolve().parents[1] / "assets" / "cover-art"
SIZES = [3000, 1400, 1024, 512, 256, 128, 64]
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
RGB_COLOUR_TYPE = 2
ORANGE = "#FF6B35"
WHITE = "#F3EFE6"


def read_png_header(path: Path) -> tuple[int, int, int, int]:
    """Return width, height, bit depth and colour type from the IHDR chunk."""
    data = path.read_bytes()[:33]
    assert data[:8] == PNG_SIGNATURE, f"{path.name} is not a PNG file"
    assert data[12:16] == b"IHDR", f"{path.name} has no IHDR chunk first"
    width, height, bit_depth, colour_type = struct.unpack(">IIBB", data[16:26])
    return width, height, bit_depth, colour_type


def test_svg_source_exists():
    svg = COVER_DIR / "linkcast-cover.svg"
    text = svg.read_text(encoding="utf-8")
    assert text.startswith("<svg"), "the source must be a bare SVG document"
    assert 'viewBox="0 0 1000 1000"' in text, "the source must be square"


def test_svg_link_and_wave_colours():
    root = ET.parse(COVER_DIR / "linkcast-cover.svg").getroot()
    # The links and waves are 66 wide; the wider strokes are the dark outlines.
    strokes = [
        (element.get("x") or element.get("d").split()[0], element.get("stroke"))
        for element in root.iter()
        if element.get("stroke-width") == "66"
    ]
    assert strokes == [
        ("0", ORANGE),  # lower link
        ("210", WHITE),  # upper link
        ("M299.6", ORANGE),  # lower link, the part that passes over the upper one
        ("M542.5", ORANGE),  # waves
        ("M613.1", ORANGE),
        ("M683.7", ORANGE),
    ]


@pytest.mark.parametrize("size", SIZES)
def test_png_is_square_rgb_of_its_size(size):
    path = COVER_DIR / f"linkcast-cover-{size}.png"
    width, height, bit_depth, colour_type = read_png_header(path)
    assert (width, height) == (size, size)
    assert bit_depth == 8
    assert colour_type == RGB_COLOUR_TYPE, f"{path.name} must be RGB without alpha"


def test_feed_cover_is_within_podcast_limits():
    width, _, _, _ = read_png_header(COVER_DIR / "linkcast-cover-3000.png")
    assert 1400 <= width <= 3000
    assert (COVER_DIR / "linkcast-cover-3000.png").stat().st_size < 512 * 1024


def test_no_unexpected_files():
    expected = {"linkcast-cover.svg", "README.md"} | {f"linkcast-cover-{n}.png" for n in SIZES}
    assert {p.name for p in COVER_DIR.iterdir()} == expected
