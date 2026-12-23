"""A writable fake of the feed bucket, with the welcome template."""

from datetime import datetime, timezone

from google.api_core import exceptions as google_exceptions

from conftest import FakeBlob, FakeBucket
from linkcast import welcome

NOW = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)
TITLE = "Welcome to the test"
PAGE = "https://page.example"


class Writable(FakeBlob):
    def __init__(self, bucket, name, data=b""):
        super().__init__(name, data, NOW)
        self.bucket, self.content_type = bucket, None

    def _store(self, data, content_type):
        self.bucket.fail_if(self.name)
        self.data, self.size, self.content_type = data, len(data), content_type
        self.bucket.blobs[self.name] = self
        self.bucket.writes.append(self.name)

    def upload_from_string(self, data, content_type):
        self._store(data.encode() if isinstance(data, str) else data, content_type)

    def rewrite(self, source, token=None):
        self._store(source.data, self.content_type)
        return None, self.size, self.size


class WelcomeBucket(FakeBucket):
    """``blobs`` may be shared with another fake; ``fail`` holds name endings that cannot be written."""

    def __init__(self, blobs=None):
        super().__init__([])
        self.blobs = {} if blobs is None else blobs
        self.writes, self.fail = [], set()

    def fail_if(self, name):
        if any(name.endswith(ending) for ending in self.fail):
            raise google_exceptions.ServiceUnavailable("secret.example")

    def blob(self, name):
        return Writable(self, name)


def add_template(bucket):
    for name, data, content_type, metadata in (
        (welcome.TEXT, b"Welcome to the test\nBody.\n", "text/plain; charset=utf-8", None),
        (welcome.VTT, b"WEBVTT\n", "text/vtt; charset=utf-8", None),
        (welcome.MP3, b"mp3-welcome", "audio/mpeg", {"title": TITLE, "duration": "61"}),
    ):
        blob = bucket.blob(name)
        blob.metadata = metadata
        blob.upload_from_string(data, content_type)
    bucket.writes.clear()
    return bucket
