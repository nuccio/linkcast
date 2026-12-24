"""``linkcast-ctl user remove`` and ``user reopen`` (#263, design #273), with fake stores.

Nothing here touches the network or the real GCP project: Firestore, the two
buckets, BigQuery, Workflows, IAP, the clipboard and the clock are fakes. The
clock moves only when the tool pauses.
"""

import copy
import json
import re
import subprocess
import sys
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from google.api_core import exceptions as google_exceptions
from google.cloud.firestore_v1 import DELETE_FIELD
from google.cloud.firestore_v1.base_query import FieldFilter

from identity_fakes import keys, keys_of_the_session  # noqa: F401
from linkcast import ctl, removal
from linkcast.pipeline.entry import users
from user_fakes import Collection, FakeFirestore, Reference, add_user

REPO_ROOT = Path(__file__).resolve().parents[2]
ENVIRON = {"PROJECT_ID": "proj-x", "REGION": "europe-west1", "BUCKET_NAME": "feed-b", "PIPELINE_BUCKET": "pipe-b"}
START = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
OLD = START - timedelta(days=5)

PERSON = "Person@Example.com"
ADDRESS = "person@example.com"
OTHER = "other@example.com"
OWNER = "owner@example.com"
TOKENS = {"feed_token": "person-feed", "sending_token": "person-send"}

UID = users.user_id("dev", ADDRESS)
OTHER_UID = users.user_id("dev", OTHER)
PROD_UID = users.user_id("prod", ADDRESS)

# Link ids, of the form of the workflow.
L1, L2, GONE = "20261220-100000-aaaaaa", "20261221-100000-bbbbbb", "20261001-100000-cccccc"
ORPHAN_RUN_LINK = "20261222-100000-dddddd"
OTHER_LINK, PROD_LINK, OWNER_LINK = "20261220-110000-eeeeee", "20261220-120000-ffffff", "20261220-130000-abcdef"

SERVICE = "linkcast-ui-dev"
ROLE = "roles/iap.httpsResourceAccessor"


class DbReference(Reference):
    def update(self, fields, option=None, **options):
        self.store.write()
        self.store.fail_if("update")
        documents = self.store.data.setdefault(self.name, {})
        if self.id not in documents:
            raise google_exceptions.NotFound("gone")
        for field, value in fields.items():
            if value is DELETE_FIELD:
                documents[self.id].pop(field, None)
            else:
                documents[self.id][field] = value
        self.store.changed(self.name, self.id)

    def create(self, data):
        self.store.fail_if("create")
        super().create(data)

    def delete(self):
        self.store.write(deletion=True)
        self.store.fail_if(f"delete {self.name}")
        self.store.data.setdefault(self.name, {}).pop(self.id, None)
        self.store.log.append(("firestore", self.name, self.id))


class DbCollection(Collection):
    def document(self, id):
        return DbReference(self.store, self.name, id)

    def list_documents(self):
        return [DbReference(self.store, self.name, i) for i in sorted(self.store.data.get(self.name, {}))]

    def where(self, filter):
        assert filter.op_string == "=="
        return DbCollection(self.store, self.name, (*self.filters, (filter.field_path, filter.value)))


class Database(FakeFirestore):
    def __init__(self):
        super().__init__()
        self.failures, self.log = set(), []
        self.write = lambda deletion=False: None

    def check(self, options):
        if self.down:
            raise RuntimeError("firestore down")

    def fail_if(self, operation):
        if operation in self.failures:
            raise google_exceptions.ServiceUnavailable("secret.example " + ADDRESS)

    def collection(self, name):
        return DbCollection(self, name)


class Blob:
    def __init__(self, world, bucket, name):
        self.world, self.bucket, self.name = world, bucket, name

    def delete(self):
        self.world.write(deletion=True)
        if "files" in self.world.failures:
            raise google_exceptions.ServiceUnavailable("secret.example")
        if self.name not in self.world.buckets[self.bucket]:
            raise google_exceptions.NotFound(self.name)
        self.world.buckets[self.bucket].remove(self.name)
        self.world.log.append(("gcs", self.bucket, self.name))


class Bucket:
    def __init__(self, world, name):
        self.world, self.name = world, name

    def blob(self, name):
        return Blob(self.world, self.name, name)

    def get_blob(self, name):
        return Blob(self.world, self.name, name) if name in self.world.buckets[self.name] else None


class Run:
    def __init__(self, id, argument, active=False, started=OLD):
        self.value = removal.Run(f"projects/p/locations/l/workflows/w/executions/{id}", active, started, argument)


class Workflows:
    """The runs of the workflow of each environment."""

    def __init__(self, world):
        self.world = world

    def __call__(self, env):
        self.world.run_environments.append(env)
        return self

    def list(self):
        if "runs" in self.world.failures:
            raise google_exceptions.ServiceUnavailable("secret.example")
        env = self.world.run_environments[-1]
        return [copy.deepcopy(r) for r in self.world.runs[env]]

    def cancel(self, name):
        self.world.cancelled.append((self.world.clock.now(), name))
        env = self.world.run_environments[-1]
        for run in self.world.runs[env]:
            if run.name == name:
                run.active = False


class Clock:
    def __init__(self):
        self.time, self.sleeps, self.hooks = START, [], []

    def now(self):
        return self.time

    def sleep(self, seconds):
        assert seconds > 0
        assert len(self.sleeps) < 200, "the command waits without end"
        self.sleeps.append(seconds)
        self.time += timedelta(seconds=seconds)
        for hook in list(self.hooks):
            hook(self)


class World:
    """Two users and the maintainer in ``dev``, the same address in ``prod``."""

    def __init__(self):
        self.db, self.clock = Database(), Clock()
        self.db.log = self.log = []
        self.db.write = self.write
        self.writes, self.stop_at, self.first_deletion = 0, None, None
        self.failures = set()
        self.buckets = {"feed-b": set(), "pipe-b": set()}
        self.rows = []
        self.queries = []
        self.streaming = 0  # how many history deletions still meet recent rows
        self.runs = {"dev": [], "prod": []}
        self.run_environments, self.cancelled = [], []
        self.gcloud = []
        self.members = {SERVICE: [f"user:{ADDRESS}", f"user:{OTHER}", f"user:{OWNER}"]}
        self.remove_fails = False
        self.clipboard, self.clipboard_fails = [], False
        self.answers, self.prompts = [], []

        add_user(self.db, ADDRESS, **TOKENS)
        add_user(self.db, OTHER, feed_token="other-feed", sending_token="other-send")
        add_user(self.db, OWNER, feed_token="owner-feed", sending_token="owner-send",
                 service_feed_token="svc-feed", service_sending_token="svc-send")
        add_user(self.db, ADDRESS, "prod", **TOKENS)
        links = self.db.data.setdefault("links", {})
        for env, link, address, run in (
            ("dev", L1, ADDRESS, "r1"), ("dev", L2, ADDRESS, ""), ("dev", OTHER_LINK, OTHER, "r-other"),
            ("dev", OWNER_LINK, OWNER, "r-owner"), ("prod", PROD_LINK, ADDRESS, "r-prod"),
        ):
            links[link] = {
                "environment": env, "user": address, "execution": run, "status": "processed",
                "updated": OLD, "url": "https://secret.example/a", "brief": "secret",
            }
            self.buckets["feed-b"] |= {f"{env}/{link}.mp3", f"{env}/{link}.vtt"}
            self.rows.append({"environment": env, "execution": run or "r-welcome", "link_id": link})
            self.buckets["pipe-b"].add(f"{env}/request/{link}.txt")
        # A link deleted from the page: only its history and its run are left.
        self.rows.append({"environment": "dev", "execution": "r-gone", "link_id": GONE})
        self.buckets["feed-b"] |= {
            "dev/test-episode.mp3", "prod/test-episode.mp3", "dev/cover.png",
            "welcome/welcome.mp3", "welcome/welcome.vtt", "welcome/welcome.txt",
        }
        self.db.data["settings"] = {"dev": {"rewrite_model": "m"}}
        self.db.data["daily_limits"] = {
            f"{uid}-2026-12-{day}": {"count": 1} for uid in (UID, OTHER_UID, PROD_UID) for day in ("23", "24")
        }
        self.db.data["digest_links"] = {f"{uid}-2026-12-24-{'0' * 32}": {} for uid in (UID, OTHER_UID, PROD_UID)}
        self.runs["dev"] = [
            Run("r1", {"url": "u", "brief": "", "user_id": UID}).value,
            Run("r-gone", {"url": "u", "brief": "", "user_id": UID}).value,
            Run("r-other", {"url": "u", "brief": "", "user_id": OTHER_UID}).value,
            Run("r-owner", {"url": "u", "brief": "", "user_id": users.user_id("dev", OWNER)}).value,
        ]
        self.runs["prod"] = [Run("r-prod", {"url": "u", "brief": "", "user_id": PROD_UID}).value]

    def write(self, deletion=False):
        """Every change of a store passes here; ``stop_at`` interrupts before that one."""
        if self.writes == self.stop_at:
            self.writes += 1
            raise KeyboardInterrupt
        self.writes += 1
        if deletion and self.first_deletion is None:
            self.first_deletion = self.clock.now()

    # ---------------------------------------------------------------- BigQuery

    def query(self, sql, env, **arrays):
        self.queries.append((sql, env, arrays))
        assert "@env" in sql and ADDRESS not in sql and UID not in sql
        for values in arrays.values():
            assert values and all(values)
            assert ADDRESS not in values and UID not in values
        rows = [r for r in self.rows if r["environment"] == env]
        if sql.startswith("SELECT DISTINCT link_id"):
            assert "execution IN UNNEST(@executions)" in sql
            return [(i,) for i in sorted({r["link_id"] for r in rows if r["execution"] in arrays["executions"]}, key=str)]
        assert "link_id IN UNNEST(@links)" in sql
        if sql.startswith("SELECT COUNT(*)"):
            return [(sum(r["link_id"] in arrays["links"] for r in rows),)]
        assert sql.startswith("DELETE")
        self.write(deletion=True)
        if "history" in self.failures:
            raise google_exceptions.ServiceUnavailable("secret.example")
        if self.streaming:
            self.streaming -= 1
            raise google_exceptions.BadRequest("would affect rows in the streaming buffer")
        self.rows = [r for r in self.rows if not (r["environment"] == env and r["link_id"] in arrays["links"])]
        self.log.append(("bigquery", env, tuple(arrays["links"])))
        return []

    # ------------------------------------------------------------------ gcloud

    def policy_json(self):
        return json.dumps({"bindings": [{"role": ROLE, "members": list(self.members.get(SERVICE, []))}]})

    def run_command(self, argv, input=None, **options):
        if argv[1:3] == ["config", "config-helper"]:
            payload = {"credential": {"access_token": "t", "token_expiry": "2099-01-01T00:00:00Z"}}
            return subprocess.CompletedProcess(argv, 0, json.dumps(payload), "")
        self.gcloud.append(argv)
        ok = lambda out="": subprocess.CompletedProcess(argv, 0, out, "")
        failed = lambda err: subprocess.CompletedProcess(argv, 1, "", err)
        if argv == ["pbcopy"]:
            if self.clipboard_fails:
                raise FileNotFoundError("pbcopy")
            self.clipboard.append(input)
            return ok()
        if argv[1:4] == ["run", "services", "describe"]:
            if argv[4] == "linkcast-ui-prod":
                return failed(f"ERROR: Cannot find service [{argv[4]}]")
            return ok(json.dumps({"status": {"url": f"https://{argv[4]}.example"}}))
        if argv[1:3] == ["iap", "web"]:
            assert f"--service={SERVICE}" in argv
            if "iap" in self.failures:
                return failed("ERROR: permission denied for user:" + OTHER)
            if argv[3] == "get-iam-policy":
                return ok(self.policy_json())
            member = next(a for a in argv if a.startswith("--member=")).removeprefix("--member=")
            assert f"--role={ROLE}" in argv and "--quiet" in argv
            if argv[3] == "remove-iam-policy-binding":
                assert "--all" in argv
                self.write()
                if self.remove_fails:
                    return failed(f"ERROR: cannot remove {member}, policy lists user:{OTHER}")
                if member not in self.members[SERVICE]:
                    return failed("ERROR: Policy bindings with the specified principal and role not found!")
                self.members[SERVICE].remove(member)
                self.log.append(("iap", "remove", member))
                return ok(self.policy_json())
            assert argv[3] == "add-iam-policy-binding"
            if member not in self.members[SERVICE]:
                self.members[SERVICE].append(member)
            return ok(self.policy_json())
        raise AssertionError(argv)

    # ------------------------------------------------------------------- the tool

    def clients(self, config, credentials=None):
        storage = types.SimpleNamespace(bucket=lambda name: Bucket(self, name))
        return ctl.Clients(
            storage=storage, firestore=self.db, query=self.query, field_filter=FieldFilter,
            runs=Workflows(self),
        )

    def ask(self, prompt):
        self.prompts.append(prompt)
        return self.answers.pop(0) if self.answers else ""

    def main(self, *argv, environ=ENVIRON):
        return ctl.main(
            list(argv), environ=environ, build_clients=self.clients, run=self.run_command,
            ask=self.ask, now=self.clock.now, sleep=self.clock.sleep,
        )

    def remove(self, *flags, address=PERSON, env="dev", answer=None):
        if answer is not None:
            self.answers.append(answer)
        elif "--dry-run" not in flags:
            self.answers.append(address if "--all" in flags else env)
        return self.main("user", "remove", address, "--env", env, *flags)

    def reopen(self, address=PERSON, env="dev"):
        return self.main("user", "reopen", address, "--env", env)

    # ------------------------------------------------------------------- state

    def state(self):
        """A full copy of every store."""
        return copy.deepcopy(
            (self.db.data, self.buckets, self.rows, {k: list(v) for k, v in self.members.items()})
        )

    def entry(self, uid=UID):
        return self.db.data["users"].get(uid)


def without_the_dev_user(state):
    """What a full removal of the dev user leaves of ``state``: the only thing that may change."""
    data, buckets, rows, members = copy.deepcopy(state)
    del data["users"][UID]
    for link in (L1, L2):
        del data["links"][link]
    for name in ("daily_limits", "digest_links"):
        for key in [k for k in data[name] if k.startswith(f"{UID}-")]:
            del data[name][key]
    buckets["feed-b"] -= {f"dev/{link}.{ext}" for link in (L1, L2) for ext in ("mp3", "vtt")}
    rows = [r for r in rows if not (r["environment"] == "dev" and r["link_id"] in (L1, L2, GONE))]
    members[SERVICE].remove(f"user:{ADDRESS}")
    return data, buckets, rows, members


@pytest.fixture
def world(monkeypatch):
    monkeypatch.setattr(ctl.GcloudToken, "credentials", lambda self, project: None)
    return World()


def active(world, kind, token):
    return users.find(world.db, "dev", kind, token) is not None


# ------------------------------------------------------------------- arguments


@pytest.mark.parametrize("argv, named", [
    (("user", "remove", "--env", "dev", "--all"), "address"),
    (("user", "remove", PERSON, "--all"), "--env"),
    (("user", "remove", PERSON, "--env", "dev"), "--access-only"),
    (("user", "remove", PERSON, "--env", "dev", "--all", "--access-only"), "--all"),
    (("user", "reopen", "--env", "dev"), "address"),
])
def test_without_the_address_the_environment_or_one_option_nothing_is_done(world, argv, named, capsys):
    before = world.state()
    with pytest.raises(SystemExit) as stopped:
        world.main(*argv)
    assert stopped.value.code == 2
    assert named in capsys.readouterr().err
    assert world.state() == before and not world.gcloud


@pytest.mark.parametrize("command", [("remove", "--all"), ("remove", "--access-only"), ("reopen",)])
def test_a_worker_session_cannot_remove_or_reopen(world, command, capsys):
    before = world.state()
    argv = ("user", command[0], PERSON, "--env", "dev", *command[1:])
    assert world.main(*argv, environ={**ENVIRON, "AGENT_ROLE": "worker"}) == 2
    assert "worker sessions" in capsys.readouterr().err
    assert world.state() == before and not world.gcloud


@pytest.mark.parametrize("flag", ["--access-only", "--all"])
def test_an_unknown_address_is_an_error_and_changes_nothing(world, flag, capsys):
    before = world.state()
    assert world.remove(flag, address="nobody@example.com") == 1
    assert "no user and no access" in capsys.readouterr().err
    assert world.state() == before


@pytest.mark.parametrize("flag", ["--access-only", "--all"])
def test_the_maintainer_is_never_removed(world, flag, capsys):
    before = world.state()
    assert world.remove(flag, address=OWNER) == 1
    assert "maintainer" in capsys.readouterr().err
    assert world.state() == before and not world.prompts


@pytest.mark.parametrize("flag", ["--access-only", "--all"])
def test_dry_run_shows_the_counts_and_changes_nothing(world, flag, capsys):
    before = world.state()
    assert world.remove(flag, "--dry-run") == 0
    out = capsys.readouterr().out
    assert world.state() == before and not world.prompts and not world.clock.sleeps
    assert "can open the page" in out
    assert "state: active" in out
    for line in ("links: 2", "episodes: 2", "transcripts: 2", "rows of the run history: 3"):
        assert line in out
    assert "email" not in out.lower().replace(ADDRESS, "")
    assert not world.clipboard


@pytest.mark.parametrize("flag, answer", [("--access-only", "no"), ("--all", "dev"), ("--all", OTHER)])
def test_a_wrong_confirmation_changes_nothing(world, flag, answer):
    before = world.state()
    assert world.remove(flag, answer=answer) == 1
    assert world.state() == before


def test_the_confirmation_of_the_address_ignores_its_case(world):
    assert world.remove("--all", answer=ADDRESS.upper()) == 0


# ----------------------------------------------------------------- access only


def test_access_only_refuses_the_user_and_keeps_the_links_and_the_files(world, capsys):
    before = world.state()
    assert world.remove("--access-only") == 0
    assert not active(world, "feed", "person-feed") and not active(world, "sending", "person-send")
    entry = world.entry()
    assert entry["state"] == "revoked" and entry["closed"] == START
    assert "feed_token" not in entry and "sending_token" not in entry
    assert f"user:{ADDRESS}" not in world.members[SERVICE]
    data, buckets, rows, members = world.state()
    assert buckets == before[1] and rows == before[2]
    assert data["links"] == before[0]["links"] and data["daily_limits"] == before[0]["daily_limits"]
    assert users.get(world.db, "dev", UID).active is False
    assert not world.clock.sleeps
    assert "What stays" in capsys.readouterr().out


def test_after_access_only_every_service_refuses_the_user(world, keys):
    """The page, the feed, the MP3, the transcript and each route of the entry."""
    from conftest import FakeBlob, FakeBucket
    from linkcast.app import Config, create_app
    from linkcast.pipeline.entry import main as entry
    from linkcast.storage import AudioStorage

    assert world.remove("--access-only") == 0
    bucket = FakeBucket([FakeBlob(f"dev/{L1}.{ext}", b"x", OLD) for ext in ("mp3", "vtt")])
    feed = create_app(Config("b", "dev/", "t"), AudioStorage(bucket, "dev/"), world.db).test_client()
    for path in ("feed.xml", f"{L1}.mp3", f"{L1}.vtt"):
        assert feed.get(f"/feed/person-feed/{path}").status_code == 404
    entry_find = lambda environment, token: users.find(world.db, environment, "sending", token)
    original = entry.find_user
    entry.find_user = entry_find
    try:
        for path in ("/links", "/retry", "/mcp"):
            answer = entry.handle("POST", path, {}, "w", "dev", 50, START, "Bearer person-send")
            assert answer[1] == 401
    finally:
        entry.find_user = original


# --------------------------------------------------------------- the full removal


def test_all_deletes_only_what_is_of_the_user(world):
    before = world.state()
    assert world.remove("--all") == 0
    assert world.state() == without_the_dev_user(before)


def test_all_after_access_only_does_not_wait_and_ends_the_same(world):
    before = world.state()
    assert world.remove("--access-only") == 0
    world.clock.time += timedelta(days=1)
    assert world.remove("--all") == 0
    assert not world.clock.sleeps
    assert world.state() == without_the_dev_user(before)


def test_all_waits_15_minutes_from_the_closing(world):
    assert world.remove("--all") == 0
    assert sum(world.clock.sleeps) == 15 * 60
    assert world.first_deletion - START == removal.WAIT == timedelta(minutes=15)


def test_an_access_given_back_by_hand_starts_the_15_minutes_again(world):
    assert world.remove("--access-only") == 0
    world.clock.time += timedelta(days=1)
    world.members[SERVICE].append(f"user:{ADDRESS}")
    assert world.remove("--all") == 0
    assert sum(world.clock.sleeps) == 15 * 60


def test_the_order_of_the_deletions(world):
    assert world.remove("--all") == 0
    kinds = [(e[0], e[1]) if e[0] == "firestore" else (e[0],) for e in world.log]
    order = [kinds.index(k) for k in (
        ("iap",), ("gcs",), ("bigquery",), ("firestore", "links"), ("firestore", "daily_limits"), ("firestore", "users")
    )]
    assert order == sorted(order)
    assert kinds[-1] == ("firestore", "users")


def test_the_protected_files_and_stores_are_never_touched(world):
    assert world.remove("--all") == 0
    touched = [e[2] for e in world.log if e[0] == "gcs"]
    assert all(re.fullmatch(r"dev/[0-9]{8}-[0-9]{6}-[a-z]{6}\.(mp3|vtt)", name) for name in touched)
    assert {e[1] for e in world.log if e[0] == "gcs"} == {"feed-b"}
    assert "dev/test-episode.mp3" in world.buckets["feed-b"]
    assert "welcome/welcome.mp3" in world.buckets["feed-b"]
    assert world.db.data["settings"] == {"dev": {"rewrite_model": "m"}}


def test_a_file_already_missing_is_not_an_error(world):
    world.buckets["feed-b"].remove(f"dev/{L1}.vtt")
    assert world.remove("--all") == 0
    assert f"dev/{L1}.mp3" not in world.buckets["feed-b"]


def test_a_link_with_no_address_from_a_run_of_the_user_is_deleted(world):
    world.db.data["links"][ORPHAN_RUN_LINK] = {"environment": "dev", "execution": "r-orphan", "status": "failed", "updated": OLD}
    world.rows.append({"environment": "dev", "execution": "r-orphan", "link_id": ORPHAN_RUN_LINK})
    world.runs["dev"].append(Run("r-orphan", {"user_id": UID}).value)
    assert world.remove("--all") == 0
    assert ORPHAN_RUN_LINK not in world.db.data["links"]
    assert all(r["link_id"] != ORPHAN_RUN_LINK for r in world.rows)


def test_a_link_with_no_address_and_no_run_of_the_user_stays(world):
    world.db.data["links"][ORPHAN_RUN_LINK] = {"environment": "dev", "execution": "", "status": "failed", "updated": OLD}
    assert world.remove("--all") == 0
    assert ORPHAN_RUN_LINK in world.db.data["links"]


def test_a_run_that_leads_to_the_link_of_another_user_deletes_nothing_of_it(world):
    world.rows.append({"environment": "dev", "execution": "r1", "link_id": OTHER_LINK})
    before = world.state()
    assert world.remove("--all") == 0
    data, buckets, rows, _ = world.state()
    assert data["links"][OTHER_LINK] == before[0]["links"][OTHER_LINK]
    assert f"dev/{OTHER_LINK}.mp3" in buckets["feed-b"]
    assert [r for r in rows if r["link_id"] == OTHER_LINK] == [r for r in before[2] if r["link_id"] == OTHER_LINK]


@pytest.mark.parametrize("bad", ["", None, "../x", "20261220-100000-aaaaaa/", "welcome"])
def test_a_missing_or_malformed_id_stops_and_deletes_nothing(world, bad, capsys):
    world.rows.append({"environment": "dev", "execution": "r1", "link_id": bad})
    before = world.state()
    assert world.remove("--all") == 1
    data, buckets, rows, _ = world.state()
    assert (data["links"], buckets, rows) == (before[0]["links"], before[1], before[2])
    assert "not the form" in capsys.readouterr().err


def test_no_query_holds_the_address_or_the_user_id(world):
    assert world.remove("--all") == 0
    assert world.queries  # the fake refuses the address and the id in the SQL and in the parameters


def test_the_same_address_in_prod_and_its_runs_are_not_read(world):
    assert world.remove("--all") == 0
    assert set(world.run_environments) == {"dev"}
    assert {env for _, env, _ in world.queries} == {"dev"}


# ------------------------------------------------------------ links in progress


def in_progress(world, run="r-live", link=ORPHAN_RUN_LINK, argument=None, updated=None, started=None):
    """A run that is not finished, with its document when ``updated`` is given."""
    value = Run(run, argument or {"user_id": UID}, active=True, started=started or START).value
    world.runs["dev"].append(value)
    if updated is not None:
        world.db.data["links"][link] = {
            "environment": "dev", "user": ADDRESS, "execution": run, "status": "running", "updated": updated,
        }
    return value


def end_after(world, value, minutes, link=None):
    """The run ends ``minutes`` after the start of the test."""
    def hook(clock):
        if clock.now() >= START + timedelta(minutes=minutes):
            value.active = False
            for live in world.runs["dev"]:
                if live.name == value.name:
                    live.active = False
            if link:
                world.db.data["links"][link]["status"] = "processed"
        elif link:
            world.db.data["links"][link]["updated"] = clock.now()
    world.clock.hooks.append(hook)


def test_a_link_in_progress_is_waited_for_and_then_deleted(world):
    run = in_progress(world, updated=START)
    end_after(world, run, 40, ORPHAN_RUN_LINK)
    assert world.remove("--all") == 0
    assert world.first_deletion >= START + timedelta(minutes=40)
    assert not world.cancelled
    assert ORPHAN_RUN_LINK not in world.db.data["links"]


def test_a_link_accepted_just_before_with_no_document_yet_is_waited_for(world):
    run = in_progress(world)
    end_after(world, run, 30)
    assert world.remove("--all") == 0
    assert world.clock.now() >= START + timedelta(minutes=30)


def test_a_retry_in_progress_is_waited_for(world):
    world.db.data["links"][L1].update(status="running", execution="r-retry", updated=START)
    run = in_progress(world, "r-retry", argument={"link_id": L1, "update_time": "x"})
    end_after(world, run, 25, L1)
    assert world.remove("--all") == 0
    assert world.clock.now() >= START + timedelta(minutes=25)


def test_a_run_of_another_user_is_not_waited_for(world):
    in_progress(world, "r-live", argument={"user_id": OTHER_UID})
    assert world.remove("--all") == 0
    assert sum(world.clock.sleeps) == 15 * 60 and not world.cancelled


def test_a_dead_run_is_cancelled_and_the_command_waits_10_minutes_more(world):
    run = in_progress(world, started=START - timedelta(hours=3), updated=START - timedelta(hours=2))
    assert world.remove("--all") == 0
    assert [name for _, name in world.cancelled] == [run.name]
    cancelled_at = world.cancelled[0][0]
    assert world.clock.now() - cancelled_at >= timedelta(minutes=10)
    assert ORPHAN_RUN_LINK not in world.db.data["links"]


def test_a_run_that_stops_updating_is_dead_after_one_hour(world):
    in_progress(world, updated=START)
    assert world.remove("--all") == 0
    (cancelled_at, _), = world.cancelled
    assert cancelled_at - START > timedelta(hours=1)


# ----------------------------------------------------------- failures and reruns


def fail(world, step):
    if step == "entry":
        world.db.failures = {"update"}
    elif step == "entry-delete":
        world.db.failures = {"delete users"}
    elif step == "links":
        world.db.failures = {"delete links"}
    elif step == "counters":
        world.db.failures = {"delete daily_limits"}
    else:
        world.failures = {step}


# The closing (entry, IAP, time), the state, 6 files (2 are of a link deleted from
# the page, so missing), the history, 2 links, 3 counters and the entry.
WRITES = 17
STEPS = ["entry", "iap", "runs", "files", "history", "links", "counters", "entry-delete"]


@pytest.mark.parametrize("step", STEPS)
def test_a_failure_in_any_step_is_reported_and_a_second_run_finishes(world, step, capsys):
    before = world.state()
    fail(world, step)
    assert world.remove("--all") == 1
    captured = capsys.readouterr()
    assert not world.clipboard
    assert "secret.example" not in captured.out + captured.err
    assert OTHER not in captured.out + captured.err
    # Nothing that is not the user's changed, whatever the step.
    expected_keep = without_the_dev_user(before)
    data, buckets, rows, members = world.state()
    assert all(row in rows for row in expected_keep[2])
    assert expected_keep[1]["feed-b"] <= buckets["feed-b"]
    for name in ("links", "daily_limits", "digest_links", "users"):
        for key, value in expected_keep[0][name].items():
            assert data[name][key] == value

    world.db.failures, world.failures = set(), set()
    assert world.remove("--all") == 0
    assert world.state() == without_the_dev_user(before)


@pytest.mark.parametrize("stop_at", range(WRITES))
def test_an_interruption_before_any_single_write_is_finished_by_a_second_run(world, stop_at):
    before = world.state()
    world.stop_at = stop_at
    interrupted = world.remove("--all")
    assert interrupted == (1 if world.writes > stop_at else 0)
    if interrupted:
        world.stop_at = None
        assert world.remove("--all") == 0
    assert world.state() == without_the_dev_user(before)


def test_the_writes_of_a_full_removal_are_all_covered_above(world):
    assert world.remove("--all") == 0
    assert world.writes == WRITES


def test_after_a_failure_the_command_says_what_is_done_and_what_is_left(world, capsys):
    fail(world, "history")
    assert world.remove("--all") == 1
    err = capsys.readouterr().err
    assert "Done:" in err and "files" in err.split("Left:")[0]
    assert "run history" in err.split("Left:")[1]
    assert "Run the same command again" in err


def test_after_access_only_fails_only_its_own_steps_are_left(world, capsys):
    world.remove_fails = True
    assert world.remove("--access-only") == 1
    left = capsys.readouterr().err.split("Left:")[1]
    assert "IAP" in left and "files" not in left


def test_an_interruption_is_reported_and_the_job_can_be_finished(world, capsys):
    before = world.state()
    def interrupt(clock):
        raise KeyboardInterrupt
    world.clock.hooks.append(interrupt)
    assert world.remove("--all") == 1
    assert "Run the same command again" in capsys.readouterr().err
    world.clock.hooks.clear()
    assert world.remove("--all") == 0
    assert world.state() == without_the_dev_user(before)


def test_a_second_run_after_a_complete_removal_finds_nothing(world, capsys):
    assert world.remove("--all") == 0
    after = world.state()
    assert world.remove("--all") == 1
    assert "no user and no access" in capsys.readouterr().err
    assert world.state() == after


def test_rows_too_recent_are_tried_again_every_5_minutes(world):
    before = world.state()
    world.streaming = 3
    assert world.remove("--all") == 0
    assert world.clock.sleeps.count(300) == 3
    assert world.state() == without_the_dev_user(before)


def test_rows_still_too_recent_after_2_hours_say_to_run_again(world, capsys):
    world.streaming = 1000
    assert world.remove("--all") == 1
    assert sum(world.clock.sleeps) - 15 * 60 <= 2 * 3600
    assert "Run the same command again" in capsys.readouterr().err
    assert world.entry()["state"] == "deleting" and world.db.data["links"][L1]
    world.streaming = 0
    assert world.remove("--all") == 0


def test_a_half_deleted_user_is_not_reopened_or_closed_again(world, capsys):
    fail(world, "links")
    assert world.remove("--all") == 1
    assert world.entry()["state"] == "deleting"
    world.db.failures = set()
    before = world.state()
    assert world.reopen() == 1
    assert world.remove("--access-only") == 1
    assert world.main("user", "add", PERSON, "--env", "dev") == 1
    err = capsys.readouterr().err
    assert "user remove" in err and world.state() == before


def test_a_user_reopened_during_the_wait_is_not_deleted(world):
    before = world.state()
    def reopen(clock):
        world.db.data["users"][UID]["state"] = "active"
    world.clock.hooks.append(reopen)
    assert world.remove("--all") == 1
    data, buckets, rows, _ = world.state()
    assert (data["links"], buckets, rows) == (before[0]["links"], before[1], before[2])


# ------------------------------------------------------------------------- IAP


def test_no_other_member_of_the_policy_is_printed(world, capsys):
    world.members[SERVICE] += ["group:team@example.com", "domain:secret.example", "user:third@example.com"]
    assert world.remove("--all") == 1
    captured = capsys.readouterr()
    text = captured.out + captured.err
    for member in (OTHER, OWNER, "third@example.com", "team@example.com", "secret.example"):
        assert member not in text


@pytest.mark.parametrize("extra, said", [
    ("group:team@example.com", "a group"),
    ("domain:example.com", "a domain"),
    ("allAuthenticatedUsers", "everybody"),
    ("allUsers", "everybody"),
])
@pytest.mark.parametrize("flag", ["--access-only", "--all"])
def test_an_account_admitted_another_way_is_revoked_and_nothing_is_deleted(world, flag, extra, said, capsys):
    world.members[SERVICE].append(extra)
    before = world.state()
    assert world.remove(flag) == 1
    captured = capsys.readouterr()
    assert said in captured.out + captured.err
    assert world.entry()["state"] == "revoked" and "closed" not in world.entry()
    data, buckets, rows, members = world.state()
    assert (data["links"], buckets, rows) == (before[0]["links"], before[1], before[2])
    assert f"user:{ADDRESS}" not in members[SERVICE] and not world.clipboard


def test_another_domain_does_not_admit_the_user(world):
    world.members[SERVICE].append("domain:other.example")
    assert world.remove("--access-only") == 0


def test_a_member_written_with_capitals_is_removed_as_it_is_written(world):
    world.members[SERVICE][0] = f"user:{PERSON}"
    assert world.remove("--access-only") == 0
    assert f"user:{PERSON}" not in world.members[SERVICE]


def test_an_access_that_cannot_be_removed_stops_and_prints_no_other_address(world, capsys):
    world.remove_fails = True
    before = world.state()
    assert world.remove("--all") == 1
    captured = capsys.readouterr()
    assert OTHER not in captured.out + captured.err
    assert world.entry()["state"] == "revoked" and "closed" not in world.entry()
    data, buckets, rows, _ = world.state()
    assert (data["links"], buckets, rows) == (before[0]["links"], before[1], before[2])


def test_without_a_web_page_the_access_in_iap_is_skipped_and_there_is_no_email(world, capsys):
    before = world.state()
    assert world.remove("--all", env="prod") == 0
    out = capsys.readouterr().out
    assert "no email" in out.lower() and not world.clipboard
    assert not any(argv[1:3] == ["iap", "web"] for argv in world.gcloud)
    data, buckets, rows, _ = world.state()
    assert PROD_UID not in data["users"] and PROD_LINK not in data["links"]
    assert data["users"][UID] == before[0]["users"][UID]
    assert data["links"][L1] == before[0]["links"][L1]
    assert {f"dev/{L1}.mp3", f"dev/{L2}.mp3"} <= buckets["feed-b"]
    assert [r for r in rows if r["environment"] == "dev"] == [r for r in before[2] if r["environment"] == "dev"]


# ---------------------------------------------------------- never signed in


@pytest.mark.parametrize("flag", ["--access-only", "--all"])
def test_an_account_that_never_signed_in_loses_the_access_and_leaves_no_entry(world, flag, capsys):
    newcomer = "new@example.com"
    world.members[SERVICE].append(f"user:{newcomer}")
    before = world.state()
    assert world.remove(flag, address=newcomer) == 0
    assert sum(world.clock.sleeps) == 15 * 60
    data, buckets, rows, members = world.state()
    assert f"user:{newcomer}" not in members[SERVICE]
    assert (data, buckets, rows) == (before[0], before[1], before[2])
    assert not world.clipboard and "no email" in capsys.readouterr().out.lower()


def test_an_account_that_never_signed_in_cannot_sign_in_during_the_wait(world):
    newcomer = "new@example.com"
    world.members[SERVICE].append(f"user:{newcomer}")
    seen = []

    def check(clock):
        entry = world.db.data["users"].get(users.user_id("dev", newcomer))
        seen.append(entry and (entry["state"], sorted(entry)))

    world.clock.hooks.append(check)
    assert world.remove("--all", address=newcomer) == 0
    assert seen == [("revoked", ["closed", "email", "environment", "state"])]


def test_an_interrupted_removal_of_an_account_that_never_signed_in_is_finished(world, capsys):
    newcomer = "new@example.com"
    world.members[SERVICE].append(f"user:{newcomer}")

    def interrupt(clock):
        raise KeyboardInterrupt

    world.clock.hooks.append(interrupt)
    assert world.remove("--access-only", address=newcomer) == 1
    world.clock.hooks.clear()
    assert world.reopen(newcomer) == 1
    assert world.remove("--access-only", address=newcomer) == 0
    assert users.user_id("dev", newcomer) not in world.db.data["users"]
    assert not world.clipboard


def test_a_user_who_signs_in_while_the_command_starts_is_revoked(world, monkeypatch):
    newcomer = "new@example.com"
    world.members[SERVICE].append(f"user:{newcomer}")
    original = DbReference.create

    def create(self, data):
        if self.name == "users":
            add_user(world.db, newcomer, feed_token="t1")
        original(self, data)

    monkeypatch.setattr(DbReference, "create", create)
    assert world.remove("--access-only", address=newcomer) == 0
    assert world.db.data["users"][users.user_id("dev", newcomer)]["state"] == "revoked"
    assert not active(world, "feed", "t1")


def test_a_request_of_the_page_during_the_removal_creates_nothing(world, keys):
    from linkcast.ui.backend import app as backend
    from test_ui_backend import IAP_AUDIENCE, PAGE

    config = backend.Config("dev", "p", "f", "https://entry.example", IAP_AUDIENCE, 50, PAGE)
    page = backend.create_app(config, object(), object(), object(), world.db, lambda audience: "t").test_client()
    answers = []

    def visit(clock):
        headers = {"X-LinkCast-Identity": keys.assertion(ADDRESS)}
        answers.append(page.get("/user", headers=headers).status_code)
        answers.append(page.post("/user", headers=headers).status_code)

    world.clock.hooks.append(visit)
    assert world.remove("--all") == 0
    assert answers == [403, 403]
    assert world.entry() is None


# ------------------------------------------------------------------- reopening


def test_reopen_gives_the_access_back_with_the_links_and_no_old_token(world, capsys):
    before = world.state()
    assert world.remove("--access-only") == 0
    capsys.readouterr()
    assert world.reopen() == 0
    out = capsys.readouterr().out
    entry = world.entry()
    assert entry["state"] == "active" and "closed" not in entry
    assert f"user:{ADDRESS}" in world.members[SERVICE]
    assert not active(world, "feed", "person-feed") and not active(world, "sending", "person-send")
    assert world.state()[0]["links"] == before[0]["links"] and world.state()[1] == before[1]
    assert "Connections" in out


def test_reopen_run_again_after_a_failure_finishes(world):
    assert world.remove("--access-only") == 0
    world.db.failures = {"update"}
    assert world.reopen() == 1
    assert world.entry()["state"] == "revoked"
    world.db.failures = set()
    assert world.reopen() == 0
    assert world.entry()["state"] == "active"


def test_reopen_that_cannot_give_the_access_changes_nothing(world, capsys):
    assert world.remove("--access-only") == 0
    before = world.state()
    world.failures = {"iap"}
    assert world.reopen() == 1
    assert OTHER not in capsys.readouterr().err
    assert world.state() == before


@pytest.mark.parametrize("address, said", [("nobody@example.com", "no user"), (OTHER, "active")])
def test_reopen_of_a_user_who_is_not_revoked_changes_nothing(world, address, said, capsys):
    before = world.state()
    assert world.reopen(address) == 1
    assert said in capsys.readouterr().err
    assert world.state() == before


def test_access_given_back_by_hand_does_not_reopen_and_user_add_names_reopen(world, capsys):
    assert world.remove("--access-only") == 0
    world.members[SERVICE].append(f"user:{ADDRESS}")
    capsys.readouterr()
    before = world.state()
    assert world.main("user", "add", PERSON, "--env", "dev") == 1
    assert "user reopen" in capsys.readouterr().err
    assert world.state() == before


# ------------------------------------------------------------------- the email


@pytest.mark.parametrize("flag, name", [("--access-only", "removal_access_it.txt"), ("--all", "removal_all_it.txt")])
def test_the_email_of_each_option_is_printed_and_copied(world, flag, name, capsys):
    assert world.remove(flag) == 0
    text = (REPO_ROOT / "src" / "linkcast" / name).read_text(encoding="utf-8")
    assert world.clipboard == [text]
    assert text in capsys.readouterr().out
    assert text.startswith("Oggetto: ") and "token" not in text.lower() and "http" not in text


def test_a_clipboard_that_fails_leaves_the_printed_email_and_succeeds(world, capsys):
    world.clipboard_fails = True
    assert world.remove("--access-only") == 0
    captured = capsys.readouterr()
    assert "Oggetto:" in captured.out and "clipboard" in captured.err


def test_the_last_message_lists_what_stays_and_for_how_long(world, capsys):
    assert world.remove("--all") == 0
    out = capsys.readouterr().out
    for period in ("400 days", "180 days", "90 days", "30 days", "7 days", "1 hour"):
        assert period in out
    assert "pipeline bucket" in out


def test_the_tool_logs_no_address_and_no_token(world, capsys, caplog):
    assert world.remove("--all") == 0
    captured = capsys.readouterr()
    assert not caplog.records
    for token in ("person-feed", "person-send", users.hash_token("person-feed")):
        assert token not in captured.out + captured.err


# --------------------------------------------------------- the real adapters


def test_the_runs_are_listed_whole_with_their_argument(monkeypatch):
    from google.cloud.workflows import executions_v1

    asked, cancelled = [], []

    class Client:
        def __init__(self, credentials=None):
            assert credentials == "c"

        def list_executions(self, request):
            asked.append(request)
            make = lambda n, state, argument: executions_v1.Execution(
                name=f"wf/executions/{n}", state=state, argument=argument, start_time=OLD
            )
            state = executions_v1.Execution.State
            # The pager of the library yields the runs of every page.
            return [
                make("a", state.ACTIVE, '{"user_id": "u"}'),
                make("b", state.QUEUED, '{"link_id": "l"}'),
                make("c", state.SUCCEEDED, "not json"),
                make("d", state.FAILED, '["list"]'),
            ]

        def cancel_execution(self, name):
            cancelled.append(name)

    monkeypatch.setattr(executions_v1, "ExecutionsClient", Client)
    adapter = removal.WorkflowRuns("proj-x", "europe-west1", "dev", "c")
    runs = adapter.list()
    assert asked == [{
        "parent": "projects/proj-x/locations/europe-west1/workflows/linkcast-episode-dev",
        "view": executions_v1.ExecutionView.FULL,
        "page_size": 100,
    }]
    assert [(r.id, r.active, r.argument) for r in runs] == [
        ("a", True, {"user_id": "u"}), ("b", True, {"link_id": "l"}), ("c", False, {}), ("d", False, {}),
    ]
    assert runs[0].started == OLD
    adapter.cancel(runs[0].name)
    assert cancelled == ["wf/executions/a"]


def test_the_query_parameters_of_the_real_client(monkeypatch):
    import google.cloud

    jobs = []

    class Query:
        def __init__(self, **kwargs):
            pass

        def query(self, sql, job_config):
            jobs.append(job_config)
            return types.SimpleNamespace(result=lambda: [])

    parameter = lambda name, kind, value: (name, kind, value)
    fakes = {
        "bigquery": types.SimpleNamespace(
            Client=Query, ScalarQueryParameter=parameter, ArrayQueryParameter=parameter,
            QueryJobConfig=lambda query_parameters: query_parameters,
        ),
        "firestore": types.SimpleNamespace(Client=lambda **kwargs: None),
        "storage": types.SimpleNamespace(Client=lambda **kwargs: None),
    }
    for name, module in fakes.items():
        monkeypatch.setitem(sys.modules, f"google.cloud.{name}", module)
        monkeypatch.setattr(google.cloud, name, module, raising=False)
    ctl.build_real_clients(ctl.Config("proj-x", "europe-west1")).query("q", "dev", links=["a", "b"])
    assert jobs == [[("env", "STRING", "dev"), ("links", "STRING", ["a", "b"])]]


# ------------------------------------------------------------------ the runbook


def test_the_runbooks_cover_removing_and_reopening():
    ctl_md = (REPO_ROOT / "infra" / "ctl.md").read_text(encoding="utf-8")
    for text in (
        "user remove", "--access-only", "--all", "--dry-run", "user reopen", "15 minutes", "awake",
        "run the same command again", "400 days", "group",
    ):
        assert text in ctl_md, text
    assert "no command of the tool removes it" not in ctl_md
    users_md = (REPO_ROOT / "infra" / "users.md").read_text(encoding="utf-8")
    assert "user remove" in users_md and "user reopen" in users_md
