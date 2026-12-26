"""The audio step: the body of the episode read by Cloud Text-to-Speech.

Run with gunicorn `linkcast.pipeline.audio:create_app()`. The output is one MP3
file: the body of the rewrite output (``spoken.py``), one request per chunk, the
pieces joined. The title and the brief are spoken by the mp3 step, which builds
the episode around this file (``episode.py``).
"""

import os

from google.api_core import exceptions as google_exceptions
from google.cloud import texttospeech

from linkcast.pipeline.spoken import body_speech
from linkcast.pipeline.step import StepError, api_error
from linkcast.pipeline.step import create_app as _create_app
from linkcast.pipeline.text import TTS_CHUNK_BYTES, chunk_text

STEP = "audio"


def synthesize(client, voice: str, text: str) -> bytes:
    """Speak the text with one request per chunk; the MP3 pieces are concatenated."""
    audio = []
    for chunk in chunk_text(text, TTS_CHUNK_BYTES):
        try:
            response = client.synthesize_speech(
                input=texttospeech.SynthesisInput(text=chunk),
                voice=texttospeech.VoiceSelectionParams(language_code="it-IT", name=voice),
                audio_config=texttospeech.AudioConfig(
                    audio_encoding=texttospeech.AudioEncoding.MP3
                ),
            )
        except google_exceptions.GoogleAPICallError as exc:
            raise api_error(exc, "speech") from None
        audio.append(response.audio_content)
    return b"".join(audio)


def run(ctx, client, voice: str) -> bytes:
    return synthesize(client, voice, body_speech(ctx.read_input().decode("utf-8")))


def build_app(step: str, step_run, bucket=None, client=None):
    """Build the service of a speech step: ``step_run(ctx, client, voice)`` is its function."""
    mocked = step in [n for n in os.environ.get("MOCK_STEPS", "").split(",") if n]
    voice = ""
    if not mocked:
        voice = os.environ.get("TTS_VOICE", "")
        if not voice:
            raise RuntimeError("missing environment variables: TTS_VOICE")
        if client is None:
            client = texttospeech.TextToSpeechClient()
    return _create_app(
        step, bucket, run=lambda ctx: step_run(ctx, client, voice), extension="mp3"
    )


def create_app(bucket=None, client=None):
    return build_app(STEP, run, bucket, client)
