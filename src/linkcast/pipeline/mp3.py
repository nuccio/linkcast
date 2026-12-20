"""The mp3 step: the opening spoken, then the audio file of the body.

The opening is the Italian title and the brief written by the rewrite step
(``spoken.py``); the brief sent with the link is not spoken (#191). With no
opening the episode starts with the body.

Run with gunicorn `linkcast.pipeline.mp3:create_app()`. The input is the MP3 of
the audio step; the output is the finished episode.
"""

from linkcast.pipeline.audio import build_app, synthesize
from linkcast.pipeline.spoken import opening_speech, read_rewrite
from linkcast.pipeline.step import StepError

STEP = "mp3"


def run(ctx, client, voice: str) -> bytes:
    rewrite = read_rewrite(ctx)
    if rewrite is None:
        raise StepError(422, "the rewrite output does not exist")
    text = opening_speech(rewrite).strip()
    intro = synthesize(client, voice, text) if text else b""
    return intro + ctx.read_input()


def create_app(bucket=None, client=None):
    return build_app(STEP, run, bucket, client)
