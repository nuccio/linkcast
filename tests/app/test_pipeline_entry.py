"""The entry function: 202 with the execution id, 400 for each malformed case, 503."""

import importlib
import json

import pytest

from linkcast.pipeline.entry import main as entry_main

WORKFLOW = "projects/p/locations/l/workflows/linkcast-episode-dev"
GOOD = {"url": "https://example.com/article?a=1", "brief": "Read this"}


@pytest.fixture
def started(monkeypatch):
    calls = []

    def fake(workflow, argument):
        calls.append((workflow, argument))
        return "exec-123"

    monkeypatch.setattr(entry_main, "start_execution", fake)
    return calls


def post(body, path="/links", method="POST"):
    return entry_main.handle(method, path, body, WORKFLOW)


def test_well_formed_request_starts_one_execution(started):
    assert post(GOOD) == ({"execution": "exec-123"}, 202)
    assert started == [(WORKFLOW, GOOD)]


def test_duplicate_looking_links_are_accepted_too(started):
    assert post(GOOD)[1] == 202 and post(GOOD)[1] == 202


@pytest.mark.parametrize(
    "body",
    [
        None,
        "text",
        [],
        {},
        {"brief": "x"},
        {"url": "https://example.com"},
        {"url": "https://example.com", "brief": "   "},
        {"url": "https://example.com", "brief": 3},
        {"url": 3, "brief": "x"},
        {"url": "ftp://example.com/a", "brief": "x"},
        {"url": "javascript:alert(1)", "brief": "x"},
        {"url": "not a url", "brief": "x"},
        {"url": "https://example.com/a b", "brief": "x"},
        {"url": "https://", "brief": "x"},
    ],
)
def test_malformed_requests_are_400_and_start_nothing(started, body):
    answer, status = post(body)
    assert status == 400 and "error" in answer
    assert started == []


@pytest.mark.parametrize("path,method", [("/other", "POST"), ("/links", "GET")])
def test_other_routes_are_400(started, path, method):
    assert post(GOOD, path, method)[1] == 400
    assert started == []


def test_execution_that_cannot_start_is_503(monkeypatch):
    def broken(workflow, argument):
        raise RuntimeError("quota")

    monkeypatch.setattr(entry_main, "start_execution", broken)
    answer, status = post(GOOD)
    assert status == 503
    assert "quota" not in json.dumps(answer)


def test_the_function_reads_the_workflow_from_the_environment(started, monkeypatch):
    monkeypatch.setenv("WORKFLOW", WORKFLOW)
    from flask import Flask

    app = Flask("t")
    with app.test_request_context("/links", method="POST", json=GOOD):
        from flask import request

        result = entry_main.entry(request)
    assert result == ({"execution": "exec-123"}, 202)
    assert started[0][0] == WORKFLOW
