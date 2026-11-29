"""Fakes of the pipeline tests: a bucket with no network and no credentials."""

LINK_ID = "20261129-153012-k3f9qa"


class FakeBlob:
    def __init__(self, bucket, name):
        self.bucket, self.name = bucket, name

    def exists(self):
        return self.name in self.bucket.objects

    def download_as_text(self):
        return self.bucket.objects[self.name]

    def upload_from_string(self, data, content_type=None):
        self.bucket.objects[self.name] = data


class FakeBucket:
    def __init__(self, objects=None):
        self.objects = dict(objects or {})

    def blob(self, name):
        return FakeBlob(self, name)
