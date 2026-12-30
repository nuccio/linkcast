"""``linkcast-ctl verify --env dev|prod`` (#278, design #283; ``prod``: #357), with fake stores.

Nothing here touches the network or the real GCP project: Firestore, the two
buckets, the entry, ``gcloud`` and the HTTP client are fakes. The feed is served
by the real feed service on those fakes.
"""

import base64
import json
import re
import subprocess
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import pytest
import requests
from google.api_core import exceptions as google_exceptions

from conftest import FakeBucket
from linkcast import ctl, verify, welcome
from linkcast.app import Config, create_app
from linkcast.pipeline import episode
from linkcast.pipeline.captions import mp3_seconds, webvtt
from linkcast.pipeline.entry import users
from linkcast.storage import AudioStorage
from user_fakes import FakeFirestore, add_user
from welcome_fakes import Writable

ADDRESS = "test-user@example.com"
OTHER = "other@example.com"
ENVIRON = {
    "PROJECT_ID": "proj-secret",
    "REGION": "europe-west1",
    "PIPELINE_BUCKET": "pipe-b",
    "BUCKET_NAME": "feed-b",
    "TEST_USER": ADDRESS,
}
NOW = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
UID = users.user_id("dev", ADDRESS)
ENTRY = "https://entry.secret-service.test"
FEED = "https://feed.secret-service.test"
RUN_LINK = "20261224-120100-abcdef"
OTHER_LINK = "20261220-110000-eeeeee"
EXECUTION = "exec-run-1"

# 24 ms frames of 32 kbit/s at 24 kHz mono: MPEG 2 Layer III, 96 bytes each.
FRAME = b"\xff\xf3\x44\xc4" + b"\0" * 92


def mp3(seconds: float) -> bytes:
    return FRAME * round(seconds / mp3_seconds(FRAME))


def marked(seconds: float, mark: bytes) -> bytes:
    """Frames told apart from the others by their content."""
    return (FRAME[:4] + mark * 92) * round(seconds / mp3_seconds(FRAME))


# What the episode says (#324): the title, the brief and the body.
SPOKEN = (
    "Dictionary comprehensions for Python.\n"
    "The proposal asks for a short way to build a mapping from any iterable.\n"
    "Today a r\u00e9sum\u00e9 of the idea is simple.\n"
    "Lists already have their own compact form, and readers know it well.\n"
    "A mapping still needs a loop or a call with a generator inside.\n"
    "The authors want braces, a key, a colon, a value and then the loop.\n"
    "Conditions can follow, exactly as they do for lists.\n"
    "The change is small, the gain in clarity is large, and the document is final."
)
SAID = SPOKEN.split()
START, END = " ".join(SAID[:20]), " ".join(SAID[-20:])
OTHER_WORDS = "zebra quartz violin lantern meadow copper anchor walnut glacier ribbon"


def episode_audio(seconds: float = 100) -> bytes:
    """An episode as the mp3 step builds it, about ``seconds`` long."""
    title, brief = marked(3, b"\x01"), marked(4, b"\x02")
    rest = seconds - mp3_seconds(episode.assemble(title, brief, b""))
    return episode.assemble(title, brief, marked(rest, b"\x03"))


class Database(FakeFirestore):
    def check(self, options):
        if self.down:
            raise RuntimeError("firestore down")


class Blob(Writable):
    def delete(self):
        if self.bucket.blobs.pop(self.name, None) is None:
            raise google_exceptions.NotFound(self.name)


class Bucket(FakeBucket):
    def __init__(self):
        super().__init__([])
        self.writes, self.fail = [], set()

    def fail_if(self, name):
        pass

    def blob(self, name):
        found = self.blobs.get(name)
        blob = Blob(self, name, found.data if found else b"")
        blob.metadata = found.metadata if found else None
        return blob


class Storage:
    def __init__(self):
        self.buckets = {"feed-b": Bucket(), "pipe-b": Bucket()}

    def bucket(self, name):
        return self.buckets[name]

    def list_blobs(self, name, prefix=""):
        return [self.buckets[name].blob(b.name) for b in self.buckets[name].list_blobs(prefix=prefix)]


class Speech:
    """The authorized HTTP session of Speech-to-Text."""

    def __init__(self, world):
        self.world = world

    def post(self, url, json=None, timeout=None):
        audio = base64.b64decode(json["content"])
        self.world.speech_calls.append({"url": url, "json": json, "timeout": timeout, "audio": audio})
        answer = self.world.speech_answers.pop(0) if self.world.speech_answers else 200
        if isinstance(answer, BaseException):
            raise answer
        if answer != 200:
            return Response(answer, dumps({"error": {"message": "secret-body of proj-secret"}}))
        piece = "start" if self.world.audio.startswith(audio) else "end"
        assert piece == "start" or self.world.audio.endswith(audio)
        heard = self.world.heard[piece].split()
        results = [{"alternatives": [{"transcript": " ".join(part)}]} for part in (heard[:5], heard[5:]) if part]
        return Response(200, dumps({"results": results} if results else {}))


class Response:
    def __init__(self, status_code, content=b"", headers=None):
        self.status_code, self.content, self.headers = status_code, content, headers or {}

    def json(self):
        return json.loads(self.content)


class World:
    """One world: stores, the two public services, ``gcloud`` and the clock."""

    def __init__(self, env="dev"):
        self.env, self.uid, self.now = env, users.user_id(env, ADDRESS), NOW
        self.db, self.storage = Database(), Storage()
        self.feed_bucket = self.storage.buckets["feed-b"]
        self.pipeline_bucket = self.storage.buckets["pipe-b"]
        for name, data, metadata in (
            (welcome.TEXT, b"T\nB\n", None),
            (welcome.VTT, b"WEBVTT\n", None),
            (welcome.MP3, mp3(20), {"title": "Welcome", "duration": "20"}),
        ):
            self.put("feed-b", name, data, metadata)
        add_user(self.db, OTHER, env, feed_token="other-feed", sending_token="other-send")
        self.db.data["links"] = {
            OTHER_LINK: {"environment": env, "user": OTHER, "status": "processed", "execution": "old"}
        }
        self.put("feed-b", f"{env}/{OTHER_LINK}.mp3", mp3(5))
        self.put("feed-b", f"{env}/{OTHER_LINK}.vtt", b"WEBVTT\n")
        self.put("feed-b", f"{env}/test-episode.mp3", mp3(5))
        self.db.data["daily_limits"] = {f"{users.user_id(env, OTHER)}-2026-12-24": {"count": 1}}

        app = create_app(
            Config(audio_bucket="feed-b", audio_prefix=f"{env}/", feed_title="LinkCast"),
            AudioStorage(self.feed_bucket, f"{env}/"),
            self.db,
        )
        self.feed = app.test_client()

        self.audio = episode_audio()
        self.heard = {"start": START, "end": END}  # what Speech-to-Text hears in each piece
        self.speech_answers = []  # for the next calls: a status or an exception
        self.speech_calls, self.speech_sessions = [], 0
        self.metadata = {"duration": "100", "rewrite_words": "240", "title": "Secret title"}
        self.fail_run = None  # (stage, reason)
        self.states = []  # the states `describe` gives before the final one
        self.cancel_ends = True
        self.cancelled, self.gcloud, self.requests, self.logs = [], [], [], []
        self.ingress = "all"
        self.logs_fail = False
        self.interrupt_at = None  # a part of a URL: Ctrl-C at that request
        self.explode_at = None  # a part of a URL: an unexpected error at that request
        self.patch_http = lambda method, url, response: response
        self.sleeps = []
        self.time = 0.0  # the monotonic clock, moved by the waits and the calls
        self.call_seconds = 0  # how long a call of `workflows executions` takes
        self.hanging = []  # the verbs whose next call takes an hour
        self.cancelled_at = self.described_at = None
        self.executions = {}  # id -> state

    # ---------------------------------------------------------------- stores

    def put(self, bucket, name, data, metadata=None):
        blob = self.storage.buckets[bucket].blob(name)
        blob.metadata = metadata
        blob.upload_from_string(data, "audio/mpeg")
        self.storage.buckets[bucket].blobs[name].time_created = NOW

    def query(self, sql, env, **arrays):
        raise AssertionError("verify runs no query")

    def clients(self, config, credentials=None):
        return ctl.Clients(
            storage=self.storage, firestore=self.db, query=self.query, field_filter=field_filter,
            recognition=self.recognition,
        )

    # ---------------------------------------------------------------- Speech-to-Text

    def recognition(self):
        self.speech_sessions += 1
        return Speech(self)

    # ---------------------------------------------------------------- HTTP

    def request(self, method, url, headers=None, json=None, **options):
        headers = headers or {}
        self.requests.append((method, url))
        if self.interrupt_at and self.interrupt_at in url:
            self.interrupt_at = None
            raise KeyboardInterrupt
        if self.explode_at and self.explode_at in url:
            self.explode_at = None
            raise RuntimeError(f"boom {url} {ADDRESS}")
        if url.startswith(ENTRY):
            response = self.entry(method, url, headers, json)
        else:
            parts = urlsplit(url)
            flask = self.feed.open(parts.path, method=method, headers=headers, base_url=FEED)
            response = Response(flask.status_code, flask.data, dict(flask.headers))
        return self.patch_http(method, url, response)

    def entry(self, method, url, headers, body):
        token = headers.get("Authorization", "").removeprefix("Bearer ")
        user = users.find(self.db, self.env, "sending", token)
        if user is None:
            return Response(401)
        if body is None:
            return Response(400)
        assert body == {"url": verify.ARTICLE_URL, "brief": ""}
        self.executions[EXECUTION] = "ACTIVE"
        self.db.data["links"][RUN_LINK] = {
            "environment": self.env, "user": user.email, "status": "running", "stage": "rewrite",
            "execution": EXECUTION, "metadata": {}, "url": body["url"],
        }
        self.db.data.setdefault("daily_limits", {})[f"{user.id}-2026-12-24"] = {"count": 1}
        for folder in ("request", "rewrite", "audio"):
            self.put("pipe-b", f"{self.env}/{folder}/{RUN_LINK}.txt", b"x")
        return Response(202, dumps({"execution": EXECUTION}))

    def finish_run(self):
        """The workflow ends: the link and its files, or the error."""
        link = self.db.data["links"].get(RUN_LINK)
        if self.fail_run:
            self.executions[EXECUTION] = "FAILED"
            stage, reason = self.fail_run
            link.update(status="failed", stage=stage, error={"step": stage, "reason": reason, "kind": "transient"})
            return
        self.executions[EXECUTION] = "SUCCEEDED"
        link.update(status="processed", stage="feed", metadata=dict(self.metadata))
        # No cue covers the final pause (#304).
        transcript = webvtt([(SPOKEN, mp3_seconds(self.audio) - episode.FINAL_PAUSE)])
        self.put("feed-b", f"{self.env}/{RUN_LINK}.mp3", self.audio, {"title": "Secret title", "duration": "100"})
        self.put("feed-b", f"{self.env}/{RUN_LINK}.vtt", self.vtt or transcript.encode())
        self.executions[EXECUTION] = self.end_state or "SUCCEEDED"
        link.update(self.end_link)

    vtt = None

    # ---------------------------------------------------------------- the clock

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.time += seconds

    def take(self, argv, timeout):
        """The time of one call of `workflows executions`; a timeout cuts it."""
        verb = argv[3]
        takes = self.call_seconds
        if verb in self.hanging:
            self.hanging.remove(verb)
            takes = 3600
        if timeout is not None and takes > timeout:
            self.time += timeout
            raise subprocess.TimeoutExpired(argv, timeout)
        self.time += takes
        if verb == "describe":
            self.described_at = self.time
        else:
            self.cancelled_at = self.time

    # ---------------------------------------------------------------- gcloud

    def run(self, argv, **options):
        self.gcloud.append(argv)
        out = ""
        if argv[1:3] == ["workflows", "executions"]:
            self.take(argv, options.get("timeout"))
        if argv[1:4] == ["run", "services", "describe"]:
            url = ENTRY if "entry" in argv[4] else FEED
            out = json.dumps({
                "metadata": {"annotations": {"run.googleapis.com/ingress": self.ingress}},
                "status": {"url": url},
            })
        elif argv[1:4] == ["workflows", "executions", "describe"]:
            if self.failed_describes:
                self.failed_describes -= 1
                return subprocess.CompletedProcess(argv, 1, "", f"ERROR: proj-secret {ADDRESS}")
            execution = argv[4]
            assert f"--workflow=linkcast-episode-{self.env}" in argv
            if execution == EXECUTION and self.executions.get(execution) == "ACTIVE" and execution not in self.cancelled:
                if self.states:
                    out = self.states.pop(0)
                    if out == "done":
                        self.finish_run()
                        out = self.executions[execution]
                elif self.hang:
                    out = "ACTIVE"
                else:
                    self.finish_run()
                    out = self.executions[execution]
            else:
                out = self.executions.get(execution, "SUCCEEDED")
        elif argv[1:4] == ["workflows", "executions", "cancel"]:
            self.cancelled.append(argv[4])
            if self.cancel_ends:
                self.executions[argv[4]] = "CANCELLED"
        elif argv[1:3] == ["logging", "read"]:
            if self.logs_fail:
                return subprocess.CompletedProcess(argv, 1, "", f"ERROR: proj-secret {ADDRESS}")
            out = json.dumps(self.logs)
        else:
            raise AssertionError(argv)
        return subprocess.CompletedProcess(argv, 0, out + "\n", "")

    hang = False
    failed_describes = 0
    end_state, end_link = None, {}

    def main(self, *argv, environ=ENVIRON):
        return ctl.main(
            list(argv) or ["verify", "--env", self.env],
            environ=environ,
            build_clients=self.clients,
            run=self.run,
            now=lambda: self.now,
        )

    def mine(self):
        """Everything of the test user that is still stored."""
        links = [i for i, d in self.db.data["links"].items() if d.get("user") == ADDRESS]
        files = [n for b in self.storage.buckets.values() for n in b.blobs if RUN_LINK in n]
        counters = [i for i in self.db.data.get("daily_limits", {}) if i.startswith(self.uid)]
        entry = [self.uid] if self.uid in self.db.data["users"] else []
        texts = [i for i in self.db.data.get("section_texts", {}) if i.startswith(self.uid)]
        return links + files + counters + entry + texts


def dumps(value):
    return json.dumps(value).encode()


class Filter:
    def __init__(self, field, op, value):
        self.field_path, self.op_string, self.value = field, op, value


def field_filter(field, op, value):
    return Filter(field, op, value)


def installed(monkeypatch, w):
    monkeypatch.setattr(verify, "http_client", lambda: w)
    monkeypatch.setattr(verify, "sleep", w.sleep)
    monkeypatch.setattr(verify, "clock", lambda: w.time)
    return w


@pytest.fixture
def world(monkeypatch):
    # In a worker session the tool uses the application default credentials.
    monkeypatch.setitem(ENVIRON, "AGENT_ROLE", "worker")
    return installed(monkeypatch, World())


@pytest.fixture(params=["dev", "prod"])
def env_world(request, monkeypatch):
    """Each environment; ``prod`` is the maintainer's, with the login of ``gcloud``."""
    if request.param == "dev":
        monkeypatch.setitem(ENVIRON, "AGENT_ROLE", "worker")
    else:
        monkeypatch.setattr(ctl.GcloudToken, "credentials", lambda self, project: None)
    return installed(monkeypatch, World(request.param))


def lines(out: str) -> dict[str, str]:
    """The check lines by name."""
    found = {}
    for name in verify.CHECKS:
        match = re.search(rf"^{name}: (.*)$", out, flags=re.MULTILINE)
        if match:
            found[name] = match.group(1)
    return found


def run(world, capsys, **options):
    code = world.main(**options)
    captured = capsys.readouterr()
    return code, lines(captured.out), captured.out + captured.err


PRIVATE = (ADDRESS, OTHER, "proj-secret", "secret-service", "Secret title", "feed-b", "pipe-b")


def assert_private_stays_private(text, world):
    for value in PRIVATE:
        assert value not in text, value
    assert not re.search(r"[A-Za-z0-9_-]{40,}", text)


# ------------------------------------------------------------------ the good run


def test_a_good_run_passes_every_check_and_leaves_nothing(env_world, capsys):
    world, env = env_world, env_world.env
    other_before = dict(world.db.data["links"])
    code, result, text = run(world, capsys)
    assert code == 0, text
    assert list(result) == list(verify.CHECKS)
    assert result["Duration"] == "ok (144 words per minute)"
    for name, value in result.items():
        assert value.startswith("ok"), (name, value)
    assert world.mine() == []
    assert set(world.db.data["links"]) == set(other_before)
    assert f"{env}/{OTHER_LINK}.mp3" in world.feed_bucket.blobs
    assert f"{env}/test-episode.mp3" in world.feed_bucket.blobs
    assert len(world.db.data["daily_limits"]) == 1
    # The services, the workflow and the files are those of the environment.
    described = [argv[4] for argv in world.gcloud if argv[1:4] == ["run", "services", "describe"]]
    assert described == [f"linkcast-entry-{env}", f"linkcast-feed-{env}"]
    workflows = {a for argv in world.gcloud for a in argv if a.startswith("--workflow=")}
    assert workflows == {f"--workflow=linkcast-episode-{env}"}
    assert all(name.startswith((f"{env}/", "welcome/")) for name in world.feed_bucket.blobs)
    # No step error: the links of other users are not read.
    assert not [s for s in world.db.selects if s == ("links", ["environment", "updated"])]
    assert "What stays" in text and "no end" in text
    assert 30 in world.sleeps
    assert_private_stays_private(text, world)


def test_the_user_and_the_mark_are_in_one_write(world, capsys):
    writes = []
    original = world.db.batch

    def batch():
        made = original()
        create = made.create
        made.create = lambda ref, data: (writes.append((ref.name, data)), create(ref, data))
        return made

    world.db.batch = batch
    run(world, capsys)
    entry = dict(writes)["users"]
    assert entry["test_user"] is True and entry["feed_token"] and entry["sending_token"]


def test_a_user_created_in_the_normal_way_has_no_mark():
    db, bucket = Database(), Bucket()
    for name, metadata in ((welcome.VTT, None), (welcome.MP3, {"title": "t", "duration": "1"})):
        blob = bucket.blob(name)
        blob.metadata = metadata
        blob.upload_from_string(b"x", "audio/mpeg")
    welcome.create_user(db, bucket, "dev", ADDRESS, {"feed_token": "h"}, "", NOW)
    assert "test_user" not in db.data["users"][UID]


# ------------------------------------------------------------------ refusals


def test_a_worker_session_never_verifies_prod(monkeypatch, capsys):
    world = installed(monkeypatch, World("prod"))
    built = []
    world.clients = lambda *args, **kwargs: built.append(1)
    assert world.main(environ={**ENVIRON, "AGENT_ROLE": "worker"}) == 2
    assert world.gcloud == [] and world.requests == [] and built == []
    assert "prod" in capsys.readouterr().err


def test_an_unknown_environment_is_a_wrong_argument(world):
    with pytest.raises(SystemExit) as stop:
        world.main("verify", "--env", "test")
    assert stop.value.code == 2
    assert world.gcloud == [] and world.requests == []


def test_a_missing_or_invalid_test_user_stops_with_code_2(env_world, capsys):
    world = env_world
    for value in ("", "not an address"):
        assert world.main(environ={**ENVIRON, "TEST_USER": value}) == 2
    assert world.requests == [] and world.db.data["links"].keys() == {OTHER_LINK}
    assert_private_stays_private("".join(capsys.readouterr()), world)


def test_a_user_without_the_mark_is_left_alone(env_world, capsys):
    world = env_world
    add_user(world.db, ADDRESS, world.env, feed_token="real", sending_token="real2")
    world.db.data["links"]["20261201-100000-cccccc"] = {"environment": world.env, "user": ADDRESS}
    before = json.dumps(world.db.data, default=str, sort_keys=True)
    objects = [set(b.blobs) for b in world.storage.buckets.values()]
    code, result, text = run(world, capsys)
    assert code == 1
    assert json.dumps(world.db.data, default=str, sort_keys=True) == before
    assert [set(b.blobs) for b in world.storage.buckets.values()] == objects
    assert world.requests == []
    assert "test_user" in text
    assert_private_stays_private(text, world)


def test_the_mark_gone_before_the_last_deletion_keeps_the_entry(world, capsys, monkeypatch):
    original = verify.removal.delete_counters

    def unmark(*args):
        world.db.data["users"][UID].pop("test_user")
        original(*args)

    monkeypatch.setattr(verify.removal, "delete_counters", unmark)
    code, result, text = run(world, capsys)
    assert code == 1
    assert UID in world.db.data["users"]
    assert result["Removal"].startswith("FAILED")


def test_a_closed_service_stops_before_anything_is_created(env_world, capsys):
    world = env_world
    world.ingress = "internal"
    code, result, text = run(world, capsys)
    assert code == 1 and f"linkcast-ctl start --env {world.env}" in text
    assert world.requests == [] and world.uid not in world.db.data["users"]
    assert [argv[1:4] for argv in world.gcloud if argv[1] != "auth"] == [["run", "services", "describe"]]
    assert_private_stays_private(text, world)


# ------------------------------------------------------------------ the checks


def answer(part, response_of):
    """Change the answers to the requests whose URL holds ``part``."""

    def patch(method, url, response):
        return response_of(method, url, response) if part in url else response

    return patch


def break_answer(world, part, **changes):
    world.patch_http = answer(
        part, lambda m, u, r: Response(changes.get("status", r.status_code), changes.get("content", r.content),
                                       changes.get("headers", r.headers))
    )


def failed(result, name):
    assert result[name].startswith("FAILED"), (name, result[name])


def test_user_check_fails_without_the_welcome_episode(world, capsys):
    calls = []

    def empty_first_feed(method, url, response):
        calls.append(url)
        return Response(200, b"<rss><channel/></rss>") if len(calls) == 1 else response

    world.patch_http = answer("feed.xml", empty_first_feed)
    code, result, _ = run(world, capsys)
    assert code == 1
    failed(result, "User")
    assert result["Run"] == "ok"


def test_user_check_fails_when_the_feed_is_refused(world, capsys):
    break_answer(world, "feed.xml", status=503)
    _, result, _ = run(world, capsys)
    failed(result, "User")


def test_a_failed_run_names_its_step(world, capsys):
    world.fail_run = ("rewrite", "HTTP 503")
    code, result, _ = run(world, capsys)
    assert code == 1
    assert result["Run"] == "FAILED (rewrite: HTTP 503)"
    for name in ("Feed and MP3", "Duration", "Transcript", "Voice"):
        assert result[name] == "not checked (Run failed)", name
    assert world.speech_calls == []
    assert result["Access"].startswith("ok") and result["Removal"].startswith("ok")
    assert world.mine() == []


def test_a_run_over_the_time_limit_names_the_step_in_progress(world, capsys):
    world.hang = True
    code, result, _ = run(world, capsys)
    assert code == 1
    failed(result, "Run")
    assert "rewrite" in result["Run"] and "10 minutes" in result["Run"]
    assert world.sleeps.count(10) >= 60
    assert world.cancelled == [EXECUTION]
    assert world.mine() == []


def test_slow_calls_do_not_stretch_the_time_limits(world, capsys):
    world.hang, world.cancel_ends, world.call_seconds = True, False, 30
    _, result, _ = run(world, capsys)
    assert "10 minutes" in result["Run"]
    failed(result, "Removal")
    # The run, then the describe of the stop before its cancel.
    assert 600 <= world.cancelled_at - 60 <= 640
    assert 300 <= world.described_at - world.cancelled_at <= 335


def test_a_describe_that_hangs_is_cut_and_the_state_is_asked_again(world, capsys):
    world.hanging = ["describe"]
    code, result, text = run(world, capsys)
    assert code == 0, text
    assert result["Run"] == "ok"
    assert world.time < 600


def test_a_cancel_that_hangs_is_cut_and_the_stop_goes_on(world, capsys):
    world.hang, world.hanging = True, ["cancel"]
    _, result, _ = run(world, capsys)
    assert result["Removal"] == "FAILED (an execution did not stop: nothing deleted)"
    assert world.time < 1100


def test_one_failed_describe_does_not_fail_the_run(world, capsys):
    world.failed_describes = 1
    code, result, text = run(world, capsys)
    assert code == 0, text
    assert result["Run"] == "ok"


def test_a_state_that_is_never_read_fails_the_run_and_deletes_nothing(world, capsys):
    world.failed_describes = 10_000
    code, result, text = run(world, capsys)
    assert code == 1
    assert result["Run"] == "FAILED (the state of the execution could not be read in 10 minutes)"
    assert result["Removal"] == "FAILED (an execution did not stop: nothing deleted)"
    assert world.sleeps.count(10) == 60
    assert UID in world.db.data["users"] and RUN_LINK in world.db.data["links"]
    assert_private_stays_private(text, world)


@pytest.mark.parametrize(
    "end_state,end_link,line",
    [
        ("CANCELLED", {}, "the execution ended CANCELLED at feed"),
        (None, {"status": "running"}, "the link is not processed"),
    ],
    ids=["not succeeded, no stored error", "link not processed"],
)
def test_a_run_that_did_not_end_well_fails(world, capsys, end_state, end_link, line):
    world.end_state, world.end_link = end_state, end_link
    code, result, _ = run(world, capsys)
    assert code == 1
    assert result["Run"] == f"FAILED ({line})"


def test_a_refused_link_fails_the_run(world, capsys):
    break_answer(world, "/links", status=429)
    _, result, _ = run(world, capsys)
    failed(result, "Run")
    assert "429" in result["Run"]


def test_a_run_that_waits_passes(world, capsys):
    world.states = ["ACTIVE", "ACTIVE"]
    code, result, text = run(world, capsys)
    assert code == 0, text


def feed_edit(world, edit):
    """Edit the answers of the feed once the run is over."""

    def change(method, url, response):
        if RUN_LINK.encode() in response.content:
            return Response(200, edit(response.content), response.headers)
        return response

    world.patch_http = answer("feed.xml", change)


@pytest.mark.parametrize(
    "edit",
    [
        lambda xml: b"<rss><broken",
        lambda xml: xml.replace(b"<rss", b"<feed").replace(b"</rss>", b"</feed>"),
        lambda xml: re.sub(rb"<item>.*?</item>", b"", xml, count=1),
        lambda xml: re.sub(rb'length="\d+"', b'length="7"', xml),
    ],
    ids=["not XML", "not RSS", "an episode missing", "size in the feed"],
)
def test_feed_check_fails_on_a_bad_feed(world, capsys, edit):
    feed_edit(world, edit)
    code, result, _ = run(world, capsys)
    assert code == 1
    failed(result, "Feed and MP3")
    assert result["Duration"] == "not checked (Feed and MP3 failed)"
    assert result["Transcript"] == "not checked (Feed and MP3 failed)"


@pytest.mark.parametrize(
    "change",
    [
        lambda r: Response(r.status_code, r.content, {**r.headers, "Content-Length": "5"}),
        lambda r: Response(r.status_code, r.content[:-1], r.headers),
    ],
    ids=["size in the answer", "bytes received"],
)
def test_feed_check_fails_on_a_bad_mp3(world, capsys, change):
    world.patch_http = lambda m, u, r: change(r) if RUN_LINK + ".mp3" in u and r.status_code == 200 else r
    _, result, _ = run(world, capsys)
    failed(result, "Feed and MP3")


@pytest.mark.parametrize(
    "change",
    [
        lambda r: Response(200, r.content, r.headers),
        lambda r: Response(206, b"x" * len(r.content), r.headers),
    ],
    ids=["no range", "wrong bytes"],
)
def test_feed_check_fails_on_a_bad_range(world, capsys, change):
    world.patch_http = lambda m, u, r: change(r) if RUN_LINK + ".mp3" in u and r.status_code == 206 else r
    _, result, _ = run(world, capsys)
    failed(result, "Feed and MP3")


@pytest.mark.parametrize(
    "duration,words",
    [("103", "240"), ("100", "150"), ("100", "320"), ("x", "240")],
    ids=["recorded duration", "too few words", "too many words", "no duration"],
)
def test_duration_check_fails(world, capsys, duration, words):
    world.metadata.update(duration=duration, rewrite_words=words)
    code, result, _ = run(world, capsys)
    assert code == 1
    failed(result, "Duration")


@pytest.mark.parametrize(
    "duration,words", [("102", "240"), ("100", "170"), ("100", "316")], ids=["2 seconds", "low", "high"]
)
def test_duration_check_passes_at_the_limits(world, capsys, duration, words):
    world.metadata.update(duration=duration, rewrite_words=words)
    _, result, _ = run(world, capsys)
    assert result["Duration"].startswith("ok")


def vtt(*times):
    cues = "".join(f"{a} --> {b}\nx\n\n" for a, b in times)
    return ("WEBVTT\n\n" + cues).encode()


@pytest.mark.parametrize(
    "content",
    [
        vtt(("00:00:50.000", "00:01:40.000"), ("00:00:00.000", "00:00:50.000")),
        vtt(("00:00:00.000", "00:01:30.000")),
        vtt(("00:00:00.000", "00:01:40.000")),
        b"WEBVTT\n\n",
        b"<html>",
    ],
    ids=["out of order", "ends early", "covers the final pause", "no cue", "not WebVTT"],
)
def test_transcript_check_fails(world, capsys, content):
    world.vtt = content
    _, result, _ = run(world, capsys)
    failed(result, "Transcript")


def test_transcript_check_allows_for_the_final_pause(world, capsys, monkeypatch):
    monkeypatch.setattr(episode, "FINAL_PAUSE", 5.0)
    _, result, _ = run(world, capsys)
    assert result["Transcript"] == "ok"


@pytest.mark.parametrize(
    "changes", [{"headers": {"Content-Type": "text/plain"}}, {"status": 404}], ids=["content type", "status"]
)
def test_transcript_check_fails_on_the_answer(world, capsys, changes):
    break_answer(world, RUN_LINK + ".vtt", **changes)
    _, result, _ = run(world, capsys)
    failed(result, "Transcript")


@pytest.mark.parametrize(
    "part,when,status",
    [
        ("feed.xml", "wrong", 200),
        ("/links", "wrong", 400),
        (f"{OTHER_LINK}.mp3", None, 200),
        (f"{OTHER_LINK}.vtt", None, 200),
    ],
    ids=["wrong token on the feed", "wrong token on the entry", "another user's MP3", "another user's transcript"],
)
def test_access_check_fails_when_a_refusal_is_missing(world, capsys, part, when, status):
    # Answers of the Access phase only: after the run, and before the removal.
    seen = []

    def change(method, url, response):
        seen.append(url)
        if part in url and response.status_code in (401, 404):
            return Response(status, b"")
        return response

    world.patch_http = change
    code, result, _ = run(world, capsys)
    assert code == 1
    failed(result, "Access")


@pytest.mark.parametrize(
    "service,line",
    [("feed", "the feed answered 200 to the sending token"), ("entry", "the entry answered 400 to the feed token")],
)
def test_access_check_fails_on_a_token_of_the_other_kind(world, capsys, service, line):
    original, tokens = world.request, {}

    def request(method, url, headers=None, json=None, **options):
        bearer = (headers or {}).get("Authorization", "").removeprefix("Bearer ")
        if json is not None:
            tokens["sending"] = bearer
        if url.endswith("feed.xml"):
            tokens.setdefault("feed", url.split("/")[-2])
        response = original(method, url, headers=headers, json=json, **options)
        if service == "feed" and url.endswith("feed.xml") and url.split("/")[-2] == tokens.get("sending"):
            return Response(200)
        if service == "entry" and url.endswith("/links") and bearer == tokens["feed"]:
            return Response(400)
        return response

    world.request = request
    code, result, _ = run(world, capsys)
    assert code == 1
    assert result["Access"] == f"FAILED ({line})"


def test_access_without_an_episode_of_another_user_is_not_checked(env_world, capsys):
    world = env_world
    del world.db.data["links"][OTHER_LINK]
    code, result, _ = run(world, capsys)
    assert code == 0
    assert result["Access"] == f"not checked (no episode of another user in {world.env}; the other refusals passed)"


# ------------------------------------------------------------------ the voice (#324)


def test_the_two_pieces_are_whole_frames_from_the_start_and_from_the_end():
    data = episode_audio()
    first, last = verify.pieces(data)
    assert data.startswith(first) and data.endswith(last)
    for piece in (first, last):
        assert len(piece) % len(FRAME) == 0
        assert 10 - mp3_seconds(FRAME) < mp3_seconds(piece) <= 10


def test_bytes_that_are_not_a_frame_stay_out_of_the_pieces():
    first, last = verify.pieces(b"ID3 a tag" + FRAME * 3 + b"another tag")
    assert first == last == FRAME * 3


def test_a_good_run_prints_the_two_percentages_and_sends_only_the_test_episode(world, capsys):
    code, result, text = run(world, capsys)
    assert code == 0, text
    assert result["Voice"] == "ok (start 100%, end 100%)"
    assert [call["audio"] for call in world.speech_calls] == list(verify.pieces(world.audio))
    call = world.speech_calls[0]
    assert call["url"] == (
        "https://eu-speech.googleapis.com/v2/projects/proj-secret/locations/eu/recognizers/_:recognize"
    )
    assert call["json"]["config"] == {"autoDecodingConfig": {}, "model": "chirp_3", "languageCodes": ["it-IT"]}
    assert call["timeout"] == 60
    assert world.speech_sessions == 1


@pytest.mark.parametrize(
    "heard,line",
    [
        ({"start": "", "end": ""}, "FAILED (start 0 words heard, end 0 words heard)"),
        ({"start": "Dictionary comprehensions"}, "FAILED (start 2 words heard, end 100%)"),
        ({"start": OTHER_WORDS, "end": OTHER_WORDS}, "FAILED (start 0%, end 0%)"),
        ({"start": " ".join(SAID[30:50]), "end": " ".join(SAID[30:50])}, None),
        ({"start": " ".join(SAID[4:24])}, "FAILED (start 0%, end 100%)"),
        ({"end": " ".join(SAID[-24:-4])}, "FAILED (start 100%, end 0%)"),
        ({"start": END, "end": START}, None),
    ],
    ids=["silence", "too few words", "other words", "from the middle", "first words missing",
         "last words missing", "start and end swapped"],
)
def test_voice_check_fails(world, capsys, heard, line):
    world.heard.update(heard)
    code, result, text = run(world, capsys)
    assert code == 1
    failed(result, "Voice")
    if line:
        assert result["Voice"] == line
    assert len(world.speech_calls) == 2
    assert world.mine() == []


def test_voice_check_passes_with_the_errors_a_recogniser_makes(world, capsys):
    # A misspelt English term, no accents, digits for words and a word cut in half.
    world.heard["start"] = (
        "Dictionnary comprehension for Python. The proposal asks for a short way to build a mapping "
        "from any iterable today a resume of the ide"
    )
    world.heard["end"] = "ists. The change is small, the gain in 1 clarity is large, and the document is fin"
    code, result, text = run(world, capsys)
    assert code == 0, text
    assert result["Voice"].startswith("ok (")


def test_words_have_no_case_no_accents_and_no_punctuation():
    assert verify.words("R\u00e9sum\u00e9: L'idea, 274!") == ["resume", "l", "idea", "274"]


def test_the_words_of_a_transcript_have_no_times():
    transcript = webvtt([("First line.\nA <b> & more.", 4.0)])
    assert verify.transcript_words(transcript) == ["first", "line", "a", "b", "more"]


def test_a_word_counts_only_near_its_place():
    said = [f"w{number}" for number in range(40)]
    assert verify.match(said[3:13], said) == 100
    assert verify.match(said[4:14], said) == 0
    assert verify.match(said[:5] + ["x"] * 5, said) == 50
    assert verify.match(said[:8], said) == 100


@pytest.mark.parametrize(
    "start,line",
    [
        (" ".join(SAID[:8]), "ok (start 100%, end 100%)"),
        (" ".join(SAID[:7]), "FAILED (start 7 words heard, end 100%)"),
        (" ".join(SAID[:4]) + " zebra quartz violin lantern", "ok (start 50%, end 100%)"),
        (" ".join(SAID[:4]) + " zebra quartz violin lantern meadow", "FAILED (start 44%, end 100%)"),
    ],
    ids=["8 words", "7 words", "half", "under half"],
)
def test_voice_check_at_the_limits(world, capsys, start, line):
    world.heard["start"] = start
    _, result, _ = run(world, capsys)
    assert result["Voice"] == line


@pytest.mark.parametrize(
    "error",
    [429, 500, 503, requests.ConnectionError("lost"), requests.ReadTimeout("slow")],
    ids=["429", "500", "503", "lost connection", "timeout"],
)
def test_one_transient_error_is_tried_again(world, capsys, error):
    world.speech_answers = [error]
    code, result, text = run(world, capsys)
    assert code == 0, text
    assert result["Voice"] == "ok (start 100%, end 100%)"
    assert len(world.speech_calls) == 3
    assert world.sleeps.count(5) == 1


@pytest.mark.parametrize(
    "answers,line,calls",
    [
        ([503, 503], "Speech-to-Text answered 503", 2),
        ([403], "Speech-to-Text answered 403", 1),
        ([400], "Speech-to-Text answered 400", 1),
        ([requests.ConnectionError("proj-secret"), requests.ConnectionError("proj-secret")], "ConnectionError", 2),
        ([ValueError("secret-body")], "ValueError", 1),
    ],
    ids=["503 twice", "403", "400", "lost connection", "unexpected"],
)
def test_voice_check_fails_on_a_failed_call_and_the_user_is_still_removed(world, capsys, answers, line, calls):
    world.speech_answers = answers
    code, result, text = run(world, capsys)
    assert code == 1
    assert result["Voice"] == f"FAILED ({line})"
    assert len(world.speech_calls) == calls
    assert result["Removal"] == "ok"
    assert world.mine() == []
    assert "secret-body" not in text
    assert_private_stays_private(text, world)


def test_voice_is_not_checked_when_the_transcript_failed(world, capsys):
    world.vtt = b"<html>"
    _, result, _ = run(world, capsys)
    assert result["Voice"] == "not checked (Transcript failed)"
    assert world.speech_sessions == 0 and world.speech_calls == []


@pytest.mark.parametrize("start", [START, OTHER_WORDS], ids=["passes", "fails"])
def test_no_word_of_the_audio_or_of_the_transcript_is_printed(world, capsys, start):
    world.heard["start"] = start
    _, _, text = run(world, capsys)
    for word in ("Dictionary", "comprehensions", "iterable", "braces", "zebra", "lantern", "final"):
        assert word.lower() not in text.lower(), word
    assert_private_stays_private(text, world)


# ------------------------------------------------------------------ errors, Ctrl-C, removal


def test_the_user_is_removed_after_an_unexpected_error(world, capsys):
    world.explode_at = "/links"
    code, result, text = run(world, capsys)
    assert code == 1
    assert result["Run"] == "FAILED (RuntimeError)"
    assert world.mine() == []
    assert_private_stays_private(text, world)


def test_the_user_is_removed_after_ctrl_c_and_the_execution_is_stopped_first(world, capsys):
    deletions, interrupts = [], [KeyboardInterrupt]
    original = world.run

    def run_gcloud(argv, **options):
        if argv[1:4] == ["workflows", "executions", "describe"] and interrupts:
            raise interrupts.pop()
        if argv[1:4] == ["workflows", "executions", "cancel"]:
            deletions.append(len(world.mine()))
        return original(argv, **options)

    world.run = run_gcloud
    world.hang = True
    code, result, text = run(world, capsys)
    assert code == 1
    for name in ("Run", "Feed and MP3", "Duration", "Transcript", "Voice", "Access"):
        assert result[name] == "not checked (interrupted)", name
    assert result["User"] == "ok"
    assert world.cancelled == [EXECUTION] and deletions[0] > 0
    assert world.mine() == []


def test_an_execution_that_does_not_stop_keeps_everything(world, capsys):
    world.hang = True
    world.cancel_ends = False
    code, result, _ = run(world, capsys)
    assert code == 1
    failed(result, "Removal")
    assert UID in world.db.data["users"] and RUN_LINK in world.db.data["links"]


def test_the_next_run_removes_what_an_interrupted_one_left(env_world, capsys):
    world = env_world
    add_user(world.db, ADDRESS, world.env, feed_token="old-f", sending_token="old-s", test_user=True)
    old = "20261223-100000-bbbbbb"
    world.db.data["links"][old] = {
        "environment": world.env, "user": ADDRESS, "status": "running", "execution": "exec-old",
    }
    world.executions["exec-old"] = "ACTIVE"
    world.put("feed-b", f"{world.env}/{old}.mp3", mp3(5))
    world.put("pipe-b", f"{world.env}/audio/{old}.mp3", b"x")
    world.db.data["daily_limits"][f"{world.uid}-2026-12-23"] = {"count": 1}
    code, result, text = run(world, capsys)
    assert code == 0, text
    assert world.cancelled == ["exec-old"]
    assert not [n for b in world.storage.buckets.values() for n in b.blobs if old in n]
    assert world.mine() == []


def test_the_files_and_links_of_another_user_are_never_deleted(env_world, capsys):
    world, env = env_world, env_world.env
    world.put("pipe-b", f"{env}/audio/{OTHER_LINK}.mp3", b"x")
    run(world, capsys)
    assert OTHER_LINK in world.db.data["links"]
    assert f"{env}/{OTHER_LINK}.mp3" in world.feed_bucket.blobs
    assert f"{env}/audio/{OTHER_LINK}.mp3" in world.pipeline_bucket.blobs
    assert users.user_id(env, OTHER) in world.db.data["users"]


def test_a_removal_that_leaves_something_is_failed(world, capsys, monkeypatch):
    monkeypatch.setattr(verify.removal, "delete_counters", lambda *a: None)
    code, result, _ = run(world, capsys)
    assert code == 1
    failed(result, "Removal")


def accept_after_removal(world, part, status):
    """The service still accepts the token once the user is gone."""
    world.patch_http = lambda method, url, response: (
        Response(status) if part in url and UID not in world.db.data["users"] else response
    )


def leave_after_removal(world, leave):
    """Put something back at the last request of the removal, after the deletions."""

    def change(method, url, response):
        if url.endswith("/links") and UID not in world.db.data["users"]:
            leave()
        return response

    world.patch_http = change


@pytest.mark.parametrize(
    "break_it,line",
    [
        (lambda w: accept_after_removal(w, "feed.xml", 200), "the feed still accepts the token"),
        (lambda w: accept_after_removal(w, "/links", 400), "the entry still accepts the token"),
        (
            lambda w: leave_after_removal(w, lambda: w.db.data["users"].update({UID: {"test_user": True}})),
            "the user is still there",
        ),
        (
            lambda w: leave_after_removal(
                w, lambda: w.db.data["links"].update({RUN_LINK: {"environment": "dev", "user": ADDRESS}})
            ),
            "a link is left",
        ),
        (lambda w: leave_after_removal(w, lambda: w.put("feed-b", f"dev/{RUN_LINK}.mp3", b"x")), "a file is left"),
        (
            lambda w: leave_after_removal(w, lambda: w.put("pipe-b", f"dev/audio/{RUN_LINK}.mp3", b"x")),
            "a file is left",
        ),
    ],
    ids=["feed token", "sending token", "user", "link", "feed file", "pipeline file"],
)
def test_removal_check_fails_when_something_is_left(world, capsys, break_it, line):
    break_it(world)
    code, result, _ = run(world, capsys)
    assert code == 1
    assert result["Removal"] == f"FAILED ({line})"


def test_an_entry_that_changed_after_the_last_read_is_not_deleted(world, capsys):
    def write_option(last_update_time):
        world.db.changed("users", UID)
        return last_update_time

    world.db.write_option = write_option
    code, result, _ = run(world, capsys)
    assert code == 1
    assert result["Removal"] == "FAILED (FailedPrecondition)"
    assert UID in world.db.data["users"]


# ------------------------------------------------------------------ logs


def log(service, severity="ERROR", text="", status=None, agent=None):
    entry = {"severity": severity, "resource": {"labels": {"service_name": service}}, "textPayload": text}
    if status or agent:
        entry["httpRequest"] = {key: value for key, value in (("status", status), ("userAgent", agent)) if value}
    return entry


OURS = "linkcast-verify"
MAYBE = "not checked (may be of other requests: {})"


@pytest.mark.parametrize(
    "entry,line",
    [
        (log("linkcast-feed-dev", "WARNING", "", 404), "ok"),
        (log("linkcast-entry-dev", "WARNING", "", 401, OURS), "ok"),
        (log("linkcast-step-audio-dev", "ERROR", "", 503), "ok"),
        (log("linkcast-step-audio-dev", "ERROR", "", 500), "FAILED (linkcast-step-audio-dev: 1)"),
        (log("linkcast-feed-dev", "ERROR", "", 503, OURS), "FAILED (linkcast-feed-dev: 1)"),
        (log("linkcast-entry-dev", "ERROR", "", 500, OURS), "FAILED (linkcast-entry-dev: 1)"),
        (log("linkcast-feed-dev", "ERROR", "", 500, "Castamatic"), MAYBE.format("linkcast-feed-dev: 1")),
        (log("linkcast-entry-dev", "ERROR", "", 500), MAYBE.format("linkcast-entry-dev: 1")),
        (log("linkcast-feed-dev", "DEFAULT", "ERROR error route=feed exception=X"), MAYBE.format("linkcast-feed-dev: 1")),
        (log("linkcast-entry-dev", "DEFAULT", "Traceback (most recent call last):"), MAYBE.format("linkcast-entry-dev: 1")),
        (log("linkcast-step-mp3-dev", "DEFAULT", "2026 [ERROR] worker"), "FAILED (linkcast-step-mp3-dev: 1)"),
    ],
)
def test_which_log_entries_are_errors(world, capsys, entry, line):
    world.logs = [entry]
    code, result, text = run(world, capsys)
    assert result["Logs"] == line, text
    assert code == (1 if line.startswith("FAILED") else 0)


def other_link(world, updated, environment=None, user=OTHER):
    world.db.data["links"]["20261224-115900-dddddd"] = {
        "environment": environment or world.env, "user": user, "updated": updated,
    }


@pytest.mark.parametrize(
    "updated,environment,line",
    [
        (None, None, "FAILED (linkcast-step-audio-{env}: 1)"),
        (timedelta(seconds=40), None, MAYBE.format("linkcast-step-audio-{env}: 1")),
        (timedelta(0), None, MAYBE.format("linkcast-step-audio-{env}: 1")),
        (-timedelta(seconds=1), None, "FAILED (linkcast-step-audio-{env}: 1)"),
        (timedelta(seconds=40), "another", "FAILED (linkcast-step-audio-{env}: 1)"),
    ],
    ids=["no other link", "updated since", "updated at the start", "updated before", "other environment"],
)
def test_a_step_error_is_ours_unless_another_link_moved(env_world, capsys, updated, environment, line):
    world, env = env_world, env_world.env
    if updated is not None:
        other = {"dev": "prod", "prod": "dev"}[env] if environment else None
        other_link(world, NOW + updated, other)
    world.logs = [log(f"linkcast-step-audio-{env}", status=500), log(f"linkcast-step-mp3-{env}", status=503)]
    code, result, text = run(world, capsys)
    assert result["Logs"] == line.format(env=env), text
    assert code == (1 if line.startswith("FAILED") else 0)
    assert ("links", ["environment", "updated"]) in world.db.selects
    assert ("links", (("updated", NOW, ">="),)) in world.db.queries
    assert_private_stays_private(text, world)


def test_the_start_is_cut_to_the_second_as_in_the_log_query(world, capsys):
    world.now = NOW.replace(microsecond=500_000)
    other_link(world, NOW.replace(microsecond=200_000))
    world.logs = [log("linkcast-step-audio-dev", status=500)]
    _, result, _ = run(world, capsys)
    assert result["Logs"] == MAYBE.format("linkcast-step-audio-dev: 1")


def test_a_link_of_the_test_user_is_not_a_link_of_another_user(world, capsys):
    world.hang, world.cancel_ends = True, False  # nothing is deleted: the link stays
    original = world.entry

    def entry(*args):
        response = original(*args)
        if RUN_LINK in world.db.data["links"]:
            world.db.data["links"][RUN_LINK]["updated"] = NOW
        return response

    world.entry = entry
    world.logs = [log("linkcast-step-audio-dev", status=500)]
    _, result, _ = run(world, capsys)
    assert RUN_LINK in world.db.data["links"]
    assert result["Logs"] == "FAILED (linkcast-step-audio-dev: 1)"


@pytest.mark.parametrize(
    "moved,line",
    [
        (False, "FAILED (linkcast-feed-{env}: 1, linkcast-step-audio-{env}: 2)"),
        (True, "FAILED (linkcast-feed-{env}: 1)"),
    ],
    ids=["no other link", "another link moved"],
)
def test_only_our_errors_are_failed_when_both_are_there(env_world, capsys, moved, line):
    world, env = env_world, env_world.env
    if moved:
        other_link(world, NOW)
    world.logs = [
        log(f"linkcast-feed-{env}", status=500, agent=OURS),
        log(f"linkcast-feed-{env}", status=500, agent="Castamatic"),
        log(f"linkcast-entry-{env}", status=500),
        log(f"linkcast-step-audio-{env}", status=500),
        log(f"linkcast-step-audio-{env}", status=500),
    ]
    code, result, _ = run(world, capsys)
    assert code == 1
    assert result["Logs"] == line.format(env=env)


def test_the_requests_carry_the_user_agent_of_verify():
    with verify.http_client() as client:
        assert client.headers["User-Agent"] == OURS


@pytest.mark.parametrize("env", ["dev", "prod"])
def test_the_log_read_covers_the_seven_services_of_the_run(env, monkeypatch, capsys):
    monkeypatch.setattr(ctl.GcloudToken, "credentials", lambda self, project: None)
    world = installed(monkeypatch, World(env))
    assert world.main(environ={k: v for k, v in ENVIRON.items() if k != "AGENT_ROLE"}) == 0
    argv = next(a for a in world.gcloud if a[1:3] == ["logging", "read"])
    query = argv[3]
    names = [f"linkcast-entry-{env}", f"linkcast-feed-{env}"] + [
        f"linkcast-step-{step}-{env}" for step in ("extraction", "rewrite", "audio", "mp3", "feed")
    ]
    assert re.findall(r'"(linkcast-[^"]+)"', query) == names
    assert "severity>=ERROR" in query and "2026-12-24T12:00:00" in query


def test_a_failed_check_exits_with_1_and_prints_nothing_private(env_world, capsys):
    world = env_world
    world.fail_run = ("rewrite", "HTTP 503")
    code, result, text = run(world, capsys)
    assert code == 1
    assert result["Run"] == "FAILED (rewrite: HTTP 503)"
    assert world.mine() == []
    assert_private_stays_private(text, world)


def test_logs_that_cannot_be_read_are_not_checked(world, capsys):
    world.logs_fail = True
    code, result, text = run(world, capsys)
    assert code == 0
    assert result["Logs"].startswith("not checked")
    assert_private_stays_private(text, world)


def test_texts_the_test_user_saved_are_removed_too(world, capsys):
    other = f"{users.user_id('dev', OTHER)}-default"
    world.db.data["section_texts"] = {f"{UID}-default": {"approach": "x"}, other: {"approach": "y"}}
    code, _, _ = run(world, capsys)
    assert code == 0 and world.mine() == []
    assert list(world.db.data["section_texts"]) == [other]
