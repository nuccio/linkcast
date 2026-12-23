"""The entry function: 401 without the token, 202 with the execution id, 400, the daily limit (429) and 503."""

import importlib
import json
import logging
from datetime import datetime, timezone

import pytest

from linkcast.pipeline.entry import main as entry_main
from linkcast.pipeline.entry import users
from identity_fakes import keys, keys_of_the_session  # noqa: F401
from user_fakes import FakeFirestore, add_user

WORKFLOW = "projects/p/locations/l/workflows/linkcast-episode-dev"
GOOD = {"url": "https://example.com/article?a=1", "brief": "Read this"}
NOON = datetime(2026, 11, 29, 11, 0, tzinfo=timezone.utc)
RETRY_ID = "20261222-190512-k3f9qa"
SECRET = "test-secret-value"
BEARER = f"Bearer {SECRET}"
ALICE, BOB = "alice@example.com", "bob@example.com"
UID = users.user_id("dev", ALICE)
BOB_UID = users.user_id("dev", BOB)
DAY = f"{UID}-2026-11-29"
ARGUMENT = {**GOOD, "user_id": UID}


@pytest.fixture(autouse=True)
def store(monkeypatch):
    """Alice (own and service tokens) and Bob in both environments, and the links of the retry."""
    store = FakeFirestore()
    for env in ("dev", "prod"):
        add_user(store, ALICE, env, sending_token="alice-own", service_sending_token=SECRET)
        add_user(store, BOB, env, sending_token="bob-own")
    store.data["links"] = {
        RETRY_ID: {"environment": "dev", "user": ALICE},
        "20261222-190512-bobbob": {"environment": "dev", "user": BOB},
        "20261222-190512-nouser": {"environment": "dev"},
        "20261222-190512-proddd": {"environment": "prod", "user": ALICE},
    }
    # The client is faked, so find_user and read_link of the entry run as they are.
    monkeypatch.setattr("google.cloud.firestore.Client", lambda: store)
    return store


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


def post(
    body,
    path="/links",
    method="POST",
    environment="dev",
    limit=50,
    now=NOON,
    authorization=BEARER,
):
    return entry_main.handle(method, path, body, WORKFLOW, environment, limit, now, authorization)


def test_well_formed_request_starts_one_execution(started, counters):
    assert post(GOOD) == ({"execution": "exec-123"}, 202)
    assert started == [(WORKFLOW, ARGUMENT)]
    assert counters == {DAY: 1}


@pytest.mark.parametrize("extra", [{}, {"brief": ""}, {"brief": "   "}])
def test_the_brief_is_optional(started, counters, extra):
    body = {"url": "https://example.com/a", **extra}
    assert post(body)[1] == 202
    assert started == [(WORKFLOW, {"url": "https://example.com/a", "brief": extra.get("brief", ""), "user_id": UID})]
    assert counters == {DAY: 1}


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
        {"url": "https://example.com", "brief": 3},
        {"url": "https://example.com", "brief": None},
        {"url": "https://example.com", "brief": ["x"]},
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
    assert counters == {DAY: 50, f"{UID}-2026-11-30": 1}


def test_dev_and_prod_count_apart(started, counters):
    for _ in range(50):
        post(GOOD)
    assert post(GOOD)[1] == 429
    assert post(GOOD, environment="prod", limit=20)[1] == 202
    assert counters == {DAY: 50, f"{users.user_id('prod', ALICE)}-2026-11-29": 1}


def test_the_day_is_the_calendar_day_in_rome():
    # 23:30 UTC on 29 November is already 30 November in Rome (UTC+1).
    late = datetime(2026, 11, 29, 23, 30, tzinfo=timezone.utc)
    assert entry_main.counter_id(UID, late) == f"{UID}-2026-11-30"
    # 22:30 UTC on 30 June is already 1 July in Rome (UTC+2, summer time).
    summer = datetime(2026, 6, 30, 22, 30, tzinfo=timezone.utc)
    assert entry_main.counter_id("prod-x", summer) == "prod-x-2026-07-01"
    assert entry_main.counter_id(UID, NOON) == DAY
    assert DAY.startswith("dev-")


def test_a_link_whose_execution_cannot_start_stays_counted(monkeypatch, counters):
    def broken(workflow, argument):
        raise RuntimeError("quota")

    monkeypatch.setattr(entry_main, "start_execution", broken)
    answer, status = post(GOOD)
    assert status == 503
    assert "quota" not in json.dumps(answer)
    assert counters == {DAY: 1}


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
    headers = {"Authorization": BEARER}
    with app.test_request_context("/links", method="POST", json=GOOD, headers=headers):
        from flask import request

        result = entry_main.entry(request)
    assert result == ({"execution": "exec-123"}, 202)
    assert started[0][0] == WORKFLOW
    assert list(counters) == [entry_main.counter_id(UID, datetime.now(timezone.utc))]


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


UNAUTHORIZED = ({"error": "unauthorized"}, 401)


@pytest.mark.parametrize(
    "authorization",
    [
        None,
        "",
        "Bearer",
        "Bearer ",
        f"Basic {SECRET}",
        SECRET,
        "Bearer wrong-secret",
        f"Bearer {SECRET}x",
        f"Bearer  {SECRET}",
        f"bearer {SECRET}",
        "Bearer \u2603-\u00fc",
    ],
)
def test_a_missing_or_wrong_token_is_401_and_starts_nothing(started, counters, authorization):
    assert post(GOOD, authorization=authorization) == UNAUTHORIZED
    assert started == [] and counters == {}


@pytest.mark.parametrize(
    "kwargs",
    [
        {"body": None},
        {"body": {}},
        {"body": GOOD, "path": "/other"},
        {"body": GOOD, "method": "GET"},
    ],
)
def test_the_token_is_checked_before_the_request(started, counters, kwargs):
    assert post(authorization=None, **kwargs) == UNAUTHORIZED
    assert started == [] and counters == {}


def test_the_right_token_with_a_malformed_body_is_400_and_not_counted(started, counters):
    assert post({}, authorization=BEARER)[1] == 400
    assert counters == {}


def test_the_right_token_is_not_enough_over_the_limit(started, counters):
    for _ in range(50):
        post(GOOD)
    assert post(GOOD)[1] == 429


def test_the_token_never_reaches_a_log_or_an_answer(started, counters, caplog):
    caplog.set_level(logging.DEBUG)
    answer, status = post(GOOD, authorization="Bearer wrong-secret")
    assert status == 401
    assert "wrong-secret" not in json.dumps(answer) + caplog.text
    assert SECRET not in json.dumps(answer) + caplog.text


def test_a_call_without_the_header_through_the_function_is_401(started, counters, monkeypatch):
    monkeypatch.setenv("WORKFLOW", WORKFLOW)
    from flask import Flask, request

    with Flask("t").test_request_context("/links", method="POST", json=GOOD):
        assert entry_main.entry(request) == UNAUTHORIZED
    assert started == [] and counters == {}


# -------------------------------------------- retry of a failed link (#15)

RETRY = {"link_id": RETRY_ID, "update_time": "2026-12-22T18:05:12.123456Z"}


def test_a_retry_counts_and_starts_the_workflow_with_the_two_fields(started, counters):
    assert post({**RETRY, "url": "https://ignored.example"}, "/retry") == ({"execution": "exec-123"}, 202)
    assert started == [(WORKFLOW, RETRY)]
    assert counters == {DAY: 1}


def test_a_retry_without_the_token_is_401_before_anything(started, counters):
    assert post(RETRY, "/retry", authorization="Bearer wrong")[1] == 401
    assert started == [] and counters == {}


@pytest.mark.parametrize(
    "body",
    [
        None,
        {},
        {**RETRY, "link_id": "x"},
        {**RETRY, "link_id": RETRY["link_id"] + "/x"},
        {**RETRY, "link_id": 3},
        {**RETRY, "update_time": "yesterday"},
        {**RETRY, "update_time": None},
    ],
)
def test_a_malformed_retry_is_400_and_does_not_count(started, counters, body):
    assert post(body, "/retry")[1] == 400
    assert started == [] and counters == {}


def test_a_retry_over_the_limit_is_429_and_starts_nothing(started, counters):
    assert post(GOOD, limit=1)[1] == 202
    assert post(RETRY, "/retry", limit=1) == ({"error": "daily limit of 1 links reached"}, 429)
    assert len(started) == 1


# -------------------------------------------- users (#260)


@pytest.mark.parametrize("token", ["alice-own", SECRET])
def test_the_own_and_the_service_token_send_as_the_same_user(started, counters, token):
    assert post(GOOD, authorization=f"Bearer {token}")[1] == 202
    assert started == [(WORKFLOW, ARGUMENT)] and counters == {DAY: 1}


def test_each_user_has_their_own_counter_and_argument(started, counters):
    assert post(GOOD, limit=1)[1] == 202
    assert post(GOOD, limit=1)[1] == 429
    assert post(GOOD, limit=1, authorization="Bearer bob-own")[1] == 202
    assert [a["user_id"] for _, a in started] == [UID, BOB_UID]


def test_a_user_in_the_body_is_ignored(started, counters):
    assert post({**GOOD, "user": BOB, "user_id": BOB_UID, "daily_limit": 999}, limit=1)[1] == 202
    assert started == [(WORKFLOW, ARGUMENT)]
    assert post({**GOOD, "daily_limit": 999}, limit=1)[1] == 429


def test_the_limit_of_the_user_applies_at_once_and_to_the_429(store, started, counters):
    assert post(GOOD, limit=1)[1] == 202 and post(GOOD, limit=1)[1] == 429
    store.data["users"][UID]["daily_limit"] = 3
    assert post(GOOD, limit=1)[1] == 202 and post(GOOD, limit=1)[1] == 202
    assert post(GOOD, limit=1) == ({"error": "daily limit of 3 links reached"}, 429)
    # A limit below today's count stops new links and touches nothing accepted.
    store.data["users"][UID]["daily_limit"] = 2
    assert post(GOOD, limit=1)[1] == 429 and len(started) == 3
    del store.data["users"][UID]["daily_limit"]
    assert post(GOOD, limit=50)[1] == 202


def test_an_unknown_or_revoked_token_is_401(store, started, counters):
    assert post(GOOD, authorization="Bearer nope") == UNAUTHORIZED
    store.data["users"][UID]["state"] = "revoked"
    assert post(GOOD) == UNAUTHORIZED
    assert started == [] and counters == {}


@pytest.mark.parametrize("link_id", ["20261222-190512-bobbob", "20261222-190512-nouser", "20261222-190512-proddd", "20261222-190512-gone00"])
def test_a_retry_of_another_link_is_404_and_not_counted(started, counters, link_id):
    assert post({**RETRY, "link_id": link_id}, "/retry") == ({"error": "link not found"}, 404)
    assert started == [] and counters == {}


def test_a_retry_of_the_link_of_bob_by_bob(started, counters):
    assert post({**RETRY, "link_id": "20261222-190512-bobbob"}, "/retry", authorization="Bearer bob-own")[1] == 202


@pytest.mark.parametrize("path, body", [("/links", GOOD), ("/retry", RETRY)])
def test_firestore_down_is_503_and_counts_and_starts_nothing(store, started, counters, path, body):
    store.down = True
    assert post(body, path) == ({"error": "could not check the token"}, 503)
    assert started == [] and counters == {}


def test_a_link_that_cannot_be_read_is_503(store, monkeypatch, started, counters):
    collection = store.collection

    def broken(name):
        if name == "links":
            raise RuntimeError("secret detail")
        return collection(name)

    monkeypatch.setattr(store, "collection", broken)
    assert post(RETRY, "/retry") == ({"error": "could not check the token"}, 503)
    assert started == [] and counters == {}


def test_no_address_and_no_token_in_a_log_of_any_route(store, started, counters, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    post(GOOD, limit=1)
    post(GOOD, limit=1)
    post(RETRY, "/retry", limit=1)
    post(GOOD, authorization="Bearer alice-own-wrong")
    store.data["users"][UID]["daily_limit"] = "lots"
    post(GOOD)
    store.down = True
    post(GOOD, authorization="Bearer alice-own")

    def broken(workflow, argument):
        raise RuntimeError(f"{ALICE} {SECRET}")

    store.down = False
    monkeypatch.setattr(entry_main, "start_execution", broken)
    post(GOOD, limit=99, authorization="Bearer bob-own")
    for forbidden in (ALICE, BOB, SECRET, "alice-own", "bob-own", UID, BOB_UID):
        assert forbidden not in caplog.text, forbidden


# -------------------------------------------- the backend of the page (#262)

BACKEND = "backend@test.invalid"
AUDIENCE = "linkcast-entry-dev"


def from_backend(token, body, path="/links", environment="dev", limit=50, authorization=None):
    return entry_main.handle(
        "POST", path, body, WORKFLOW, environment, limit, NOON, authorization, backend_token=token
    )


def backend_token(keys, account=BACKEND, audience=AUDIENCE, **options):
    return keys.id_token(account, audience, **options)


def test_the_backend_sends_a_link_for_a_user_and_it_counts_for_them(keys, started, counters):
    answer = from_backend(backend_token(keys), {**GOOD, "user_id": BOB_UID})
    assert answer == ({"execution": "exec-123"}, 202)
    assert started == [(WORKFLOW, {**GOOD, "user_id": BOB_UID})]
    assert counters == {f"{BOB_UID}-2026-11-29": 1}
    assert keys.requests == [("https://www.googleapis.com/oauth2/v1/certs", 10)]


def test_the_limit_of_the_named_user_applies(keys, store, started, counters):
    store.data["users"][BOB_UID]["daily_limit"] = 1
    token = backend_token(keys)
    assert from_backend(token, {**GOOD, "user_id": BOB_UID})[1] == 202
    assert from_backend(token, {**GOOD, "user_id": BOB_UID}) == ({"error": "daily limit of 1 links reached"}, 429)


@pytest.mark.parametrize(
    "options",
    [
        {"account": "other@test.invalid"},
        {"audience": "linkcast-entry-prod"},
        {"verified": False},
        {"verified": "true"},
        {"issuer": "https://cloud.google.com/iap"},
        {"life": -100},
    ],
    ids=["account", "audience", "unverified", "not-a-boolean", "issuer", "expired"],
)
def test_a_wrong_identity_of_the_backend_is_401_and_starts_nothing(keys, started, counters, options):
    assert from_backend(backend_token(keys, **options), {**GOOD, "user_id": UID}) == UNAUTHORIZED
    assert started == [] and counters == {}


@pytest.mark.parametrize("issued, status", [(20, 202), (60, 401)], ids=["inside", "outside"])
def test_the_identity_of_the_backend_has_30_seconds_of_clock_tolerance(keys, started, counters, issued, status):
    assert from_backend(backend_token(keys, issued=issued), {**GOOD, "user_id": UID})[1] == status


def test_a_token_signed_with_another_key_is_401(keys, started, counters):
    token = backend_token(keys, key=keys.other_google)
    assert from_backend(token, {**GOOD, "user_id": UID}) == UNAUTHORIZED
    assert from_backend("not-a-token", {**GOOD, "user_id": UID}) == UNAUTHORIZED
    assert from_backend("", {**GOOD, "user_id": UID}) == UNAUTHORIZED
    assert started == [] and counters == {}


@pytest.mark.parametrize("user_id", [None, 3, "", "x", users.user_id("dev", "nobody@example.com"), users.user_id("prod", ALICE)])
def test_an_unknown_or_malformed_user_id_is_401(keys, started, counters, user_id):
    body = dict(GOOD) if user_id is None else {**GOOD, "user_id": user_id}
    assert from_backend(backend_token(keys), body) == UNAUTHORIZED
    assert from_backend(backend_token(keys), "text") == UNAUTHORIZED
    assert started == [] and counters == {}


def test_a_revoked_user_is_401(keys, store, started, counters):
    store.data["users"][UID]["state"] = "revoked"
    assert from_backend(backend_token(keys), {**GOOD, "user_id": UID}) == UNAUTHORIZED
    assert started == [] and counters == {}


@pytest.mark.parametrize("token", ["", "wrong"])
def test_a_wrong_backend_header_never_falls_back_to_the_sending_token(keys, started, counters, token):
    assert from_backend(token, {**GOOD, "user_id": UID}, authorization=BEARER) == UNAUTHORIZED
    assert started == [] and counters == {}


def test_mcp_refuses_the_backend(keys, started, counters):
    token = backend_token(keys)
    assert from_backend(token, {"jsonrpc": "2.0", "id": 1, "method": "ping"}, "/mcp") == UNAUTHORIZED
    assert from_backend(token, {**GOOD, "user_id": UID}, "/mcp", authorization=BEARER) == UNAUTHORIZED
    assert started == [] and counters == {}


def test_the_backend_retries_only_a_link_of_the_named_user(keys, started, counters):
    token = backend_token(keys)
    assert from_backend(token, {**RETRY, "user_id": UID}, "/retry")[1] == 202
    for link in ("20261222-190512-bobbob", "20261222-190512-nouser"):
        body = {**RETRY, "link_id": link, "user_id": UID}
        assert from_backend(token, body, "/retry") == ({"error": "link not found"}, 404)
    assert len(started) == 1 and counters == {DAY: 1}


def test_the_first_link_of_a_new_user_creates_the_counter_of_the_day(keys, store, started, counters):
    carol = users.user_id("dev", "carol@example.com")
    users.create_with_tokens(store, "dev", "carol@example.com", NOON)
    assert from_backend(backend_token(keys), {**GOOD, "user_id": carol})[1] == 202
    assert counters == {f"{carol}-2026-11-29": 1}


def test_keys_that_cannot_be_read_are_503(keys, started, counters):
    token = backend_token(keys)
    keys.down = True
    assert from_backend(token, {**GOOD, "user_id": UID}) == ({"error": "could not check the token"}, 503)
    assert started == [] and counters == {}


def test_firestore_down_for_the_backend_is_503(keys, store, started, counters):
    store.down = True
    answer = from_backend(backend_token(keys), {**GOOD, "user_id": UID})
    assert answer == ({"error": "could not check the token"}, 503)
    assert started == [] and counters == {}


def test_the_function_reads_the_header_of_the_backend(keys, started, counters, monkeypatch):
    monkeypatch.setenv("WORKFLOW", WORKFLOW)
    from flask import Flask, request

    headers = {"X-LinkCast-Backend": backend_token(keys)}
    with Flask("t").test_request_context("/links", method="POST", json={**GOOD, "user_id": UID}, headers=headers):
        assert entry_main.entry(request)[1] == 202
    with Flask("t").test_request_context("/links", method="POST", json=GOOD, headers={"X-LinkCast-Backend": ""}):
        assert entry_main.entry(request) == UNAUTHORIZED


def test_the_function_refuses_to_start_without_the_account_of_the_backend(monkeypatch):
    monkeypatch.delenv("BACKEND_ACCOUNT")
    try:
        with pytest.raises(RuntimeError, match="BACKEND_ACCOUNT"):
            importlib.reload(entry_main)
    finally:
        monkeypatch.undo()
        importlib.reload(entry_main)


def test_no_token_and_no_address_of_the_backend_path_in_a_log(keys, started, counters, caplog):
    caplog.set_level(logging.DEBUG)
    tokens = [backend_token(keys), backend_token(keys, account="intruder@test.invalid")]
    for token in tokens:
        from_backend(token, {**GOOD, "user_id": UID})
    keys.down = True
    from_backend(tokens[0], {**GOOD, "user_id": UID})
    for secret in (*tokens, ALICE, "intruder@", BACKEND, "secret.example"):
        assert secret not in caplog.text
