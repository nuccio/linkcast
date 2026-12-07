"""The five step services and their mocks, with a fake bucket."""

import importlib

import pytest

from pipeline_fakes import LINK_ID, FakeBucket

STEPS = ["extraction", "translation", "audio", "mp3", "feed"]
REQUEST = f"dev/request/{LINK_ID}.txt"


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("MOCK_STEPS", "extraction,translation,audio,mp3,feed")
    monkeypatch.setenv("PIPELINE_BUCKET", "a-bucket")


def client(step, bucket):
    module = importlib.import_module(f"linkcast.pipeline.{step}")
    return module.create_app(bucket).test_client()


def call(http, input_name, attempt=1, link_id=LINK_ID):
    return http.post(
        "/", json={"link_id": link_id, "input": input_name, "attempt": attempt, "params": {}}
    )


def test_every_step_reads_its_input_and_writes_its_own_folder(env):
    bucket = FakeBucket({REQUEST: "https://example.com/a brief"})
    previous = REQUEST
    for step in STEPS:
        response = call(client(step, bucket), previous)
        assert response.status_code == 200
        assert response.get_json() == {"output": f"dev/{step}/{LINK_ID}.txt"}
        previous = response.get_json()["output"]
    lines = bucket.objects[f"dev/feed/{LINK_ID}.txt"].split("\n")
    assert len(lines) == 6
    assert lines[0] == "https://example.com/a brief"
    for line, step in zip(lines[1:], STEPS):
        assert line.startswith(f"{step} {LINK_ID} ") and line.endswith(" mock")
    assert set(bucket.objects) == {REQUEST} | {f"dev/{s}/{LINK_ID}.txt" for s in STEPS}


def test_a_retry_writes_the_same_name_again(env):
    bucket = FakeBucket({REQUEST: "https://example.com/a brief"})
    http = client("extraction", bucket)
    call(http, REQUEST)
    call(http, REQUEST, attempt=2)
    assert len(bucket.objects) == 2


def test_permanent_failure_at_every_attempt(env):
    url = "https://example.com/a?mock_fail=translation:permanent"
    bucket = FakeBucket({REQUEST: f"{url} brief"})
    http = client("translation", bucket)
    for attempt in (1, 2, 3):
        response = call(http, REQUEST, attempt)
        assert response.status_code == 422
        assert response.get_json() == {"error": "mock_fail permanent at translation"}
    assert f"dev/translation/{LINK_ID}.txt" not in bucket.objects
    # Another step ignores the instruction.
    assert call(client("audio", bucket), REQUEST).status_code == 200


def test_transient_failure_only_at_the_first_attempt(env):
    url = "https://example.com/a?mock_fail=audio:transient"
    bucket = FakeBucket({REQUEST: f"{url} brief"})
    http = client("audio", bucket)
    assert call(http, REQUEST, 1).status_code == 503
    assert call(http, REQUEST, 2).status_code == 200


@pytest.mark.parametrize(
    "body",
    [
        None,
        {"link_id": "x", "input": REQUEST, "attempt": 1},
        {"link_id": LINK_ID, "input": "prod/request/x.txt", "attempt": 1},
        {"link_id": LINK_ID, "input": "dev/../prod/x.txt", "attempt": 1},
        {"link_id": LINK_ID, "input": REQUEST, "attempt": "1"},
    ],
)
def test_malformed_calls_are_permanent_errors(env, body):
    http = client("mp3", FakeBucket({REQUEST: "u b"}))
    response = http.post("/", json=body)
    assert response.status_code in (400, 422)
    assert "error" in response.get_json()


def test_a_step_that_is_not_a_mock_answers_501(env, monkeypatch):
    monkeypatch.setenv("MOCK_STEPS", "extraction")
    from linkcast.pipeline.step import create_app

    http = create_app("feed", FakeBucket({REQUEST: "u b"})).test_client()
    assert call(http, REQUEST).status_code == 501


@pytest.mark.parametrize("missing", ["ENVIRONMENT", "MOCK_STEPS", "PIPELINE_BUCKET"])
def test_refuses_to_start_without_a_variable(env, monkeypatch, missing):
    monkeypatch.delenv(missing)
    with pytest.raises(RuntimeError, match=missing):
        importlib.import_module("linkcast.pipeline.extraction").create_app(FakeBucket())


def test_the_environment_is_the_root_folder(env, monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "prod")
    bucket = FakeBucket({"prod/request/" + LINK_ID + ".txt": "u b"})
    response = call(client("extraction", bucket), f"prod/request/{LINK_ID}.txt")
    assert response.get_json()["output"] == f"prod/extraction/{LINK_ID}.txt"
    assert call(client("extraction", bucket), REQUEST).status_code == 422


def test_a_missing_input_file_is_a_permanent_error(env):
    response = call(client("translation", FakeBucket()), REQUEST)
    assert response.status_code == 422
    assert response.get_json() == {"error": "the input file does not exist"}
