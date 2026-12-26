"""The structure of an episode (#304): one definition for what is joined and what is read back.

In order: the opening sound, a pause, the title, a pause, the brief, a pause,
the body, a final pause. A missing piece takes the pause after it with it, and
the pause before the body follows the last piece of the opening. The pauses are
silent MP3 frames in the format of the voice, so that the pieces are joined as
they are, with no re-encoding. The ``mp3`` step and the welcome episode build an
episode with ``assemble``; the transcript takes its times from ``timeline``.
"""

from pathlib import Path

from linkcast.pipeline.captions import mp3_seconds

# One silent frame as Cloud Text-to-Speech returns them: MPEG 2 Layer III,
# 24 kHz, 32 kbit/s, mono.
SILENT_FRAME = b"\xff\xf3\x44\xc4" + bytes(92)
FRAME_SECONDS = 576 / 24000

# In seconds, rounded to whole frames; 0 removes a pause.
PAUSE_AFTER_SOUND = 0.5
PAUSE_AFTER_TITLE = 1.0
PAUSE_BEFORE_BODY = 1.5
FINAL_PAUSE = 2.0
# In the format of the voice, with no tags; None removes the sound and its pause.
OPENING_SOUND: Path | None = Path(__file__).with_name("opening-sound.mp3")


def silence(seconds: float) -> bytes:
    return SILENT_FRAME * round(seconds / FRAME_SECONDS)


def _lead() -> bytes:
    """The opening sound and its pause."""
    return OPENING_SOUND.read_bytes() + silence(PAUSE_AFTER_SOUND) if OPENING_SOUND else b""


def assemble(title: bytes, brief: bytes, body: bytes) -> bytes:
    """The episode made of the spoken pieces; an empty one is left out."""
    opening = silence(PAUSE_AFTER_TITLE).join(piece for piece in (title, brief) if piece)
    if opening:
        opening += silence(PAUSE_BEFORE_BODY)
    return _lead() + opening + body + silence(FINAL_PAUSE)


def timeline(episode: bytes, title: str, brief: str, body: str, body_audio: bytes) -> list[tuple[str, float]] | None:
    """The episode as (text, seconds) for ``webvtt``, with no text for sound and pauses.

    The title and the brief are told apart by the pause between them; with no
    such pause they share their time. None when the episode is not the shape
    that ``assemble`` gives around ``body_audio``. The final pause is left out:
    no text follows it.
    """
    lead, tail = _lead(), body_audio + silence(FINAL_PAUSE)
    if not body_audio or len(lead) + len(tail) > len(episode):
        return None
    if not episode.startswith(lead) or not episode.endswith(tail):
        return None
    opening = episode[len(lead) : len(episode) - len(tail)]
    texts = [text for text in (title, brief) if text]
    parts = [("", mp3_seconds(lead))]
    if texts:
        before_body = silence(PAUSE_BEFORE_BODY)
        if not opening.endswith(before_body):
            return None
        audio = opening[: len(opening) - len(before_body)]
        gap = silence(PAUSE_AFTER_TITLE)
        if len(texts) == 2 and gap and gap in audio:
            first, second = audio.split(gap, 1)
            parts += [(title, mp3_seconds(first)), ("", mp3_seconds(gap)), (brief, mp3_seconds(second))]
        else:
            parts.append(("\n".join(texts), mp3_seconds(audio)))
        parts.append(("", mp3_seconds(before_body)))
    elif opening:
        return None
    return [*parts, (body, mp3_seconds(body_audio))]
