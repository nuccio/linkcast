"""The text of an episode as it is spoken: one definition for the speech steps and the transcript.

The MP3 is made of two parts: the abstract (or the brief), spoken by the ``mp3``
step, then the article, spoken by the ``audio`` step from the output of the
rewrite. The ``feed`` step publishes the same text as the transcript of the
episode (#182), so the pieces are defined here and nowhere else.
"""

from google.api_core import exceptions as google_exceptions

from linkcast.pipeline.step import api_error


def spoken_abstract(ctx) -> str:
    """The generated abstract when its file exists, else the brief of the link."""
    blob = ctx.bucket.blob(f"{ctx.environment}/abstract/{ctx.link_id}.txt")
    try:
        if blob.exists():
            return blob.download_as_bytes().decode("utf-8", errors="replace")
    except google_exceptions.GoogleAPICallError as exc:
        raise api_error(exc, "abstract output") from None
    return ctx.brief


def article_speech(rewrite: str) -> str:
    """What the audio step speaks from the rewrite output: the title, then the text.

    The output has the request line, the Italian title and the text. A title is
    spoken as a sentence of its own; with no title the text is spoken alone.
    """
    lines = rewrite.split("\n", 2)
    title = lines[1].strip() if len(lines) > 1 else ""
    text = lines[2] if len(lines) > 2 else ""
    return f"{title}.\n{text}" if title else text


def transcript(intro: str, rewrite: str) -> str:
    """The text of the whole episode: the abstract or brief (when not empty), then the article."""
    intro = intro.strip()
    article = article_speech(rewrite)
    return f"{intro}\n\n{article}" if intro else article
