"""The feed step: the episode is copied to the prefix the feed service lists."""

from datetime import datetime, timezone

import pytest
from google.api_core import exceptions as google_exceptions

from linkcast.pipeline import audio, feed, mp3
from linkcast.pipeline import episode as structure
from linkcast.pipeline.step import StepContext, StepError
from linkcast.storage import AudioStorage
from pipeline_fakes import LINK_ID, FakeBucket, FakeTTS, FakeTTSResponse

MP3 = b"ID3-the-episode"

pytestmark = pytest.mark.usefixtures("fixed_sound")


class PublishedBlob:
    def __init__(self, bucket, name):
        self.bucket, self.name = bucket, name

    metadata = None

    def upload_from_string(self, data, content_type=None):
        if self.bucket.error is not None:
            raise self.bucket.error
        self.bucket.objects[self.name] = data
        self.bucket.content_types[self.name] = content_type
        self.bucket.metadata[self.name] = self.metadata
        self.size = len(data)
        self.time_created = datetime(2026, 12, 7, tzinfo=timezone.utc)


class FeedBucket:
    """A feed bucket that records uploads and lists them like the real one."""

    def __init__(self, error=None):
        self.objects, self.content_types, self.metadata, self.error = {}, {}, {}, error

    def blob(self, name):
        return PublishedBlob(self, name)

    def list_blobs(self, prefix=""):
        return [
            type(
                "B",
                (),
                {
                    "name": n,
                    "size": len(d),
                    "time_created": datetime(2026, 12, 7, tzinfo=timezone.utc),
                    "metadata": self.metadata.get(n),
                },
            )()
            for n, d in sorted(self.objects.items())
            if n.startswith(prefix)
        ]


URL = "https://x.example/a"


def extraction(title, env="dev"):
    """The extraction output: the request line, the title, the text."""
    return {f"{env}/extraction/{LINK_ID}.txt": f"{URL} a brief\n{title}\nThe text.\nMore text."}


def context(env="dev", files=None):
    objects = {f"{env}/mp3/{LINK_ID}.mp3": MP3}
    objects.update(extraction("The Title", env) if files is None else files)
    bucket = FakeBucket(objects)
    return StepContext(LINK_ID, env, bucket, f"{env}/mp3/{LINK_ID}.mp3", URL, "a brief")


def published_title(files):
    feed_bucket = FeedBucket()
    feed.run(context(files=files), feed_bucket)
    return feed_bucket.metadata[f"dev/{LINK_ID}.mp3"]["title"]


def test_title_of_the_extraction_is_stored_as_metadata():
    assert published_title(extraction("The Title")) == "The Title"


def test_title_is_kept_in_its_original_language_and_characters():
    title = "Ünïcode & <tags> \"quoted\" — 日本語 'x'"
    assert published_title(extraction(title)) == title


def test_title_is_stripped_of_surrounding_spaces():
    assert published_title(extraction("  The Title \r")) == "The Title"


def test_empty_title_falls_back_to_the_url():
    assert published_title(extraction("")) == URL
    assert published_title(extraction("   ")) == URL


def test_missing_extraction_output_falls_back_to_the_url():
    assert published_title({}) == URL


def test_long_title_is_cut():
    assert published_title(extraction("x" * 5000)) == "x" * feed.MAX_TITLE_CHARS


def test_long_url_fallback_is_cut_too():
    long_url = "https://x.example/" + "a" * 5000
    ctx = context(files={})
    ctx.url = long_url
    feed_bucket = FeedBucket()
    feed.run(ctx, feed_bucket)
    assert feed_bucket.metadata[f"dev/{LINK_ID}.mp3"]["title"] == long_url[: feed.MAX_TITLE_CHARS]


def published(files, url=URL, brief="a brief"):
    ctx = context(files=files)
    ctx.url, ctx.brief = url, brief
    feed_bucket = FeedBucket()
    feed.run(ctx, feed_bucket)
    return feed_bucket.metadata[f"dev/{LINK_ID}.mp3"]


def site(name):
    return {f"dev/extraction/{LINK_ID}.site.txt": name}


def test_source_url_and_brief_are_stored_next_to_the_title():
    metadata = published({**extraction("T"), **site("Google Blog")}, url="https://www.example.com/p?a=1&b=2")
    assert metadata == {
        "title": "T",
        "source": "Google Blog",
        "abstract": "a brief",
        "url": "https://www.example.com/p?a=1&b=2",
    }


@pytest.mark.parametrize("files", [{}, site(""), site("  \n")])
def test_source_falls_back_to_the_host_without_www(files):
    assert published({**extraction("T"), **files}, url="https://www.example.com/p")["source"] == "example.com"
    assert published({**extraction("T"), **files}, url="https://blog.example.com/p")["source"] == "blog.example.com"


def with_brief_line(brief):
    """A rewrite output whose line 3 is ``brief``."""
    return {f"dev/rewrite/{LINK_ID}.txt": f"{URL} x\nTitolo\n{brief}\nUn corpo."}


def test_the_brief_sent_with_the_link_is_in_the_notes_and_wins_over_the_new_brief():
    files = {**extraction("T"), **with_brief_line("Un nuovo brief.")}
    assert published(files, brief="a brief sent")["abstract"] == "a brief sent"


def test_without_a_brief_sent_the_notes_have_line_3_of_the_rewrite_output():
    files = {**extraction("T"), **with_brief_line("Un riassunto  scritto.")}
    assert published(files, brief="")["abstract"] == "Un riassunto scritto."
    assert published(files, brief="  ")["abstract"] == "Un riassunto scritto."


def test_an_empty_line_3_and_no_brief_leaves_the_key_out():
    files = {**extraction("T"), **with_brief_line("")}
    assert "abstract" not in published(files, brief="")


def test_no_brief_and_no_rewrite_output_leaves_the_key_out():
    assert "abstract" not in published(extraction("T"), brief="")


def test_values_are_cut_by_bytes_on_a_character_boundary():
    files = {**extraction("\u00e8" * 400), **site("\u00e8" * 300), **with_brief_line("\u00e8" * 2000)}
    metadata = published(files, brief="")
    assert metadata["title"] == "\u00e8" * 400  # 800 bytes, under both cuts
    assert metadata["source"] == "\u00e8" * 100
    assert metadata["abstract"] == "\u00e8" * 750
    assert sum(len(v.encode()) for v in metadata.values()) < 8 * 1024


def test_worst_case_metadata_stays_below_the_limit():
    files = {**extraction("\U0001f600" * 500), **site("\U0001f600" * 300), **with_brief_line("\U0001f600" * 2000)}
    url = "https://x.example/" + "a" * 1900
    metadata = published(files, url=url, brief="")
    total = sum(len(k.encode()) + len(v.encode()) for k, v in metadata.items())
    assert len(metadata["title"].encode()) <= 2000 and metadata["url"] == url
    assert total < 8 * 1024 - 1000


def test_a_url_over_2000_bytes_is_left_out_not_cut():
    metadata = published(extraction("T"), url="https://x.example/" + "a" * 2100)
    assert "url" not in metadata


def test_feed_service_reads_the_published_title():
    feed_bucket = FeedBucket()
    feed.run(context(), feed_bucket)
    episodes = AudioStorage(feed_bucket, "dev/").list_episodes()
    assert [(e.name, e.title) for e in episodes] == [(LINK_ID, "The Title")]


@pytest.mark.parametrize("env", ["dev", "prod"])
def test_episode_is_copied_to_the_folder_of_its_environment(env):
    feed_bucket = FeedBucket()
    out = feed.run(context(env), feed_bucket)
    assert feed_bucket.objects == {f"{env}/{LINK_ID}.mp3": MP3}
    assert feed_bucket.content_types[f"{env}/{LINK_ID}.mp3"] == "audio/mpeg"
    assert out == f"{env}/{LINK_ID}.mp3".encode("utf-8")


def test_published_name_is_listed_by_the_feed_service():
    feed_bucket = FeedBucket()
    feed.run(context(), feed_bucket)
    episodes = AudioStorage(feed_bucket, "dev/").list_episodes()
    assert [e.name for e in episodes] == [LINK_ID]


def test_storage_failure_is_a_step_error():
    with pytest.raises(feed.StepError) as error:
        feed.run(context(), FeedBucket(google_exceptions.ServiceUnavailable("x")))
    assert error.value.status == 503


def test_unreadable_extraction_output_is_a_transient_error():
    class Unavailable:
        def exists(self):
            raise google_exceptions.ServiceUnavailable("x")

    ctx = context()
    ctx.bucket.blob = lambda name: Unavailable() if "/extraction/" in name else FakeBucket.blob(ctx.bucket, name)
    feed_bucket = FeedBucket()
    with pytest.raises(feed.StepError) as error:
        feed.run(ctx, feed_bucket)
    assert error.value.status == 503
    assert feed_bucket.objects == {}


def test_real_feed_requires_the_feed_bucket(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("MOCK_STEPS", "")
    monkeypatch.setenv("PIPELINE_BUCKET", "b")
    monkeypatch.delenv("FEED_BUCKET", raising=False)
    with pytest.raises(RuntimeError, match="FEED_BUCKET"):
        feed.create_app(FakeBucket())


def test_real_step_publishes_through_the_app(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("MOCK_STEPS", "")
    monkeypatch.setenv("PIPELINE_BUCKET", "b")
    monkeypatch.setenv("FEED_BUCKET", "f")
    bucket = FakeBucket(
        {
            f"dev/mp3/{LINK_ID}.mp3": MP3,
            f"dev/request/{LINK_ID}.txt": "https://x.example/a",
            **extraction("The Title"),
        }
    )
    feed_bucket = FeedBucket()
    app = feed.create_app(bucket, feed_bucket)
    response = app.test_client().post(
        "/", json={"link_id": LINK_ID, "input": f"dev/mp3/{LINK_ID}.mp3", "attempt": 1}
    )
    assert response.status_code == 200
    assert response.get_json() == {"output": f"dev/feed/{LINK_ID}.txt", "metadata": {"mp3_bytes": len(MP3)}}
    assert f"dev/{LINK_ID}.mp3" in feed_bucket.objects
    assert feed_bucket.metadata[f"dev/{LINK_ID}.mp3"] == {
        "title": "The Title",
        "source": "x.example",
        "url": "https://x.example/a",
    }


# The transcript of the episode (#182): the text the MP3 was made from, as WebVTT (#188).

REWRITE = f"{URL} a brief\nTitle text\nUn brief scritto.\nPrimo paragrafo.\nSecondo paragrafo."
FRAME = b"\xff\xf3\x44\xc4" + b"a" * 92  # 24 ms of speech in the format of the voice
OPENING = ["Title text.", "Un brief scritto."]
BODY = ["Primo paragrafo.", "Secondo paragrafo."]


def episode(env="dev", opening=(40, 60), article=1000, brief="a brief", extra=None, audio_output=True):  # noqa: E501
    """A link ready to publish; ``opening`` (title, brief) and ``article`` are numbers of frames."""
    files = {f"{env}/rewrite/{LINK_ID}.txt": REWRITE, **(extra or {})}
    if audio_output:
        files[f"{env}/audio/{LINK_ID}.mp3"] = FRAME * article
    ctx = context(env, files)
    title, intro = (FRAME * frames for frames in opening)
    ctx.bucket.objects[f"{env}/mp3/{LINK_ID}.mp3"] = structure.assemble(title, intro, FRAME * article)
    ctx.brief = brief
    return ctx


def publish(ctx):
    feed_bucket = FeedBucket()
    feed.run(ctx, feed_bucket)
    return feed_bucket


def cues(ctx):
    """The published cues as (times, text)."""
    vtt = publish(ctx).objects[f"dev/{LINK_ID}.vtt"].decode("utf-8")
    header, *blocks = vtt.split("\n\n")
    assert header == "WEBVTT"
    return [tuple(block.strip().split("\n")) for block in blocks]


def test_transcript_is_the_title_the_brief_and_the_body():
    assert [text for _, text in cues(episode())] == [*OPENING, *BODY]


def test_the_brief_sent_with_the_link_is_not_in_the_transcript():
    assert "a brief" not in [text for _, text in cues(episode(brief="a brief"))]


def test_transcript_has_only_the_title_when_the_brief_is_empty():
    rewrite = {f"dev/rewrite/{LINK_ID}.txt": f"{URL} a brief\nTitle text\n\nPrimo paragrafo.\nSecondo paragrafo."}
    assert [text for _, text in cues(episode(opening=(40, 0), extra=rewrite))] == ["Title text.", *BODY]


def test_transcript_without_a_title_and_a_brief_is_the_body_alone():
    rewrite = {f"dev/rewrite/{LINK_ID}.txt": f"{URL} a brief\n\n\nOnly text."}
    assert cues(episode(opening=(0, 0), extra=rewrite)) == [("00:00:02.904 --> 00:00:26.904", "Only text.")]


def test_the_title_the_brief_and_the_body_start_at_their_real_times():
    """Sound 2.4 s and 0.504; title 0.96; 1.008; brief 1.44; 1.488; body 24; final 1.992."""
    times = [time for time, _ in cues(episode())]
    assert times[0] == "00:00:02.904 --> 00:00:03.864"
    assert times[1] == "00:00:04.872 --> 00:00:06.312"
    assert times[2].startswith("00:00:07.800 --> ")
    assert times[-1].endswith(" --> 00:00:31.800")  # no cue covers the final pause


def test_the_duration_includes_the_sound_and_the_pauses():
    ctx = episode()
    publish(ctx)
    assert ctx.metadata["duration"] == 34  # 33.792 s


def test_without_the_audio_output_the_text_is_spread_over_the_episode():
    found = cues(episode(audio_output=False))
    assert [text for _, text in found] == [*OPENING, *BODY]
    assert found[0][0].startswith("00:00:00.000 --> ")
    assert found[-1][0].endswith(" --> 00:00:33.792")


def test_an_episode_made_before_the_structure_has_its_text_spread_over_it():
    """A retried link whose mp3 output predates the deploy (#304)."""
    ctx = episode()
    ctx.bucket.objects[f"dev/mp3/{LINK_ID}.mp3"] = FRAME * 1100
    found = cues(ctx)
    assert [text for _, text in found] == [*OPENING, *BODY]
    assert found[0][0].startswith("00:00:00.000 --> ")
    assert found[-1][0].endswith(" --> 00:00:26.400")


def test_only_the_episode_and_its_vtt_are_published():
    """The text files are work files: they stay in the pipeline bucket (#188)."""
    feed_bucket = publish(episode())
    assert sorted(feed_bucket.objects) == [f"dev/{LINK_ID}.mp3", f"dev/{LINK_ID}.vtt"]
    assert feed_bucket.content_types[f"dev/{LINK_ID}.vtt"] == "text/vtt; charset=utf-8"


def test_no_rewrite_output_means_no_transcript_and_the_episode_is_still_published():
    feed_bucket = FeedBucket()
    assert feed.run(context(), feed_bucket) == f"dev/{LINK_ID}.mp3".encode()
    assert list(feed_bucket.objects) == [f"dev/{LINK_ID}.mp3"]


def test_an_unreadable_duration_means_no_transcript_and_the_episode_is_still_published():
    ctx = context(files={f"dev/rewrite/{LINK_ID}.txt": REWRITE})
    assert list(publish(ctx).objects) == [f"dev/{LINK_ID}.mp3"]


def test_publishing_twice_gives_the_same_objects():
    feed_bucket = publish(episode())
    first = dict(feed_bucket.objects)
    feed.run(episode(), feed_bucket)
    assert feed_bucket.objects == first


def test_transcript_goes_to_the_environment_folder():
    assert f"prod/{LINK_ID}.vtt" in publish(episode("prod")).objects


def test_a_failed_transcript_write_is_a_503_and_publishes_no_episode():
    feed_bucket = FeedBucket(error=google_exceptions.ServiceUnavailable("down"))
    with pytest.raises(StepError) as raised:
        feed.run(episode(), feed_bucket)
    assert raised.value.status == 503
    assert feed_bucket.objects == {}


def test_the_transcript_is_never_logged(caplog):
    publish(episode())
    assert "Primo paragrafo" not in caplog.text


class FramesTTS(FakeTTS):
    """A voice that answers with real frames, one for each character."""

    def synthesize_speech(self, input, voice, audio_config):
        super().synthesize_speech(input, voice, audio_config)
        return FakeTTSResponse(FRAME * len(input.text))


def test_the_transcript_is_exactly_what_the_speech_steps_speak():
    """The real audio and mp3 steps feed the real feed step."""
    client, ctx = FramesTTS(), episode()
    objects = ctx.bucket.objects
    ctx.input_name = f"dev/rewrite/{LINK_ID}.txt"
    objects[f"dev/audio/{LINK_ID}.mp3"] = audio.run(ctx, client, "voice")
    ctx.input_name = f"dev/audio/{LINK_ID}.mp3"
    objects[f"dev/mp3/{LINK_ID}.mp3"] = mp3.run(ctx, client, "voice")
    ctx.input_name = f"dev/mp3/{LINK_ID}.mp3"
    found = cues(ctx)
    body, title, brief = (call["input"].text for call in client.calls)
    assert "\n".join(text for _, text in found) == f"{title}\n{brief}\n{body}"
    # One frame per character: title 0.264 s, brief 0.408 s.
    assert [time.split()[0] for time, _ in found[:3]] == ["00:00:02.904", "00:00:04.176", "00:00:06.072"]


# -------------------------------------------- the metadata of the list (#15)


def test_the_answer_carries_the_duration_in_whole_seconds():
    frame = b"\xff\xf3\x44\xc4" + b"\0" * 92  # one MPEG 2 Layer III frame of 0.024 s
    ctx = context()
    ctx.bucket.objects[ctx.input_name] = frame * 100
    feed.run(ctx, FeedBucket())
    assert ctx.metadata == {"duration": 2, "mp3_bytes": 9600}


def test_a_duration_that_cannot_be_read_is_left_out_and_the_size_is_not():
    ctx = context()
    feed.run(ctx, FeedBucket())
    assert ctx.metadata == {"mp3_bytes": len(MP3)}
