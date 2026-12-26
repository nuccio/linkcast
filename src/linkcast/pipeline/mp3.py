"""The mp3 step: the episode, with the title and the brief spoken and the body joined.

The title and the brief are those written by the rewrite step (``spoken.py``);
the brief sent with the link is not spoken (#191). Each is one speech request,
so that a pause of exact length fits between them. ``episode.py`` adds the
opening sound and the pauses (#304).

Run with gunicorn `linkcast.pipeline.mp3:create_app()`. The input is the MP3 of
the audio step; the output is the finished episode.
"""

from linkcast.pipeline.audio import build_app, synthesize
from linkcast.pipeline.episode import assemble
from linkcast.pipeline.spoken import opening_speech, read_rewrite
from linkcast.pipeline.step import StepError

STEP = "mp3"


def run(ctx, client, voice: str) -> bytes:
    rewrite = read_rewrite(ctx)
    if rewrite is None:
        raise StepError(422, "the rewrite output does not exist")
    title, brief = (synthesize(client, voice, text) if text else b"" for text in opening_speech(rewrite))
    return assemble(title, brief, ctx.read_input())


def create_app(bucket=None, client=None):
    return build_app(STEP, run, bucket, client)
