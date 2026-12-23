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
    # The messages alone: the line number of the log record is no value.
    text = " ".join(caplog.messages)
    assert "invalid daily_limit" in text
    assert ALICE not in text and str(value) not in text.replace("daily_limit", "")


# ------------------------------------------------ the page (#262)

UID = users.user_id("dev", ALICE)


def test_a_user_is_read_by_id_whatever_the_state(store):
    user = users.get(store, "dev", UID)
    assert (user.id, user.email, user.active) == (UID, ALICE, True)
    store.data["users"][UID]["state"] = "revoked"
    assert users.get(store, "dev", UID).active is False


@pytest.mark.parametrize(
    "value", [None, 3, "", "alice", "dev-" + "0" * 31, "dev-" + "0" * 32 + "/x", "dev-../users"]
)
def test_a_missing_or_malformed_id_reads_nothing(store, value):
    assert users.get(store, "dev", value) is None
    assert store.reads == []


def test_an_entry_of_the_other_environment_is_not_read(store):
    store.data["users"][UID]["environment"] = "prod"
    assert users.get(store, "dev", UID) is None
    assert users.get(store, "dev", users.user_id("dev", "nobody@example.com")) is None


def test_a_creation_returns_two_tokens_and_stores_their_hashes():
    store = FakeFirestore()
    tokens = users.create_with_tokens(store, "dev", ALICE, "now")
    assert sorted(tokens) == ["feed", "sending"] and tokens["feed"] != tokens["sending"]
    (document,) = store.data["users"].values()
    assert document == {
        "email": ALICE, "environment": "dev", "state": "active", "created": "now",
        "feed_token": users.hash_token(tokens["feed"]), "sending_token": users.hash_token(tokens["sending"]),
    }
    assert email(store, "feed", tokens["feed"]) == ALICE and email(store, "sending", tokens["sending"]) == ALICE


@pytest.mark.parametrize("state", ["active", "revoked"])
def test_a_user_who_exists_is_never_created_again(store, state):
    store.data["users"][UID]["state"] = state
    before = dict(store.data["users"][UID])
    assert users.create_with_tokens(store, "dev", ALICE, "now") is None
    assert store.data["users"][UID] == before


@pytest.mark.parametrize("kind, other", [("feed", "sending"), ("sending", "feed")])
def test_a_regeneration_replaces_one_token(store, kind, other):
    before = dict(store.data["users"][UID])
    token = users.replace_token(store, users.get(store, "dev", UID), kind)
    after = store.data["users"][UID]
    assert after == {**before, f"{kind}_token": users.hash_token(token)}
    assert token not in str(store.data)
    assert email(store, kind, token) == ALICE and email(store, kind, f"alice-{'feed' if kind == 'feed' else 'send'}") is None
    # The other value and the service tokens work as before.
    assert email(store, other, f"alice-{'feed' if other == 'feed' else 'send'}") == ALICE
    assert email(store, kind, f"service-{'feed' if kind == 'feed' else 'send'}") == ALICE


def test_two_regenerations_from_the_same_read_write_once(store):
    first, second = users.get(store, "dev", UID), users.get(store, "dev", UID)
    token = users.replace_token(store, first, "feed")
    with pytest.raises(users.EntryChanged):
        users.replace_token(store, second, "feed")
    assert email(store, "feed", token) == ALICE


def test_a_revoked_user_gets_no_new_token(store):
    store.data["users"][UID]["state"] = "revoked"
    before = dict(store.data["users"][UID])
    with pytest.raises(users.EntryChanged):
        users.replace_token(store, users.get(store, "dev", UID), "feed")
    assert store.data["users"][UID] == before


def test_a_revocation_after_the_read_stops_the_regeneration(store):
    user = users.get(store, "dev", UID)
    store.data["users"][UID]["state"] = "revoked"
    store.changed("users", UID)
    with pytest.raises(users.EntryChanged):
        users.replace_token(store, user, "feed")
    assert store.data["users"][UID]["feed_token"] == users.hash_token("alice-feed")


def test_a_deleted_entry_is_a_changed_one(store):
    user = users.get(store, "dev", UID)
    del store.data["users"][UID]
    with pytest.raises(users.EntryChanged):
        users.replace_token(store, user, "sending")
