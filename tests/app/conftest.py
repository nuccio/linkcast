"""Shared fixtures of the service tests: a faked bucket, no network, no credentials.

The service dependencies are installed only by the service tests job. Where
they are missing (the repository checks job installs only pytest), these tests
are not collected.
"""

import importlib.util
import os
from datetime import datetime, timezone

import pytest

from helpers import AUDIO, TOKEN  # noqa: F401

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
COVER = PNG_SIGNATURE + b"cover-bytes"

# The entry function reads these at import and refuses to start without them.
os.environ.setdefault("ENVIRONMENT", "dev")
os.environ.setdefault("DAILY_EPISODE_LIMIT", "50")
# The entry function reads these too.
os.environ.setdefault("WORKFLOW", "projects/p/locations/l/workflows/linkcast-episode-dev")
os.environ.setdefault("DIGEST_MAX_ITEMS", "5")
os.environ.setdefault("BACKEND_ACCOUNT", "backend@test.invalid")

if importlib.util.find_spec("flask") is None:
    collect_ignore_glob = ["test_*.py"]

class FakeBlob:
    def __init__(self, name, data, created, size="auto", generation=1, metadata=None):
        self.name = name
        self.metadata = metadata
        self.data = data
        self.size = len(data) if size == "auto" else size
        self.time_created = created
        self.generation = generation
        self.downloads = []  # the options of every download

    def download_as_bytes(self, start=None, end=None, **options):
        self.downloads.append({"start": start, "end": end, **options})
        start = 0 if start is None else start
        end = len(self.data) - 1 if end is None else end
        return self.data[start : end + 1]


class FakeBucket:
    def __init__(self, blobs):
        self.blobs = {b.name: b for b in blobs}
        self.reads = []  # every call that reaches the bucket

    def list_blobs(self, prefix=""):
        self.reads.append(("list", prefix))
        return [b for n, b in sorted(self.blobs.items()) if n.startswith(prefix)]

    def get_blob(self, name):
        self.reads.append(("get", name))
        return self.blobs.get(name)


@pytest.fixture
def blobs():
    return [
        FakeBlob("dev/test-episode.mp3", AUDIO, datetime(2026, 11, 1, 10, 0, tzinfo=timezone.utc)),
        FakeBlob("dev/second.mp3", b"abc", datetime(2026, 11, 2, 10, 0, tzinfo=timezone.utc)),
        FakeBlob("dev/notes.txt", b"x", datetime(2026, 11, 3, tzinfo=timezone.utc)),
        FakeBlob("dev/linkcast-cover-v1.png", COVER, datetime(2026, 11, 3, tzinfo=timezone.utc)),
        FakeBlob("dev/big.png", PNG_SIGNATURE + b"\0" * (2 * 1024 * 1024), datetime(2026, 11, 3, tzinfo=timezone.utc)),
        FakeBlob("other/outside.png", COVER, datetime(2026, 11, 3, tzinfo=timezone.utc)),
        FakeBlob("other/outside.mp3", b"x", datetime(2026, 11, 3, tzinfo=timezone.utc)),
    ]


@pytest.fixture
def bucket(blobs):
    return FakeBucket(blobs)


@pytest.fixture
def database():
    """One user with TOKEN as their feed token, and the links of the two episodes."""
    from user_fakes import FakeFirestore, add_user

    store = FakeFirestore()
    add_user(store, "alice@example.com", feed_token=TOKEN)
    store.data["links"] = {
        name: {"environment": "dev", "user": "alice@example.com"}
        for name in ("test-episode", "second")
    }
    return store


@pytest.fixture
def client(bucket, database):
    from linkcast.app import Config, create_app
    from linkcast.storage import AudioStorage

    config = Config(audio_bucket="fake-bucket", audio_prefix="dev/", feed_title="LinkCast (dev)")
    app = create_app(config, AudioStorage(bucket, config.audio_prefix), database)
    return app.test_client()


@pytest.fixture
def fixed_sound(monkeypatch, tmp_path):
    """An opening sound of 2.4 s, so that the times of a test do not depend on the file in the package."""
    from linkcast.pipeline import episode

    path = tmp_path / "sound.mp3"
    path.write_bytes((b"\xff\xf3\x44\xc4" + b"s" * 92) * 100)
    monkeypatch.setattr(episode, "OPENING_SOUND", path)
