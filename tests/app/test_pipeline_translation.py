"""The translation step: Cloud Translation requests, chunks, errors."""

import pytest
from google.api_core import exceptions as google_exceptions

from linkcast.pipeline import translation
from linkcast.pipeline.step import StepContext
from linkcast.pipeline.text import TRANSLATE_CHUNK_BYTES
from pipeline_fakes import LINK_ID, FakeBucket, FakeTranslate

URL = "https://example.com/story"
PARENT = "projects/a-project/locations/global"


def context(content):
    bucket = FakeBucket({"dev/extraction/x.txt": content})
    return StepContext(LINK_ID, "dev", bucket, "dev/extraction/x.txt", URL, "a brief")


def test_title_and_chunks_are_translated_in_order():
    paragraphs = [f"Paragraph {i} " + "word " * 600 for i in range(3)]
    client = FakeTranslate()
    out = translation.run(
        context(f"{URL} a brief\nThe title\n" + "\n".join(paragraphs)), client, PARENT
    ).decode("utf-8")
    lines = out.split("\n")
    assert lines[0] == f"{URL} a brief"
    assert lines[1] == "IT:The title"
    sent = [r["contents"][0] for r in client.requests]
    assert sent[0] == "The title"
    assert len(sent) > 2
    assert "\n".join(lines[2:]) == "\n".join("IT:" + s for s in sent[1:])
    first = client.requests[0]
    assert first["parent"] == PARENT
    assert first["mime_type"] == "text/plain"
    assert first["target_language_code"] == "it"


def test_empty_title_is_not_sent():
    client = FakeTranslate()
    out = translation.run(context(f"{URL} a brief\n\nSome text."), client, PARENT)
    assert out.decode("utf-8").split("\n")[1] == ""
    assert [r["contents"][0] for r in client.requests] == ["Some text."]


def test_every_request_is_under_the_limit():
    text = " ".join(["sentence that is long."] * 1500)
    client = FakeTranslate()
    translation.run(context(f"{URL} a brief\nTitle\n{text}"), client, PARENT)
    assert len(client.requests) > 1
    for r in client.requests:
        assert len(r["contents"][0].encode("utf-8")) <= TRANSLATE_CHUNK_BYTES


def test_unavailable_api_is_transient():
    client = FakeTranslate(google_exceptions.ServiceUnavailable("x"))
    with pytest.raises(translation.StepError) as error:
        translation.run(context(f"{URL} a brief\nTitle\nText."), client, PARENT)
    assert error.value.status == 503


def test_permission_denied_is_permanent():
    client = FakeTranslate(google_exceptions.PermissionDenied("secret article text"))
    with pytest.raises(translation.StepError) as error:
        translation.run(context(f"{URL} a brief\nTitle\nText."), client, PARENT)
    assert error.value.status == 422
    assert "secret article text" not in error.value.reason
    assert "translation" in error.value.reason


def test_real_translation_needs_the_project(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("MOCK_STEPS", "")
    monkeypatch.setenv("PIPELINE_BUCKET", "a-bucket")
    monkeypatch.delenv("GOOGLE_CLOUD_PROJECT", raising=False)
    with pytest.raises(RuntimeError, match="GOOGLE_CLOUD_PROJECT"):
        translation.create_app(FakeBucket())


def test_service_writes_the_translated_file(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("MOCK_STEPS", "")
    monkeypatch.setenv("PIPELINE_BUCKET", "a-bucket")
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "a-project")
    bucket = FakeBucket(
        {
            f"dev/request/{LINK_ID}.txt": f"{URL} a brief",
            f"dev/extraction/{LINK_ID}.txt": f"{URL} a brief\nTitle\nText.",
        }
    )
    client = FakeTranslate()
    app = translation.create_app(bucket, client)
    reply = app.test_client().post(
        "/",
        json={"link_id": LINK_ID, "input": f"dev/extraction/{LINK_ID}.txt", "attempt": 1},
    )
    assert reply.status_code == 200
    assert bucket.objects[f"dev/translation/{LINK_ID}.txt"] == (
        f"{URL} a brief\nIT:Title\nIT:Text.".encode("utf-8")
    )
    assert client.requests[0]["parent"] == "projects/a-project/locations/global"


def test_mocked_translation_builds_no_client(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("MOCK_STEPS", "translation")
    monkeypatch.setenv("PIPELINE_BUCKET", "a-bucket")
    monkeypatch.delenv("GOOGLE_CLOUD_PROJECT", raising=False)
    assert translation.create_app(FakeBucket()) is not None
