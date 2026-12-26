"""The structure of an episode (#304): the sound, the pauses and the transcript times."""

from pathlib import Path

import pytest

from linkcast.pipeline import episode
from linkcast.pipeline.captions import mp3_seconds

ROOT = Path(__file__).parents[2]
HEADER = b"\xff\xf3\x44\xc4"  # the format of the voice: MPEG 2 Layer III, 24 kHz, 32 kbit/s, mono


def voice(mark: bytes, frames: int) -> bytes:
    """Distinct fake speech in the format of the voice; one frame lasts 0.024 s."""
    return (HEADER + mark * 92) * frames


T, B, A = voice(b"T", 30), voice(b"B", 50), voice(b"A", 100)


def sound() -> bytes:
    return episode.OPENING_SOUND.read_bytes()


def lead() -> bytes:
    return sound() + episode.silence(0.5)


def frames(data: bytes) -> list[bytes]:
    assert len(data) % 96 == 0
    return [data[at : at + 96] for at in range(0, len(data), 96)]


def spoken(parts):
    """The parts with text as (text, start, end)."""
    found, at = [], 0.0
    for text, seconds in parts:
        if text:
            found.append((text, pytest.approx(at), pytest.approx(at + seconds)))
        at += seconds
    return found


def test_sound_and_silence_have_the_voice_format():
    assert {f[:4] for f in frames(sound())} == {HEADER}
    assert {f[:4] for f in frames(episode.silence(1))} == {HEADER}
    for tag in (b"ID3", b"Xing", b"Info"):
        assert tag not in sound()
    assert mp3_seconds(sound()) == pytest.approx(2.064, abs=0.03)


@pytest.mark.parametrize("seconds", [0.5, 1.0, 1.5, 2.0])
def test_pause_lengths(seconds):
    assert mp3_seconds(episode.silence(seconds)) == pytest.approx(seconds, abs=0.012)


def test_no_pause_is_no_bytes():
    assert episode.silence(0) == b""


def test_the_lengths_of_the_pauses():
    lengths = (episode.PAUSE_AFTER_SOUND, episode.PAUSE_AFTER_TITLE, episode.PAUSE_BEFORE_BODY, episode.FINAL_PAUSE)
    assert lengths == (0.5, 1.0, 1.5, 2.0)


def test_order_of_the_pieces():
    s = episode.silence
    assert episode.assemble(T, B, A) == sound() + s(0.5) + T + s(1) + B + s(1.5) + A + s(2)


@pytest.mark.parametrize(
    "title, brief, opening",
    [(T, b"", [T]), (b"", B, [B]), (b"", b"", [])],
    ids=["no brief", "no title", "neither"],
)
def test_a_missing_piece_takes_its_pause_with_it(title, brief, opening):
    s = episode.silence
    middle = b"".join(piece + s(1.5) for piece in opening)
    assert episode.assemble(title, brief, A) == lead() + middle + A + s(2)


def test_timeline_times():
    data = episode.assemble(T, B, A)
    parts = episode.timeline(data, "Title.", "Brief.", "Body.", A)
    title = mp3_seconds(lead())
    brief = title + mp3_seconds(T + episode.silence(1))
    body = brief + mp3_seconds(B + episode.silence(1.5))
    # No text covers the sound, a pause or the final pause.
    assert spoken(parts) == [
        ("Title.", pytest.approx(title), pytest.approx(title + 30 * 0.024)),
        ("Brief.", pytest.approx(brief), pytest.approx(brief + 50 * 0.024)),
        ("Body.", pytest.approx(body), pytest.approx(body + 100 * 0.024)),
    ]
    assert sum(seconds for _, seconds in parts) == pytest.approx(mp3_seconds(data) - mp3_seconds(episode.silence(2)))


@pytest.mark.parametrize(
    "title, brief", [("Title.", ""), ("", "Brief."), ("", "")], ids=["no brief", "no title", "neither"]
)
def test_timeline_with_a_missing_piece(title, brief):
    title_audio, brief_audio = T if title else b"", B if brief else b""
    data = episode.assemble(title_audio, brief_audio, A)
    found = spoken(episode.timeline(data, title, brief, "Body.", A))
    assert [text for text, _, _ in found] == [text for text in (title, brief, "Body.") if text]
    if title or brief:
        assert found[0][1] == pytest.approx(mp3_seconds(lead()))
        assert found[0][2] == pytest.approx(mp3_seconds(lead() + title_audio + brief_audio))
    assert found[-1][1] == pytest.approx(mp3_seconds(data) - mp3_seconds(A + episode.silence(2)))


@pytest.mark.parametrize("constant", ["PAUSE_AFTER_SOUND", "PAUSE_AFTER_TITLE", "PAUSE_BEFORE_BODY", "FINAL_PAUSE"])
def test_a_pause_of_zero_is_removed(monkeypatch, constant):
    whole = mp3_seconds(episode.assemble(T, B, A))
    removed = mp3_seconds(episode.silence(getattr(episode, constant)))
    monkeypatch.setattr(episode, constant, 0)
    data = episode.assemble(T, B, A)
    assert mp3_seconds(data) == pytest.approx(whole - removed)
    found = spoken(episode.timeline(data, "Title.", "Brief.", "Body.", A))
    assert " ".join(text for text, _, _ in found).split() == ["Title.", "Brief.", "Body."]
    assert found[-1][2] == pytest.approx(mp3_seconds(data) - mp3_seconds(episode.silence(episode.FINAL_PAUSE)))


def test_a_removed_sound_takes_its_pause_with_it(monkeypatch):
    s = episode.silence
    monkeypatch.setattr(episode, "OPENING_SOUND", None)
    data = episode.assemble(T, B, A)
    assert data == T + s(1) + B + s(1.5) + A + s(2)
    assert spoken(episode.timeline(data, "Title.", "Brief.", "Body.", A))[0][1] == pytest.approx(0.0)


@pytest.mark.parametrize("data, body_audio", [(T + B + A, A), (None, b"")], ids=["old shape", "no audio output"])
def test_timeline_refuses_another_shape(data, body_audio):
    data = episode.assemble(T, B, A) if data is None else data
    assert episode.timeline(data, "Title.", "Brief.", "Body.", body_audio) is None


def test_the_image_contains_the_sound():
    assert episode.OPENING_SOUND.is_relative_to(ROOT / "src")
    assert "COPY src ./src" in (ROOT / "src/linkcast/pipeline/Dockerfile").read_text()
    assert "mp3" not in (ROOT / ".dockerignore").read_text()
