"""The real path of the step contract, with a fake bucket and a fake run function."""

import pytest
from google.api_core.exceptions import PermissionDenied, ServiceUnavailable

from linkcast.pipeline.step import StepError, api_error, create_app
from pipeline_fakes import LINK_ID, FakeBucket

REQUEST = f"dev/request/{LINK_ID}.txt"


@pytest.fixture(autouse=True)
def env(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("MOCK_STEPS", "")
    monkeypatch.setenv("PIPELINE_BUCKET", "a-bucket")


def call(http):
    return http.post(
        "/", json={"link_id": LINK_ID, "input": REQUEST, "attempt": 1, "params": {}}
    )


def test_real_step_writes_its_output_with_its_extension():
    bucket = FakeBucket({REQUEST: "https://e.com/a brief"})
    app = create_app("rewrite", bucket, run=lambda ctx: b"abc", extension="mp3")
    response = call(app.test_client())
    assert response.status_code == 200
    assert response.get_json() == {"output": f"dev/rewrite/{LINK_ID}.mp3"}
    assert bucket.objects[f"dev/rewrite/{LINK_ID}.mp3"] == b"abc"


def test_real_step_gets_url_and_brief_from_the_request_file():
    seen = []
    bucket = FakeBucket({REQUEST: "https://e.com/a my brief here"})

    def run(ctx):
        seen.append(ctx)
        return b"x"

    call(create_app("rewrite", bucket, run=run).test_client())
    assert seen[0].url == "https://e.com/a"
    assert seen[0].brief == "my brief here"
    assert seen[0].link_id == LINK_ID
    assert seen[0].environment == "dev"


def test_existing_output_is_returned_without_running():
    output = f"dev/rewrite/{LINK_ID}.txt"
    bucket = FakeBucket({REQUEST: "https://e.com/a b", output: b"done"})
    calls = []
    app = create_app("rewrite", bucket, run=lambda ctx: calls.append(1) or b"new")
    response = call(app.test_client())
    assert response.status_code == 200
    assert response.get_json() == {"output": output}
    assert calls == []
    assert bucket.objects[output] == b"done"


def test_step_error_becomes_the_answer():
    bucket = FakeBucket({REQUEST: "https://e.com/a b"})

    def run(ctx):
        raise StepError(422, "too short: 3 words")

    response = call(create_app("rewrite", bucket, run=run).test_client())
    assert response.status_code == 422
    assert response.get_json() == {"error": "too short: 3 words"}
    assert set(bucket.objects) == {REQUEST}


def test_api_error_maps_transient_and_permanent():
    assert api_error(ServiceUnavailable("x"), "rewrite").status == 503
    error = api_error(PermissionDenied("x"), "rewrite")
    assert error.status == 422
    assert error.reason == "rewrite failed: PermissionDenied"


def test_step_without_real_function_still_answers_501():
    bucket = FakeBucket({REQUEST: "https://e.com/a b"})
    response = call(create_app("rewrite", bucket).test_client())
    assert response.status_code == 501


def test_connect_timeout_of_a_download_is_transient():
    import httpx

    assert api_error(httpx.ConnectTimeout("x"), "download").status == 503


def test_the_output_is_written_only_if_it_does_not_exist():
    seen = []

    class Blob:
        def __init__(self, bucket, name):
            self.bucket, self.name = bucket, name

        def exists(self):
            return self.name in self.bucket.objects

        def download_as_bytes(self):
            return self.bucket.objects[self.name]

        def upload_from_string(self, data, content_type=None, if_generation_match=None):
            seen.append((self.name, if_generation_match))
            self.bucket.objects[self.name] = data

    class Bucket(FakeBucket):
        def blob(self, name):
            return Blob(self, name)

    bucket = Bucket({REQUEST: b"https://e.com/a b"})
    call(create_app("rewrite", bucket, run=lambda ctx: b"mine").test_client())
    assert seen == [(f"dev/rewrite/{LINK_ID}.txt", 0)]


def test_when_another_attempt_wrote_the_output_first_the_answer_names_it_and_has_no_metadata():
    output = f"dev/rewrite/{LINK_ID}.txt"
    bucket = FakeBucket({REQUEST: "https://e.com/a b"})

    def run(ctx):
        bucket.objects[output] = b"other attempt"  # it finishes while this one is working
        ctx.metadata["rewrite_words"] = 1
        return b"mine"

    response = call(create_app("rewrite", bucket, run=run).test_client())
    assert response.status_code == 200 and response.get_json() == {"output": output}
    assert bucket.objects[output] == b"other attempt"


def read_context(bucket):
    from linkcast.pipeline.step import StepContext

    return StepContext(LINK_ID, "dev", bucket, "dev/input.txt", "https://example.com/a", "")


def test_read_text_returns_the_decoded_text():
    ctx = read_context(FakeBucket({"dev/a.txt": "naïve\nline"}))
    assert ctx.read_text("dev/a.txt", "a file") == "naïve\nline"


def test_read_text_replaces_bytes_that_are_not_utf8():
    ctx = read_context(FakeBucket({"dev/a.txt": b"ok \xff end"}))
    assert ctx.read_text("dev/a.txt", "a file") == "ok \ufffd end"


def test_read_text_returns_none_for_a_missing_object():
    assert read_context(FakeBucket()).read_text("dev/a.txt", "a file") is None


@pytest.mark.parametrize(
    ("error", "status", "reason"),
    [
        (ServiceUnavailable("x"), 503, "a file unavailable"),
        (PermissionDenied("x"), 422, "a file failed: PermissionDenied"),
    ],
)
def test_read_text_maps_a_storage_error_to_api_error(error, status, reason):
    class BrokenBucket(FakeBucket):
        def blob(self, name):
            blob = super().blob(name)

            def fail():
                raise error

            blob.exists = fail
            return blob

    with pytest.raises(StepError) as raised:
        read_context(BrokenBucket()).read_text("dev/a.txt", "a file")
    assert (raised.value.status, raised.value.reason) == (status, reason)
