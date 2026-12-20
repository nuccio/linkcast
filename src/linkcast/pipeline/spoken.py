"""The text of an episode as it is spoken: one definition for the speech steps and the transcript.

The output of the rewrite step has the request line, the Italian title, the
brief on one line (may be empty) and the body, one paragraph per line (#191).
The MP3 is made of two parts: the opening (the title, then the brief), spoken
by the ``mp3`` step, and the body, spoken by the ``audio`` step. The ``feed``
step publishes the same two pieces as the transcript of the episode (#182), so
they are defined here and nowhere else.
"""

from google.api_core import exceptions as google_exceptions

from linkcast.pipeline.step import api_error


def read_rewrite(ctx) -> str | None:
    """The output of the rewrite step for the link, or None when it does not exist."""
    blob = ctx.bucket.blob(f"{ctx.environment}/rewrite/{ctx.link_id}.txt")
    try:
        if not blob.exists():
            return None
        return blob.download_as_bytes().decode("utf-8", errors="replace")
    except google_exceptions.GoogleAPICallError as exc:
        raise api_error(exc, "rewrite output") from None


def parts(rewrite: str) -> tuple[str, str, str]:
    """The title, the brief and the body of the rewrite output; each may be empty."""
    lines = rewrite.split("\n", 3) + ["", "", ""]
    return lines[1].strip(), lines[2].strip(), lines[3]


def brief(rewrite: str) -> str:
    return parts(rewrite)[1]


def opening_speech(rewrite: str) -> str:
    """What the mp3 step speaks first: the title as a sentence of its own, then the brief."""
    title, intro, _ = parts(rewrite)
    if title and title[-1] not in ".!?":
        title += "."
    return "\n".join(piece for piece in (title, intro) if piece)


def body_speech(rewrite: str) -> str:
    """What the audio step speaks from the rewrite output: the body."""
    return parts(rewrite)[2]
