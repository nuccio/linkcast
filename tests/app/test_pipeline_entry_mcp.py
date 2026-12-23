"""The MCP route of the entry (#200): ``POST /mcp``, the tool ``send_links``, duplicates, logs."""

import base64
import hashlib
import importlib
import json
import logging
from datetime import datetime, timezone
from pathlib import Path

import pytest

from linkcast.pipeline.entry import main as entry_main
from linkcast.pipeline.entry import users
from user_fakes import FakeFirestore, add_user
from linkcast.pipeline.entry.mcp import ICON_FILE, ICONS

WORKFLOW = "projects/p/locations/l/workflows/linkcast-episode-dev"
NOON = datetime(2026, 11, 29, 11, 0, tzinfo=timezone.utc)
TOMORROW = datetime(2026, 11, 30, 11, 0, tzinfo=timezone.utc)
SECRET = "test-secret-value"
BEARER = f"Bearer {SECRET}"
MAX_ITEMS = 5
ALICE, BOB = "alice@example.com", "bob@example.com"
UID, BOB_UID = users.user_id("dev", ALICE), users.user_id("dev", BOB)
DAY, NEXT_DAY = f"{UID}-2026-11-29", f"{UID}-2026-11-30"
COVER_128 = Path(__file__).parents[2] / "assets" / "cover-art" / "linkcast-cover-128.png"


@pytest.fixture
def world(monkeypatch):
    """Faked Firestore (counter and link records) and Workflows."""

    class World:
        counts: dict = {}
        records: set = set()
        started: list = []
        counter_calls = 0
        start_error = False
        counter_error = False

    w = World()
    w.counts, w.records, w.started = {}, set(), []
    w.store = FakeFirestore()
    add_user(w.store, ALICE, sending_token="alice-own", service_sending_token=SECRET)
    add_user(w.store, BOB, sending_token="bob-own")
    # The client is faked, so find_user of the entry runs as it is.
    monkeypatch.setattr("google.cloud.firestore.Client", lambda: w.store)

    def count_link(document, limit, record=None):
        w.counter_calls += 1
        if w.counter_error:
            raise RuntimeError("firestore down")
        if record is not None and record in w.records:
            return entry_main.DUPLICATE
        if w.counts.get(document, 0) >= limit:
            return False
        w.counts[document] = w.counts.get(document, 0) + 1
        if record is not None:
            w.records.add(record)
        return True

    def start_execution(workflow, argument):
        if w.start_error:
            raise RuntimeError("quota")
        w.started.append((workflow, argument))
        return f"exec-{len(w.started)}"

    monkeypatch.setattr(entry_main, "count_link", count_link)
    monkeypatch.setattr(entry_main, "start_execution", start_execution)
    monkeypatch.setattr(entry_main, "release_link", lambda record: w.records.discard(record))
    return w


def rpc(body, authorization=BEARER, method="POST", now=NOON, limit=50, max_items=MAX_ITEMS):
    return entry_main.handle(
        method, "/mcp", body, WORKFLOW, "dev", limit, now, authorization, max_items
    )


def call(items, **kwargs):
    body = {
        "jsonrpc": "2.0",
        "id": 7,
        "method": "tools/call",
        "params": {"name": "send_links", "arguments": {"items": items}},
    }
    answer, status = rpc(body, **kwargs)
    assert status == 200
    return answer["result"]


def lines(result):
    return result["content"][0]["text"].split("\n")


def link(n, brief=None):
    item = {"url": f"https://example.com/a{n}"}
    if brief is not None:
        item["brief"] = brief
    return item


# --- the protocol -----------------------------------------------------------


@pytest.mark.parametrize("authorization", [None, "", "Bearer wrong", f"Basic {SECRET}"])
def test_without_the_token_mcp_is_401_before_anything(world, authorization):
    body = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
    assert rpc(body, authorization=authorization) == ({"error": "unauthorized"}, 401)
    assert rpc(None, authorization=authorization, method="GET") == ({"error": "unauthorized"}, 401)
    assert world.counter_calls == 0


@pytest.mark.parametrize("asked", ["2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05"])
def test_initialize_echoes_a_supported_version(world, asked):
    body = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": asked}}
    answer, status = rpc(body)
    assert status == 200
    assert answer == {
        "jsonrpc": "2.0",
        "id": 1,
        "result": {
            "protocolVersion": asked,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "linkcast", "version": "1", "icons": ICONS},
        },
    }


def test_initialize_carries_the_cover_as_a_data_uri(world):
    body = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}}
    (icon,) = rpc(body)[0]["result"]["serverInfo"]["icons"]
    assert set(icon) == {"src", "mimeType", "sizes"}
    assert icon["mimeType"] == "image/png" and icon["sizes"] == ["128x128"]
    prefix = "data:image/png;base64,"
    assert icon["src"].startswith(prefix)
    assert base64.b64decode(icon["src"][len(prefix):], validate=True) == COVER_128.read_bytes()


def test_shipped_icon_is_the_cover_at_128_pixels():
    assert ICON_FILE.read_bytes() == COVER_128.read_bytes()


@pytest.mark.parametrize("params", [{"protocolVersion": "2030-01-01"}, {}, None, "x"])
def test_initialize_falls_back_to_the_latest_version(world, params):
    body = {"jsonrpc": "2.0", "id": "a", "method": "initialize", "params": params}
    answer, status = rpc(body)
    assert status == 200 and answer["result"]["protocolVersion"] == "2025-06-18"
    assert answer["id"] == "a"


@pytest.mark.parametrize("method", ["notifications/initialized", "notifications/cancelled", "anything"])
def test_a_notification_gets_202_and_no_body(world, method):
    assert rpc({"jsonrpc": "2.0", "method": method}) == ("", 202)
    assert world.counter_calls == 0


def test_ping_is_an_empty_result(world):
    assert rpc({"jsonrpc": "2.0", "id": 2, "method": "ping"}) == (
        {"jsonrpc": "2.0", "id": 2, "result": {}},
        200,
    )


def test_tools_list_shows_the_one_tool(world):
    answer, status = rpc({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
    assert status == 200
    (tool,) = answer["result"]["tools"]
    assert tool["name"] == "send_links"
    schema = tool["inputSchema"]
    assert schema["required"] == ["items"]
    assert schema["properties"]["items"]["minItems"] == 1
    item = schema["properties"]["items"]["items"]
    assert item["required"] == ["url"] and set(item["properties"]) == {"url", "brief"}


def test_an_unknown_method_with_an_id_is_32601(world):
    answer, status = rpc({"jsonrpc": "2.0", "id": 4, "method": "resources/list"})
    assert status == 200 and answer["error"]["code"] == -32601 and answer["id"] == 4


@pytest.mark.parametrize(
    "body", [None, "text", [], [{"jsonrpc": "2.0", "id": 1, "method": "ping"}], {}, {"id": 1, "method": "ping"},
             {"jsonrpc": "2.0", "id": 1}, {"jsonrpc": "2.0", "id": 1, "method": 3}]
)
def test_a_bad_request_or_a_batch_is_400_with_32600(world, body):
    answer, status = rpc(body)
    assert status == 400 and answer["error"]["code"] == -32600 and answer["id"] is None


@pytest.mark.parametrize("method", ["GET", "DELETE", "PUT"])
def test_other_methods_of_mcp_are_405_allow_post(world, method):
    answer, status, headers = rpc(None, method=method)
    assert status == 405 and headers == {"Allow": "POST"} and "error" in answer


@pytest.mark.parametrize(
    "params",
    [
        {"name": "other", "arguments": {"items": [link(1)]}},
        {"arguments": {"items": [link(1)]}},
        {"name": "send_links"},
        {"name": "send_links", "arguments": {}},
        {"name": "send_links", "arguments": {"items": "https://example.com/a"}},
        {"name": "send_links", "arguments": {"items": []}},
        {"name": "send_links", "arguments": [link(1)]},
        None,
    ],
)
def test_a_bad_tool_call_is_32602_and_starts_nothing(world, params):
    answer, status = rpc({"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": params})
    assert status == 200 and answer["error"]["code"] == -32602
    assert world.started == [] and world.counter_calls == 0


# --- the tool ---------------------------------------------------------------


def test_valid_links_are_started_with_the_brief(world):
    result = call([link(1, "One"), link(2)])
    assert result["isError"] is False
    assert lines(result) == ["1 started exec-1", "2 started exec-2", "started 2 of 2"]
    assert world.started == [
        (WORKFLOW, {"url": "https://example.com/a1", "brief": "One", "user_id": UID}),
        (WORKFLOW, {"url": "https://example.com/a2", "brief": "", "user_id": UID}),
    ]
    assert world.counts == {DAY: 2}
    assert "structuredContent" not in result


def test_a_mixed_list_starts_only_the_valid_ones(world):
    items = [
        link(1),
        {"url": "ftp://example.com/x"},
        link(1),  # a duplicate inside the list
        {"url": "https://example.com/b", "brief": 3},
        "not an object",
        {"brief": "no url"},
    ]
    result = call(items, max_items=10)
    assert result["isError"] is False
    assert lines(result) == [
        "1 started exec-1",
        "2 rejected: url must be an http or https address without spaces",
        "3 duplicate",
        "4 rejected: brief must be a string",
        "5 rejected: the item is not an object",
        "6 rejected: url must be an http or https address without spaces",
        "started 1 of 6",
    ]
    assert len(world.started) == 1


def test_items_over_the_maximum_are_rejected_and_not_processed(world):
    result = call([link(n) for n in range(1, 8)])
    assert lines(result)[-3:] == [
        "6 rejected: over the maximum of 5 items per call",
        "7 rejected: over the maximum of 5 items per call",
        "started 5 of 7",
    ]
    assert len(world.started) == 5 and world.counter_calls == 5


def test_the_limit_in_the_middle_gives_limit_reached_for_the_rest(world):
    result = call([link(1), link(2), link(3), {"url": "nope"}, link(4)], limit=2)
    assert lines(result) == [
        "1 started exec-1",
        "2 started exec-2",
        "3 limit_reached",
        "4 rejected: url must be an http or https address without spaces",
        "5 limit_reached",
        "started 2 of 5",
    ]
    assert result["isError"] is False
    assert world.counter_calls == 3  # nothing asked after the first limit_reached


def test_the_counter_is_shared_with_post_links(world):
    world.counts[DAY] = 49
    result = call([link(1), link(2)], limit=50)
    assert lines(result)[:2] == ["1 started exec-1", "2 limit_reached"]


def test_the_same_url_twice_the_same_day_is_a_duplicate_and_not_counted(world):
    call([link(1)])
    result = call([link(1)])
    assert lines(result) == ["1 duplicate", "started 0 of 1"]
    assert result["isError"] is False
    assert len(world.started) == 1 and world.counts == {DAY: 1}


def test_the_next_day_starts_the_same_url_again(world):
    call([link(1)])
    result = call([link(1)], now=TOMORROW)
    assert lines(result)[0] == "1 started exec-2"
    assert world.counts == {DAY: 1, NEXT_DAY: 1}


def test_a_failed_start_keeps_the_slot_and_frees_the_url(world):
    world.start_error = True
    result = call([link(1)])
    assert lines(result) == ["1 error", "started 0 of 1"]
    assert result["isError"] is False
    assert world.counts == {DAY: 1} and world.records == set()
    world.start_error = False
    assert lines(call([link(1)]))[0] == "1 started exec-1"


def test_an_unreadable_counter_fails_the_whole_call(world):
    world.counter_error = True
    result = call([link(1), link(2)])
    assert result["isError"] is True
    assert lines(result) == [
        "1 error: could not check the daily limit, retry",
        "2 error: could not check the daily limit, retry",
        "started 0 of 2",
    ]
    assert world.counter_calls == 1 and world.started == []


def test_post_links_does_not_use_the_record(world, monkeypatch):
    seen = []
    monkeypatch.setattr(entry_main, "count_link", lambda document, limit, record=None: seen.append(record) or True)
    body = {"url": "https://example.com/a"}
    for _ in range(2):
        answer, status = entry_main.handle(
            "POST", "/links", body, WORKFLOW, "dev", 50, NOON, BEARER
        )
        assert status == 202
    assert seen == [None, None]


def test_the_record_id_is_the_day_and_a_hash_never_the_url():
    url = "https://example.com/secret-article?id=1"
    record = entry_main.link_record_id(UID, NOON, url)
    assert record == DAY + "-" + hashlib.sha256(url.encode()).hexdigest()[:32]
    assert "example" not in record


# --- the transaction --------------------------------------------------------


class Snapshot:
    def __init__(self, data):
        self.exists = data is not None
        self._data = data or {}

    def get(self, field):
        return self._data[field]


class Ref:
    def __init__(self, data=None):
        self.data = data

    def get(self, transaction=None):
        return Snapshot(self.data)


class Transaction:
    def __init__(self):
        self.writes = []

    def set(self, ref, data):
        self.writes.append((ref, data))


def test_take_slot_with_a_new_record_writes_the_counter_and_the_record():
    ref, record, transaction = Ref({"count": 1}), Ref(), Transaction()
    assert entry_main.take_slot(transaction, ref, 50, record) is True
    assert [w[0] for w in transaction.writes] == [ref, record]
    assert transaction.writes[0][1]["count"] == 2 and "created" in transaction.writes[1][1]


def test_take_slot_with_a_known_record_is_a_duplicate_and_writes_nothing():
    transaction = Transaction()
    assert entry_main.take_slot(transaction, Ref({"count": 1}), 50, Ref({"created": 1})) == "duplicate"
    assert transaction.writes == []


def test_take_slot_at_the_limit_writes_no_record():
    transaction = Transaction()
    assert entry_main.take_slot(transaction, Ref({"count": 50}), 50, Ref()) is False
    assert transaction.writes == []


def test_count_link_gives_the_record_of_digest_links_to_the_transaction(monkeypatch):
    import sys
    import types

    seen = {}

    class Collection:
        def __init__(self, name):
            self.name = name

        def document(self, doc):
            seen[self.name] = doc
            return Ref()

    class Client:
        def collection(self, name):
            return Collection(name)

        def transaction(self):
            return Transaction()

    fake = types.ModuleType("google.cloud.firestore")
    fake.Client = Client
    fake.transactional = lambda function: function
    monkeypatch.setitem(sys.modules, "google.cloud.firestore", fake)
    import google.cloud

    monkeypatch.setattr(google.cloud, "firestore", fake, raising=False)
    assert entry_main.count_link("dev-2026-11-29", 50, "dev-2026-11-29-abc") is True
    assert seen == {"daily_limits": "dev-2026-11-29", "digest_links": "dev-2026-11-29-abc"}


# --- settings and logs ------------------------------------------------------


def test_digest_max_items_is_read_from_the_environment():
    assert entry_main.digest_max_items({"DIGEST_MAX_ITEMS": "20"}) == 20


@pytest.mark.parametrize("value", [None, "", "0", "-1", "five", "5.0"])
def test_digest_max_items_is_required(value):
    environ = {} if value is None else {"DIGEST_MAX_ITEMS": value}
    with pytest.raises(RuntimeError):
        entry_main.digest_max_items(environ)


def test_the_function_refuses_to_start_without_digest_max_items(monkeypatch):
    monkeypatch.delenv("DIGEST_MAX_ITEMS")
    try:
        with pytest.raises(RuntimeError):
            importlib.reload(entry_main)
    finally:
        monkeypatch.undo()
        importlib.reload(entry_main)


def test_the_function_answers_mcp_through_flask(world, monkeypatch):
    from flask import Flask, request

    monkeypatch.setenv("WORKFLOW", WORKFLOW)
    body = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
    app = Flask("t")
    with app.test_request_context("/mcp", method="POST", json=body, headers={"Authorization": BEARER}):
        assert entry_main.entry(request) == ({"jsonrpc": "2.0", "id": 1, "result": {}}, 200)
    with app.test_request_context("/mcp", method="POST", data="not json", headers={"Authorization": BEARER}):
        assert entry_main.entry(request)[1] == 400


def test_one_summary_line_and_no_token_url_or_brief_in_logs_or_answers(world, caplog):
    caplog.set_level(logging.DEBUG)
    url, brief = "https://example.com/private-article", "private brief text"
    items = [{"url": url, "brief": brief}, {"url": url}, {"url": "nope"}, link(2)]
    result = call(items)
    world.start_error = True
    result2 = call([link(3)])
    assert [r.getMessage() for r in caplog.records if r.getMessage().startswith("mcp")] == [
        "mcp send_links: items=4 started=2 duplicate=1 rejected=1 limit=0 error=0",
        "mcp send_links: items=1 started=0 duplicate=0 rejected=0 limit=0 error=1",
    ]
    everything = caplog.text + json.dumps(result) + json.dumps(result2)
    for secret in (SECRET, url, brief, "private-article", ALICE, UID):
        assert secret not in everything


def test_a_wrong_token_logs_nothing(world, caplog):
    caplog.set_level(logging.DEBUG)
    rpc({"jsonrpc": "2.0", "id": 1, "method": "ping"}, authorization="Bearer wrong-secret")
    assert caplog.text == ""


# --- users (#260) -----------------------------------------------------------


def test_the_same_url_is_accepted_once_for_each_user_and_counted_apart(world):
    assert lines(call([link(1)], limit=1))[0] == "1 started exec-1"
    assert lines(call([link(2)], limit=1))[0] == "1 limit_reached"
    result = call([link(1)], limit=1, authorization="Bearer bob-own")
    assert lines(result)[0] == "1 started exec-2"
    assert [a["user_id"] for _, a in world.started] == [UID, BOB_UID]
    assert world.counts == {DAY: 1, f"{BOB_UID}-2026-11-29": 1}


def test_a_user_in_the_tool_arguments_is_ignored(world):
    call([{**link(1), "user": BOB, "user_id": BOB_UID}])
    assert world.started[0][1]["user_id"] == UID


def test_the_limit_of_the_user_applies_to_the_tool(world):
    world.store.data["users"][UID]["daily_limit"] = 2
    result = call([link(1), link(2), link(3)], limit=50)
    assert lines(result)[-2:] == ["3 limit_reached", "started 2 of 3"]


def test_firestore_down_on_mcp_is_503(world):
    world.store.down = True
    assert rpc({"jsonrpc": "2.0", "id": 1, "method": "ping"}) == ({"error": "could not check the token"}, 503)
    assert world.counter_calls == 0
