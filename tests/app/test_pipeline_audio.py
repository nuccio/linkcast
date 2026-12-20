"""The audio and mp3 steps: speech synthesis, chunks, the brief, errors."""

import pytest
from google.api_core import exceptions as google_exceptions

from linkcast.pipeline import audio, mp3
from linkcast.pipeline.step import StepContext
from linkcast.pipeline.text import TTS_CHUNK_BYTES
from pipeline_fakes import LINK_ID, FakeBucket, FakeTTS

URL = "https://example.com/story"
VOICE = "it-IT-Chirp3-HD-Sadachbia"


def context(objects, source, brief="my brief"):
    bucket = FakeBucket(objects)
    return StepContext(LINK_ID, "dev", bucket, source, URL, brief)


def rewrite_context(title, text):
    content = f"{URL} my brief\n{title}\n{text}"
    return context({"dev/rewrite/x.txt": content}, "dev/rewrite/x.txt")


def spoken(client):
    return [c["input"].text for c in client.calls]


def test_audio_speaks_title_then_text_in_chunks():
    paragraphs = [f"Paragraph {i} " + "word " * 600 for i in range(3)]
    client = FakeTTS()
    out = audio.run(rewrite_context("The title", "\n".join(paragraphs)), client, VOICE)
    texts = spoken(client)
    assert len(texts) > 1
    assert texts[0].startswith("The title.")
    for text in texts:
        assert len(text.encode("utf-8")) <= TTS_CHUNK_BYTES
    assert out == b"".join(b"MP3[" + t.encode("utf-8") + b"]" for t in texts)


def test_empty_title_is_not_spoken_as_a_dot():
    client = FakeTTS()
    audio.run(rewrite_context("", "Some text."), client, VOICE)
    assert spoken(client) == ["Some text."]


def test_audio_uses_the_configured_voice():
    client = FakeTTS()
    audio.run(rewrite_context("Title", "Text."), client, VOICE)
    call = client.calls[0]
    assert call["voice"].name == VOICE
    assert call["voice"].language_code == "it-IT"
    assert call["audio_config"].audio_encoding.name == "MP3"


def test_episode_starts_with_the_brief():
    ctx = context({"dev/audio/x.mp3": b"AUDIO"}, "dev/audio/x.mp3")
    client = FakeTTS()
    out = mp3.run(ctx, client, VOICE)
    assert out == b"MP3[my brief]AUDIO"
    assert spoken(client) == ["my brief"]


def test_episode_starts_with_the_generated_abstract_when_there_is_one():
    ctx = context(
        {"dev/audio/x.mp3": b"AUDIO", f"dev/abstract/{LINK_ID}.txt": "Un riassunto."},
        "dev/audio/x.mp3",
        brief="",
    )
    client = FakeTTS()
    assert mp3.run(ctx, client, VOICE) == b"MP3[Un riassunto.]AUDIO"
    assert spoken(client) == ["Un riassunto."]


@pytest.mark.parametrize("brief", ["", "  "])
def test_episode_with_an_empty_abstract_and_no_brief_starts_with_the_article(brief):
    ctx = context(
        {"dev/audio/x.mp3": b"AUDIO", f"dev/abstract/{LINK_ID}.txt": ""}, "dev/audio/x.mp3", brief=brief
    )
    client = FakeTTS()
    assert mp3.run(ctx, client, VOICE) == b"AUDIO"
    assert client.calls == []


def test_episode_with_no_abstract_file_and_no_brief_starts_with_the_article():
    ctx = context({"dev/audio/x.mp3": b"AUDIO"}, "dev/audio/x.mp3", brief="")
    client = FakeTTS()
    assert mp3.run(ctx, client, VOICE) == b"AUDIO"
    assert client.calls == []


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
            f"dev/rewrite/{LINK_ID}.txt": f"{URL} my brief\nTitle\nText.",
        }
    )
    app = audio.create_app(bucket, FakeTTS())
    reply = app.test_client().post(
        "/",
        json={"link_id": LINK_ID, "input": f"dev/rewrite/{LINK_ID}.txt", "attempt": 1},
    )
    assert reply.status_code == 200
    assert bucket.objects[f"dev/audio/{LINK_ID}.mp3"] == b"MP3[Title.\nText.]"


def test_the_transcript_is_exactly_what_the_speech_steps_speak():
    """The feed step and the speech steps share one definition of the spoken text (#182)."""
    from linkcast.pipeline.spoken import transcript

    rewrite = f"{URL} my brief\nTitle text\nPrimo.\nSecondo."
    objects = {"dev/rewrite/x.txt": rewrite, "dev/audio/x.mp3": b"AUDIO"}
    client = FakeTTS()
    audio.run(context(objects, "dev/rewrite/x.txt"), client, VOICE)
    mp3.run(context(objects, "dev/audio/x.mp3"), client, VOICE)
    intro, article = (c["input"].text for c in sorted(client.calls, key=lambda c: c["input"].text != "my brief"))
    assert transcript("my brief", rewrite) == f"{intro}\n\n{article}"
