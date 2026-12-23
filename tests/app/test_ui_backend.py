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
from linkcast.pipeline.entry import users
from user_fakes import FakeFirestore, add_user
from linkcast.storage import AudioStorage
from linkcast.ui.backend import app as backend
from linkcast.ui.backend.links import Links

NOW = datetime.now(timezone.utc)
SECRET = "test-secret-value"
AUDIO = b"0123456789"
ALICE, BOB = "alice@example.com", "bob@example.com"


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
    """The Firestore client: the collection ``links``, and ``users`` in ``people``."""

    def __init__(self, documents):
        self.documents, self.changed, self.log = documents, False, []
        self.people = FakeFirestore()
        add_user(self.people, ALICE, service_sending_token=SECRET)
        add_user(self.people, BOB, sending_token="bob-own")

    def collection(self, name):
        if name == "users":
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

    def write_option(self, last_update_time):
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


class World:
    def __init__(self, documents=None, entry=None, feed=(), pipeline=()):
        self.store = Store(documents or {})
        self.pipeline = Bucket(pipeline, self.store, "pipeline")
        self.feed = Bucket(feed, self.store, "feed")
        self.entry = entry or Entry()
        config = backend.Config("dev", "p", "f", "https://entry.example", SECRET, 50)
        links = Links(self.store, self.pipeline, self.feed, "dev")
        app = backend.create_app(config, links, AudioStorage(self.feed, "dev/"), self.entry, self.store)
        self.client = app.test_client()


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
    assert (url, sent) == ("https://entry.example/links", {"url": "https://secret.example/a"})
    assert headers == {"Authorization": f"Bearer {SECRET}"}


@pytest.mark.parametrize(
    "fields", [{"status": "failed"}, {"status": "running", "updated": at(hours=2)}], ids=["failed", "stopped"]
)
def test_a_retry_sends_the_link_and_its_update_time(fields):
    world = World({link_id(1): document(**fields)})
    assert world.client.post(f"/links/{link_id(1)}/retry").status_code == 202
    url, sent, _ = world.entry.calls[0]
    assert url == "https://entry.example/retry"
    assert sent["link_id"] == link_id(1) and UPDATE_TIME.fullmatch(sent["update_time"])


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
    assert world.store.documents == {} and world.feed.blobs == {}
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


# ------------------------------------------- the maintainer's page only (#260)


def two_users():
    documents = {
        link_id(1): document(), link_id(2): document(user=BOB), link_id(3): document("running", user=BOB),
        link_id(4): document("failed", user=BOB), link_id(5): document(user=None), link_id(6): document("running"),
    }
    feed = [name for n in range(1, 7) for name in files(n)[0]]
    return World(documents, feed=feed)


def test_the_list_and_the_links_in_progress_hold_only_the_maintainers():
    body = two_users().client.get("/links").get_json()
    assert [r["id"] for r in body["in_progress"]] == [link_id(6)]
    assert [r["id"] for r in body["links"]] == [link_id(1)]
    assert (body["page"], body["pages"]) == (1, 1)


def test_the_pages_skip_the_links_of_another_user():
    documents = {link_id(n): document(user=ALICE if n % 2 else BOB) for n in range(30)}
    world = World(documents)
    pages = [world.client.get(f"/links?page={n}").get_json() for n in (1, 2)]
    assert [r["id"] for p in pages for r in p["links"]] == [link_id(n) for n in range(29, 0, -2)]
    assert pages[0]["pages"] == 2


@pytest.mark.parametrize("n", [2, 4, 5, 9])
def test_a_link_of_another_user_is_as_one_that_does_not_exist(n):
    world = two_users()
    assert world.client.get(f"/links/{link_id(n)}/audio").status_code == 404
    assert world.client.post(f"/links/{link_id(n)}/retry").status_code == 404
    assert world.client.delete(f"/links/{link_id(n)}").status_code == 204
    assert world.entry.calls == [] and world.store.log == []


def test_the_audio_of_an_own_link_is_played():
    assert two_users().client.get(f"/links/{link_id(1)}/audio").data == AUDIO


def test_a_404_of_the_entry_on_a_retry_is_not_found():
    world = World({link_id(1): document("failed")}, entry=Entry(404, {"error": "link not found"}))
    response = world.client.post(f"/links/{link_id(1)}/retry")
    assert (response.status_code, response.get_json()) == (404, {"error": "not_found"})


def test_the_limit_is_the_one_of_the_maintainer():
    world = two_users()
    world.store.people.data["users"][users.user_id("dev", ALICE)]["daily_limit"] = 7
    assert world.client.get("/links").get_json()["daily_limit"] == 7
    world.entry = None
    world = World(entry=Entry(429, {"error": "daily limit of 7 links reached"}))
    assert world.client.post("/links", json={"url": "https://secret.example/a"}).get_json() == {"error": "daily_limit"}


ROUTES = [("get", "/links"), ("post", "/links"), ("post", f"/links/{link_id(1)}/retry"),
          ("delete", f"/links/{link_id(1)}"), ("get", f"/links/{link_id(1)}/audio")]


@pytest.mark.parametrize("method, path", ROUTES)
@pytest.mark.parametrize("broken", ["revoked", "down"])
def test_without_the_maintainer_every_route_is_503_and_does_nothing(method, path, broken, caplog):
    caplog.set_level(logging.DEBUG, logger="linkcast.ui")
    world = two_users()
    if broken == "down":
        world.store.people.down = True
    else:
        world.store.people.data["users"][users.user_id("dev", ALICE)]["state"] = "revoked"
    response = getattr(world.client, method)(path, json={"url": "https://secret.example/a"})
    assert (response.status_code, response.get_json()) == (503, {"error": "unavailable"})
    assert world.entry.calls == [] and world.store.log == []
    assert SECRET not in caplog.text and ALICE not in caplog.text
