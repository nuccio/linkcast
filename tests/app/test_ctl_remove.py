"""``linkcast-ctl user remove`` and ``user reopen`` (#263, design #273), with fake stores.

Nothing here touches the network or the real GCP project: Firestore, the two
buckets, BigQuery, IAP and the clipboard are fakes. The time does not move: the
command never waits.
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
from linkcast import ctl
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
NO_ADDRESS_LINK = "20261222-100000-dddddd"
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

    def delete(self):
        self.store.write()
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
        self.write = lambda: None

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
        self.world.write()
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


class World:
    """Two users and the maintainer in ``dev``, the same address in ``prod``."""

    def __init__(self):
        self.db = Database()
        self.db.log = self.log = []
        self.db.write = self.write
        self.writes, self.stop_at, self.on_write = 0, None, None
        self.failures = set()
        self.buckets = {"feed-b": set(), "pipe-b": set()}
        self.rows = []
        self.queries = []
        self.recent = False  # BigQuery still refuses the rows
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
        for env, link, address in (
            ("dev", L1, ADDRESS), ("dev", L2, ADDRESS), ("dev", OTHER_LINK, OTHER),
            ("dev", OWNER_LINK, OWNER), ("prod", PROD_LINK, ADDRESS),
        ):
            links[link] = {
                "environment": env, "user": address, "status": "processed",
                "updated": OLD, "url": "https://secret.example/a", "brief": "secret",
            }
            self.buckets["feed-b"] |= {f"{env}/{link}.mp3", f"{env}/{link}.vtt"}
            self.rows.append({"environment": env, "link_id": link})
            self.buckets["pipe-b"].add(f"{env}/request/{link}.txt")
        # A link deleted from the page: only its history is left.
        self.rows.append({"environment": "dev", "link_id": GONE})
        self.buckets["feed-b"] |= {
            "dev/test-episode.mp3", "prod/test-episode.mp3", "dev/cover.png",
            "welcome/welcome.mp3", "welcome/welcome.vtt", "welcome/welcome.txt",
        }
        self.db.data["settings"] = {"dev": {"rewrite_model": "m"}}
        self.db.data["section_texts"] = {
            f"{uid}-default": {"approach": "private-words", "limits": "other-words"}
            for uid in (UID, OTHER_UID, PROD_UID)
        }
        self.db.data["daily_limits"] = {
            f"{uid}-2026-12-{day}": {"count": 1} for uid in (UID, OTHER_UID, PROD_UID) for day in ("23", "24")
        }
        self.db.data["digest_links"] = {f"{uid}-2026-12-24-{'0' * 32}": {} for uid in (UID, OTHER_UID, PROD_UID)}
    def write(self):
        """Every change of a store passes here; ``stop_at`` interrupts before that one."""
        if self.writes == self.stop_at:
            self.writes += 1
            raise KeyboardInterrupt
        self.writes += 1
        if self.on_write:
            self.on_write()

    # ---------------------------------------------------------------- BigQuery

    def query(self, sql, env, **arrays):
        self.queries.append((sql, env, arrays))
        assert "@env" in sql and ADDRESS not in sql and UID not in sql
        for values in arrays.values():
            assert values and all(values)
            assert ADDRESS not in values and UID not in values
        assert "link_id IN UNNEST(@links)" in sql
        of_env = [r for r in self.rows if r["environment"] == env and r["link_id"] in arrays["links"]]
        if sql.startswith("SELECT COUNT(*)"):
            return [(len(of_env),)]
        assert sql.startswith("DELETE")
        self.write()
        if "history" in self.failures:
            raise google_exceptions.ServiceUnavailable("secret.example")
        if self.recent:
            raise google_exceptions.BadRequest("would affect rows in the streaming buffer")
        self.rows = [r for r in self.rows if r not in of_env]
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
        return ctl.Clients(storage=storage, firestore=self.db, query=self.query, field_filter=FieldFilter)

    def ask(self, prompt):
        self.prompts.append(prompt)
        return self.answers.pop(0) if self.answers else ""

    def main(self, *argv, environ=ENVIRON):
        return ctl.main(
            list(argv), environ=environ, build_clients=self.clients, run=self.run_command,
            ask=self.ask, now=lambda: START,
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
    del data["section_texts"][f"{UID}-default"]
    for name in ("daily_limits", "digest_links"):
        for key in [k for k in data[name] if k.startswith(f"{UID}-")]:
            del data[name][key]
    buckets["feed-b"] -= {f"dev/{link}.{ext}" for link in (L1, L2) for ext in ("mp3", "vtt")}
    rows = [r for r in rows if not (r["environment"] == "dev" and r["link_id"] in (L1, L2))]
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


@pytest.mark.parametrize("field", ["service_feed_token", "service_sending_token"])
def test_one_service_token_is_enough_to_never_remove_the_entry(world, field, capsys):
    world.entry()[field] = "hash"
    before = world.state()
    assert world.remove("--all") == 1
    assert "this is the maintainer, who is never removed" in capsys.readouterr().err
    assert world.state() == before and not world.prompts


def test_a_dry_run_tells_the_maintainer_apart(world, capsys):
    """infra/prod-deploy.md, step 6, relies on it (#288): refused, and nothing is written."""
    before = world.state()
    assert world.remove("--all", "--dry-run", address=OWNER) == 1
    assert "this is the maintainer, who is never removed" in capsys.readouterr().err
    assert world.state() == before and not world.prompts and not world.writes


@pytest.mark.parametrize("flag", ["--access-only", "--all"])
def test_dry_run_shows_the_counts_and_changes_nothing(world, flag, capsys):
    before = world.state()
    assert world.remove(flag, "--dry-run") == 0
    out = capsys.readouterr().out
    assert world.state() == before and not world.prompts and not world.writes
    assert "can open the page" in out
    assert "state: active" in out
    labels = ["would be deleted:", "stays stored:"]
    said, other = labels if flag == "--all" else labels[::-1]
    assert said in out and other not in out
    for line in ("links: 2", "episodes: 2", "transcripts: 2", "rows of the run history: 2"):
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
    assert entry["state"] == "revoked"
    assert "feed_token" not in entry and "sending_token" not in entry
    assert f"user:{ADDRESS}" not in world.members[SERVICE]
    data, buckets, rows, members = world.state()
    assert buckets == before[1] and rows == before[2]
    assert data["links"] == before[0]["links"] and data["daily_limits"] == before[0]["daily_limits"]
    assert users.get(world.db, "dev", UID).active is False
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


def test_all_after_access_only_ends_the_same(world):
    before = world.state()
    assert world.remove("--access-only") == 0
    assert world.remove("--all") == 0
    assert world.state() == without_the_dev_user(before)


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


def test_the_history_of_a_link_deleted_from_the_page_stays(world):
    assert world.remove("--all") == 0
    assert {"environment": "dev", "link_id": GONE} in world.rows


def test_a_link_with_no_address_stays(world):
    world.db.data["links"][NO_ADDRESS_LINK] = {"environment": "dev", "status": "failed", "updated": OLD}
    assert world.remove("--all") == 0
    assert NO_ADDRESS_LINK in world.db.data["links"]


@pytest.mark.parametrize("bad", ["", "welcome", "20261220-100000-aaaaaa.x"])
def test_a_malformed_link_id_stops_and_deletes_nothing(world, bad, capsys):
    world.db.data["links"][bad] = dict(world.db.data["links"][L1])
    before = world.state()
    assert world.remove("--all") == 1
    data, buckets, rows, _ = world.state()
    assert (data["links"], buckets, rows) == (before[0]["links"], before[1], before[2])
    assert "not the form" in capsys.readouterr().err


def test_no_query_holds_the_address_or_the_user_id(world):
    assert world.remove("--all") == 0
    assert world.queries  # the fake refuses the address and the id in the SQL and in the parameters


# ------------------------------------------------------------- the final messages


def ending(capsys, world, flag, address=ADDRESS):
    """What the command prints after the confirmation."""
    assert world.remove(flag, address=address) == 0
    out = capsys.readouterr().out
    return out[min(i for i in (out.find("Deleted:"), out.find("What stays:")) if i >= 0):]


def test_access_only_ends_saying_that_nothing_was_deleted(world, capsys):
    end = ending(capsys, world, "--access-only")
    assert end.startswith("What stays:\n")
    assert "\nAccess closed. Nothing was deleted. Send this email, if you want to:\n" in end
    assert "Deleted" not in end and "Removed" not in end and "Copies and logs" not in end


def test_all_ends_with_what_was_deleted_and_then_what_stays(world, capsys):
    end = ending(capsys, world, "--all")
    assert end.startswith(
        "Deleted: the user, 2 links, 2 episodes, 2 transcripts, 2 rows of the run history, 2 customized sections.\n"
        "Copies and logs that stay:\n"
    )
    assert "\nSend this email, if you want to:\n" in end
    assert "What stays" not in end and "Removed" not in end


@pytest.mark.parametrize("flag", ["--access-only", "--all"])
def test_an_account_that_never_signed_in_ends_with_the_access_alone(world, flag, capsys):
    world.members[SERVICE].append("user:new@example.com")
    end = ending(capsys, world, flag, address="new@example.com")
    assert end.startswith("What stays:\n")
    assert end.endswith("\nAccess removed. No email: the account never signed in.\n")
    assert "Deleted" not in end


# ------------------------------------------------------------- what stops --all


def running(world, updated=START, status="running"):
    world.db.data["links"][L1].update(status=status, updated=updated)


def assert_closed(world):
    assert world.entry()["state"] == "revoked" and "feed_token" not in world.entry()
    assert f"user:{ADDRESS}" not in world.members[SERVICE]


@pytest.mark.parametrize("status", ["pending", "running"])
def test_a_link_in_progress_stops_before_anything_is_deleted(world, status, capsys):
    running(world, status=status)
    before = world.state()
    assert world.remove("--all") == 1
    data, buckets, rows, _ = world.state()
    assert (data["links"], buckets, rows) == (before[0]["links"], before[1], before[2])
    assert data["daily_limits"] == before[0]["daily_limits"]
    assert_closed(world)
    assert not world.clipboard
    err = capsys.readouterr().err
    assert "in progress" in err and "files" in err.split("Left:")[1] and "Run the same command again later" in err
    running(world, status="processed")
    assert world.remove("--all") == 0
    assert world.entry() is None and L1 not in world.db.data["links"]


def test_the_links_are_read_after_the_access_is_closed(world, monkeypatch):
    def answer(prompt):
        running(world)  # accepted while the command was asking
        return ADDRESS

    monkeypatch.setattr(world, "ask", answer)
    assert world.main("user", "remove", ADDRESS, "--env", "dev", "--all") == 1
    assert f"dev/{L1}.mp3" in world.buckets["feed-b"]


def test_a_run_with_no_update_for_an_hour_does_not_stop_the_removal(world):
    running(world, updated=START - timedelta(hours=1, seconds=1))
    assert world.remove("--all") == 0


def test_a_link_in_progress_does_not_stop_access_only(world):
    running(world)
    assert world.remove("--access-only") == 0


def test_rows_too_recent_stop_and_a_second_run_finishes(world, capsys):
    before = world.state()
    world.recent = True
    assert world.remove("--all") == 1
    err = capsys.readouterr().err
    assert "30 minutes" in err and "Run the same command again later" in err and not world.clipboard
    assert "files" in err.split("Left:")[0] and "run history" in err.split("Left:")[1]
    assert_closed(world)
    assert world.db.data["links"][L1]
    world.recent = False
    assert world.remove("--all") == 0
    assert world.state() == without_the_dev_user(before)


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
    elif step == "texts":
        world.db.failures = {"delete section_texts"}
    else:
        world.failures = {step}


# The entry, IAP, 4 files, the history, 2 links, 3 counters, the texts and the entry.
WRITES = 14
STEPS = ["entry", "iap", "files", "history", "links", "counters", "texts", "entry-delete"]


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


def test_an_interruption_says_so(world, capsys):
    world.stop_at = 3
    assert world.remove("--all") == 1
    err = capsys.readouterr().err
    assert "interrupted" in err and "Run the same command again" in err


def test_a_second_run_after_a_complete_removal_finds_nothing(world, capsys):
    assert world.remove("--all") == 0
    after = world.state()
    assert world.remove("--all") == 1
    assert "no user and no access" in capsys.readouterr().err
    assert world.state() == after


def test_reopen_after_a_removal_that_stopped_gives_back_what_is_left(world):
    world.recent = True
    assert world.remove("--all") == 1
    assert world.reopen() == 0
    assert world.entry()["state"] == "active" and world.db.data["links"][L1]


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
    ("allAuthenticatedUsers", "an entry for everybody"),
    ("allUsers", "an entry for everybody"),
])
@pytest.mark.parametrize("flag", ["--access-only", "--all"])
def test_an_account_admitted_another_way_is_revoked_and_nothing_is_deleted(world, flag, extra, said, capsys):
    world.members[SERVICE].append(extra)
    before = world.state()
    assert world.remove(flag) == 1
    captured = capsys.readouterr()
    assert f"it may also get in through {said}, which this command cannot remove" in captured.out
    assert world.entry()["state"] == "revoked"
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
    assert world.entry()["state"] == "revoked"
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
def test_an_account_that_never_signed_in_only_loses_the_access(world, flag, capsys):
    newcomer = "new@example.com"
    world.members[SERVICE].append(f"user:{newcomer}")
    before = world.state()
    assert world.remove(flag, address=newcomer) == 0
    data, buckets, rows, members = world.state()
    assert (data, buckets, rows) == (before[0], before[1], before[2])
    assert f"user:{newcomer}" not in members[SERVICE] and world.writes == 1
    assert not world.clipboard and "no email" in capsys.readouterr().out.lower()


def test_an_account_that_never_signed_in_admitted_through_a_group_gets_no_entry(world, capsys):
    world.members[SERVICE] = ["group:team@example.com"]
    before = world.state()
    assert world.remove("--all", address="new@example.com") == 1
    assert world.state() == before
    err = capsys.readouterr().err
    assert "a group" in err and "first" in err and not world.clipboard


def test_a_request_of_the_page_during_the_removal_creates_nothing(world, keys):
    from linkcast.ui.backend import app as backend
    from test_ui_backend import IAP_AUDIENCE, PAGE

    config = backend.Config("dev", "p", "f", "https://entry.example", IAP_AUDIENCE, 50, PAGE)
    page = backend.create_app(config, object(), object(), object(), world.db, lambda audience: "t").test_client()
    answers = []

    def visit():  # before each write after the closing
        if world.entry() and world.entry()["state"] == "revoked":
            headers = {"X-LinkCast-Identity": keys.assertion(ADDRESS)}
            answers.append(page.get("/user", headers=headers).status_code)

    world.on_write = visit
    assert world.remove("--all") == 0
    assert set(answers) == {403} and world.entry() is None


# ------------------------------------------------------------------- reopening


def test_reopen_gives_the_access_back_with_the_links_and_no_old_token(world, capsys):
    before = world.state()
    assert world.remove("--access-only") == 0
    capsys.readouterr()
    assert world.reopen() == 0
    out = capsys.readouterr().out
    entry = world.entry()
    assert entry["state"] == "active"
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
    (history,) = [line for line in out.splitlines() if "deleted from the page" in line]
    assert "with no end" in history and "90 days" not in history


def test_all_names_the_texts_and_prints_none_of_them(world, capsys):
    assert world.remove("--all", "--dry-run") == 0
    dry = capsys.readouterr().out
    assert "customized sections: 2" in dry
    assert world.remove("--all") == 0
    out = capsys.readouterr().out
    assert "private-words" not in dry + out and "other-words" not in dry + out


def test_access_only_keeps_the_texts_of_the_sections(world, capsys):
    before = copy.deepcopy(world.db.data["section_texts"])
    assert world.remove("--access-only") == 0
    assert world.db.data["section_texts"] == before
    assert "texts of the sections" in capsys.readouterr().out


def test_the_tool_logs_no_address_and_no_token(world, capsys, caplog):
    assert world.remove("--all") == 0
    captured = capsys.readouterr()
    assert not caplog.records
    for token in ("person-feed", "person-send", users.hash_token("person-feed")):
        assert token not in captured.out + captured.err


# --------------------------------------------------------- the real client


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
        "user remove", "--access-only", "--all", "--dry-run", "user reopen", "in progress", "later",
        "run the same command again", "400 days", "group",
    ):
        assert text in ctl_md, text
    assert "no command of the tool removes it" not in ctl_md
    users_md = (REPO_ROOT / "infra" / "users.md").read_text(encoding="utf-8")
    assert "user remove" in users_md and "user reopen" in users_md
