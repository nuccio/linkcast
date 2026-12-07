"""The mp3 step: the brief spoken, then the audio file of the article.

Run with gunicorn `linkcast.pipeline.mp3:create_app()`. The input is the MP3 of
the audio step; the output is the finished episode.
"""

from linkcast.pipeline.audio import build_app, synthesize

STEP = "mp3"


def run(ctx, client, voice: str) -> bytes:
    return synthesize(client, voice, ctx.brief) + ctx.read_input()


def create_app(bucket=None, client=None):
    return build_app(STEP, run, bucket, client)
