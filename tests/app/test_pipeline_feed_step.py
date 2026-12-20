"""The feed step: the episode is copied to the prefix the feed service lists."""

from datetime import datetime, timezone

import pytest
from google.api_core import exceptions as google_exceptions

from linkcast.pipeline import feed
from linkcast.pipeline.step import StepContext, StepError
from linkcast.storage import AudioStorage
from pipeline_fakes import LINK_ID, FakeBucket

MP3 = b"ID3-the-episode"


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


def test_the_generated_abstract_wins_over_the_brief():
    files = {**extraction("T"), f"dev/abstract/{LINK_ID}.txt": "Un riassunto\ngenerato."}
    assert published(files, brief="")["abstract"] == "Un riassunto generato."


def test_an_empty_abstract_file_leaves_the_key_out():
    files = {**extraction("T"), f"dev/abstract/{LINK_ID}.txt": ""}
    assert "abstract" not in published(files, brief="")


def test_no_brief_and_no_abstract_file_leaves_the_key_out():
    assert "abstract" not in published(extraction("T"), brief="")


def test_values_are_cut_by_bytes_on_a_character_boundary():
    files = {**extraction("\u00e8" * 400), **site("\u00e8" * 300),
             f"dev/abstract/{LINK_ID}.txt": "\u00e8" * 2000}
    metadata = published(files)
    assert metadata["title"] == "\u00e8" * 400  # 800 bytes, under both cuts
    assert metadata["source"] == "\u00e8" * 100
    assert metadata["abstract"] == "\u00e8" * 750
    assert sum(len(v.encode()) for v in metadata.values()) < 8 * 1024


def test_worst_case_metadata_stays_below_the_limit():
    files = {**extraction("\U0001f600" * 500), **site("\U0001f600" * 300),
             f"dev/abstract/{LINK_ID}.txt": "\U0001f600" * 2000}
    url = "https://x.example/" + "a" * 1900
    metadata = published(files, url=url)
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
    assert response.get_json() == {"output": f"dev/feed/{LINK_ID}.txt"}
    assert f"dev/{LINK_ID}.mp3" in feed_bucket.objects
    assert feed_bucket.metadata[f"dev/{LINK_ID}.mp3"] == {
        "title": "The Title",
        "source": "x.example",
        "url": "https://x.example/a",
    }


# The transcript of the episode (#182): the text the MP3 was made from.

REWRITE = f"{URL} a brief\nTitle text\nPrimo paragrafo.\nSecondo paragrafo."


def with_rewrite(extra=None):
    files = {**extraction("The Title"), f"dev/rewrite/{LINK_ID}.txt": REWRITE}
    files.update(extra or {})
    return context(files=files)


def test_transcript_is_the_brief_then_the_title_and_the_text():
    feed_bucket = FeedBucket()
    feed.run(with_rewrite(), feed_bucket)
    assert feed_bucket.objects[f"dev/{LINK_ID}.txt"] == (
        b"a brief\n\nTitle text.\nPrimo paragrafo.\nSecondo paragrafo."
    )
    assert feed_bucket.content_types[f"dev/{LINK_ID}.txt"] == "text/plain; charset=utf-8"


def test_transcript_has_the_abstract_instead_of_the_brief_when_there_is_one():
    feed_bucket = FeedBucket()
    feed.run(with_rewrite({f"dev/abstract/{LINK_ID}.txt": "  Un riassunto.\n"}), feed_bucket)
    assert feed_bucket.objects[f"dev/{LINK_ID}.txt"].decode().startswith("Un riassunto.\n\nTitle text.")
    assert b"a brief" not in feed_bucket.objects[f"dev/{LINK_ID}.txt"]


def test_transcript_has_no_intro_when_the_brief_is_empty():
    ctx = with_rewrite()
    ctx.brief = ""
    feed_bucket = FeedBucket()
    feed.run(ctx, feed_bucket)
    assert feed_bucket.objects[f"dev/{LINK_ID}.txt"] == b"Title text.\nPrimo paragrafo.\nSecondo paragrafo."


def test_transcript_without_a_title_is_the_text_alone():
    ctx = context(files={f"dev/rewrite/{LINK_ID}.txt": f"{URL} a brief\n\nOnly text."})
    ctx.brief = ""
    feed_bucket = FeedBucket()
    feed.run(ctx, feed_bucket)
    assert feed_bucket.objects[f"dev/{LINK_ID}.txt"] == b"Only text."


def test_no_rewrite_output_means_no_transcript_and_the_episode_is_still_published():
    feed_bucket = FeedBucket()
    assert feed.run(context(), feed_bucket) == f"dev/{LINK_ID}.mp3".encode()
    assert list(feed_bucket.objects) == [f"dev/{LINK_ID}.mp3"]


def test_publishing_twice_gives_the_same_objects():
    feed_bucket = FeedBucket()
    feed.run(with_rewrite(), feed_bucket)
    first = dict(feed_bucket.objects)
    feed.run(with_rewrite(), feed_bucket)
    assert feed_bucket.objects == first


def test_transcript_goes_to_the_environment_folder():
    feed_bucket = FeedBucket()
    ctx = context("prod", {f"prod/rewrite/{LINK_ID}.txt": REWRITE})
    feed.run(ctx, feed_bucket)
    assert f"prod/{LINK_ID}.txt" in feed_bucket.objects


def test_a_failed_transcript_write_is_a_503_and_publishes_no_episode():
    feed_bucket = FeedBucket(error=google_exceptions.ServiceUnavailable("down"))
    with pytest.raises(StepError) as raised:
        feed.run(with_rewrite(), feed_bucket)
    assert raised.value.status == 503
    assert feed_bucket.objects == {}


def test_the_transcript_is_never_logged(caplog):
    feed.run(with_rewrite(), FeedBucket())
    assert "Primo paragrafo" not in caplog.text


# The WebVTT transcript (#188).

FRAME = bytes([0xFF, 0xF3, 0x84, 0xC4]) + b"\0" * 188  # 24 ms


def with_audio(intro_frames, article_frames, audio=True, brief="a brief"):
    files = {f"dev/rewrite/{LINK_ID}.txt": REWRITE}
    if audio:
        files[f"dev/audio/{LINK_ID}.mp3"] = FRAME * article_frames
    ctx = context(files=files)
    ctx.bucket.objects[f"dev/mp3/{LINK_ID}.mp3"] = FRAME * (intro_frames + article_frames)
    ctx.brief = brief
    return ctx


def published_vtt(ctx):
    feed_bucket = FeedBucket()
    feed.run(ctx, feed_bucket)
    assert feed_bucket.content_types[f"dev/{LINK_ID}.vtt"] == "text/vtt; charset=utf-8"
    return feed_bucket.objects[f"dev/{LINK_ID}.vtt"].decode("utf-8")


def test_vtt_puts_the_article_where_its_audio_starts():
    vtt = published_vtt(with_audio(100, 1000))
    assert vtt.startswith("WEBVTT\n\n00:00:00.000 --> 00:00:02.400\na brief\n\n00:00:02.400 --> ")
    assert vtt.rstrip().split("\n")[-2].endswith("--> 00:00:26.400")


def test_vtt_has_the_same_words_as_the_plain_text():
    feed_bucket = FeedBucket()
    feed.run(with_audio(100, 1000), feed_bucket)
    vtt = feed_bucket.objects[f"dev/{LINK_ID}.vtt"].decode("utf-8")
    spoken = [l for l in vtt.split("\n")[1:] if l and "-->" not in l]
    assert " ".join(spoken).split() == feed_bucket.objects[f"dev/{LINK_ID}.txt"].decode("utf-8").split()


def test_vtt_without_an_intro_starts_with_the_article():
    assert published_vtt(with_audio(0, 100, brief="")).split("\n")[2].startswith("00:00:00.000")


def test_vtt_without_the_audio_output_is_spread_over_the_episode():
    vtt = published_vtt(with_audio(100, 1000, audio=False))
    assert "00:00:00.000 --> " in vtt
    assert vtt.rstrip().split("\n")[-2].endswith("--> 00:00:26.400")


def test_an_unreadable_duration_means_no_vtt_but_text_and_episode_are_published():
    feed_bucket = FeedBucket()
    feed.run(with_rewrite(), feed_bucket)
    assert sorted(feed_bucket.objects) == [f"dev/{LINK_ID}.mp3", f"dev/{LINK_ID}.txt"]
