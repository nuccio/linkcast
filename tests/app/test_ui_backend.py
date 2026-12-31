"""The backend of the web page: fake Firestore, buckets and entry."""

import json
import logging
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from google.api_core import exceptions as google_exceptions
from proto.datetime_helpers import DatetimeWithNanoseconds

from conftest import FakeBlob, FakeBucket
from linkcast.pipeline.entry.main import UPDATE_TIME
from linkcast.pipeline import sections
from linkcast.pipeline.entry import users
from linkcast import welcome
from identity_fakes import IAP_AUDIENCE, keys, keys_of_the_session  # noqa: F401
from user_fakes import Batch, FakeFirestore, add_user
from welcome_fakes import PAGE, TITLE, WelcomeBucket, add_template
from linkcast.storage import AudioStorage
from linkcast.ui.backend import app as backend
from linkcast.ui.backend.links import Links

NOW = datetime.now(timezone.utc)
SECRET = "test-secret-value"
AUDIO = b"0123456789"
ALICE, BOB = "alice@example.com", "bob@example.com"
CAROL = "carol@example.com"
UID, BOB_UID = users.user_id("dev", ALICE), users.user_id("dev", BOB)
BACKEND_TOKEN = "token-for-linkcast-entry-dev"


def at(**ago) -> DatetimeWithNanoseconds:
    value = NOW - timedelta(**ago)
    return DatetimeWithNanoseconds(*value.timetuple()[:6], value.microsecond, tzinfo=timezone.utc)


def link_id(n: int) -> str:
    return f"20261222-1905{n:02d}-abc123"


def document(status="processed", env="dev", url="https://secret.example/a", **fields) -> dict:
    return {
        "environment": env, "url": url, "status": status, "stage": "feed", "user": ALICE,
        "created": at(hours=3), "updated": at(minutes=1), **fields,
    }


class Snapshot:
    def __init__(self, store, id):
        self.id, self.reference = id, Reference(store, id)
        self.exists = id in store.documents
        self._data = dict(store.documents.get(id, {}))
        self.update_time = self._data.get("updated")

    def to_dict(self):
        return dict(self._data)


class Reference:
    def __init__(self, store, id):
        self.store, self.id = store, id

    def get(self):
        return Snapshot(self.store, self.id)

    def taken(self):
        return self.id in self.store.documents

    def create(self, data):
        self.store.documents[self.id] = dict(data)

    def delete(self, option):
        if self.store.changed:
            self.store.documents[self.id]["updated"] = at()
        if option != self.store.documents[self.id].get("updated"):
            raise google_exceptions.FailedPrecondition("changed")
        self.store.log.append(f"document {self.id}")
        del self.store.documents[self.id]


class Query:
    def __init__(self, store, equal, start=0, size=None):
        self.store, self.equal, self.start, self.size = store, equal, start, size

    def where(self, filter):
        assert filter.op_string == "=="
        return Query(self.store, {**self.equal, filter.field_path: filter.value}, self.start, self.size)

    def _ids(self):
        return sorted(
            k for k, v in self.store.documents.items()
            if all(v.get(f) == value for f, value in self.equal.items())
        )

    def count(self):
        value = type("R", (), {"value": len(self._ids())})()
        return type("Q", (), {"get": lambda _: [[value]]})()

    def offset(self, start):
        return Query(self.store, self.equal, start, self.size)

    def limit(self, size):
        return Query(self.store, self.equal, self.start, size)

    def stream(self):
        return [Snapshot(self.store, k) for k in self._ids()[self.start : self.start + self.size]]


class Store:
    """The Firestore client: the collection ``links``, and ``users`` and ``section_texts`` in ``people``."""

    def __init__(self, documents):
        self.documents, self.changed, self.log = documents, False, []
        self.people = FakeFirestore()
        add_user(self.people, ALICE, feed_token="alice-feed", sending_token="alice-own",
                 service_feed_token="service-feed", service_sending_token=SECRET)
        add_user(self.people, BOB, feed_token="bob-feed", sending_token="bob-own")

    def collection(self, name):
        if name in ("users", sections.COLLECTION):
            return self.people.collection(name)
        assert name == "links"
        return self

    def where(self, filter):
        if filter.field_path == "status":
            assert filter.op_string == "in"
            found = [Snapshot(self, k) for k, v in self.documents.items() if v["status"] in filter.value]
            return type("Q", (), {"stream": lambda _: found})()
        assert (filter.field_path, filter.op_string) == ("environment", "==")
        return Query(self, {filter.field_path: filter.value})

    def document(self, id):
        return Reference(self, id)

    def batch(self):
        return Batch()

    def write_option(self, last_update_time):
        # A version of the fake users, or the time of a link: each is compared as it is.
        return last_update_time


class Bucket(FakeBucket):
    def __init__(self, names, store, label):
        super().__init__([FakeBlob(n, AUDIO, NOW) for n in names])
        self.store, self.label, self.fail = store, label, set()

    def _deleter(self, name):
        def delete():
            if name in self.fail:
                raise google_exceptions.ServiceUnavailable("secret.example")
            if name not in self.blobs:
                raise google_exceptions.NotFound(name)
            del self.blobs[name]
            self.store.log.append(f"{self.label} {name}")

        return type("B", (), {"delete": staticmethod(delete), "name": name})()

    def blob(self, name):
        return self._deleter(name)

    def list_blobs(self, prefix=""):
        return [self._deleter(n) for n in sorted(self.blobs) if n.startswith(prefix)]


class Entry:
    """The entry function: records the calls, answers ``status`` and ``body``."""

    def __init__(self, status=202, body=None):
        self.status, self.body, self.calls = status, body or {}, []

    def post(self, url, json, headers):
        self.calls.append((url, json, headers))
        if self.status is None:
            raise httpx.ConnectTimeout("secret.example")
        return httpx.Response(self.status, json=self.body)


class Client:
    """The frontend as the backend sees it: the identity of IAP on each request."""

    def __init__(self, client, keys, email):
        self.client, self.keys, self.email = client, keys, email

    def open(self, method, path, **options):
        headers = options.pop("headers", {})
        if self.email is not None:
            headers = {"X-LinkCast-Identity": self.keys.assertion(self.email), **headers}
        return getattr(self.client, method)(path, headers=headers, **options)

    def get(self, path, **options):
        return self.open("get", path, **options)

    def post(self, path, **options):
        return self.open("post", path, **options)

    def delete(self, path, **options):
        return self.open("delete", path, **options)


class World:
    def __init__(self, documents=None, entry=None, feed=(), pipeline=()):
        self.store = Store(documents or {})
        self.pipeline = Bucket(pipeline, self.store, "pipeline")
        self.feed = Bucket(feed, self.store, "feed")
        self.entry = entry or Entry()
        config = backend.Config("dev", "p", "f", "https://entry.example", IAP_AUDIENCE, 50, PAGE)
        self.welcome = add_template(WelcomeBucket(self.feed.blobs))
        links = Links(self.store, self.pipeline, self.feed, "dev")
        self.tokens = []

        def token(audience):
            self.tokens.append(audience)
            return f"token-for-{audience}"

        app = backend.create_app(config, links, AudioStorage(self.feed, "dev/"), self.entry, self.store, token, self.welcome)
        self.app = app.test_client()
        self.client = self.of(ALICE)

    def of(self, email):
        return Client(self.app, KEYS, email)

    def user(self, address=ALICE):
        return self.store.people.data["users"][users.user_id("dev", address)]


KEYS = None


@pytest.fixture(autouse=True)
def signed(keys):
    global KEYS
    KEYS = keys
    return keys


# -------------------------------------------------------------------- list


def test_the_list_shows_every_status_newest_first():
    documents = {
        link_id(0): document(metadata={"title": "A title", "source": "Site", "duration": "342"}),
        link_id(1): document("failed", stage="extraction", error={"reason": "too short: 96 words"}),
        link_id(2): document("rejected", stage="register", error={"reason": "no"}),
        link_id(3): document("running", stage="audio"),
        link_id(4): document("pending", stage="register", updated=at(minutes=61)),
        link_id(5): document("running", env="prod"),
    }
    body = World(documents).client.get("/links").get_json()
    assert (body["page"], body["pages"], body["daily_limit"]) == (1, 1, 50)
    rows = body["links"]
    assert [(r["id"], r["status"]) for r in body["in_progress"]] == [(link_id(3), "in_progress")]
    assert [r["id"] for r in rows] == [link_id(n) for n in (4, 2, 1, 0)]
    assert [(r["status"], r["stopped"]) for r in rows] == [
        ("failed", True), ("rejected", False), ("failed", False), ("processed", False),
    ]
    first = rows[-1]
    assert (first["title"], first["source"], first["duration"]) == ("A title", "Site", 342)
    assert (rows[2]["title"], rows[2]["duration"], rows[2]["reason"]) == (None, None, "too short: 96 words")
    assert rows[0]["reason"] is None
    assert first["added"].endswith("Z") and len(first["added"]) == 20


def test_the_pages_hold_10_links_and_a_page_past_the_end_is_the_last():
    world = World({link_id(n): document() for n in range(25)})
    pages = {n: world.client.get(f"/links?page={n}").get_json() for n in (1, 2, 3, 9)}
    assert [r["id"] for r in pages[1]["links"]] == [link_id(n) for n in range(24, 14, -1)]
    assert [r["id"] for r in pages[2]["links"]] == [link_id(n) for n in range(14, 4, -1)]
    assert [r["id"] for r in pages[3]["links"]] == [link_id(n) for n in range(4, -1, -1)]
    assert (pages[9]["page"], pages[9]["pages"]) == (3, 3)
    assert pages[1]["in_progress"] == []


@pytest.mark.parametrize(
    "running", [(), (44,), (0,), (0, 9, 10, 19, 20, 44), tuple(range(30, 42)), tuple(range(45))]
)
def test_no_link_is_missing_or_repeated_between_pages(running):
    documents = {link_id(n): document("running" if n in running else "processed") for n in range(45)}
    world = World(documents)
    first = world.client.get("/links").get_json()
    pages = [world.client.get(f"/links?page={n}").get_json() for n in range(1, first["pages"] + 1)]
    listed = [n for n in range(44, -1, -1) if n not in running]
    assert [r["id"] for p in pages for r in p["links"]] == [link_id(n) for n in listed]
    assert [len(p["links"]) for p in pages[:-1]] == [10] * (len(pages) - 1)
    assert len(pages) == max(1, -(-len(listed) // 10))
    for p in pages:
        assert [r["id"] for r in p["in_progress"]] == [link_id(n) for n in sorted(running, reverse=True)]


def test_a_retried_old_link_is_in_progress_a_stopped_run_and_the_other_environment_are_not():
    documents = {
        link_id(0): document("pending", created=at(days=30)),
        link_id(1): document("running", updated=at(minutes=61)),
        link_id(2): document("running", env="prod"),
    }
    body = World(documents).client.get("/links?page=2").get_json()
    assert (body["page"], body["pages"]) == (1, 1)
    assert [r["id"] for r in body["in_progress"]] == [link_id(0)]
    assert [(r["id"], r["status"], r["stopped"]) for r in body["links"]] == [(link_id(1), "failed", True)]


def test_an_empty_list_is_page_1_of_1():
    body = World().client.get("/links?page=4").get_json()
    assert (body["page"], body["pages"], body["links"]) == (1, 1, [])


# --------------------------------------------------------------- add, retry


@pytest.mark.parametrize(
    "status, body, expected",
    [
        (202, {"execution": "e"}, (202, None)),
        (400, {"error": "x"}, (400, "invalid_url")),
        (429, {"error": "daily limit of 50 links reached"}, (429, "daily_limit")),
        (429, {}, (503, "unavailable")),
        (429, {"error": "daily limit of 50 links reached today"}, (503, "unavailable")),
        (429, {"error": "not the daily limit of 50 links reached"}, (503, "unavailable")),
        (404, {"error": "link not found"}, (503, "unavailable")),
        (503, {}, (503, "unavailable")),
        (401, {}, (503, "unavailable")),
        (None, None, (503, "unavailable")),
    ],
)
def test_each_result_of_adding_a_link(status, body, expected):
    world = World(entry=Entry(status, body))
    response = world.client.post("/links", json={"url": "https://secret.example/a"})
    assert response.status_code == expected[0]
    assert (response.get_json() or {}).get("error") == expected[1]
    url, sent, headers = world.entry.calls[0]
    assert (url, sent) == ("https://entry.example/links", {"url": "https://secret.example/a", "user_id": UID})
    assert headers == {"X-LinkCast-Backend": BACKEND_TOKEN}
    assert world.tokens == ["linkcast-entry-dev"]


@pytest.mark.parametrize(
    "fields", [{"status": "failed"}, {"status": "running", "updated": at(hours=2)}], ids=["failed", "stopped"]
)
def test_a_retry_sends_the_link_and_its_update_time(fields):
    world = World({link_id(1): document(**fields)})
    assert world.client.post(f"/links/{link_id(1)}/retry").status_code == 202
    url, sent, _ = world.entry.calls[0]
    assert url == "https://entry.example/retry"
    assert sent["link_id"] == link_id(1) and UPDATE_TIME.fullmatch(sent["update_time"])
    assert sent["user_id"] == UID


@pytest.mark.parametrize("nanosecond", [0, 123456000, 123456789])
def test_every_update_time_has_the_form_the_entry_accepts(nanosecond):
    value = DatetimeWithNanoseconds(2026, 12, 22, 1, 2, 3, nanosecond=nanosecond, tzinfo=timezone.utc)
    assert UPDATE_TIME.fullmatch(value.rfc3339())


@pytest.mark.parametrize("status", ["processed", "rejected", "running", "pending"])
def test_a_link_that_has_not_failed_is_not_retried(status):
    world = World({link_id(1): document(status)})
    response = world.client.post(f"/links/{link_id(1)}/retry")
    assert (response.status_code, response.get_json()) == (409, {"error": "not_failed"})
    assert world.entry.calls == []


@pytest.mark.parametrize("target", [link_id(2), link_id(3), "not-an-id"])
def test_a_retry_of_an_unknown_link_or_of_another_environment_is_404(target):
    world = World({link_id(2): document("failed", env="prod")})
    assert world.client.post(f"/links/{target}/retry").status_code == 404
    assert world.entry.calls == []


# ------------------------------------------------------------------ delete


def files(n=1, env="dev"):
    i = link_id(n)
    feed = [f"{env}/{i}.mp3", f"{env}/{i}.vtt"]
    pipeline = [
        f"{env}/{name}" for name in (
            f"request/{i}.txt", f"extraction/{i}.txt", f"extraction/{i}.blocks.json",
            f"extraction/{i}.site.txt", f"rewrite/{i}.txt", f"rewrite/{i}.sections.json",
            f"audio/{i}.mp3", f"mp3/{i}.mp3", f"feed/{i}.txt", f"outcome/{i}.txt",
        )
    ]
    return feed, pipeline


def test_a_deletion_removes_the_episode_first_and_the_document_last():
    feed, pipeline = files()
    others = files(2)[1] + files(1, "prod")[1]
    world = World({link_id(1): document()}, feed=feed, pipeline=pipeline + others)
    assert world.client.delete(f"/links/{link_id(1)}").status_code == 204
    assert world.store.documents == {} and all(n.startswith("welcome/") for n in world.feed.blobs)
    assert sorted(world.pipeline.blobs) == sorted(others)
    log = world.store.log
    assert [entry.split()[0] for entry in log] == ["feed"] * 2 + ["pipeline"] * 10 + ["document"]
    assert log[0].endswith(".mp3")


def test_a_failed_link_with_no_files_is_deleted():
    world = World({link_id(1): document("failed")})
    assert world.client.delete(f"/links/{link_id(1)}").status_code == 204
    assert world.store.documents == {}


def test_a_deletion_that_failed_keeps_the_row_and_can_be_repeated():
    feed, pipeline = files()
    world = World({link_id(1): document()}, feed=feed, pipeline=pipeline)
    world.pipeline.fail = {f"dev/rewrite/{link_id(1)}.txt"}
    response = world.client.delete(f"/links/{link_id(1)}")
    assert (response.status_code, response.get_json()) == (503, {"error": "incomplete"})
    assert link_id(1) in world.store.documents
    world.pipeline.fail = set()
    assert world.client.delete(f"/links/{link_id(1)}").status_code == 204
    assert world.store.documents == {} and world.pipeline.blobs == {}
    assert world.client.delete(f"/links/{link_id(1)}").status_code == 204


def test_a_link_in_progress_is_not_deleted():
    feed, pipeline = files()
    world = World({link_id(1): document("running")}, feed=feed, pipeline=pipeline)
    response = world.client.delete(f"/links/{link_id(1)}")
    assert (response.status_code, response.get_json()) == (409, {"error": "in_progress"})
    assert world.store.log == []


def test_a_document_changed_during_the_deletion_stays():
    world = World({link_id(1): document("failed")})
    world.store.changed = True
    response = world.client.delete(f"/links/{link_id(1)}")
    assert (response.status_code, response.get_json()) == (409, {"error": "changed"})
    assert link_id(1) in world.store.documents


def test_a_link_of_another_environment_is_left_alone():
    feed, pipeline = files(1, "prod")
    world = World({link_id(1): document(env="prod")}, feed=feed, pipeline=pipeline)
    assert world.client.delete(f"/links/{link_id(1)}").status_code == 204
    assert world.store.log == []


# ------------------------------------------------------------------- audio


def test_the_audio_of_an_episode_whole_and_by_range():
    world = World({link_id(1): document()}, feed=files()[0])
    whole = world.client.get(f"/links/{link_id(1)}/audio")
    assert (whole.status_code, whole.data, whole.headers["Content-Length"]) == (200, AUDIO, "10")
    part = world.client.get(f"/links/{link_id(1)}/audio", headers={"Range": "bytes=2-4"})
    assert (part.status_code, part.data) == (206, b"234")
    assert part.headers["Content-Range"] == "bytes 2-4/10"
    assert world.client.get(f"/links/{link_id(1)}/audio", headers={"Range": "bytes=50-"}).status_code == 416
    assert world.client.get(f"/links/{link_id(2)}/audio").status_code == 404
    assert world.client.get("/links/nope/audio").status_code == 404


# -------------------------------------------------------------------- logs


def test_no_log_line_holds_a_url_a_title_or_an_exception_message(caplog):
    caplog.set_level(logging.DEBUG, logger="linkcast.ui")
    documents = {link_id(1): document(metadata={"title": "secret title"})}
    world = World(documents, entry=Entry(None), pipeline=files()[1])
    world.client.get("/links")
    world.client.post("/links", json={"url": "https://secret.example/a"})
    world.pipeline.fail = set(world.pipeline.blobs)
    world.client.delete(f"/links/{link_id(1)}")
    world.store.documents = None  # the list breaks
    assert world.client.get("/links").status_code == 503
    assert "request method=GET route=/links status=200" in caplog.text
    assert "secret" not in caplog.text and link_id(1) not in caplog.text


def test_it_refuses_to_start_without_its_configuration():
    with pytest.raises(RuntimeError, match="ENTRY_URL"):
        backend.Config.from_env({"ENVIRONMENT": "dev"})
    environ = {name: "1" for name in backend.REQUIRED} | {"ENVIRONMENT": "dev"}
    assert backend.Config.from_env(environ).iap_audience == "1"
    del environ["IAP_AUDIENCE"]
    with pytest.raises(RuntimeError, match="IAP_AUDIENCE"):
        backend.Config.from_env(environ)
    with pytest.raises(RuntimeError, match="ENVIRONMENT"):
        backend.Config.from_env({name: "1" for name in backend.REQUIRED} | {"ENVIRONMENT": "test"})
    assert "API_SECRET" not in backend.REQUIRED


# ------------------------------------------------- two users (#262)


def two_users():
    documents = {
        link_id(1): document(), link_id(2): document(user=BOB), link_id(3): document("running", user=BOB),
        link_id(4): document("failed", user=BOB), link_id(5): document(user=None), link_id(6): document("running"),
        link_id(7): document("failed"),
    }
    feed = [name for n in range(1, 8) for name in files(n)[0]]
    return World(documents, feed=feed)


@pytest.mark.parametrize(
    "email, running, listed", [(ALICE, [6], [7, 1]), (BOB, [3], [4, 2])], ids=["alice", "bob"]
)
def test_the_list_and_the_links_in_progress_hold_only_ones_own(email, running, listed):
    body = two_users().of(email).get("/links").get_json()
    assert [r["id"] for r in body["in_progress"]] == [link_id(n) for n in running]
    assert [r["id"] for r in body["links"]] == [link_id(n) for n in listed]
    assert (body["page"], body["pages"]) == (1, 1)


@pytest.mark.parametrize("email, own", [(ALICE, 1), (BOB, 0)])
def test_the_pages_skip_the_links_of_another_user(email, own):
    documents = {link_id(n): document(user=ALICE if n % 2 else BOB) for n in range(30)}
    world = World(documents)
    pages = [world.of(email).get(f"/links?page={n}").get_json() for n in (1, 2)]
    assert [r["id"] for p in pages for r in p["links"]] == [link_id(n) for n in range(28 + own, -1, -2)]
    assert pages[0]["pages"] == 2


@pytest.mark.parametrize("email, others", [(ALICE, [2, 3, 4, 5, 9]), (BOB, [1, 5, 6, 7, 9])])
def test_a_link_of_another_user_is_as_one_that_does_not_exist(email, others):
    world = two_users()
    for n in others:
        client = world.of(email)
        assert client.get(f"/links/{link_id(n)}/audio").status_code == 404
        assert client.post(f"/links/{link_id(n)}/retry").status_code == 404
        assert client.delete(f"/links/{link_id(n)}").status_code == 204
    assert world.entry.calls == [] and world.store.log == []


@pytest.mark.parametrize("email, own, failed, uid", [(ALICE, 1, 7, UID), (BOB, 2, 4, BOB_UID)], ids=["alice", "bob"])
def test_ones_own_links_are_played_retried_and_deleted(email, own, failed, uid):
    world = two_users()
    assert world.of(email).get(f"/links/{link_id(own)}/audio").data == AUDIO
    assert world.of(email).post(f"/links/{link_id(failed)}/retry").status_code == 202
    assert world.entry.calls[0][1]["user_id"] == uid
    assert world.of(email).delete(f"/links/{link_id(own)}").status_code == 204
    assert link_id(own) not in world.store.documents


@pytest.mark.parametrize("email, uid", [(ALICE, UID), (BOB, BOB_UID)])
def test_a_link_added_in_the_page_belongs_to_the_signed_in_user(email, uid):
    world = World()
    world.of(email).post("/links", json={"url": "https://secret.example/a", "user_id": UID, "user": ALICE})
    assert world.entry.calls[0][1] == {"url": "https://secret.example/a", "user_id": uid}


def test_a_404_of_the_entry_on_a_retry_is_not_found():
    world = World({link_id(1): document("failed")}, entry=Entry(404, {"error": "link not found"}))
    response = world.client.post(f"/links/{link_id(1)}/retry")
    assert (response.status_code, response.get_json()) == (404, {"error": "not_found"})


def test_the_limit_is_the_one_of_the_signed_in_user():
    world = two_users()
    world.user()["daily_limit"] = 7
    assert world.client.get("/links").get_json()["daily_limit"] == 7
    assert world.of(BOB).get("/links").get_json()["daily_limit"] == 50
    world = World(entry=Entry(429, {"error": "daily limit of 7 links reached"}))
    assert world.client.post("/links", json={"url": "https://secret.example/a"}).get_json() == {"error": "daily_limit"}


def test_a_token_of_the_backend_that_cannot_be_had_is_503(monkeypatch):
    world = World()

    def broken(audience):
        raise httpx.ConnectError("secret.example")

    app = backend.create_app(
        backend.Config("dev", "p", "f", "https://entry.example", IAP_AUDIENCE, 50),
        Links(world.store, world.pipeline, world.feed, "dev"),
        AudioStorage(world.feed, "dev/"), world.entry, world.store, broken,
    )
    client = Client(app.test_client(), KEYS, ALICE)
    response = client.post("/links", json={"url": "https://secret.example/a"})
    assert (response.status_code, response.get_json()) == (503, {"error": "unavailable"})
    assert world.entry.calls == []


def test_the_id_token_of_the_backend_is_asked_in_the_full_format(monkeypatch):
    """Without it the token holds no address, and the entry refuses it."""
    asked = []

    def metadata(url, params, **options):
        asked.append(params)
        return httpx.Response(200, text="id-token", request=httpx.Request("GET", url))

    monkeypatch.setattr("linkcast.ui.web.httpx.get", metadata)
    world = World()
    app = backend.create_app(
        backend.Config("dev", "p", "f", "https://entry.example", IAP_AUDIENCE, 50),
        Links(world.store, world.pipeline, world.feed, "dev"),
        AudioStorage(world.feed, "dev/"), world.entry, world.store,
    )
    client = Client(app.test_client(), KEYS, ALICE)
    assert client.post("/links", json={"url": "https://secret.example/a"}).status_code == 202
    assert asked == [{"audience": "linkcast-entry-dev", "format": "full"}]


# ------------------------------------------------------ who is signed in (#262)


@pytest.mark.parametrize("issued, status", [(20, 200), (60, 401)], ids=["inside", "outside"])
def test_the_identity_of_iap_has_30_seconds_of_clock_tolerance(signed, issued, status):
    headers = {"X-LinkCast-Identity": signed.assertion(ALICE, issued=issued)}
    assert World().app.get("/links", headers=headers).status_code == status


ROUTES = [("get", "/links"), ("post", "/links"), ("post", f"/links/{link_id(1)}/retry"),
          ("delete", f"/links/{link_id(1)}"), ("get", f"/links/{link_id(1)}/audio")]
USER_ROUTES = [("get", "/user"), ("post", "/user"), ("post", "/user/tokens/feed"), ("post", "/user/tokens/sending")]


def bad_identity(keys, case):
    """The headers of a request whose identity is missing or wrong."""
    if case == "missing":
        return {}
    options = {
        "expired": {"life": -100},
        "wrong-key": {"key": keys.other_iap},
        "audience": {"audience": IAP_AUDIENCE.replace("-dev", "-prod")},
        "issuer": {"issuer": "https://accounts.google.com"},
        "no-address": {},
        "not-an-address": {},
        "garbage": {},
    }[case]
    email = {"no-address": None, "not-an-address": "alice"}.get(case, ALICE)
    token = "a.b.c" if case == "garbage" else keys.assertion(email, **options)
    return {"X-LinkCast-Identity": token}


def untouched(world):
    return (world.store.people.data, world.store.documents, world.entry.calls, world.store.log)


@pytest.mark.parametrize("method, path", ROUTES + USER_ROUTES)
@pytest.mark.parametrize(
    "case",
    ["missing", "expired", "wrong-key", "audience", "issuer", "no-address", "not-an-address", "garbage"],
)
def test_a_missing_or_invalid_identity_is_401_and_reads_nothing(method, path, case, signed):
    world = two_users()
    before = json.dumps(world.store.people.data, default=str)
    response = world.of(None).open(method, path, headers=bad_identity(signed, case), json={})
    assert (response.status_code, response.get_json()) == (401, {"error": "unauthorized"})
    assert world.store.people.reads == [] and world.store.people.queries == []
    assert json.dumps(world.store.people.data, default=str) == before
    assert world.entry.calls == [] and world.store.log == []


def test_iap_s_own_header_is_not_an_identity_here(signed):
    world = World()
    headers = {"x-goog-iap-jwt-assertion": signed.assertion(ALICE)}
    assert world.of(None).get("/links", headers=headers).status_code == 401


def test_the_keys_of_iap_are_read_with_a_limit(signed):
    World().client.get("/links")
    assert signed.requests == [("https://www.gstatic.com/iap/verify/public_key", 10)]


@pytest.mark.parametrize("method, path", ROUTES + USER_ROUTES)
@pytest.mark.parametrize("broken", ["keys", "firestore"])
def test_keys_or_firestore_that_cannot_be_read_are_503(method, path, broken, signed, caplog):
    caplog.set_level(logging.DEBUG, logger="linkcast.ui")
    world = two_users()
    if broken == "keys":
        signed.down = True
    else:
        world.store.people.down = True
    response = world.client.open(method, path, json={"url": "https://secret.example/a"})
    assert (response.status_code, response.get_json()) == (503, {"error": "unavailable"})
    assert world.entry.calls == [] and world.store.log == []
    assert ALICE not in caplog.text and "secret" not in caplog.text


@pytest.mark.parametrize("method, path", ROUTES + USER_ROUTES)
def test_a_revoked_user_gets_403_everywhere_and_is_not_created_again(method, path):
    world = two_users()
    world.user()["state"] = "revoked"
    before = dict(world.user())
    response = world.client.open(method, path, json={"url": "https://secret.example/a"})
    assert (response.status_code, response.get_json()) == (403, {"error": "revoked"})
    assert world.user() == before and world.entry.calls == [] and world.store.log == []


@pytest.mark.parametrize("method, path", ROUTES + USER_ROUTES[2:])
def test_an_account_with_no_user_is_told_so_and_nothing_is_created(method, path):
    world = two_users()
    response = world.of(CAROL).open(method, path, json={"url": "https://secret.example/a"})
    assert (response.status_code, response.get_json()) == (403, {"error": "no_user"})
    assert len(world.store.people.data["users"]) == 2
    assert world.entry.calls == [] and world.store.log == []


# ------------------------------------------- the address for the page (#354)

ADDRESS_HEADER = "X-LinkCast-Address"


@pytest.mark.parametrize("path", ["/user", "/links", "/sections"])
def test_an_answer_names_the_signed_in_address(path):
    response = World().client.get(path)
    assert (response.status_code, response.headers[ADDRESS_HEADER]) == (200, ALICE)


def test_a_closed_account_and_one_with_no_user_are_named_too():
    world = two_users()
    world.user()["state"] = "revoked"
    response = world.client.get("/links")
    assert (response.status_code, response.headers[ADDRESS_HEADER]) == (403, ALICE)
    response = world.of(CAROL).get("/links")
    assert (response.status_code, response.headers[ADDRESS_HEADER]) == (403, CAROL)


def test_firestore_unreadable_still_names_the_verified_address():
    world = World()
    world.store.people.down = True
    response = world.client.get("/links")
    assert (response.status_code, response.headers[ADDRESS_HEADER]) == (503, ALICE)


def test_an_address_that_is_not_ascii_is_percent_encoded():
    response = World().of("\u00e8va+x@example.com").get("/user")
    assert response.headers[ADDRESS_HEADER] == "%C3%A8va%2Bx@example.com"


@pytest.mark.parametrize("case", ["missing", "expired", "wrong-key", "audience", "garbage"])
def test_an_invalid_identity_names_no_address(case, signed):
    response = World().of(None).get("/user", headers=bad_identity(signed, case))
    assert response.status_code == 401 and ADDRESS_HEADER not in response.headers


def test_keys_that_cannot_be_read_name_no_address(signed):
    signed.down = True
    response = World().client.get("/user")
    assert response.status_code == 503 and ADDRESS_HEADER not in response.headers


# ------------------------------------------------------- the first sign-in (#262)


def test_a_get_never_creates_a_user():
    world = World()
    assert world.of(CAROL).get("/user").get_json() == {"user": "none"}
    assert world.of(ALICE).get("/user").get_json() == {"user": "exists"}
    assert len(world.store.people.data["users"]) == 2


def test_the_first_sign_in_creates_the_user_and_returns_the_two_tokens():
    world = World()
    response = world.of("  Carol@Example.com ").post("/user")
    assert response.status_code == 201 and response.headers["Cache-Control"] == "no-store"
    tokens = response.get_json()
    assert sorted(tokens) == ["feed", "sending"]
    entry = world.user(CAROL)
    assert (entry["email"], entry["environment"], entry["state"]) == (CAROL, "dev", "active")
    assert entry["feed_token"] == users.hash_token(tokens["feed"])
    assert entry["sending_token"] == users.hash_token(tokens["sending"])
    assert "daily_limit" not in entry
    assert not [t for t in tokens.values() if t in str(world.store.people.data)]
    assert world.of(CAROL).get("/user").get_json() == {"user": "exists"}
    body = world.of(CAROL).get("/links").get_json()
    assert (len(body["links"]), body["in_progress"], body["daily_limit"]) == (1, [], 50)


def test_a_second_sign_in_creates_nothing_and_shows_no_token():
    world = World()
    world.of(CAROL).post("/user")
    before = dict(world.user(CAROL))
    response = world.of(CAROL).post("/user")
    assert (response.status_code, response.get_json()) == (409, {"error": "exists"})
    assert world.user(CAROL) == before


def test_two_first_sign_ins_at_once_create_one_user_with_one_pair(monkeypatch):
    world = World()
    read = users.get

    def both_read_before_either_writes(*args):
        found = read(*args)
        if found is None:
            monkeypatch.setattr(users, "get", read)
            world.first = world.of(CAROL).post("/user")
        return found

    monkeypatch.setattr(users, "get", both_read_before_either_writes)
    second = world.of(CAROL).post("/user")
    assert world.first.status_code == 201
    assert (second.status_code, second.get_json()) == (409, {"error": "exists"})
    assert world.user(CAROL)["feed_token"] == users.hash_token(world.first.get_json()["feed"])


@pytest.mark.parametrize("when", ["before", "after"])
def test_a_first_sign_in_that_fails_before_or_after_the_write(monkeypatch, when):
    world = World()
    write = Batch.commit

    def fails(batch):
        if when == "after":
            write(batch)
        raise google_exceptions.ServiceUnavailable("secret.example")

    monkeypatch.setattr(Batch, "commit", fails)
    assert world.of(CAROL).post("/user").status_code == 503
    monkeypatch.setattr(Batch, "commit", write)
    if when == "before":
        assert world.of(CAROL).get("/user").get_json() == {"user": "none"}
        assert world.of(CAROL).post("/user").status_code == 201
    else:
        assert world.of(CAROL).get("/user").get_json() == {"user": "exists"}
        assert world.of(CAROL).post("/user").status_code == 409
        # The values never seen are regenerated in "Connections".
        assert world.of(CAROL).post("/user/tokens/feed").status_code == 200


def test_the_maintainer_finds_the_links_and_the_tokens_of_before():
    world = two_users()
    before = dict(world.user())
    assert world.client.get("/user").get_json() == {"user": "exists"}
    assert world.client.post("/user").status_code == 409
    assert world.user() == before
    assert [r["id"] for r in world.client.get("/links").get_json()["links"]] == [link_id(7), link_id(1)]


def test_each_row_has_its_sizes_and_what_is_missing_or_invalid_is_none():
    documents = {
        link_id(0): document(metadata={"article_bytes": "14200", "rewrite_bytes": "6800", "mp3_bytes": "7900000"}),
        link_id(1): document(metadata={"article_bytes": "0", "rewrite_bytes": "1.5", "mp3_bytes": "\u00b2"}),
        link_id(2): document(),
    }
    rows = World(documents).client.get("/links").get_json()["links"]
    missing = {"article": None, "rewrite": None, "mp3": None}
    assert [r["sizes"] for r in rows] == [missing, missing, {"article": 14200, "rewrite": 6800, "mp3": 7900000}]


# ------------------------------------------------------ the welcome episode (#267)


def test_a_new_user_has_one_episode_in_their_page_only_and_no_link_counted():
    world = World()
    assert world.of(CAROL).post("/user").status_code == 201
    (row,) = world.of(CAROL).get("/links").get_json()["links"]
    assert (row["title"], row["url"], row["source"], row["status"], row["duration"]) == (
        TITLE, PAGE, None, "processed", 61,
    )
    assert row["id"] not in [r["id"] for r in world.client.get("/links").get_json()["links"]]
    audio = world.of(CAROL).get(f"/links/{row['id']}/audio")
    assert (audio.status_code, audio.data) == (200, b"mp3-welcome")
    assert world.client.get(f"/links/{row['id']}/audio").status_code == 404
    assert world.entry.calls == [] and "daily_limits" not in world.store.people.data


def test_the_welcome_episode_is_deleted_as_any_other_and_the_template_stays():
    world = World()
    world.of(CAROL).post("/user")
    (row,) = world.of(CAROL).get("/links").get_json()["links"]
    assert world.of(CAROL).delete(f"/links/{row['id']}").status_code == 204
    assert world.of(CAROL).get("/links").get_json()["links"] == []
    assert not [n for n in world.feed.blobs if n.startswith("dev/")]
    assert welcome.MP3 in world.feed.blobs and welcome.VTT in world.feed.blobs


def test_a_first_sign_in_with_no_template_creates_nothing(caplog):
    world = World()
    del world.welcome.blobs[welcome.MP3]
    response = world.of(CAROL).post("/user")
    assert (response.status_code, response.get_json()) == (503, {"error": "unavailable"})
    assert world.of(CAROL).get("/user").get_json() == {"user": "none"}
    assert world.welcome.writes == [] and world.store.documents == {}
    assert "NoTemplate" in caplog.text


def test_the_address_of_the_page_is_optional():
    environ = {name: "1" for name in backend.REQUIRED} | {"ENVIRONMENT": "dev"}
    assert backend.Config.from_env(environ).page_url == ""
    assert backend.Config.from_env(environ | {"PAGE_URL": PAGE}).page_url == PAGE


# ------------------------------------------------------------ "Connections" (#262)


def finds(world, kind, token):
    found = users.find(world.store.people, "dev", kind, token)
    return found and found.email


@pytest.mark.parametrize("kind, other", [("feed", "sending"), ("sending", "feed")])
def test_a_regeneration_replaces_ones_own_value_only(kind, other):
    world = World()
    bob = dict(world.user(BOB))
    before = dict(world.user())
    response = world.client.post(f"/user/tokens/{kind}", json={"user_id": BOB_UID})
    assert response.status_code == 200 and response.headers["Cache-Control"] == "no-store"
    token = response.get_json()["token"]
    old = {"feed": "alice-feed", "sending": "alice-own"}
    service = {"feed": "service-feed", "sending": SECRET}
    assert finds(world, kind, token) == ALICE and finds(world, kind, old[kind]) is None
    assert finds(world, other, old[other]) == ALICE
    assert finds(world, "feed", "service-feed") == ALICE and finds(world, "sending", SECRET) == ALICE
    assert world.user() == {**before, f"{kind}_token": users.hash_token(token)}
    assert world.user(BOB) == bob and token not in str(world.store.people.data)


def test_two_regenerations_at_once_one_wins(monkeypatch):
    world = World()
    replace = users.replace_token

    def while_another_page_does_the_same(client, user, kind):
        monkeypatch.setattr(users, "replace_token", replace)
        world.other = world.client.post("/user/tokens/feed")
        return replace(client, user, kind)

    monkeypatch.setattr(users, "replace_token", while_another_page_does_the_same)
    response = world.client.post("/user/tokens/feed")
    assert (response.status_code, response.get_json()) == (409, {"error": "changed"})
    assert finds(world, "feed", world.other.get_json()["token"]) == ALICE


def test_only_the_two_kinds_are_regenerated():
    assert World().client.post("/user/tokens/service_feed").status_code == 404


def test_no_address_and_no_token_in_a_log_of_any_route(caplog, signed):
    caplog.set_level(logging.DEBUG, logger="linkcast.ui")
    world = World()
    tokens = world.of(CAROL).post("/user").get_json()
    new = world.of(CAROL).post("/user/tokens/feed").get_json()["token"]
    world.of(CAROL).get("/user")
    world.of(None).get("/user", headers=bad_identity(signed, "audience"))
    world.user(CAROL)["state"] = "revoked"
    world.of(CAROL).get("/links")
    world.store.people.down = True
    world.of(CAROL).post("/user")
    assert "request method=POST route=/user status=201" in caplog.text
    for secret in (*tokens.values(), new, CAROL, "carol", "eyJ"):
        assert secret not in caplog.text


# ----------------------------------------------------------- customize (#305)


def stored(world):
    return world.store.people.data.get(sections.COLLECTION, {})


def test_the_sections_are_the_defaults_with_their_maxima_and_no_technical_part():
    body = World().client.get("/sections").get_json()["sections"]
    assert [s["name"] for s in body] == list(sections.FIELDS)
    for item in body:
        name = item["name"]
        assert item == {
            "name": name, "text": sections.FUNCTIONAL[name], "customized": False, "maximum": sections.MAXIMA[name],
        }
    sent = json.dumps(body)
    for technical in sections.TECHNICAL.values():
        assert technical not in sent


def test_saving_and_restoring_change_only_the_section_of_the_signed_in_user():
    world = World()
    response = world.client.post("/sections/approach", json={"text": "**mine**"})
    assert (response.status_code, response.get_json()) == (200, {"text": "**mine**", "customized": True})
    assert world.of(BOB).post("/sections/approach", json={"text": "bob's"}).status_code == 200
    assert stored(world) == {f"{UID}-default": {"approach": "**mine**"}, f"{BOB_UID}-default": {"approach": "bob's"}}
    texts = {s["name"]: s for s in world.client.get("/sections").get_json()["sections"]}
    assert (texts["approach"]["text"], texts["approach"]["customized"]) == ("**mine**", True)
    assert not texts["limits"]["customized"]
    assert world.of(BOB).post("/sections/approach/restore").status_code == 200
    assert stored(world) == {f"{UID}-default": {"approach": "**mine**"}, f"{BOB_UID}-default": {}}
    response = world.client.post("/sections/approach/restore")
    assert response.get_json() == {"text": sections.FUNCTIONAL["approach"], "customized": False}


@pytest.mark.parametrize(
    "body, code",
    [
        ({"text": ""}, "empty"),
        ({"text": "  \n"}, "empty"),
        ({"text": "#\n- \n> "}, "empty"),
        ({"text": "x" * 2001}, "too_long"),
        ({"text": 5}, "invalid"),
        ({}, "invalid"),
        (["text"], "invalid"),
    ],
)
def test_a_text_that_is_refused_is_not_stored(body, code):
    world = World()
    response = world.client.post("/sections/approach", json=body)
    assert (response.status_code, response.get_json()) == (400, {"error": code})
    assert stored(world) == {}


@pytest.mark.parametrize("path", ["/sections/nope", "/sections/nope/restore", "/sections/__name__"])
def test_an_unknown_section_is_refused(path):
    world = World()
    assert world.client.post(path, json={"text": "x"}).status_code == 404
    assert stored(world) == {}


@pytest.mark.parametrize("method, path", [("get", "/sections"), ("post", "/sections/who"), ("post", "/sections/who/restore")])
@pytest.mark.parametrize(
    "address, status, code", [(None, 401, "unauthorized"), (CAROL, 403, "no_user"), (BOB, 403, "revoked")]
)
def test_the_texts_are_of_a_signed_in_active_user_only(method, path, address, status, code):
    world = World()
    world.user(BOB)["state"] = "revoked"
    client = world.of(address)
    response = client.open(method, path, json={"text": "x"}) if method == "post" else client.get(path)
    assert (response.status_code, response.get_json()) == (status, {"error": code})
    assert stored(world) == {}


def test_firestore_unreadable_is_503_and_no_text_of_a_user_is_logged(caplog):
    caplog.set_level(logging.DEBUG)
    world = World()
    assert world.client.post("/sections/who", json={"text": "secret-words"}).status_code == 200

    def failing(name):
        if name == sections.COLLECTION:
            raise google_exceptions.ServiceUnavailable("secret-words")
        return world.store.people.collection(name)

    world.store.collection = failing
    for response in (world.client.get("/sections"), world.client.post("/sections/who", json={"text": "secret-words"})):
        assert (response.status_code, response.get_json()) == (503, {"error": "unavailable"})
    assert "secret-words" not in caplog.text and ALICE not in caplog.text
