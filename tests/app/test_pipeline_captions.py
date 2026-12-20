"""The WebVTT transcript (#188): durations read from the MP3, cues, escaping."""

import re
from pathlib import Path

import pytest

from linkcast.pipeline.captions import mp3_seconds, webvtt

TEST_EPISODE = Path(__file__).parents[2] / "infra" / "test-episode.mp3"
# One silent frame of the kind Cloud Text-to-Speech returns: MPEG 2, 24 kHz, 64 kbit/s.
FRAME = bytes([0xFF, 0xF3, 0x84, 0xC4]) + b"\0" * 188
FRAME_SECONDS = 576 / 24000


def cues(vtt):
    """The cues as (start, end, text), times in milliseconds."""
    blocks = vtt.split("\n\n")
    assert blocks[0] == "WEBVTT"
    found = []
    for block in blocks[1:]:
        times, text = block.strip().split("\n")
        match = re.fullmatch(r"(\d\d):(\d\d):(\d\d)\.(\d{3}) --> (\d\d):(\d\d):(\d\d)\.(\d{3})", times)
        n = [int(g) for g in match.groups()]
        start, end = (((h * 60 + m) * 60 + s) * 1000 + ms for h, m, s, ms in (n[:4], n[4:]))
        found.append((start, end, text))
    return found


def test_duration_of_a_real_mp3():
    assert mp3_seconds(TEST_EPISODE.read_bytes()) == pytest.approx(10.005, abs=0.01)


def test_duration_of_joined_pieces_and_of_a_24_khz_voice():
    assert mp3_seconds(FRAME * 100) == pytest.approx(100 * FRAME_SECONDS)
    joined = FRAME * 10 + b"ID3 tag between pieces \xff\x00" + FRAME * 5
    assert mp3_seconds(joined) == pytest.approx(15 * FRAME_SECONDS)


@pytest.mark.parametrize("data", [b"", b"\xff", b"\xff" * 50, b"not an mp3", b"\xff\xf3\x04\xc4" * 5])
def test_bytes_without_a_frame_last_nothing(data):
    assert mp3_seconds(data) == 0


def test_cues_are_contiguous_and_cover_every_part():
    found = cues(webvtt([("Intro.", 2.0), ("Title.\nFirst one.\n\nSecond paragraph.", 10.0)]))
    assert [text for _, _, text in found] == ["Intro.", "Title.", "First one.", "Second paragraph."]
    assert found[0][0] == 0
    assert found[1][0] == 2000  # the article starts where its audio starts
    assert found[-1][1] == 12000
    for (_, end, _), (start, _, _) in zip(found, found[1:]):
        assert end == start
    assert all(start < end for start, end, _ in found)


def test_time_is_shared_by_characters():
    assert [c[:2] for c in cues(webvtt([("a" * 10 + "\n" + "b" * 30, 8.0)]))] == [(0, 2000), (2000, 8000)]


def test_times_over_an_hour():
    assert "00:00:00.000 --> 01:01:01.500" in webvtt([("Long.", 3661.5)])


def test_special_characters_cannot_break_the_file():
    vtt = webvtt([("a & b <c> --> d\r\nWEBVTT", 4.0)])
    assert [text for _, _, text in cues(vtt)] == ["a &amp; b &lt;c&gt; --&gt; d", "WEBVTT"]


def test_a_silent_part_moves_the_next_one():
    assert cues(webvtt([("", 1.0), ("Text.", 2.0)])) == [(1000, 3000, "Text.")]


def test_no_duration_or_no_text_gives_no_file():
    assert webvtt([("Text.", 0.0)]) is None
    assert webvtt([("Intro.", 0.0), ("Text.", 2.0)]) is None
    assert webvtt([("", 2.0)]) is None
