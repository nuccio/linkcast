"""The transcript of an episode as WebVTT, with estimated times (#188).

Cloud Text-to-Speech gives no times for the voice in use, so they are worked
out from the audio. The duration of each part of the episode (the title, the
brief, the body, the sound and the pauses, which have no text) is measured by
reading the headers of its MP3 frames; inside a part, each paragraph is one cue
and takes a share of the time proportional to its characters. The times are
exact at the ends of a part and estimates inside it.
"""

# Layer III bit rates in kbit/s by index; 0 (free) and 15 (invalid) are refused.
_BITRATES_V1 = (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 0)
_BITRATES_V2 = (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160, 0)
# Sample rates by version bits: 3 is MPEG 1, 2 is MPEG 2, 0 is MPEG 2.5.
_SAMPLE_RATES = {3: (44100, 48000, 32000), 2: (22050, 24000, 16000), 0: (11025, 12000, 8000)}


def _frame(data: bytes, at: int) -> tuple[int, float] | None:
    """The length in bytes and in seconds of the MP3 frame at ``at``, or None."""
    if data[at] != 0xFF or data[at + 1] & 0xE6 != 0xE2:  # sync word, Layer III
        return None
    rates = _SAMPLE_RATES.get(data[at + 1] >> 3 & 3)
    rate_index = data[at + 2] >> 2 & 3
    if rates is None or rate_index == 3:
        return None
    first = rates is _SAMPLE_RATES[3]
    bitrate = (_BITRATES_V1 if first else _BITRATES_V2)[data[at + 2] >> 4] * 1000
    if not bitrate:
        return None
    samples, rate = 1152 if first else 576, rates[rate_index]
    return samples // 8 * bitrate // rate + (data[at + 2] >> 1 & 1), samples / rate


def mp3_seconds(data: bytes) -> float:
    """The duration of an MP3, also one made of joined pieces; 0 when it has no frame.

    Bytes that are not a frame, such as a tag between two pieces, are skipped.
    """
    at, seconds = 0, 0.0
    while 0 <= at < len(data) - 3:
        frame = _frame(data, at)
        if frame is None:
            at = data.find(b"\xff", at + 1)
            continue
        at += frame[0]
        seconds += frame[1]
    return seconds


def _time(milliseconds: int) -> str:
    seconds, ms = divmod(milliseconds, 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02}:{minutes:02}:{seconds:02}.{ms:03}"


def _escape(text: str) -> str:
    """The text safe inside a cue: escaping ``>`` also breaks a ``-->``."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def webvtt(parts: list[tuple[str, float]]) -> str | None:
    """The WebVTT file of the parts (text, seconds) spoken one after the other.

    None when a part with text has no duration: there is nothing to place it on.
    """
    cues, offset = [], 0.0
    for text, seconds in parts:
        paragraphs = [p for p in (" ".join(line.split()) for line in text.split("\n")) if p]
        if paragraphs and seconds <= 0:
            return None
        total, done = sum(map(len, paragraphs)), 0
        for paragraph in paragraphs:
            start = round((offset + seconds * done / total) * 1000)
            done += len(paragraph)
            end = round((offset + seconds * done / total) * 1000)
            cues.append(f"{_time(start)} --> {_time(end)}\n{_escape(paragraph)}\n")
        offset += seconds
    return "WEBVTT\n\n" + "\n".join(cues) if cues else None
