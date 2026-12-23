"""The users (#260): the id, the lookup of a token, the creation and the daily limit."""

import logging

import pytest
from google.api_core.exceptions import Conflict

from linkcast.pipeline.entry import users
from user_fakes import FakeFirestore, add_user

ALICE, BOB = "alice@example.com", "bob@example.com"
TOKENS = dict(
    feed_token="alice-feed", sending_token="alice-send",
    service_feed_token="service-feed", service_sending_token="service-send",
)


@pytest.fixture
def store():
    store = FakeFirestore()
    add_user(store, ALICE, **TOKENS)
    add_user(store, BOB, feed_token="bob-feed", sending_token="bob-send")
    return store


def email(store, kind, token, environment="dev"):
    found = users.find(store, environment, kind, token)
    return found and found.email


def test_the_id_holds_no_address_and_is_the_same_for_every_case_of_it():
    first = users.user_id("dev", "Alice@Example.com")
    assert first == users.user_id("dev", ALICE)
    assert first != users.user_id("prod", ALICE) and first != users.user_id("dev", BOB)
    assert first.startswith("dev-") and len(first) == 4 + 32
    assert "alice" not in first and "example" not in first


@pytest.mark.parametrize("address, stored", [(" Alice@Example.COM ", ALICE), ("a.b+c@sub.example.org", "a.b+c@sub.example.org")])
def test_an_address_is_stored_in_lower_case(address, stored):
    assert users.normalize(address) == stored


@pytest.mark.parametrize("address", ["", "alice", "alice@example", "a b@example.com", "a@@example.com", "a/b@example.com", "@example.com", "a@example..com", "a" * 250 + "@example.com"])
def test_an_invalid_address_is_refused(address):
    assert users.normalize(address) is None


def test_a_new_token_has_256_random_bits():
    assert len(users.new_token()) == 43 and users.new_token() != users.new_token()


@pytest.mark.parametrize("kind, token", [("feed", "alice-feed"), ("feed", "service-feed"), ("sending", "alice-send"), ("sending", "service-send")])
def test_own_and_service_tokens_find_the_same_user(store, kind, token):
    assert email(store, kind, token) == ALICE


@pytest.mark.parametrize("kind, token", [("sending", "alice-feed"), ("sending", "service-feed"), ("feed", "alice-send"), ("feed", "service-send"), ("feed", "unknown"), ("feed", "")])
def test_a_token_of_the_other_kind_or_an_unknown_one_finds_nobody(store, kind, token):
    assert email(store, kind, token) is None


def test_a_revoked_user_is_refused(store):
    store.data["users"][users.user_id("dev", ALICE)]["state"] = "revoked"
    assert email(store, "feed", "alice-feed") is None and email(store, "sending", "service-send") is None
    assert email(store, "feed", "bob-feed") == BOB


def test_a_user_of_the_other_environment_is_refused(store):
    assert email(store, "feed", "alice-feed", environment="prod") is None


def test_a_hash_in_two_entries_is_refused(store):
    store.data["users"][users.user_id("dev", BOB)]["feed_token"] = users.hash_token("alice-feed")
    assert email(store, "feed", "alice-feed") is None


@pytest.mark.parametrize("missing", ["feed_token", "sending_token", "service_feed_token", "service_sending_token"])
def test_without_one_of_the_four_fields_the_others_still_work(store, missing):
    del store.data["users"][users.user_id("dev", ALICE)][missing]
    works = {("feed", "alice-feed"): "feed_token", ("sending", "alice-send"): "sending_token",
             ("feed", "service-feed"): "service_feed_token", ("sending", "service-send"): "service_sending_token"}
    for (kind, token), field in works.items():
        assert email(store, kind, token) == (None if field == missing else ALICE)


def test_the_token_is_found_by_its_hash_alone(store):
    users.find(store, "dev", "feed", "alice-feed")
    assert store.queries == [("users", (("feed_token", users.hash_token("alice-feed")),))]


def test_a_wrong_token_costs_two_queries(store):
    users.find(store, "dev", "feed", "nope")
    assert [filters[0][0] for _, filters in store.queries] == ["feed_token", "service_feed_token"]


def test_an_error_of_firestore_reaches_the_caller(store):
    store.down = True
    with pytest.raises(RuntimeError):
        users.find(store, "dev", "feed", "alice-feed")


def test_a_created_entry_holds_no_token_and_no_limit():
    store = FakeFirestore()
    users.create(store, "dev", ALICE, {"feed_token": users.hash_token("clear-token")}, "now")
    (document,) = store.data["users"].values()
    assert document == {"email": ALICE, "environment": "dev", "state": "active", "created": "now",
                        "feed_token": users.hash_token("clear-token")}
    assert "clear-token" not in str(store.data) and "daily_limit" not in document


def test_two_creations_leave_one_entry():
    store = FakeFirestore()
    users.create(store, "dev", ALICE, {"feed_token": "first"}, "now")
    with pytest.raises(Conflict):
        users.create(store, "dev", ALICE, {"feed_token": "second"}, "later")
    assert [d["feed_token"] for d in store.data["users"].values()] == ["first"]


@pytest.mark.parametrize("data, expected", [({}, 50), ({"daily_limit": 5}, 5), ({"daily_limit": 200}, 200)])
def test_the_limit_of_a_user_or_the_default(data, expected):
    assert users.daily_limit(data, 50) == expected


@pytest.mark.parametrize("value", ["7", 0, -1, 2.5, True])
def test_an_invalid_limit_counts_as_missing_and_logs_no_value(value, caplog):
    caplog.set_level(logging.WARNING)
    assert users.daily_limit({"daily_limit": value, "email": ALICE}, 50) == 50
    assert "invalid daily_limit" in caplog.text
    assert ALICE not in caplog.text and str(value) not in caplog.text.replace("daily_limit", "")
