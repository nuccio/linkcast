"""The feed step: publishes the episode in the bucket the feed service lists.

Run with gunicorn `linkcast.pipeline.feed:create_app()`. The input is the MP3
of the mp3 step; the output file holds the name of the published object. The
episode carries, as custom metadata, the original title of the article, the
second line of the extraction output, as ``title`` (#156; with no title, the URL
of the article) and, since #159, ``source`` (the site name file of the
extraction, else the host of the URL without ``www.``), ``abstract`` (the file
of the abstract step, else the brief) and ``url``. The feed service builds the
title and the notes from them. Each value is cut by bytes so that the metadata
stays well below the 8 KiB limit of Cloud Storage; a URL that is too long is
left out, never cut. Since #182 the step also publishes the transcript of the
episode, ``<environment>/<link id>.txt``: the text the MP3 was made from; since
#188 also ``<link id>.vtt``, the same text as WebVTT with estimated times.
"""

import os
from urllib.parse import urlsplit

from google.api_core import exceptions as google_exceptions

from linkcast.pipeline.captions import mp3_seconds, webvtt
from linkcast.pipeline.spoken import article_speech, spoken_abstract, transcript
from linkcast.pipeline.step import StepError, api_error
from linkcast.pipeline.step import create_app as _create_app

STEP = "feed"
# Custom metadata of an object is at most 8 KiB: every value is cut well below it.
MAX_TITLE_CHARS = 500
MAX_TITLE_BYTES = 2000
MAX_SOURCE_BYTES = 200
MAX_ABSTRACT_BYTES = 1500
MAX_URL_BYTES = 2000


def cut_bytes(text: str, limit: int) -> str:
    """The text cut to at most ``limit`` UTF-8 bytes, on a character boundary."""
    return text.encode("utf-8")[:limit].decode("utf-8", errors="ignore")


def read_text(ctx, name: str) -> str | None:
    """The text of an object of the pipeline bucket, or None when it does not exist."""
    blob = ctx.bucket.blob(name)
    try:
        if not blob.exists():
            return None
        return blob.download_as_bytes().decode("utf-8", errors="replace")
    except google_exceptions.GoogleAPICallError as exc:
        raise api_error(exc, "pipeline output") from None


def episode_title(ctx) -> str:
    """The title extracted from the page, as it is, or the URL when there is none."""
    content = read_text(ctx, f"{ctx.environment}/extraction/{ctx.link_id}.txt")
    if content is None:
        return cut_bytes(ctx.url[:MAX_TITLE_CHARS], MAX_TITLE_BYTES)
    lines = content.split("\n", 2)
    title = lines[1].strip() if len(lines) > 1 else ""
    return cut_bytes((title or ctx.url)[:MAX_TITLE_CHARS], MAX_TITLE_BYTES)


def episode_source(ctx) -> str:
    """The site name found by the extraction, else the host of the URL without ``www.``."""
    site = read_text(ctx, f"{ctx.environment}/extraction/{ctx.link_id}.site.txt")
    name = " ".join((site or "").split())
    if not name:
        try:
            name = (urlsplit(ctx.url).hostname or "").removeprefix("www.")
        except ValueError:
            name = ""
    return cut_bytes(name, MAX_SOURCE_BYTES)


def episode_abstract(ctx) -> str:
    """The abstract of the abstract step when its file exists, else the brief."""
    text = read_text(ctx, f"{ctx.environment}/abstract/{ctx.link_id}.txt")
    if text is None:
        text = ctx.brief
    return cut_bytes(" ".join(text.split()), MAX_ABSTRACT_BYTES)


def episode_metadata(ctx) -> dict[str, str]:
    """The custom metadata of the episode; a key with no value is left out."""
    metadata = {
        "title": episode_title(ctx),
        "source": episode_source(ctx),
        "abstract": episode_abstract(ctx),
        "url": ctx.url if len(ctx.url.encode("utf-8")) <= MAX_URL_BYTES else "",
    }
    return {key: value for key, value in metadata.items() if value or key == "title"}


def episode_captions(ctx, episode: bytes, intro: str, article: str) -> str | None:
    """The episode as WebVTT, or None when its duration cannot be read (#188).

    The episode is the spoken intro followed by the output of the audio step, so
    the two are measured apart; if it is not, the text is spread over the whole.
    """
    try:
        blob = ctx.bucket.blob(f"{ctx.environment}/audio/{ctx.link_id}.mp3")
        audio = blob.download_as_bytes() if blob.exists() else b""
    except google_exceptions.GoogleAPICallError as exc:
        raise api_error(exc, "audio output") from None
    if not audio or not episode.endswith(audio):
        return webvtt([(f"{intro}\n{article}", mp3_seconds(episode))])
    return webvtt(
        [(intro, mp3_seconds(episode[: -len(audio)])), (article, mp3_seconds(audio))]
    )


def episode_transcripts(ctx, episode: bytes) -> dict[str, tuple[str, str]]:
    """The content type and the text of each transcript file, by extension.

    The text is what the speech steps speak (``spoken.py``, #182): the abstract
    or the brief, then the article. Empty when the rewrite output is missing.
    """
    article = read_text(ctx, f"{ctx.environment}/rewrite/{ctx.link_id}.txt")
    if article is None:
        return {}
    intro = spoken_abstract(ctx)
    files = {"txt": ("text/plain; charset=utf-8", transcript(intro, article))}
    captions = episode_captions(ctx, episode, intro, article_speech(article))
    if captions is not None:
        files["vtt"] = ("text/vtt; charset=utf-8", captions)
    return files


def run(ctx, feed_bucket) -> bytes:
    """Copy the episode to ``<environment>/<link id>.mp3`` and return that name.

    The transcripts go first, to ``<environment>/<link id>.txt`` and ``.vtt``, so
    that an episode is never listed without them; every write replaces what is there.
    """
    data = ctx.read_input()
    metadata = episode_metadata(ctx)
    transcripts = episode_transcripts(ctx, data)
    name = f"{ctx.environment}/{ctx.link_id}.mp3"
    try:
        for extension, (content_type, text) in transcripts.items():
            feed_bucket.blob(f"{ctx.environment}/{ctx.link_id}.{extension}").upload_from_string(
                text.encode("utf-8"), content_type=content_type
            )
        blob = feed_bucket.blob(name)
        blob.metadata = metadata
        blob.upload_from_string(data, content_type="audio/mpeg")
    except google_exceptions.GoogleAPICallError as exc:
        raise api_error(exc, "feed bucket") from None
    return name.encode("utf-8")


def create_app(bucket=None, feed_bucket=None):
    mocked = STEP in [n for n in os.environ.get("MOCK_STEPS", "").split(",") if n]
    if not mocked:
        if not os.environ.get("FEED_BUCKET"):
            raise RuntimeError("missing environment variables: FEED_BUCKET")
        if feed_bucket is None:
            from google.cloud import storage

            feed_bucket = storage.Client().bucket(os.environ["FEED_BUCKET"])
    return _create_app(STEP, bucket, run=lambda ctx: run(ctx, feed_bucket))
