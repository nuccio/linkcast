"""The audio and mp3 steps: speech synthesis, chunks, the brief, errors."""

import pytest
from google.api_core import exceptions as google_exceptions

from linkcast.pipeline import audio, mp3
from linkcast.pipeline import episode as structure
from linkcast.pipeline.step import StepContext
from linkcast.pipeline.text import TTS_CHUNK_BYTES
from pipeline_fakes import LINK_ID, FakeBucket, FakeTTS

URL = "https://example.com/story"
VOICE = "it-IT-Chirp3-HD-Sadachbia"


def context(objects, source, brief="my brief"):
    bucket = FakeBucket(objects)
    return StepContext(LINK_ID, "dev", bucket, source, URL, brief)


def rewrite_context(title, text, brief="Un brief."):
    content = f"{URL} my brief\n{title}\n{brief}\n{text}"
    return context({f"dev/rewrite/{LINK_ID}.txt": content}, f"dev/rewrite/{LINK_ID}.txt")


def spoken(client):
    return [c["input"].text for c in client.calls]


def test_audio_speaks_the_body_only_in_chunks():
    paragraphs = [f"Paragraph {i} " + "word " * 600 for i in range(3)]
    client = FakeTTS()
    out = audio.run(rewrite_context("The title", "\n".join(paragraphs)), client, VOICE)
    texts = spoken(client)
    assert len(texts) > 1
    assert texts[0].startswith("Paragraph 0")
    assert not any("The title" in t or "Un brief" in t for t in texts)
    for text in texts:
        assert len(text.encode("utf-8")) <= TTS_CHUNK_BYTES
    assert out == b"".join(b"MP3[" + t.encode("utf-8") + b"]" for t in texts)


def test_audio_with_no_body_is_empty():
    client = FakeTTS()
    assert audio.run(rewrite_context("Title", ""), client, VOICE) == b""
    assert client.calls == []


def test_audio_uses_the_configured_voice():
    client = FakeTTS()
    audio.run(rewrite_context("Title", "Text."), client, VOICE)
    call = client.calls[0]
    assert call["voice"].name == VOICE
    assert call["voice"].language_code == "it-IT"
    assert call["audio_config"].audio_encoding.name == "MP3"


def episode(title="Un titolo", brief="Un brief.", **kwargs):
    ctx = rewrite_context(title, "Un corpo.", brief)
    ctx.bucket.objects["dev/audio/x.mp3"] = b"AUDIO"
    ctx.input_name = "dev/audio/x.mp3"
    for key, value in kwargs.items():
        setattr(ctx, key, value)
    return ctx


def test_the_title_and_the_brief_are_two_requests_around_the_body_audio():
    client = FakeTTS()
    out = mp3.run(episode(), client, VOICE)
    assert spoken(client) == ["Un titolo.", "Un brief."]
    assert out == structure.assemble(b"MP3[Un titolo.]", b"MP3[Un brief.]", b"AUDIO")


def test_the_brief_sent_with_the_link_is_not_spoken():
    client = FakeTTS()
    mp3.run(episode(brief="Un brief."), client, VOICE)  # the request brief of the context is "my brief"
    assert not any("my brief" in text for text in spoken(client))


def test_episode_with_an_empty_brief_speaks_the_title_alone():
    client = FakeTTS()
    assert mp3.run(episode(brief=""), client, VOICE) == structure.assemble(b"MP3[Un titolo.]", b"", b"AUDIO")
    assert spoken(client) == ["Un titolo."]


def test_a_title_that_ends_with_a_stop_gets_no_second_one():
    client = FakeTTS()
    mp3.run(episode(title="Fatto!"), client, VOICE)
    assert spoken(client)[0] == "Fatto!"


def test_episode_with_no_title_and_no_brief_has_no_speech_request():
    client = FakeTTS()
    assert mp3.run(episode(title="", brief=""), client, VOICE) == structure.assemble(b"", b"", b"AUDIO")
    assert client.calls == []


def test_mp3_without_the_rewrite_output_is_a_422():
    ctx = context({"dev/audio/x.mp3": b"AUDIO"}, "dev/audio/x.mp3")
    with pytest.raises(audio.StepError) as error:
        mp3.run(ctx, FakeTTS(), VOICE)
    assert error.value.status == 422


def test_speech_unavailable_is_transient():
    client = FakeTTS(google_exceptions.ServiceUnavailable("x"))
    with pytest.raises(audio.StepError) as error:
        audio.run(rewrite_context("Title", "Text."), client, VOICE)
    assert error.value.status == 503


def test_speech_permission_denied_is_permanent_and_quiet():
    client = FakeTTS(google_exceptions.PermissionDenied("secret article text"))
    with pytest.raises(audio.StepError) as error:
        audio.run(rewrite_context("Title", "Text."), client, VOICE)
    assert error.value.status == 422
    assert "secret article text" not in error.value.reason


@pytest.mark.parametrize("module", [audio, mp3])
def test_real_audio_needs_a_voice(monkeypatch, module):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("MOCK_STEPS", "")
    monkeypatch.setenv("PIPELINE_BUCKET", "a-bucket")
    monkeypatch.delenv("TTS_VOICE", raising=False)
    with pytest.raises(RuntimeError, match="TTS_VOICE"):
        module.create_app(FakeBucket())


@pytest.mark.parametrize("module", [audio, mp3])
def test_mocked_step_builds_no_client(monkeypatch, module):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("MOCK_STEPS", "audio,mp3")
    monkeypatch.setenv("PIPELINE_BUCKET", "a-bucket")
    monkeypatch.delenv("TTS_VOICE", raising=False)
    assert module.create_app(FakeBucket()) is not None


def test_service_writes_the_mp3_file(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("MOCK_STEPS", "")
    monkeypatch.setenv("PIPELINE_BUCKET", "a-bucket")
    monkeypatch.setenv("TTS_VOICE", VOICE)
    bucket = FakeBucket(
        {
            f"dev/request/{LINK_ID}.txt": f"{URL} my brief",
            f"dev/rewrite/{LINK_ID}.txt": f"{URL} my brief\nTitle\nUn brief.\nText.",
        }
    )
    app = audio.create_app(bucket, FakeTTS())
    reply = app.test_client().post(
        "/",
        json={"link_id": LINK_ID, "input": f"dev/rewrite/{LINK_ID}.txt", "attempt": 1},
    )
    assert reply.status_code == 200
    assert bucket.objects[f"dev/audio/{LINK_ID}.mp3"] == b"MP3[Text.]"
