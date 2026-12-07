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
    app = create_app("translation", bucket, run=lambda ctx: b"abc", extension="mp3")
    response = call(app.test_client())
    assert response.status_code == 200
    assert response.get_json() == {"output": f"dev/translation/{LINK_ID}.mp3"}
    assert bucket.objects[f"dev/translation/{LINK_ID}.mp3"] == b"abc"


def test_real_step_gets_url_and_brief_from_the_request_file():
    seen = []
    bucket = FakeBucket({REQUEST: "https://e.com/a my brief here"})

    def run(ctx):
        seen.append(ctx)
        return b"x"

    call(create_app("translation", bucket, run=run).test_client())
    assert seen[0].url == "https://e.com/a"
    assert seen[0].brief == "my brief here"
    assert seen[0].link_id == LINK_ID
    assert seen[0].environment == "dev"


def test_existing_output_is_returned_without_running():
    output = f"dev/translation/{LINK_ID}.txt"
    bucket = FakeBucket({REQUEST: "https://e.com/a b", output: b"done"})
    calls = []
    app = create_app("translation", bucket, run=lambda ctx: calls.append(1) or b"new")
    response = call(app.test_client())
    assert response.status_code == 200
    assert response.get_json() == {"output": output}
    assert calls == []
    assert bucket.objects[output] == b"done"


def test_step_error_becomes_the_answer():
    bucket = FakeBucket({REQUEST: "https://e.com/a b"})

    def run(ctx):
        raise StepError(422, "too short: 3 words")

    response = call(create_app("translation", bucket, run=run).test_client())
    assert response.status_code == 422
    assert response.get_json() == {"error": "too short: 3 words"}
    assert set(bucket.objects) == {REQUEST}


def test_api_error_maps_transient_and_permanent():
    assert api_error(ServiceUnavailable("x"), "translation").status == 503
    error = api_error(PermissionDenied("x"), "translation")
    assert error.status == 422
    assert error.reason == "translation failed: PermissionDenied"


def test_step_without_real_function_still_answers_501():
    bucket = FakeBucket({REQUEST: "https://e.com/a b"})
    response = call(create_app("translation", bucket).test_client())
    assert response.status_code == 501


def test_connect_timeout_of_a_download_is_transient():
    import httpx

    assert api_error(httpx.ConnectTimeout("x"), "download").status == 503
