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

    def upload_from_string(self, data, content_type=None):
        if self.bucket.error is not None:
            raise self.bucket.error
        self.bucket.objects[self.name] = data
        self.bucket.content_types[self.name] = content_type
        self.size = len(data)
        self.time_created = datetime(2026, 12, 7, tzinfo=timezone.utc)


class FeedBucket:
    """A feed bucket that records uploads and lists them like the real one."""

    def __init__(self, error=None):
        self.objects, self.content_types, self.error = {}, {}, error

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
                },
            )()
            for n, d in sorted(self.objects.items())
            if n.startswith(prefix)
        ]


def context():
    bucket = FakeBucket({f"dev/mp3/{LINK_ID}.mp3": MP3})
    return StepContext(LINK_ID, "dev", bucket, f"dev/mp3/{LINK_ID}.mp3", "https://x.example/a", "")


def test_episode_is_copied_to_the_feed_prefix():
    feed_bucket = FeedBucket()
    out = feed.run(context(), feed_bucket, "test")
    assert feed_bucket.objects == {f"test/{LINK_ID}.mp3": MP3}
    assert feed_bucket.content_types[f"test/{LINK_ID}.mp3"] == "audio/mpeg"
    assert out == f"test/{LINK_ID}.mp3".encode("utf-8")


def test_published_name_is_listed_by_the_feed_service():
    feed_bucket = FeedBucket()
    feed.run(context(), feed_bucket, "test")
    episodes = AudioStorage(feed_bucket, "test/").list_episodes()
    assert [e.name for e in episodes] == [LINK_ID]


def test_storage_failure_is_a_step_error():
    with pytest.raises(feed.StepError) as error:
        feed.run(context(), FeedBucket(google_exceptions.ServiceUnavailable("x")), "test")
    assert error.value.status == 503


def test_feed_prefix_with_a_slash_is_refused(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("MOCK_STEPS", "")
    monkeypatch.setenv("PIPELINE_BUCKET", "b")
    monkeypatch.setenv("FEED_BUCKET", "f")
    monkeypatch.setenv("FEED_PREFIX", "test/")
    with pytest.raises(RuntimeError, match="FEED_PREFIX"):
        feed.create_app(FakeBucket(), FeedBucket())


def test_real_feed_requires_its_variables(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("MOCK_STEPS", "")
    monkeypatch.setenv("PIPELINE_BUCKET", "b")
    monkeypatch.delenv("FEED_BUCKET", raising=False)
    monkeypatch.delenv("FEED_PREFIX", raising=False)
    with pytest.raises(RuntimeError, match="FEED_BUCKET"):
        feed.create_app(FakeBucket())


def test_real_step_publishes_through_the_app(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("MOCK_STEPS", "")
    monkeypatch.setenv("PIPELINE_BUCKET", "b")
    monkeypatch.setenv("FEED_BUCKET", "f")
    monkeypatch.setenv("FEED_PREFIX", "test")
    bucket = FakeBucket(
        {f"dev/mp3/{LINK_ID}.mp3": MP3, f"dev/request/{LINK_ID}.txt": "https://x.example/a"}
    )
    feed_bucket = FeedBucket()
    app = feed.create_app(bucket, feed_bucket)
    response = app.test_client().post(
        "/", json={"link_id": LINK_ID, "input": f"dev/mp3/{LINK_ID}.mp3", "attempt": 1}
    )
    assert response.status_code == 200
    assert response.get_json() == {"output": f"dev/feed/{LINK_ID}.txt"}
    assert f"test/{LINK_ID}.mp3" in feed_bucket.objects
