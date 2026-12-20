"""The mp3 step: the abstract spoken, then the audio file of the article.

The abstract is ``<environment>/abstract/<link id>.txt`` when it exists (a link
sent without a brief, #159), otherwise the brief; with neither, the episode
starts with the article.

Run with gunicorn `linkcast.pipeline.mp3:create_app()`. The input is the MP3 of
the audio step; the output is the finished episode.
"""

from linkcast.pipeline.audio import build_app, synthesize
from linkcast.pipeline.spoken import spoken_abstract

STEP = "mp3"


def run(ctx, client, voice: str) -> bytes:
    text = spoken_abstract(ctx).strip()
    intro = synthesize(client, voice, text) if text else b""
    return intro + ctx.read_input()


def create_app(bucket=None, client=None):
    return build_app(STEP, run, bucket, client)
