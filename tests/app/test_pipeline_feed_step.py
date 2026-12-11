"""The feed step: the episode is copied to the prefix the feed service lists."""

from datetime import datetime, timezone

import pytest
from google.api_core import exceptions as google_exceptions

from linkcast.pipeline import feed
from linkcast.pipeline.step import StepContext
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
    assert feed_bucket.metadata[f"dev/{LINK_ID}.mp3"] == {"title": "The Title"}
