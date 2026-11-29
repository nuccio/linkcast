"""The entry function: 202 with the execution id, 400, the daily limit (429) and 503."""

import importlib
import json
from datetime import datetime, timezone

import pytest

from linkcast.pipeline.entry import main as entry_main

WORKFLOW = "projects/p/locations/l/workflows/linkcast-episode-dev"
GOOD = {"url": "https://example.com/article?a=1", "brief": "Read this"}
NOON = datetime(2026, 11, 29, 11, 0, tzinfo=timezone.utc)


@pytest.fixture
def started(monkeypatch):
    calls = []

    def fake(workflow, argument):
        calls.append((workflow, argument))
        return "exec-123"

    monkeypatch.setattr(entry_main, "start_execution", fake)
    return calls


@pytest.fixture
def counters(monkeypatch):
    """A faked Firestore counter: document id -> count, with the real rule."""
    counts = {}

    def fake(document, limit):
        if counts.get(document, 0) >= limit:
            return False
        counts[document] = counts.get(document, 0) + 1
        return True

    monkeypatch.setattr(entry_main, "count_link", fake)
    return counts


def post(body, path="/links", method="POST", environment="dev", limit=50, now=NOON):
    return entry_main.handle(method, path, body, WORKFLOW, environment, limit, now)


def test_well_formed_request_starts_one_execution(started, counters):
    assert post(GOOD) == ({"execution": "exec-123"}, 202)
    assert started == [(WORKFLOW, GOOD)]
    assert counters == {"dev-2026-11-29": 1}


def test_duplicate_looking_links_are_accepted_too(started, counters):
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
def test_malformed_requests_are_400_start_nothing_and_do_not_count(started, counters, body):
    answer, status = post(body)
    assert status == 400 and "error" in answer
    assert started == []
    assert counters == {}


@pytest.mark.parametrize("path,method", [("/other", "POST"), ("/links", "GET")])
def test_other_routes_are_400(started, counters, path, method):
    assert post(GOOD, path, method)[1] == 400
    assert started == [] and counters == {}


def test_the_link_that_reaches_the_limit_is_accepted_and_the_next_is_429(started, counters):
    for _ in range(50):
        assert post(GOOD)[1] == 202
    answer, status = post(GOOD)
    assert status == 429
    assert answer == {"error": "daily limit of 50 links reached"}
    assert len(started) == 50


def test_the_error_names_the_limit_of_the_environment(started, counters):
    for _ in range(20):
        assert post(GOOD, environment="prod", limit=20)[1] == 202
    assert post(GOOD, environment="prod", limit=20) == (
        {"error": "daily limit of 20 links reached"},
        429,
    )


def test_the_counter_restarts_the_next_day(started, counters):
    for _ in range(50):
        post(GOOD)
    assert post(GOOD)[1] == 429
    tomorrow = datetime(2026, 11, 30, 11, 0, tzinfo=timezone.utc)
    assert post(GOOD, now=tomorrow)[1] == 202
    assert counters == {"dev-2026-11-29": 50, "dev-2026-11-30": 1}


def test_dev_and_prod_count_apart(started, counters):
    for _ in range(50):
        post(GOOD)
    assert post(GOOD)[1] == 429
    assert post(GOOD, environment="prod", limit=20)[1] == 202
    assert counters == {"dev-2026-11-29": 50, "prod-2026-11-29": 1}


def test_the_day_is_the_calendar_day_in_rome():
    # 23:30 UTC on 29 November is already 30 November in Rome (UTC+1).
    late = datetime(2026, 11, 29, 23, 30, tzinfo=timezone.utc)
    assert entry_main.counter_id("dev", late) == "dev-2026-11-30"
    # 22:30 UTC on 30 June is already 1 July in Rome (UTC+2, summer time).
    summer = datetime(2026, 6, 30, 22, 30, tzinfo=timezone.utc)
    assert entry_main.counter_id("prod", summer) == "prod-2026-07-01"
    assert entry_main.counter_id("dev", NOON) == "dev-2026-11-29"


def test_a_link_whose_execution_cannot_start_stays_counted(monkeypatch, counters):
    def broken(workflow, argument):
        raise RuntimeError("quota")

    monkeypatch.setattr(entry_main, "start_execution", broken)
    answer, status = post(GOOD)
    assert status == 503
    assert "quota" not in json.dumps(answer)
    assert counters == {"dev-2026-11-29": 1}


def test_a_counter_that_cannot_be_read_is_503_and_starts_nothing(monkeypatch, started):
    def broken(document, limit):
        raise RuntimeError("firestore down")

    monkeypatch.setattr(entry_main, "count_link", broken)
    answer, status = post(GOOD)
    assert status == 503
    assert "firestore" not in json.dumps(answer)
    assert started == []


class FakeSnapshot:
    def __init__(self, data):
        self.exists = data is not None
        self._data = data or {}

    def get(self, field):
        return self._data[field]


class FakeRef:
    def __init__(self, data=None):
        self.data = data
        self.reads = []

    def get(self, transaction=None):
        self.reads.append(transaction)
        return FakeSnapshot(self.data)


class FakeTransaction:
    def __init__(self):
        self.writes = []

    def set(self, ref, data):
        self.writes.append((ref, data))


def test_take_slot_creates_the_counter_of_a_new_day():
    ref, transaction = FakeRef(), FakeTransaction()
    assert entry_main.take_slot(transaction, ref, 50) is True
    assert ref.reads == [transaction]
    assert len(transaction.writes) == 1
    written = transaction.writes[0]
    assert written[0] is ref and written[1]["count"] == 1 and written[1]["limit"] == 50


def test_take_slot_increments_below_the_limit():
    ref, transaction = FakeRef({"count": 49}), FakeTransaction()
    assert entry_main.take_slot(transaction, ref, 50) is True
    assert transaction.writes[0][1]["count"] == 50


@pytest.mark.parametrize("count", [50, 51])
def test_take_slot_at_or_over_the_limit_refuses_and_writes_nothing(count):
    ref, transaction = FakeRef({"count": count}), FakeTransaction()
    assert entry_main.take_slot(transaction, ref, 50) is False
    assert transaction.writes == []


def test_settings_read_the_environment_and_the_limit():
    assert entry_main.settings({"ENVIRONMENT": "dev", "DAILY_EPISODE_LIMIT": "50"}) == ("dev", 50)
    assert entry_main.settings({"ENVIRONMENT": "prod", "DAILY_EPISODE_LIMIT": "20"}) == ("prod", 20)


@pytest.mark.parametrize(
    "environ",
    [
        {},
        {"ENVIRONMENT": "dev"},
        {"DAILY_EPISODE_LIMIT": "50"},
        {"ENVIRONMENT": "dev", "DAILY_EPISODE_LIMIT": ""},
        {"ENVIRONMENT": "dev", "DAILY_EPISODE_LIMIT": "0"},
        {"ENVIRONMENT": "dev", "DAILY_EPISODE_LIMIT": "-5"},
        {"ENVIRONMENT": "dev", "DAILY_EPISODE_LIMIT": "fifty"},
        {"ENVIRONMENT": "dev", "DAILY_EPISODE_LIMIT": "5.0"},
        {"ENVIRONMENT": "test", "DAILY_EPISODE_LIMIT": "50"},
    ],
)
def test_settings_refuse_a_missing_or_invalid_value(environ):
    with pytest.raises(RuntimeError):
        entry_main.settings(environ)


def test_the_function_refuses_to_start_without_the_limit(monkeypatch):
    monkeypatch.delenv("DAILY_EPISODE_LIMIT")
    try:
        with pytest.raises(RuntimeError):
            importlib.reload(entry_main)
    finally:
        monkeypatch.undo()
        importlib.reload(entry_main)


def test_the_function_reads_its_settings_from_the_environment(started, counters, monkeypatch):
    monkeypatch.setenv("WORKFLOW", WORKFLOW)
    from flask import Flask

    app = Flask("t")
    with app.test_request_context("/links", method="POST", json=GOOD):
        from flask import request

        result = entry_main.entry(request)
    assert result == ({"execution": "exec-123"}, 202)
    assert started[0][0] == WORKFLOW
    assert list(counters) == [entry_main.counter_id("dev", datetime.now(timezone.utc))]


def test_count_link_runs_take_slot_in_a_transaction_on_the_counter(monkeypatch):
    # google-cloud-firestore is deployed with the function but is not a test
    # dependency: a fake module stands in for it, to check the wiring.
    import sys
    import types

    ref = FakeRef({"count": 3})
    transaction = FakeTransaction()
    seen = {}

    class FakeCollection:
        def document(self, name):
            seen["document"] = name
            return ref

    class FakeClient:
        def collection(self, name):
            seen["collection"] = name
            return FakeCollection()

        def transaction(self):
            return transaction

    def transactional(function):
        seen["wrapped"] = function
        return function

    fake = types.ModuleType("google.cloud.firestore")
    fake.Client = FakeClient
    fake.transactional = transactional
    monkeypatch.setitem(sys.modules, "google.cloud.firestore", fake)
    import google.cloud

    monkeypatch.setattr(google.cloud, "firestore", fake, raising=False)

    assert entry_main.count_link("dev-2026-11-29", 50) is True
    assert seen == {
        "collection": "daily_limits",
        "document": "dev-2026-11-29",
        "wrapped": entry_main.take_slot,
    }
    assert transaction.writes[0][1]["count"] == 4
