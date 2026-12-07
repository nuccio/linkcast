"""The translation step: the title and the text into Italian with Cloud Translation.

Run with gunicorn `linkcast.pipeline.translation:create_app()`. The output has
the same shape as the extraction output: the request line, the title, the text.
"""

import os

from google.api_core import exceptions as google_exceptions

from linkcast.pipeline.step import StepError, api_error
from linkcast.pipeline.step import create_app as _create_app
from linkcast.pipeline.text import TRANSLATE_CHUNK_BYTES, chunk_text

STEP = "translation"


def translate(client, parent: str, texts: list[str]) -> list[str]:
    """Translate each text to Italian with one request per text."""
    translated = []
    for text in texts:
        try:
            response = client.translate_text(
                request={
                    "parent": parent,
                    "contents": [text],
                    "mime_type": "text/plain",
                    "target_language_code": "it",
                }
            )
        except google_exceptions.GoogleAPICallError as exc:
            raise api_error(exc, "translation") from None
        translated.append(response.translations[0].translated_text)
    return translated


def run(ctx, client, parent: str) -> bytes:
    lines = ctx.read_input().decode("utf-8").split("\n", 2)
    title = lines[1] if len(lines) > 1 else ""
    text = lines[2] if len(lines) > 2 else ""
    chunks = chunk_text(text, TRANSLATE_CHUNK_BYTES)
    if title.strip():
        translated = translate(client, parent, [title] + chunks)
        it_title, it_chunks = translated[0], translated[1:]
    else:
        it_title, it_chunks = "", translate(client, parent, chunks)
    return (f"{ctx.url} {ctx.brief}\n{it_title}\n" + "\n".join(it_chunks)).encode("utf-8")


def create_app(bucket=None, client=None):
    mocked = STEP in [n for n in os.environ.get("MOCK_STEPS", "").split(",") if n]
    parent = ""
    if not mocked:
        project = os.environ.get("GOOGLE_CLOUD_PROJECT")
        if not project:
            raise RuntimeError("missing environment variables: GOOGLE_CLOUD_PROJECT")
        parent = f"projects/{project}/locations/global"
        if client is None:
            from google.cloud import translate_v3

            client = translate_v3.TranslationServiceClient()
    return _create_app(STEP, bucket, run=lambda ctx: run(ctx, client, parent))
