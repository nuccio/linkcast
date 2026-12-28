"""Tests of ``linkcast.ctl``, the maintainer's control tool, with fake clients.

Nothing here touches the network or the real GCP project: the Cloud Storage,
Firestore and BigQuery clients and the ``gcloud`` runner are fakes.
"""

import importlib.util
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import types
from pathlib import Path

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from linkcast import ctl

REPO_ROOT = Path(__file__).resolve().parents[2]
RUNBOOK = REPO_ROOT / "infra" / "ctl.md"
WRAPPER = REPO_ROOT / "linkcast-ctl.sh"

ENVIRON = {
    "PROJECT_ID": "proj-x",
    "REGION": "europe-west1",
    "PIPELINE_BUCKET": "pipe-b",
    "BUCKET_NAME": "feed-b",
}
WORKER_ENVIRON = {**ENVIRON, "AGENT_ROLE": "worker"}

FEED_OBJECTS = {
    "dev/cover.png",
    "dev/test-episode.mp3",
    "dev/a1.mp3",
    "dev/a2.mp3",
    "dev/a1.vtt",
    "dev/a2.vtt",
    "dev/orphan.vtt",  # a transcript whose MP3 is already gone
    "dev/sub/nested.vtt",  # not directly under dev/: never touched
    "dev/notes.txt",
    "prod/cover.png",
    "prod/test-episode.mp3",
    "prod/p1.mp3",
    "prod/p1.vtt",
    "cover.png",
    "test-episode.mp3",
    "x.mp3",
    "x.vtt",
}
PIPELINE_OBJECTS = {
    "dev/request/a1.txt",
    "dev/audio/a1.mp3",
    "dev/extraction/a1.txt",
    "prod/request/p1.txt",
    "prod/audio/p1.mp3",
    "development/x.txt",
}
LIMITS = {"dev-2026-12-09", "dev-2026-12-10", "prod-2026-12-10", "devx-2026-12-10"}
LINKS = {"a1": "dev", "a2": "dev", "p1": "prod"}
DIGESTS = {"dev-2026-12-09", "dev-2026-12-10", "prod-2026-12-10", "devx-2026-12-10"}
LINK_RECORDS = {"dev-2026-12-09-aa01", "dev-2026-12-10-bb02", "prod-2026-12-10-cc03", "devx-2026-12-10-dd04"}
ROWS = ["dev", "dev", "dev", "prod", "prod"]


# --- fakes -----------------------------------------------------------------


class FakeBlob:
    def __init__(self, store, bucket, name):
        self.store, self.bucket, self.name = store, bucket, name

    def delete(self):
        self.store.objects[self.bucket].remove(self.name)
        self.store.log.append(("gcs", self.bucket, self.name))


class FakeStorage:
    def __init__(self):
        self.objects = {"feed-b": set(FEED_OBJECTS), "pipe-b": set(PIPELINE_OBJECTS)}
        self.log = []

    def list_blobs(self, bucket, prefix=""):
        return [
            FakeBlob(self, bucket, n)
            for n in sorted(self.objects[bucket])
            if n.startswith(prefix)
        ]


class FakeRef:
    def __init__(self, db, collection, doc_id):
        self.db, self.collection, self.id = db, collection, doc_id

    def delete(self):
        self.db.docs[self.collection].pop(self.id)
        self.db.log.append(("firestore", self.collection, self.id))


class FakeSnapshot:
    def __init__(self, ref, data=None):
        self.id, self.reference, self._data = ref.id, ref, data

    def to_dict(self):
        return dict(self._data)


class FakeDocument:
    def __init__(self, db, collection, doc_id):
        self.db, self.collection, self.id = db, collection, doc_id

    def get(self):
        data = self.db.docs.get(self.collection, {}).get(self.id)
        return FakeDocumentSnapshot(data)

    def on_snapshot(self, callback):
        self.db.listeners.append((self.collection, (), self.id))
        self.db.deliver = lambda batch: callback([FakeWatchedSnapshot(i, d) for i, d in batch if i == self.id], [], None)
        return FakeWatchHandle(self.db)

    def set(self, data, merge=False):
        assert merge is True
        self.db.docs.setdefault(self.collection, {}).setdefault(self.id, {}).update(data)
        self.db.log.append(("firestore-set", self.collection, self.id))


class FakeWatchHandle:
    def __init__(self, db):
        self.db = db

    def unsubscribe(self):
        self.db.unsubscribed += 1


class FakeWatchedSnapshot:
    """What a Firestore listener hands to the callback: an id and a document."""

    def __init__(self, doc_id, data):
        self.id, self.exists, self._data = doc_id, True, data

    def to_dict(self):
        return dict(self._data)


class FakeDocumentSnapshot:
    def __init__(self, data):
        self.exists = data is not None
        self._data = data

    def to_dict(self):
        return dict(self._data) if self._data is not None else None


def dotted(data, field):
    """The value at a Firestore field path such as ``metadata.title``."""
    for part in field.split("."):
        data = data.get(part) if isinstance(data, dict) else None
    return data


class FakeQuery:
    def __init__(self, db, collection, filters=(), fields=None):
        self.db, self.collection, self.filters, self.fields = db, collection, filters, fields

    def document(self, doc_id):
        return FakeDocument(self.db, self.collection, doc_id)

    def where(self, *, filter):
        return FakeQuery(self.db, self.collection, (*self.filters, filter), self.fields)

    def on_snapshot(self, callback):
        self.db.listeners.append((self.collection, self.filters, None))
        self.db.deliver = lambda batch: callback([FakeWatchedSnapshot(i, d) for i, d in batch], [], None)
        return FakeWatchHandle(self.db)

    def select(self, fields):
        return FakeQuery(self.db, self.collection, self.filters, list(fields))

    def stream(self):
        self.db.selects.append(self.fields)
        for doc_id, data in sorted(self.db.docs[self.collection].items()):
            if all(op == "==" and dotted(data, f) == v for f, op, v in self.filters):
                yield FakeSnapshot(FakeRef(self.db, self.collection, doc_id), data)

    def list_documents(self):
        return [FakeRef(self.db, self.collection, d) for d in sorted(self.db.docs[self.collection])]


class FakeFirestore:
    def __init__(self):
        self.docs = {
            "daily_limits": {d: {"count": 1} for d in LIMITS},
            "links": {
                d: {"environment": e, "url": "https://x", "brief": "secret article text"}
                for d, e in LINKS.items()
            },
            "digest_links": {d: {"created": 1} for d in LINK_RECORDS},
            "digest_imports": {d: {"page": "page-1", "max_items": 5, "items": []} for d in DIGESTS},
        }
        self.log = []
        self.selects = []
        self.batches = []  # what a listener delivers, one list of (id, data) per snapshot
        self.listeners = []
        self.unsubscribed = 0
        self.deliver = None  # the callback of the listener, set when it is registered

    def collection(self, name):
        return FakeQuery(self, name)


class FakeBigQuery:
    def __init__(self):
        self.rows = list(ROWS)
        self.calls = []
        self.log = []
        self.delete_error = None

    def __call__(self, sql, env):
        self.calls.append((sql, env))
        assert "@env" in sql
        assert "'dev'" not in sql and '"dev"' not in sql
        if sql.startswith("SELECT COUNT(*)"):
            return [(self.rows.count(env),)]
        if sql.startswith("DELETE"):
            if self.delete_error:
                raise self.delete_error
            self.rows = [r for r in self.rows if r != env]
            self.log.append(("bigquery", env, None))
            return []
        raise AssertionError(sql)


def field_filter(field, op, value):
    return (field, op, value)


TOKEN = "ya29.fake-token-"  # a number follows, one per call of config-helper
LOGIN_LINE = "linkcast-ctl: gcloud gave no access token; run `gcloud auth login` and try again ({})\n"
MISSING_LINE = "linkcast-ctl: gcloud not found; install the Google Cloud SDK or add it to PATH\n"
NO_LOGIN = "ERROR: (gcloud.config.config-helper) You do not currently have an active account selected."


TOKEN_ARGV = ["gcloud", "config", "config-helper", "--format=json", "--min-expiry=10m", "--quiet"]


def is_token_call(argv):
    return argv[1:3] == ["config", "config-helper"]


def utc_in(delta):
    return (datetime.now(timezone.utc) + delta).strftime("%Y-%m-%dT%H:%M:%SZ")


def describe_json(service, ingress):
    return json.dumps(
        {
            "metadata": {"name": service, "annotations": {"run.googleapis.com/ingress": ingress}},
            "status": {
                "url": f"https://{service}-abc.a.run.app",
                "latestReadyRevisionName": f"{service}-00007-xyz",
                "traffic": [
                    {"revisionName": f"{service}-00007-xyz", "percent": 90, "latestRevision": True},
                    {"revisionName": f"{service}-00006-old", "percent": 10},
                    {"revisionName": f"{service}-00005-tag", "tag": "test"},
                ],
            },
        }
    )


class World:
    def __init__(self):
        self.storage = FakeStorage()
        self.firestore = FakeFirestore()
        self.bigquery = FakeBigQuery()
        self.ingress = "internal"  # what describe returns for every service
        self.gcloud_fails = False  # every gcloud call fails
        self.describe_raw = None  # stdout of describe instead of the JSON
        self.update_fails = set()  # services whose update fails
        self.gcloud_calls = []
        self.answers = []
        self.prompts = []
        self.built = 0
        self.token_calls = []  # the calls of config-helper, apart from the other gcloud calls
        self.token_result = None  # (exit code, stdout, stderr) instead of a token
        self.credentials = []  # what each build of the clients was given

    def clients(self, config, credentials=None):
        self.built += 1
        self.credentials.append(credentials)
        assert config.project == "proj-x"
        return ctl.Clients(
            storage=self.storage,
            firestore=self.firestore,
            query=self.bigquery,
            field_filter=field_filter,
        )

    def token(self, argv):
        self.token_calls.append(argv)
        if self.token_result is not None:
            return subprocess.CompletedProcess(argv, *self.token_result)
        body = {"credential": {"access_token": f"{TOKEN}{len(self.token_calls)}", "token_expiry": utc_in(timedelta(hours=1))}}
        return subprocess.CompletedProcess(argv, 0, json.dumps(body), "")

    def run(self, argv, **kwargs):
        if is_token_call(argv):
            return self.token(argv)
        self.gcloud_calls.append(argv)
        if self.gcloud_fails:
            return subprocess.CompletedProcess(argv, 1, "", "ERROR: denied")
        service = argv[4]
        if argv[3] == "update":
            if service in self.update_fails:
                return subprocess.CompletedProcess(argv, 1, "", "Deploying...\nERROR: permission denied")
            return subprocess.CompletedProcess(argv, 0, "", "Done.")
        if self.describe_raw is not None:
            return subprocess.CompletedProcess(argv, 0, self.describe_raw, "")
        return subprocess.CompletedProcess(argv, 0, describe_json(service, self.ingress), "")

    def updates(self):
        return [argv for argv in self.gcloud_calls if argv[3] == "update"]

    def ask(self, prompt):
        self.prompts.append(prompt)
        return self.answers.pop(0) if self.answers else ""

    def main(self, *argv, environ=ENVIRON):
        return ctl.main(
            list(argv),
            environ=environ,
            build_clients=self.clients,
            run=self.run,
            ask=self.ask,
        )

    def snapshot(self):
        return (
            {b: set(o) for b, o in self.storage.objects.items()},
            {c: set(d) for c, d in self.firestore.docs.items()},
            list(self.bigquery.rows),
        )


@pytest.fixture
def world():
    return World()


# --- expected results ------------------------------------------------------

EXPECTED_DELETED = {
    "limits": (
        {},
        {
            "daily_limits": {"dev-2026-12-09", "dev-2026-12-10"},
            "digest_links": {"dev-2026-12-09-aa01", "dev-2026-12-10-bb02"},
        },
        0,
    ),
    "work": (
        {"pipe-b": {"dev/request/a1.txt", "dev/audio/a1.mp3", "dev/extraction/a1.txt"}},
        {},
        0,
    ),
    "episodes": (
        {"feed-b": {"dev/a1.mp3", "dev/a2.mp3", "dev/a1.vtt", "dev/a2.vtt", "dev/orphan.vtt"}},
        {"links": {"a1", "a2"}},
        0,
    ),
    "history": ({}, {}, 3),
}


def expected_after(parts):
    objects = {"feed-b": set(FEED_OBJECTS), "pipe-b": set(PIPELINE_OBJECTS)}
    docs = {
        "daily_limits": set(LIMITS),
        "digest_links": set(LINK_RECORDS),
        "links": set(LINKS),
        "digest_imports": set(DIGESTS),
    }
    rows = list(ROWS)
    for part in parts:
        gone_objects, gone_docs, gone_rows = EXPECTED_DELETED[part]
        for bucket, names in gone_objects.items():
            objects[bucket] -= names
        for collection, ids in gone_docs.items():
            docs[collection] -= ids
        if gone_rows:
            rows = [r for r in rows if r != "dev"]
    return objects, docs, rows


# --- the parts ---------------------------------------------------------------


@pytest.mark.parametrize("part", ["limits", "work", "episodes", "history"])
def test_each_part_deletes_exactly_its_dev_items(world, part, capsys):
    world.answers = ["dev"]
    assert world.main("reset", part, "--env", "dev") == 0
    assert world.snapshot() == expected_after([part])
    out = capsys.readouterr().out
    assert "secret article text" not in out
    assert "https://x" not in out


def test_all_deletes_every_dev_item_and_nothing_of_prod(world):
    world.answers = ["dev"]
    assert world.main("reset", "all", "--env", "dev") == 0
    objects, docs, rows = world.snapshot()
    assert (objects, docs, rows) == expected_after(["episodes", "work", "history", "limits"])
    assert {"prod/cover.png", "prod/test-episode.mp3", "prod/p1.mp3"} <= objects["feed-b"]
    assert {"prod/request/p1.txt", "prod/audio/p1.mp3"} <= objects["pipe-b"]
    assert docs["links"] == {"p1"}
    assert docs["daily_limits"] == {"prod-2026-12-10", "devx-2026-12-10"}
    assert docs["digest_links"] == {"prod-2026-12-10-cc03", "devx-2026-12-10-dd04"}
    assert docs["digest_imports"] == DIGESTS  # the records of the removed reader (#252)
    assert rows == ["prod", "prod"]


def test_prod_reset_leaves_dev_untouched(world):
    world.answers = ["prod"]
    assert world.main("reset", "all", "--env", "prod") == 0
    objects, docs, rows = world.snapshot()
    assert objects["feed-b"] == FEED_OBJECTS - {"prod/p1.mp3", "prod/p1.vtt"}
    assert objects["pipe-b"] == PIPELINE_OBJECTS - {"prod/request/p1.txt", "prod/audio/p1.mp3"}
    assert docs["links"] == {"a1", "a2"}
    assert docs["daily_limits"] == LIMITS - {"prod-2026-12-10"}
    assert docs["digest_links"] == LINK_RECORDS - {"prod-2026-12-10-cc03"}
    assert docs["digest_imports"] == DIGESTS
    assert rows == ["dev", "dev", "dev"]


@pytest.mark.parametrize("part", ["limits", "work", "episodes", "history", "all"])
@pytest.mark.parametrize("env", ["dev", "prod"])
def test_cover_and_test_episode_survive_every_part(world, part, env):
    world.answers = [env]
    assert world.main("reset", part, "--env", env) == 0
    feed = world.storage.objects["feed-b"]
    for name in ("cover.png", "test-episode.mp3"):
        assert name in feed
        assert f"dev/{name}" in feed
        assert f"prod/{name}" in feed
    assert "dev/notes.txt" in feed
    assert "dev/sub/nested.vtt" in feed
    assert "x.mp3" in feed
    assert "x.vtt" in feed
    if env == "dev":
        assert "prod/p1.vtt" in feed


def test_all_runs_episodes_work_history_limits_in_order(world):
    world.answers = ["dev"]
    assert world.main("reset", "all", "--env", "dev") == 0
    kinds = []
    for store, where, _ in world.journal:
        if store == "gcs":
            kind = "episode files" if where == "feed-b" else "work"
        elif store == "firestore":
            kind = {"links": "links"}.get(where, "limits")
        else:
            kind = "history"
        if not kinds or kinds[-1] != kind:
            kinds.append(kind)
    assert kinds == ["episode files", "links", "work", "history", "limits"]


@pytest.fixture(autouse=True)
def shared_journal(world):
    """Make every fake append to one journal, so the order across stores is known."""
    world.journal = []
    for store in (world.storage, world.firestore, world.bigquery):
        store.log = JournalList(world.journal)


class JournalList(list):
    def __init__(self, journal):
        super().__init__()
        self.journal = journal

    def append(self, item):
        super().append(item)
        self.journal.append(item)


def test_episode_files_go_before_link_documents(world):
    world.answers = ["dev"]
    assert world.main("reset", "episodes", "--env", "dev") == 0
    kinds = [e[0] for e in world.journal]
    assert kinds == ["gcs"] * 5 + ["firestore"] * 2  # 2 MP3 + 3 transcripts, then the links


def test_link_query_filters_by_environment_and_reads_no_article_field(world):
    world.answers = ["dev"]
    assert world.main("reset", "episodes", "--env", "dev") == 0
    assert world.firestore.selects == [["environment"]]


# --- plan, dry run, confirmation ---------------------------------------------


def test_dry_run_prints_the_plan_deletes_nothing_and_does_not_prompt(world, capsys):
    before = world.snapshot()
    assert world.main("reset", "all", "--env", "dev", "--dry-run") == 0
    assert world.snapshot() == before
    assert world.prompts == []
    out = capsys.readouterr().out
    for needle in (
        "dev/a1.mp3",
        "dev/a2.mp3",
        "dev/a1.vtt",
        "dev/orphan.vtt",
        "a1",
        "dev/request/a1.txt",
        "dev-2026-12-09",
        "3",
        "proj-x.linkcast.step_runs",
    ):
        assert needle in out, needle
    assert "prod/p1.mp3" not in out
    assert "prod/p1.vtt" not in out
    assert "dev/sub/nested.vtt" not in out
    assert "dev/test-episode.mp3" not in out
    assert "secret article text" not in out
    assert "Dry run" in out


def test_dry_run_lists_transcripts_on_a_line_of_their_own(world, capsys):
    assert world.main("reset", "episodes", "--env", "dev", "--dry-run") == 0
    lines = capsys.readouterr().out.splitlines()
    vtt_line = next(i for i, l in enumerate(lines) if ".vtt" in l and l.rstrip().endswith(": 3"))
    assert "dev/orphan.vtt" in "\n".join(lines[vtt_line + 1 : vtt_line + 5])
    assert not any(l.rstrip().endswith(": 2") and ".vtt" in l for l in lines)


def test_plan_comes_before_the_prompt(world, capsys):
    world.answers = ["nope"]
    world.main("reset", "episodes", "--env", "dev")
    out = capsys.readouterr().out
    assert "dev/a1.mp3" in out
    assert len(world.prompts) == 1
    assert "dev" in world.prompts[0]


@pytest.mark.parametrize("answer", ["", "prod", "DEV", "yes", " dev x"])
def test_wrong_confirmation_deletes_nothing(world, answer, capsys):
    before = world.snapshot()
    world.answers = [answer]
    assert world.main("reset", "all", "--env", "dev") != 0
    assert world.snapshot() == before
    assert "nothing deleted" in capsys.readouterr().out.lower()


def test_confirmation_tolerates_surrounding_spaces(world):
    world.answers = ["  dev \n"]
    assert world.main("reset", "limits", "--env", "dev") == 0


def test_end_of_input_at_the_prompt_deletes_nothing(world):
    before = world.snapshot()

    def eof(prompt):
        raise EOFError

    world.ask = eof
    assert world.main("reset", "all", "--env", "dev") != 0
    assert world.snapshot() == before


def test_long_lists_are_truncated(world, capsys):
    world.storage.objects["pipe-b"] = {f"dev/request/{i:03}.txt" for i in range(45)}
    world.main("reset", "work", "--env", "dev", "--dry-run")
    out = capsys.readouterr().out
    assert "dev/request/019.txt" in out
    assert "dev/request/020.txt" not in out
    assert "... and 25 more" in out
    assert "45" in out


def test_nothing_to_delete_is_said(world, capsys):
    world.answers = ["dev", "dev"]
    world.main("reset", "limits", "--env", "dev")
    capsys.readouterr()
    assert world.main("reset", "limits", "--env", "dev") == 0
    assert "0" in capsys.readouterr().out


def test_rerun_after_all_finds_nothing_and_succeeds(world):
    world.answers = ["dev", "dev"]
    assert world.main("reset", "all", "--env", "dev") == 0
    after = world.snapshot()
    assert world.main("reset", "all", "--env", "dev") == 0
    assert world.snapshot() == after


# --- refusal while the entry is open -------------------------------------------


@pytest.mark.parametrize("ingress", ["all", "", "internal-and-cloud-load-balancing"])
def test_refuses_while_the_entry_is_open(world, ingress, capsys):
    world.ingress = ingress
    world.answers = ["dev"]
    before = world.snapshot()
    assert world.main("reset", "all", "--env", "dev") != 0
    assert world.snapshot() == before
    assert world.prompts == []
    assert world.built == 0
    err = capsys.readouterr().err
    assert "linkcast-ctl stop --env dev" in err


def test_refuses_when_gcloud_fails(world, capsys):
    world.gcloud_fails = True
    world.answers = ["dev"]
    before = world.snapshot()
    assert world.main("reset", "work", "--env", "dev", environ=WORKER_ENVIRON) != 0
    assert world.snapshot() == before
    assert "linkcast-ctl stop --env dev" in capsys.readouterr().err


def test_refuses_when_gcloud_is_missing(world, capsys):
    def missing(argv, **kwargs):
        raise FileNotFoundError("gcloud")

    world.run = missing
    world.answers = ["dev"]
    before = world.snapshot()
    assert world.main("reset", "work", "--env", "dev", environ=WORKER_ENVIRON) != 0
    assert world.snapshot() == before


@pytest.mark.parametrize("part", ["work", "episodes", "history", "all"])
def test_every_part_that_needs_it_refuses_while_the_entry_is_open(world, part, capsys):
    world.ingress = "all"
    world.answers = ["dev"]
    before = world.snapshot()
    assert world.main("reset", part, "--env", "dev") != 0
    assert world.snapshot() == before
    assert "linkcast-ctl stop --env dev" in capsys.readouterr().err


@pytest.mark.parametrize("part", ["limits"])
@pytest.mark.parametrize("ingress", ["all", ""])
def test_limits_runs_while_the_entry_is_open_without_reading_it(world, part, ingress):
    world.ingress = ingress
    world.answers = ["dev"]
    assert world.main("reset", part, "--env", "dev") == 0
    assert world.gcloud_calls == []
    assert world.prompts != []


def test_limits_runs_when_gcloud_fails(world):
    world.gcloud_fails = True
    world.answers = ["dev"]
    assert world.main("reset", "limits", "--env", "dev", environ=WORKER_ENVIRON) == 0


def test_proceeds_when_ingress_is_internal(world):
    world.ingress = "internal"
    world.answers = ["dev"]
    assert world.main("reset", "work", "--env", "dev") == 0
    argv = world.gcloud_calls[0]
    assert argv[:5] == ["gcloud", "run", "services", "describe", "linkcast-entry-dev"]
    assert "--region" in argv and argv[argv.index("--region") + 1] == "europe-west1"
    assert "--project" in argv and argv[argv.index("--project") + 1] == "proj-x"
    assert "--format=json" in argv
    assert all(call[3] == "describe" for call in world.gcloud_calls)


def test_prod_checks_the_prod_entry(world):
    world.answers = ["prod"]
    world.main("reset", "work", "--env", "prod")
    assert world.gcloud_calls[0][4] == "linkcast-entry-prod"


def test_dry_run_while_open_prints_the_plan_and_says_so(world, capsys):
    world.ingress = "all"
    before = world.snapshot()
    world.main("reset", "all", "--env", "dev", "--dry-run")
    assert world.snapshot() == before
    assert world.prompts == []
    captured = capsys.readouterr()
    assert "dev/a1.mp3" in captured.out
    assert "linkcast-ctl stop --env dev" in captured.out + captured.err


# --- history --------------------------------------------------------------------


def test_history_uses_a_query_parameter(world):
    world.answers = ["dev"]
    assert world.main("reset", "history", "--env", "dev") == 0
    sqls = [sql for sql, _ in world.bigquery.calls]
    assert all(env == "dev" for _, env in world.bigquery.calls)
    assert any(s.startswith("SELECT COUNT(*)") for s in sqls)
    delete = [s for s in sqls if s.startswith("DELETE")]
    assert delete == ["DELETE FROM `proj-x.linkcast.step_runs` WHERE environment = @env"]


def test_streaming_buffer_error_is_explained(world, capsys):
    world.bigquery.delete_error = RuntimeError(
        "400 UPDATE or DELETE statement over table proj-x.linkcast.step_runs "
        "would affect rows in the streaming buffer, which is not supported"
    )
    world.answers = ["dev"]
    assert world.main("reset", "history", "--env", "dev") != 0
    err = capsys.readouterr().err
    assert "30 minutes" in err
    assert "retry" in err.lower()


def test_all_stops_at_the_first_failure(world, capsys):
    world.bigquery.delete_error = RuntimeError("streaming buffer")
    world.answers = ["dev"]
    assert world.main("reset", "all", "--env", "dev") != 0
    objects, docs, rows = world.snapshot()
    # episodes and work ran, history failed, limits did not run.
    assert "dev/a1.mp3" not in objects["feed-b"]
    assert not any(n.startswith("dev/") for n in objects["pipe-b"])
    assert docs["daily_limits"] == LIMITS
    assert "re-run" in capsys.readouterr().err.lower()


def test_other_failure_names_the_part(world, capsys):
    world.bigquery.delete_error = RuntimeError("403 access denied")
    world.answers = ["dev"]
    assert world.main("reset", "history", "--env", "dev") != 0
    err = capsys.readouterr().err
    assert "history" in err
    assert "30 minutes" not in err


# --- arguments and configuration ------------------------------------------------


@pytest.mark.parametrize(
    "argv",
    [
        ["reset", "all", "--env", "test"],
        ["reset", "all"],
        ["reset", "everything", "--env", "dev"],
        ["start", "--env", "test"],
        ["stop"],
        ["status", "--env", "dev", "--dry-run"],
        ["settings", "--env", "dev"],
        ["settings", "show"],
        ["settings", "set", "rewrite_model", "--env", "dev"],
        ["settings", "set", "rewrite_model", "x"],
        ["settings", "set", "rewrite_model", "x", "--env", "test"],
        ["settings", "show", "--env", "dev", "--dry-run"],
        [],
    ],
)
def test_bad_arguments_are_refused(world, argv):
    with pytest.raises(SystemExit) as exc:
        world.main(*argv)
    assert exc.value.code != 0
    assert world.gcloud_calls == []


@pytest.mark.parametrize("missing", ["PROJECT_ID", "REGION", "PIPELINE_BUCKET", "BUCKET_NAME"])
def test_missing_variables_are_named(world, missing, capsys):
    environ = {k: v for k, v in ENVIRON.items() if k != missing}
    assert world.main("reset", "all", "--env", "dev", environ=environ) != 0
    assert missing in capsys.readouterr().err
    assert world.gcloud_calls == []


def test_all_missing_variables_are_named_together(world, capsys):
    assert world.main("reset", "all", "--env", "dev", "--dry-run", environ={}) != 0
    err = capsys.readouterr().err
    for name in ENVIRON:
        assert name in err


def test_empty_variable_counts_as_missing(world, capsys):
    environ = dict(ENVIRON, BUCKET_NAME="")
    assert world.main("reset", "all", "--env", "dev", environ=environ) != 0
    assert "BUCKET_NAME" in capsys.readouterr().err


# --- help ----------------------------------------------------------------------


# --- module, wrapper and runbook -------------------------------------------------


def test_the_wrapper_turns_off_the_grpc_fork_handlers(tmp_path):
    """#293: they print notices when gcloud or pbcopy starts; the child never uses gRPC."""
    result = run_wrapper(tmp_path, BOTH, "status", "--env", "dev", extra_env={"GRPC_ENABLE_FORK_SUPPORT": "1"})
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "grpc").read_text() == "0\n"


def test_module_imports_without_the_ctl_group():
    source = (REPO_ROOT / "src" / "linkcast" / "ctl.py").read_text(encoding="utf-8")
    top_level = [line for line in source.splitlines() if re.match(r"(from|import) ", line)]
    assert not any("google" in line for line in top_level), top_level


def test_wrapper_is_executable_and_runs_the_module():
    body = WRAPPER.read_text(encoding="utf-8")
    assert os.stat(WRAPPER).st_mode & stat.S_IXUSR
    assert body.startswith("#!/bin/bash")
    assert "set -euo pipefail" in body
    assert "uv run --group ctl" in body
    assert "python -m linkcast.ctl" in body
    assert '"$@"' in body
    assert "start|stop|status --env dev|prod" in body
    assert "reset limits|work|episodes|history|all" in body


def test_ctl_group_holds_bigquery_and_firestore_is_a_default_dependency():
    # Firestore moved to the defaults for the settings read of the rewrite step (#177).
    pyproject = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    group = pyproject[pyproject.index("ctl = [") :]
    group = group[: group.index("]")]
    assert "google-cloud-bigquery" in group
    defaults = pyproject[pyproject.index("dependencies = [") :]
    defaults = defaults[: defaults.index("]")]
    assert "google-cloud-firestore" in defaults and "bigquery" not in defaults


def test_runbook_covers_the_steps_and_has_no_identifiers():
    body = RUNBOOK.read_text(encoding="utf-8")
    for needle in (
        "set -a; source config/dev/gcp.env; source config/dev/app.env; set +a",
        "gcloud auth login",
        "gcloud auth application-default revoke",
        "--update-adc",
        "`CLOUDSDK_CONFIG`",
        "--dry-run",
        "./linkcast-ctl.sh reset all --env dev",
        "streaming buffer",
        "linkcast-ctl stop --env",
        "test-episode.mp3",
        "`.vtt` transcript",
        "./linkcast-ctl.sh stop --env dev",
        "./linkcast-ctl.sh start --env dev",
        "./linkcast-ctl.sh status --env dev",
        "Aborted: nothing changed.",
        "gcp-deploy.sh",
        "pipeline-deploy.sh",
        "exactly `internal`",
    ):
        assert needle in body, needle
    assert "Until that command exists" not in body
    assert "application-default login" not in body
    spec = importlib.util.spec_from_file_location(
        "infra_runbook_checks", REPO_ROOT / "tests" / "test_infra_runbook.py"
    )
    checks = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(checks)
    assert checks.identifier_problems(body) == []
    used = set(re.findall(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)", body))
    assert used <= {"PROJECT_ID", "REGION", "PIPELINE_BUCKET", "BUCKET_NAME", "WELCOME_TEXT", "OLD_USER"}, used  # the last two are read by their blocks


# --- start, stop and status ------------------------------------------------------

SERVICE_ENVIRON = {"PROJECT_ID": "proj-x", "REGION": "europe-west1"}


def update_argv(service, ingress):
    return [
        "gcloud", "run", "services", "update", service,
        f"--ingress={ingress}",
        "--region", "europe-west1",
        "--project", "proj-x",
        "--quiet",
    ]


@pytest.mark.parametrize("env", ["dev", "prod"])
def test_stop_confirmed_closes_the_two_services_of_the_env(world, env, capsys):
    world.answers = [env]
    assert world.main("stop", "--env", env) == 0
    assert world.gcloud_calls == [
        update_argv(f"linkcast-entry-{env}", "internal"),
        update_argv(f"linkcast-feed-{env}", "internal"),
    ]
    assert len(world.prompts) == 1 and env in world.prompts[0]
    out = capsys.readouterr().out
    assert out.index(f"linkcast-feed-{env}") < out.index(f"linkcast-entry-{env}: ingress internal")


@pytest.mark.parametrize("answer", ["", "prod", "yes", "DEV"])
def test_stop_aborted_changes_nothing(world, answer, capsys):
    world.answers = [answer]
    assert world.main("stop", "--env", "dev") != 0
    assert world.gcloud_calls == []
    assert "Aborted: nothing changed." in capsys.readouterr().out


def test_stop_end_of_input_changes_nothing(world):
    def eof(prompt):
        raise EOFError

    world.ask = eof
    assert world.main("stop", "--env", "dev") != 0
    assert world.gcloud_calls == []


@pytest.mark.parametrize("env", ["dev", "prod"])
def test_start_opens_the_two_services_without_a_question(world, env):
    assert world.main("start", "--env", env) == 0
    assert world.prompts == []
    assert world.gcloud_calls == [
        update_argv(f"linkcast-entry-{env}", "all"),
        update_argv(f"linkcast-feed-{env}", "all"),
    ]


def test_service_commands_never_touch_steps_or_the_workflow(world):
    world.answers = ["dev"]
    world.main("stop", "--env", "dev")
    world.main("start", "--env", "dev")
    world.main("status", "--env", "dev")
    touched = {argv[4] for argv in world.gcloud_calls}
    assert touched == {"linkcast-entry-dev", "linkcast-feed-dev"}
    assert all(argv[:3] == ["gcloud", "run", "services"] for argv in world.gcloud_calls)
    assert world.built == 0


@pytest.mark.parametrize("command", ["start", "stop"])
def test_update_failure_names_the_service_and_still_tries_the_other(world, command, capsys):
    world.update_fails = {"linkcast-entry-dev"}
    world.answers = ["dev"]
    assert world.main(command, "--env", "dev") != 0
    assert [argv[4] for argv in world.updates()] == ["linkcast-entry-dev", "linkcast-feed-dev"]
    captured = capsys.readouterr()
    assert "linkcast-entry-dev: failed" in captured.err
    assert "permission denied" in captured.err
    assert "linkcast-ctl status --env dev" in captured.err
    assert "linkcast-feed-dev: ingress" in captured.out


def test_update_with_gcloud_missing_fails_cleanly(world, capsys):
    def missing(argv, **kwargs):
        raise FileNotFoundError("gcloud")

    world.run = missing
    assert world.main("start", "--env", "dev") != 0
    err = capsys.readouterr().err
    assert "linkcast-entry-dev: failed" in err and "linkcast-feed-dev: failed" in err


def test_status_closed(world, capsys):
    world.ingress = "internal"
    assert world.main("status", "--env", "dev") == 0
    out = capsys.readouterr().out
    assert "linkcast-entry-dev: closed (ingress internal)" in out
    assert "linkcast-feed-dev: closed (ingress internal)" in out
    assert "URL: https://linkcast-feed-dev-abc.a.run.app" in out
    assert "serving: linkcast-entry-dev-00007-xyz (90%), linkcast-entry-dev-00006-old (10%)" in out
    assert "00005-tag" not in out
    assert world.prompts == []
    assert all(argv[3] == "describe" for argv in world.gcloud_calls)
    assert [argv[4] for argv in world.gcloud_calls] == ["linkcast-entry-dev", "linkcast-feed-dev"]


@pytest.mark.parametrize("ingress", ["all", "internal-and-cloud-load-balancing", ""])
def test_status_open(world, ingress, capsys):
    world.ingress = ingress
    assert world.main("status", "--env", "prod") == 0
    out = capsys.readouterr().out
    assert "linkcast-entry-prod: open" in out
    assert "linkcast-feed-prod: open" in out


@pytest.mark.parametrize("raw", ["not json", "[]"])
def test_status_unreadable_output_is_open(world, raw, capsys):
    world.describe_raw = raw
    assert world.main("status", "--env", "dev") != 0
    out = capsys.readouterr().out
    assert "linkcast-entry-dev: open (the ingress could not be read" in out


def test_status_gcloud_error_is_open_and_says_so(world, capsys):
    world.gcloud_fails = True
    assert world.main("status", "--env", "dev") != 0
    out = capsys.readouterr().out
    assert "linkcast-entry-dev: open (the ingress could not be read: ERROR: denied)" in out
    assert "linkcast-feed-dev: open (the ingress could not be read" in out


@pytest.mark.parametrize(
    "description, expected",
    [
        ({"metadata": {"annotations": {"run.googleapis.com/ingress": "internal"}}}, False),
        ({"metadata": {"annotations": {"run.googleapis.com/ingress": "all"}}}, True),
        ({"metadata": {"annotations": {"run.googleapis.com/ingress": " internal"}}}, True),
        ({"metadata": {"annotations": {}}}, True),
        ({}, True),
        (None, True),
    ],
)
def test_is_open_rule(description, expected):
    assert ctl.is_open(description) is expected


def test_reset_and_status_share_the_open_rule(world, monkeypatch, capsys):
    seen = []
    real = ctl.is_open

    def spy(description):
        seen.append(description is not None)
        return real(description)

    monkeypatch.setattr(ctl, "is_open", spy)
    world.answers = ["dev"]
    world.main("reset", "work", "--env", "dev", "--dry-run")
    assert len(seen) == 1
    world.main("status", "--env", "dev")
    assert len(seen) == 3


@pytest.mark.parametrize("command", ["start", "stop", "status"])
def test_service_commands_need_only_project_and_region(world, command):
    world.answers = ["dev"]
    assert world.main(command, "--env", "dev", environ=SERVICE_ENVIRON) == 0


@pytest.mark.parametrize("command", ["start", "stop", "status"])
@pytest.mark.parametrize("missing", ["PROJECT_ID", "REGION"])
def test_service_commands_name_missing_variables(world, command, missing, capsys):
    environ = {k: v for k, v in SERVICE_ENVIRON.items() if k != missing}
    world.answers = ["dev"]
    assert world.main(command, "--env", "dev", environ=environ) == 2
    assert missing in capsys.readouterr().err
    assert world.gcloud_calls == []


# --- the removed digest reader (#252) ------------------------------------------------

DATA_ENVIRON = {"PROJECT_ID": "proj-x"}


@pytest.mark.parametrize(
    "argv, refused",
    [(("reset", "digest"), "'digest'"), (("digest", "show"), "'digest'")],
    ids=["reset digest", "digest show"],
)
def test_the_digest_commands_are_refused(world, argv, refused, capsys):
    with pytest.raises(SystemExit) as stopped:
        world.main(*argv, "--env", "dev")
    assert stopped.value.code == 2
    assert f"invalid choice: {refused}" in capsys.readouterr().err
    assert world.built == 0 and world.gcloud_calls == []


# --- the run-time settings (#177) ---------------------------------------------------


def settings_main(world, *argv, environ=DATA_ENVIRON):
    return world.main("settings", *argv, environ=environ)


def test_settings_show_prints_the_default_when_nothing_is_set(world, capsys):
    assert settings_main(world, "show", "--env", "dev") == 0
    out = capsys.readouterr().out
    assert "settings/dev" in out
    assert "rewrite_model: gemini-3.1-flash-lite (default)" in out
    assert world.gcloud_calls == [] and world.prompts == []


def test_settings_show_prints_the_value_in_firestore(world, capsys):
    world.firestore.docs["settings"] = {"dev": {"rewrite_model": "gemini-3.5-flash"}}
    assert settings_main(world, "show", "--env", "dev") == 0
    assert "rewrite_model: gemini-3.5-flash (set)" in capsys.readouterr().out


def test_settings_show_reads_the_document_of_its_environment(world, capsys):
    world.firestore.docs["settings"] = {"prod": {"rewrite_model": "gemini-3.5-flash"}}
    assert settings_main(world, "show", "--env", "dev") == 0
    assert "(default)" in capsys.readouterr().out


def test_settings_set_writes_one_field_and_keeps_the_others(world, capsys):
    world.firestore.docs["settings"] = {"dev": {"other": "kept"}}
    assert settings_main(world, "set", "rewrite_model", "gemini-3.5-flash", "--env", "dev") == 0
    document = world.firestore.docs["settings"]["dev"]
    assert document["rewrite_model"] == "gemini-3.5-flash" and document["other"] == "kept"
    assert isinstance(document["updated"], datetime)
    assert "rewrite_model set to gemini-3.5-flash" in capsys.readouterr().out
    assert world.prompts == []


def test_settings_set_dry_run_writes_nothing(world, capsys):
    assert settings_main(world, "set", "rewrite_model", "gemini-3.5-flash", "--env", "dev", "--dry-run") == 0
    assert "Dry run" in capsys.readouterr().out
    assert "settings" not in world.firestore.docs and world.built == 0


def test_settings_set_refuses_an_unknown_key(world, capsys):
    assert settings_main(world, "set", "daily_limit", "5", "--env", "dev") == 2
    err = capsys.readouterr().err
    assert "unknown setting" in err and "rewrite_model" in err
    assert "settings" not in world.firestore.docs and world.built == 0


@pytest.mark.parametrize("value", ["", "Gemini 3", "gemini/3", ".x", "x" * 65, "a\nb"])
def test_settings_set_refuses_a_value_that_is_not_a_model_id(world, capsys, value):
    assert settings_main(world, "set", "rewrite_model", value, "--env", "dev") == 2
    assert "settings" not in world.firestore.docs


@pytest.mark.parametrize("argv", [("show", "--env", "dev"), ("set", "rewrite_model", "m", "--env", "dev")])
def test_settings_need_only_project_id(world, capsys, argv):
    assert settings_main(world, *argv, environ={}) == 2
    assert "PROJECT_ID" in capsys.readouterr().err and world.built == 0


def test_reset_all_does_not_touch_the_settings(world):
    world.firestore.docs["settings"] = {"dev": {"rewrite_model": "gemini-3.5-flash"}}
    world.ingress = "internal"
    world.answers = ["dev"]
    assert world.main("reset", "all", "--env", "dev") == 0
    assert world.firestore.docs["settings"] == {"dev": {"rewrite_model": "gemini-3.5-flash"}}


def app_env(config_dir, env):
    (config_dir / env).mkdir(exist_ok=True)
    return config_dir / env / "app.env"


def test_config_default_reads_the_line_of_the_environment_file(tmp_path):
    app_env(tmp_path, "dev").write_text("ENVIRONMENT=dev\nREWRITE_MODEL=some-model.1\n", encoding="utf-8")
    assert ctl.config_default("dev", tmp_path) == "some-model.1"
    assert ctl.config_default("prod", tmp_path) == ""


def test_config_default_accepts_a_value_in_one_pair_of_quotes(tmp_path):
    app_env(tmp_path, "dev").write_text('ENVIRONMENT=dev\nREWRITE_MODEL="some-model.1"\n', encoding="utf-8")
    assert ctl.config_default("dev", tmp_path) == "some-model.1"
    app_env(tmp_path, "dev").write_text("REWRITE_MODEL='some-model.1'\n", encoding="utf-8")
    assert ctl.config_default("dev", tmp_path) == "some-model.1"


def test_config_default_keeps_a_value_with_spaces_and_uses_the_file_of_the_environment(tmp_path):
    app_env(tmp_path, "dev").write_text('REWRITE_MODEL="a model name"\n', encoding="utf-8")
    app_env(tmp_path, "prod").write_text("REWRITE_MODEL=prod-model\n", encoding="utf-8")
    assert ctl.config_default("dev", tmp_path) == "a model name"
    assert ctl.config_default("prod", tmp_path) == "prod-model"


# --- watch (#228) -------------------------------------------------------------------

START = datetime(2026, 12, 21, 10, 0, 0, tzinfo=ZoneInfo("UTC"))
SECRET = {"url": "https://secret.example/a", "brief": "secret brief", "metadata": {"title": "secret title"}}


def link(status, stage, outputs=(), error=None, environment="dev", **extra):
    data = {
        "environment": environment,
        "status": status,
        "stage": stage,
        "outputs": {step: "secret article text" for step in outputs},
        **SECRET,
        **extra,
    }
    if error:
        data["error"] = error
    return data


def watch(world, *argv, environ=DATA_ENVIRON):
    def wait(stop):
        """Firestore delivers one snapshot at a time while the command waits, and none after it stopped.
        The test plays the maintainer's Ctrl-C when the command does not stop alone."""
        for batch in world.firestore.batches:
            if stop.is_set():
                return
            world.firestore.deliver(batch)
        if not stop.is_set():
            raise KeyboardInterrupt

    return ctl.main(
        ["watch", *argv],
        environ=environ,
        build_clients=world.clients,
        run=world.run,
        ask=world.ask,
        wait=wait,
        now=lambda: START,
    )


def test_watch_prints_one_line_per_change_and_none_for_an_unchanged_snapshot(world, capsys):
    world.firestore.batches = [
        [("l1", link("pending", "register"))],
        [("l1", link("pending", "register"))],
        [("l1", link("running", "extraction"))],
        [("l1", link("running", "rewrite", outputs=["extraction"]))],
    ]
    assert watch(world, "--env", "dev") == 0
    lines = [l for l in capsys.readouterr().out.splitlines() if " l1 " in l]
    assert len(lines) == 3
    assert "pending" in lines[0] and "register" in lines[0]
    assert "running" in lines[1] and "extraction" in lines[1]
    assert "rewrite" in lines[2] and "extraction" in lines[2] and "done" in lines[2]


def test_watch_shows_the_time_the_link_id_status_and_stage(world, capsys):
    world.firestore.batches = [[("l1", link("running", "audio"))]]
    watch(world, "--env", "dev")
    assert "10:00:00 l1 running audio" in capsys.readouterr().out.replace("\t", " ")


def test_watch_listens_on_links_created_since_the_start_and_unsubscribes(world):
    watch(world, "--env", "dev")
    assert world.firestore.listeners == [("links", (("created", ">=", START),), None)]
    assert world.firestore.unsubscribed == 1


def test_watch_ignores_the_links_of_the_other_environment(world, capsys):
    world.firestore.batches = [[("p1", link("running", "audio", environment="prod"))]]
    watch(world, "--env", "dev")
    assert " p1 " not in capsys.readouterr().out


def test_watch_shows_the_error_step_and_reason(world, capsys):
    world.firestore.batches = [
        [("l1", link("failed", "audio", error={"step": "audio", "kind": "permanent", "reason": "speech quota"}))]
    ]
    watch(world, "--env", "dev")
    out = capsys.readouterr().out
    assert "failed" in out and "audio" in out and "speech quota" in out


def test_watch_prints_no_url_brief_text_or_metadata(world, capsys):
    world.firestore.batches = [[("l1", link("running", "rewrite", outputs=["extraction"]))]]
    watch(world, "--env", "dev")
    out = capsys.readouterr()
    for needle in ("secret.example", "secret brief", "secret title", "secret article text"):
        assert needle not in out.out + out.err


def test_watch_with_a_link_id_listens_on_that_document(world):
    world.firestore.batches = [[("l1", link("processed", "feed"))]]
    assert watch(world, "--env", "dev", "l1") == 0
    assert world.firestore.listeners == [("links", (), "l1")]
    assert world.firestore.unsubscribed == 1


@pytest.mark.parametrize("final", ["processed", "failed", "rejected"])
def test_watch_with_a_link_id_stops_by_itself_on_a_final_status(world, capsys, final):
    world.firestore.batches = [[("l1", link("running", "audio"))], [("l1", link(final, "feed"))]]
    assert watch(world, "--env", "dev", "l1") == 0  # the test wait would raise KeyboardInterrupt if it were still waiting
    assert final in capsys.readouterr().out


@pytest.mark.parametrize("final", ["failed", "rejected"])
def test_watch_with_a_link_id_waits_for_the_error_of_a_failed_link(world, capsys, final):
    # The workflow patches the status first and the error in a second write.
    error = {"step": "audio", "kind": "permanent", "reason": "speech quota"}
    world.firestore.batches = [[("l1", link(final, "audio"))], [("l1", link(final, "audio", error=error))]]
    watch(world, "--env", "dev", "l1")
    assert "speech quota" in capsys.readouterr().out


def test_watch_with_a_link_id_ignores_a_document_of_the_other_environment(world, capsys):
    world.firestore.batches = [[("l1", link("processed", "feed", environment="prod"))]]
    watch(world, "--env", "dev", "l1")
    assert "l1 processed" not in capsys.readouterr().out


def test_watch_ctrl_c_ends_with_success(world, capsys):
    assert watch(world, "--env", "dev") == 0
    assert world.gcloud_calls == [] and world.prompts == []


def test_watch_needs_only_project_id(world, capsys):
    assert watch(world, "--env", "dev", environ={}) == 2
    assert "PROJECT_ID" in capsys.readouterr().err
    assert world.built == 0


def test_watch_is_in_the_runbook_the_readme_and_the_layout():
    for path in (RUNBOOK, REPO_ROOT / "README.md", REPO_ROOT / "CLAUDE.md"):
        assert "watch" in path.read_text(encoding="utf-8"), path
    assert "linkcast-ctl.sh watch --env dev" in RUNBOOK.read_text(encoding="utf-8")


# --- worker sessions (#233) --------------------------------------------------------

COMMANDS_FOR_PROD = [
    ("reset", "all"),
    ("reset", "limits"),
    ("start",),
    ("stop",),
    ("status",),
    ("settings", "show"),
    ("watch",),
]


@pytest.mark.parametrize("command", COMMANDS_FOR_PROD, ids=lambda c: " ".join(c))
def test_a_worker_session_cannot_use_prod(world, command, capsys):
    before = world.snapshot()
    environ = {**ENVIRON, "AGENT_ROLE": "worker"}
    assert world.main(*command, "--env", "prod", environ=environ) == 2
    assert "never use --env prod" in capsys.readouterr().err
    assert world.gcloud_calls == [] and world.prompts == []
    assert world.snapshot() == before


def test_a_worker_session_may_use_dev(world, capsys):
    environ = {**ENVIRON, "AGENT_ROLE": "worker"}
    assert world.main("status", "--env", "dev", environ=environ) == 0
    assert "linkcast-entry-dev" in capsys.readouterr().out


def test_prod_is_still_allowed_with_no_role(world):
    assert world.main("status", "--env", "prod", environ={**ENVIRON, "AGENT_ROLE": ""}) == 0
    assert world.main("status", "--env", "prod") == 0


def run_wrapper(tmp_path, files, *args, extra_env=None):
    """A copy of the wrapper and the reader, with its own config folder and a fake ``uv``.

    The fake prints the variables the tool would get, so nothing runs.
    """
    tree = tmp_path / "tree"
    (tree / "scripts").mkdir(parents=True, exist_ok=True)
    shutil.copy(WRAPPER, tree / "linkcast-ctl.sh")
    shutil.copy(REPO_ROOT / "scripts" / "read-env.sh", tree / "scripts" / "read-env.sh")
    for env, text in files.items():
        (tree / "config" / env).mkdir(parents=True, exist_ok=True)
        (tree / "config" / env / "gcp.env").write_text(text, encoding="utf-8")
    shim = tmp_path / "shims"
    shim.mkdir(exist_ok=True)
    (shim / "uv").write_text(
        "#!/bin/bash\n"
        'printf "%s %s %s %s %s [%s]\\n" "${PROJECT_ID:-unset}" "${REGION:-unset}" "${PIPELINE_BUCKET:-unset}" '
        '"${BUCKET_NAME:-unset}" "${TEST_USER:-unset}" "${EVIL:-}"\n'
        f'echo "${{GRPC_ENABLE_FORK_SUPPORT:-unset}}" > "{tmp_path}/grpc"\n'
        f'echo "${{UI_DOMAIN:-unset}} ${{FEED_DOMAIN:-unset}}" > "{tmp_path}/domains"\n'
    )
    (shim / "uv").chmod(0o755)
    env = {"PATH": f"{shim}:{os.environ['PATH']}", "HOME": str(tmp_path), **(extra_env or {})}
    return subprocess.run(
        ["bash", str(tree / "linkcast-ctl.sh"), *args], env=env, capture_output=True, text=True, check=False
    )


def gcp_env(env):
    return (
        f'PROJECT_ID="proj-{env}"\nREGION=europe-west1\nPIPELINE_BUCKET=pipe-{env}\n'
        f'BUCKET_NAME="feed-{env}"\nTEST_USER="{env}+a%b@example.com"\n'
    )


BOTH = {"dev": gcp_env("dev"), "prod": gcp_env("prod")}


@pytest.mark.parametrize("env,other", [("dev", "prod"), ("prod", "dev")])
def test_the_wrapper_reads_the_file_of_env_and_ignores_the_shell(tmp_path, env, other):
    shell = {
        "PROJECT_ID": f"proj-{other}", "REGION": "other-region", "BUCKET_NAME": f"feed-{other}",
        "PIPELINE_BUCKET": f"pipe-{other}", "TEST_USER": "shell@example.com",
    }
    for args in (("status", "--env", env), ("status", f"--env={env}")):
        result = run_wrapper(tmp_path, BOTH, *args, extra_env=shell)
        assert result.returncode == 0, result.stderr
        assert result.stdout == f"proj-{env} europe-west1 pipe-{env} feed-{env} {env}+a%b@example.com []\n"


@pytest.mark.parametrize("env", ["dev", "prod"])
def test_the_wrapper_passes_the_domains_of_the_file_and_never_those_of_the_shell(tmp_path, env):
    shell = {"UI_DOMAIN": "shell.example.com", "FEED_DOMAIN": "shell.example.com"}
    lines = 'UI_DOMAIN="page.example.com"\nFEED_DOMAIN="feed.example.com"\n'
    for text, want in ((gcp_env(env) + lines, "page.example.com feed.example.com\n"), (gcp_env(env), "unset unset\n")):
        assert run_wrapper(tmp_path, {env: text}, "status", "--env", env, extra_env=shell).returncode == 0
        assert (tmp_path / "domains").read_text() == want


@pytest.mark.parametrize("args", [("status",), ("status", "--env", "staging"), ("status", "dev"), ("reset", "--help", "--env", "dev")])
def test_the_wrapper_reads_nothing_without_a_valid_env(tmp_path, args):
    # The tool then prints its usage; no value of the shell reaches it.
    result = run_wrapper(tmp_path, BOTH, *args, extra_env={"PROJECT_ID": "proj-shell"})
    assert result.returncode == 0, result.stderr
    assert result.stdout == "unset unset unset unset unset []\n"


@pytest.mark.parametrize(
    "files,named",
    [
        ({"dev": gcp_env("dev")}, "config/prod/gcp.env"),
        ({"prod": "PROJECT_ID=BAD_ID\n"}, "PROJECT_ID"),
        ({"prod": "EVIL=$(touch pwned)\n"}, "line 1"),
    ],
)
def test_the_wrapper_stops_on_a_missing_or_bad_file(tmp_path, files, named):
    result = run_wrapper(tmp_path, files, "status", "--env", "prod", extra_env={"PROJECT_ID": "proj-shell"})
    assert result.returncode == 2
    assert result.stdout == ""
    assert named in result.stderr and "config/prod/gcp.env" in result.stderr
    assert "BAD_ID" not in result.stderr
    assert not (tmp_path / "pwned").exists()


def test_the_wrapper_reads_the_file_of_the_main_checkout_in_a_worktree(tmp_path):
    main = tmp_path / "main"
    worktree = tmp_path / "wt"
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
    (main / "scripts").mkdir(parents=True)
    shutil.copy(WRAPPER, main / "linkcast-ctl.sh")
    shutil.copy(REPO_ROOT / "scripts" / "read-env.sh", main / "scripts" / "read-env.sh")
    for command in (["init", "-q"], ["add", "."], ["commit", "-qm", "x"], ["worktree", "add", "-q", str(worktree)]):
        subprocess.run([*git, *command], cwd=main, check=True, capture_output=True)
    (main / "config" / "dev").mkdir(parents=True)
    (main / "config" / "dev" / "gcp.env").write_text(gcp_env("dev"), encoding="utf-8")
    shim = tmp_path / "shims"
    shim.mkdir()
    (shim / "uv").write_text('#!/bin/bash\necho "$PROJECT_ID"\n')
    (shim / "uv").chmod(0o755)
    result = subprocess.run(
        ["bash", str(worktree / "linkcast-ctl.sh"), "status", "--env", "dev"],
        env={"PATH": f"{shim}:{os.environ['PATH']}", "HOME": str(tmp_path)}, capture_output=True, text=True, check=False,
    )
    assert result.stdout == "proj-dev\n", result.stderr


@pytest.mark.parametrize(
    "args",
    [("welcome", "publish", "x.txt"), ("welcome", "publish", "x.txt", "--env", "staging"), ("status",), ("status", "dev")],
)
def test_the_tool_refuses_a_missing_or_unknown_env(args, capsys):
    with pytest.raises(SystemExit) as error:
        ctl.main(list(args), environ=dict(ENVIRON))
    assert error.value.code == 2
    assert "usage:" in capsys.readouterr().err


@pytest.mark.parametrize(
    "args",
    [
        ("status", "--en", "dev"),
        ("status", "--env", "dev", "--en", "prod"),
        ("reset", "limits", "--env", "dev", "--dry"),
        ("user", "remove", "someone@example.com", "--env", "dev", "--access"),
        ("user", "add", "someone@example.com", "--en", "dev"),
        ("settings", "show", "--en", "dev"),
        ("welcome", "publish", "x.txt", "--env", "dev", "--dry"),
    ],
)
def test_an_abbreviated_option_is_refused(args, capsys):
    with pytest.raises(SystemExit) as error:
        ctl.main(list(args), environ=dict(ENVIRON))
    assert error.value.code == 2
    assert "usage:" in capsys.readouterr().err


def test_welcome_publish_uses_the_voice_of_its_environment(cloud, text_file, monkeypatch):
    asked = []
    monkeypatch.setattr(ctl, "config_value", lambda env, name: asked.append((env, name)) or "")
    assert cloud.main("welcome", "publish", str(text_file), "--env", "prod") == 2
    assert asked == [("prod", "TTS_VOICE")]


# --- the gcloud login of the owner (#158) ------------------------------------------

DATA_COMMANDS = [
    ("reset", "limits", "--dry-run"),
    ("reset", "all", "--dry-run"),
    ("settings", "show"),
    ("settings", "set", "rewrite_model", "m", "--dry-run"),
    ("watch",),
]


def command_id(command):
    return " ".join(command)


def no_wait(stop):
    raise KeyboardInterrupt


def run_main(world, *argv, environ=ENVIRON, wait=no_wait):
    return ctl.main(
        [*argv], environ=environ, build_clients=world.clients, run=world.run, ask=world.ask, wait=wait, now=lambda: START
    )


def expire(credentials):
    credentials.expiry = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(minutes=1)


@pytest.mark.parametrize("command", DATA_COMMANDS, ids=command_id)
def test_the_owner_gets_the_token_and_the_quota_project_to_the_clients(world, command, capsys):
    assert run_main(world, *command, "--env", "dev") == 0
    assert world.token_calls == [TOKEN_ARGV]
    for credentials in world.credentials:
        assert credentials.token == f"{TOKEN}1"
        assert credentials.quota_project_id == "proj-x"
        assert credentials.expiry.tzinfo is None
        assert credentials.valid
    output = capsys.readouterr()
    assert TOKEN not in output.out + output.err


def test_an_expired_token_is_renewed_by_gcloud(world, capsys):
    assert run_main(world, "settings", "show", "--env", "dev") == 0
    (credentials,) = world.credentials
    expire(credentials)
    credentials.refresh(None)
    assert credentials.token == f"{TOKEN}2"
    assert credentials.valid and credentials.quota_project_id == "proj-x"
    assert world.token_calls == [TOKEN_ARGV, TOKEN_ARGV]
    assert TOKEN not in str(capsys.readouterr())


def test_a_failed_renewal_is_remembered(world):
    assert run_main(world, "settings", "show", "--env", "dev") == 0
    (credentials,) = world.credentials
    expire(credentials)
    world.token_result = (1, "", NO_LOGIN)
    for _ in range(2):
        with pytest.raises(ctl.TokenError) as raised:
            credentials.refresh(None)
        assert str(raised.value) + "\n" == LOGIN_LINE.format(NO_LOGIN)
    assert len(world.token_calls) == 2


@pytest.mark.parametrize(
    "stderr, reason",
    [
        (f"WARNING: x\n{NO_LOGIN}\nERROR: second\nPlease run:\n", NO_LOGIN),
        ("Reauthentication\nnetwork unreachable\n", "network unreachable"),
        ("", "no error message"),
    ],
)
@pytest.mark.parametrize("command", [("reset", "all"), ("watch",)], ids=command_id)
def test_no_login_is_one_line_before_anything_else(world, command, stderr, reason, capsys):
    world.token_result = (1, "", stderr)
    world.ingress = "all"
    world.answers = ["dev"]
    before = world.snapshot()
    assert run_main(world, *command, "--env", "dev") == 1
    assert capsys.readouterr() == ("", LOGIN_LINE.format(reason))
    assert world.built == 0 and world.gcloud_calls == [] and world.prompts == []
    assert world.snapshot() == before


@pytest.mark.parametrize("command", [("reset", "work"), ("settings", "show")], ids=command_id)
def test_gcloud_missing_is_one_line(world, command, capsys):
    def missing(argv, **kwargs):
        raise FileNotFoundError("gcloud")

    world.run = missing
    assert run_main(world, *command, "--env", "dev") == 1
    assert capsys.readouterr() == ("", MISSING_LINE)
    assert world.built == 0


@pytest.mark.parametrize(
    "stdout",
    [
        f'{{"credential": {{"access_token": "{TOKEN}x", ',
        f'{{"credential": {{"access_token": "{TOKEN}x"}}}}',
        f'{{"credential": {{"access_token": "{TOKEN}x", "token_expiry": "soon {TOKEN}x"}}}}',
        f'["{TOKEN}x"]',
        "",
    ],
)
def test_broken_output_of_gcloud_never_shows_the_token(world, stdout, capsys):
    world.token_result = (0, stdout, "")
    assert run_main(world, "settings", "show", "--env", "dev") == 1
    assert capsys.readouterr() == ("", LOGIN_LINE.format("unexpected output of gcloud"))


def test_the_token_error_carries_no_chained_exception(world):
    world.token_result = (0, f'{{"{TOKEN}x', "")
    with pytest.raises(ctl.TokenError) as raised:
        ctl.GcloudToken(world.run).fetch()
    assert raised.value.__context__ is None and raised.value.__cause__ is None


def test_a_watch_that_loses_the_login_ends_with_the_line(world, capsys):
    stopped = []  # asserted after run_main: an assert inside it would be caught by main

    def wait(stop):
        (credentials,) = world.credentials
        expire(credentials)
        world.token_result = (1, "", NO_LOGIN)
        with pytest.raises(ctl.TokenError):  # the library, on its own thread
            credentials.refresh(None)
        stopped.append(stop.is_set())

    assert run_main(world, "watch", "--env", "dev", wait=wait) == 1
    assert stopped == [True]
    assert capsys.readouterr().err == LOGIN_LINE.format(NO_LOGIN)
    assert world.firestore.unsubscribed == 1


def test_a_login_lost_during_a_deletion_gives_the_existing_line(world, capsys):
    def delete(sql, env):
        if sql.startswith("DELETE"):
            (credentials,) = world.credentials
            expire(credentials)
            world.token_result = (1, "", NO_LOGIN)
            credentials.refresh(None)
        return [(3,)]

    world.bigquery = delete
    world.answers = ["dev"]
    assert run_main(world, "reset", "history", "--env", "dev") == 1
    err = capsys.readouterr().err
    assert err.startswith("history: failed (TokenError: ")
    assert "re-run this command to finish" in err and TOKEN not in err


def test_a_login_lost_before_the_deletion_is_the_line_and_deletes_nothing(world, capsys):
    def count(sql, env):
        (credentials,) = world.credentials
        expire(credentials)
        world.token_result = (1, "", NO_LOGIN)
        try:
            credentials.refresh(None)
        except ctl.TokenError as error:  # gRPC wraps the failure in an error of its own
            raise RuntimeError(f"503 Getting metadata from plugin failed with error: {error}") from None

    world.bigquery = count
    assert run_main(world, "reset", "history", "--env", "dev") == 1
    assert capsys.readouterr().err == LOGIN_LINE.format(NO_LOGIN)
    assert world.prompts == []


def test_another_failure_is_not_hidden(world):
    def broken(sql, env):
        raise RuntimeError("boom")

    world.bigquery = broken
    with pytest.raises(RuntimeError, match="boom"):
        run_main(world, "reset", "history", "--env", "dev")


@pytest.mark.parametrize("command", DATA_COMMANDS, ids=command_id)
def test_a_worker_session_keeps_the_credentials_of_the_libraries(world, command):
    assert run_main(world, *command, "--env", "dev", environ=WORKER_ENVIRON) == 0
    assert world.token_calls == []
    assert set(world.credentials) <= {None}


@pytest.mark.parametrize("command", ["start", "stop", "status"])
def test_service_commands_ask_for_no_token(world, command):
    world.answers = ["dev"]
    assert run_main(world, command, "--env", "dev") == 0
    assert world.token_calls == []


def test_the_three_real_clients_get_the_same_credentials(monkeypatch):
    import google.cloud

    seen = {}
    for name in ("bigquery", "firestore", "storage"):
        module = types.ModuleType(f"google.cloud.{name}")
        module.Client = lambda name=name, **kwargs: seen.__setitem__(name, kwargs)
        monkeypatch.setitem(sys.modules, f"google.cloud.{name}", module)
        monkeypatch.setattr(google.cloud, name, module, raising=False)
    credentials = object()
    clients = ctl.build_real_clients(ctl.Config("proj-x", ""), credentials)
    assert seen == {n: {"project": "proj-x", "credentials": credentials} for n in ("bigquery", "firestore", "storage")}
    # The session of Speech-to-Text (#324) is built on request, with the same credentials.
    assert clients.recognition().credentials is credentials


def test_the_session_of_speech_to_text_finds_the_application_default_credentials(monkeypatch):
    import google.auth
    import google.cloud

    for name in ("bigquery", "firestore", "storage"):
        module = types.ModuleType(f"google.cloud.{name}")
        module.Client = lambda **kwargs: None
        monkeypatch.setitem(sys.modules, f"google.cloud.{name}", module)
        monkeypatch.setattr(google.cloud, name, module, raising=False)
    asked, found = [], object()
    monkeypatch.setattr(google.auth, "default", lambda scopes=None: (asked.append(scopes), (found, "proj-x"))[1])
    clients = ctl.build_real_clients(ctl.Config("proj-x", ""))
    assert asked == []
    assert clients.recognition().credentials is found
    assert asked == [["https://www.googleapis.com/auth/cloud-platform"]]


# --- users (#260) ----------------------------------------------------------

from google.api_core.exceptions import AlreadyExists  # noqa: E402
from google.cloud.firestore_v1 import DELETE_FIELD  # noqa: E402

from linkcast import welcome  # noqa: E402
from linkcast.pipeline.entry import users as user_entries  # noqa: E402
from user_fakes import Batch  # noqa: E402
from welcome_fakes import PAGE, TITLE, WelcomeBucket, add_template  # noqa: E402

PERSON = "Person@Example.com"
ADDRESS = "person@example.com"
FEED_URL = "https://linkcast-feed-dev.example"


class UserRef:
    def __init__(self, db, doc_id):
        self.db, self.id = db, doc_id

    def get(self, **options):
        return FakeDocumentSnapshot(self.db.documents.get(self.id))

    def taken(self):
        return self.id in self.db.documents

    def create(self, data):
        if self.id in self.db.documents:
            raise AlreadyExists("exists")
        self.db.order.append("entry")
        self.db.documents[self.id] = dict(data)

    def update(self, data):
        entry = self.db.documents[self.id]
        for field, value in data.items():
            if value is DELETE_FIELD:
                entry.pop(field, None)
            else:
                entry[field] = value


class LinkRef:
    def __init__(self, db, doc_id):
        self.db, self.id = db, doc_id

    def taken(self):
        return self.id in self.db.links

    def create(self, data):
        self.db.links[self.id] = dict(data)


class UserDatabase:
    def __init__(self, order):
        self.documents, self.links, self.order = {}, {}, order

    def collection(self, name):
        ref = {"users": UserRef, "links": LinkRef}[name]
        return types.SimpleNamespace(document=lambda doc_id: ref(self, doc_id))

    def batch(self):
        return Batch()


POLICY = "bindings:\n- members:\n  - user:other@example.com\n"


class Cloud:
    """``gcloud``: the addresses of the services and the versions of the secrets."""

    def __init__(self):
        self.order, self.secrets, self.argv = [], {}, []
        self.fail = set()
        self.database = UserDatabase(self.order)
        self.bucket = add_template(WelcomeBucket())
        # What describing the web page answers: its address, or an error line.
        self.page, self.page_error = PAGE, ""
        # What admitting an address in IAP answers: an error text makes it fail.
        self.access_error, self.accesses = "", []
        # Who the policy of the page admits; an error text makes reading it fail.
        self.members, self.policy_error, self.policy_reads = ["user:other@example.com"], "", []
        # What ``pbcopy`` got, and how it fails: "missing" or an exit code.
        self.clipboard, self.clipboard_failure = [], None

    def run(self, argv, input=None, **options):
        self.argv.append(argv)
        if argv == ["pbcopy"]:
            if self.clipboard_failure == "missing":
                raise FileNotFoundError("pbcopy")
            if self.clipboard_failure:
                return subprocess.CompletedProcess(argv, self.clipboard_failure, "", "")
            self.clipboard.append(input)
            return subprocess.CompletedProcess(argv, 0, "", "")
        if argv[1:4] == ["iap", "web", "get-iam-policy"]:
            self.policy_reads.append(argv)
            if self.policy_error:
                return subprocess.CompletedProcess(argv, 1, "", self.policy_error)
            bindings = [{"role": "roles/iap.httpsResourceAccessor", "members": self.members}]
            return subprocess.CompletedProcess(argv, 0, json.dumps({"bindings": bindings}), "")
        if argv[1:4] == ["run", "services", "describe"]:
            url = FEED_URL
            if argv[4].startswith("linkcast-ui-"):
                if self.page_error:
                    return subprocess.CompletedProcess(argv, 1, "", self.page_error)
                url = self.page
            return subprocess.CompletedProcess(argv, 0, json.dumps({"status": {"url": url}}), "")
        if argv[1:4] == ["iap", "web", "add-iam-policy-binding"]:
            if self.access_error:
                return subprocess.CompletedProcess(argv, 1, "", self.access_error)
            self.order.append("access")
            self.accesses.append(argv)
            self.members.append(f"user:{ADDRESS}")
            # gcloud prints the whole policy, with the addresses of the others.
            return subprocess.CompletedProcess(argv, 0, POLICY, "Updated IAM policy.")
        assert argv[1:4] == ["secrets", "versions", "add"] and "--data-file=-" in argv
        if argv[4] in self.fail:
            return subprocess.CompletedProcess(argv, 1, "", "ERROR: permission denied")
        self.order.append("secret")
        self.secrets.setdefault(argv[4], []).append(input)
        return subprocess.CompletedProcess(argv, 0, "", "")

    def main(self, *argv, environ=ENVIRON):
        storage = types.SimpleNamespace(bucket=lambda name: self.bucket)
        clients = types.SimpleNamespace(firestore=self.database, storage=storage, speech=lambda: self.speech)
        return ctl.main(
            list(argv), environ=environ, build_clients=lambda config, credentials=None: clients,
            run=self.run_login, ask=lambda _: "",
        )

    def run_login(self, argv, **options):
        if argv[1:3] == ["config", "config-helper"]:
            payload = {"credential": {"access_token": "t", "token_expiry": "2099-01-01T00:00:00Z"}}
            return subprocess.CompletedProcess(argv, 0, json.dumps(payload), "")
        return self.run(argv, **options)


@pytest.fixture
def cloud(monkeypatch):
    fake = Cloud()
    monkeypatch.setattr(ctl.GcloudToken, "credentials", lambda self, project: None)
    return fake


def entry_of(cloud):
    (entry,) = cloud.database.documents.values()
    return entry


def printed_tokens(out):
    feed = re.search(rf"{FEED_URL}/feed/([A-Za-z0-9_-]+)/feed.xml", out).group(1)
    # On a line of its own in the email, after a label otherwise.
    sending = re.search(r"(?:sending token: |^)([A-Za-z0-9_-]{43})$", out, re.MULTILINE).group(1)
    return feed, sending


def test_user_add_stores_hashes_and_shows_the_two_values_once(cloud, capsys):
    assert cloud.main("user", "add", PERSON, "--env", "dev") == 0
    out = capsys.readouterr().out
    feed, sending = printed_tokens(out)
    entry = entry_of(cloud)
    assert list(cloud.database.documents) == [user_entries.user_id("dev", ADDRESS)]
    assert (entry["email"], entry["environment"], entry["state"]) == (ADDRESS, "dev", "active")
    assert entry["feed_token"] == user_entries.hash_token(feed)
    assert entry["sending_token"] == user_entries.hash_token(sending)
    assert "daily_limit" not in entry and "service_feed_token" not in entry
    assert feed not in str(entry) and sending not in str(entry)
    assert cloud.secrets == {}


def test_the_maintainer_gets_the_service_tokens_written_before_the_entry_and_never_printed(cloud, capsys):
    assert cloud.main("user", "add", PERSON, "--env", "dev", "--service-tokens") == 0
    captured = capsys.readouterr()
    (service_feed,), (service_send,) = cloud.secrets["feed-token-dev"], cloud.secrets["linkcast-api-secret-dev"]
    entry = entry_of(cloud)
    assert entry["service_feed_token"] == user_entries.hash_token(service_feed)
    assert entry["service_sending_token"] == user_entries.hash_token(service_send)
    assert cloud.order == ["access", "secret", "secret", "entry"]
    for token in (service_feed, service_send):
        assert token not in captured.out + captured.err and "\n" not in token
    values = [service_feed, service_send, *printed_tokens(captured.out)]
    assert len(set(values)) == 4
    for argv in cloud.argv:
        assert not any(value in part for value in values for part in argv)


def test_user_add_refuses_a_user_that_exists_and_changes_no_secret(cloud, capsys):
    assert cloud.main("user", "add", PERSON, "--env", "dev") == 0
    before = dict(entry_of(cloud))
    capsys.readouterr()
    assert cloud.main("user", "add", ADDRESS, "--env", "dev", "--service-tokens") == 1
    assert "exists already" in capsys.readouterr().err
    assert entry_of(cloud) == before and cloud.secrets == {}


def test_a_user_created_meanwhile_is_reported_as_existing(cloud, capsys, monkeypatch):
    cloud.main("user", "add", PERSON, "--env", "dev")
    before = dict(entry_of(cloud))
    capsys.readouterr()
    # The check finds no entry, then the creation meets the one made meanwhile.
    monkeypatch.setattr(UserRef, "get", lambda self, **options: FakeDocumentSnapshot(None))
    assert cloud.main("user", "add", PERSON, "--env", "dev") == 1
    err = capsys.readouterr().err
    assert "exists already" in err and "again" not in err
    assert entry_of(cloud) == before


def test_a_revoked_user_exists_too(cloud):
    cloud.main("user", "add", PERSON, "--env", "dev")
    entry_of(cloud)["state"] = "revoked"
    assert cloud.main("user", "add", PERSON, "--env", "dev") == 1


def test_user_add_run_again_after_a_stop_half_way_works(cloud, capsys):
    cloud.fail = {"linkcast-api-secret-dev"}
    assert cloud.main("user", "add", PERSON, "--env", "dev", "--service-tokens") == 1
    assert cloud.database.documents == {} and "run the same command again" in capsys.readouterr().err
    cloud.fail = set()
    assert cloud.main("user", "add", PERSON, "--env", "dev", "--service-tokens") == 0
    assert entry_of(cloud)["service_feed_token"] == user_entries.hash_token(cloud.secrets["feed-token-dev"][-1])


def test_user_add_dry_run_makes_the_checks_and_writes_nothing(cloud, capsys):
    assert cloud.main("user", "add", PERSON, "--env", "dev", "--service-tokens", "--dry-run") == 0
    assert "Dry run" in capsys.readouterr().out
    assert cloud.database.documents == {} and cloud.secrets == {}
    cloud.main("user", "add", PERSON, "--env", "dev")
    assert cloud.main("user", "add", PERSON, "--env", "dev", "--service-tokens", "--dry-run") == 1


@pytest.mark.parametrize("address", ["person", "person@example", "a b@example.com", ""])
def test_user_add_refuses_an_invalid_address(cloud, capsys, address):
    assert cloud.main("user", "add", address, "--env", "dev", "--service-tokens") == 2
    assert cloud.database.documents == {} and cloud.argv == []


@pytest.mark.parametrize("env", ["dev", "prod"])
@pytest.mark.parametrize("command", [("add", PERSON), ("limit", PERSON, "3")])
def test_the_user_commands_are_refused_in_a_worker_session(cloud, capsys, env, command):
    assert cloud.main("user", *command, "--env", env, environ=WORKER_ENVIRON) == 2
    assert "worker sessions" in capsys.readouterr().err
    assert cloud.database.documents == {} and cloud.argv == []


def test_user_limit_sets_and_brings_back_the_default(cloud, capsys):
    cloud.main("user", "add", PERSON, "--env", "dev")
    before = dict(entry_of(cloud))
    capsys.readouterr()
    assert cloud.main("user", "limit", PERSON, "3", "--env", "dev") == 0
    assert "now 3 links" in capsys.readouterr().out
    assert entry_of(cloud) == {**before, "daily_limit": 3}
    assert user_entries.daily_limit(entry_of(cloud), 50) == 3
    assert cloud.main("user", "limit", PERSON, "default", "--env", "dev") == 0
    assert "default: 50 links" in capsys.readouterr().out
    assert entry_of(cloud) == before


@pytest.mark.parametrize("value", ["0", "-1", "3.5", "many", ""])
def test_user_limit_refuses_an_invalid_number(cloud, value):
    cloud.main("user", "add", PERSON, "--env", "dev")
    try:
        code = cloud.main("user", "limit", PERSON, value, "--env", "dev")
    except SystemExit as error:  # argparse takes "-1" as an option
        code = error.code
    assert code == 2 and "daily_limit" not in entry_of(cloud)


def test_user_limit_refuses_an_unknown_user(cloud, capsys):
    assert cloud.main("user", "limit", PERSON, "3", "--env", "dev") == 1
    assert "no user" in capsys.readouterr().err and cloud.database.documents == {}


# --- the welcome episode (#267) --------------------------------------------

from test_welcome import Speech  # noqa: E402

NOT_FOUND = "ERROR: (gcloud.run.services.describe) Cannot find service [linkcast-ui-dev]\n"
SECOND_LINE = "An invented body for the test."


@pytest.mark.parametrize("page_error, url", [("", PAGE), (NOT_FOUND, "")])
def test_user_add_creates_the_welcome_episode_with_the_address_of_the_page(cloud, page_error, url):
    cloud.page_error = page_error
    assert cloud.main("user", "add", PERSON, "--env", "dev") == 0
    ((link_id, link),) = cloud.database.links.items()
    assert (link["user"], link["environment"], link["status"], link["url"]) == (ADDRESS, "dev", "processed", url)
    assert link["metadata"] == {"title": TITLE, "duration": "61"}
    assert f"dev/{link_id}.mp3" in cloud.bucket.blobs and f"dev/{link_id}.vtt" in cloud.bucket.blobs


def test_user_add_stops_when_the_address_of_the_page_cannot_be_read(cloud, capsys):
    cloud.page_error = "ERROR: (gcloud.run.services.describe) PERMISSION_DENIED\n"
    assert cloud.main("user", "add", PERSON, "--env", "dev", "--service-tokens") == 1
    assert "linkcast-ui-dev" in capsys.readouterr().err
    assert cloud.database.documents == {} and cloud.secrets == {} and cloud.bucket.writes == []


@pytest.mark.parametrize("dry_run", [[], ["--dry-run"]])
def test_user_add_with_no_template_creates_nothing_and_says_so(cloud, capsys, dry_run):
    del cloud.bucket.blobs[welcome.MP3]
    assert cloud.main("user", "add", PERSON, "--env", "dev", "--service-tokens", *dry_run) == 1
    assert "welcome template is missing" in capsys.readouterr().err
    assert cloud.database.documents == {} and cloud.secrets == {} and cloud.bucket.writes == []


def test_user_add_run_again_after_a_failed_copy_works(cloud, capsys):
    cloud.bucket.fail = {".mp3"}
    assert cloud.main("user", "add", PERSON, "--env", "dev") == 1
    assert cloud.database.documents == {} and cloud.database.links == {}
    assert "Run the same command again" in capsys.readouterr().err
    cloud.bucket.fail = set()
    assert cloud.main("user", "add", PERSON, "--env", "dev") == 0
    assert len(cloud.database.documents) == 1 and len(cloud.database.links) == 1


def test_user_add_admits_the_address_in_the_page_and_in_nothing_else(cloud, capsys):
    assert cloud.main("user", "add", PERSON, "--env", "dev") == 0
    assert cloud.accesses == [[
        "gcloud", "iap", "web", "add-iam-policy-binding",
        "--project", "proj-x", "--region", "europe-west1",
        "--resource-type=cloud-run", "--service=linkcast-ui-dev",
        f"--member=user:{ADDRESS}", "--role=roles/iap.httpsResourceAccessor",
        "--condition=None", "--quiet",
    ]]
    assert cloud.order == ["access", "entry"]
    captured = capsys.readouterr()
    assert "can open the page (linkcast-ui-dev)" in captured.out
    assert "other@example.com" not in captured.out + captured.err


def test_user_add_with_no_access_creates_nothing(cloud, capsys):
    cloud.access_error = "ERROR: (gcloud.iap.web.add-iam-policy-binding) INVALID_ARGUMENT: no such account\nsecond line\n"
    assert cloud.main("user", "add", PERSON, "--env", "dev", "--service-tokens") == 1
    captured = capsys.readouterr()
    assert "INVALID_ARGUMENT" in captured.err and len(captured.err.strip().splitlines()) == 1
    assert "can already open" not in captured.err and captured.out == ""
    assert cloud.database.documents == {} and cloud.secrets == {} and cloud.bucket.writes == []
    cloud.access_error = ""
    assert cloud.main("user", "add", PERSON, "--env", "dev", "--service-tokens") == 0


@pytest.mark.parametrize("failure", ["secret", "copy", "exists"])
def test_a_failure_after_the_access_says_that_the_page_is_open_to_the_address(cloud, capsys, monkeypatch, failure):
    if failure == "secret":
        cloud.fail = {"linkcast-api-secret-dev"}
    elif failure == "copy":
        cloud.bucket.fail = {".mp3"}
    else:
        cloud.main("user", "add", PERSON, "--env", "dev")
        monkeypatch.setattr(UserRef, "get", lambda self, **options: FakeDocumentSnapshot(None))
        capsys.readouterr()
    assert cloud.main("user", "add", PERSON, "--env", "dev", "--service-tokens") == 1
    assert "The address can already open the page" in capsys.readouterr().err


def test_user_add_with_no_page_gives_no_access_and_says_so(cloud, capsys):
    cloud.page_error = NOT_FOUND
    assert cloud.main("user", "add", PERSON, "--env", "dev") == 0
    assert cloud.accesses == [] and cloud.clipboard == []
    out = capsys.readouterr().out
    assert "No access to a web page was given: dev has none." in out
    assert "sending token: " in out and "Oggetto" not in out
    assert cloud.main("user", "add", PERSON, "--env", "dev") == 1
    assert "exists already" in capsys.readouterr().err and cloud.policy_reads == []


@pytest.mark.parametrize("page_error, line", [
    ("", "would give the address access to the page (linkcast-ui-dev)"),
    (NOT_FOUND, "No access to a web page would be given: dev has none."),
])
def test_user_add_dry_run_names_the_access_and_gives_none(cloud, capsys, page_error, line):
    cloud.page_error = page_error
    assert cloud.main("user", "add", PERSON, "--env", "dev", "--dry-run") == 0
    assert line in capsys.readouterr().out
    assert cloud.accesses == []


def test_user_add_needs_the_feed_bucket(cloud, capsys):
    environ = {**ENVIRON, "BUCKET_NAME": ""}
    assert cloud.main("user", "add", PERSON, "--env", "dev", environ=environ) == 2
    assert "BUCKET_NAME" in capsys.readouterr().err


@pytest.fixture
def text_file(tmp_path):
    path = tmp_path / "welcome.txt"
    path.write_text(f"A title\n{SECOND_LINE}\n", encoding="utf-8")
    return path


def test_welcome_publish_writes_the_template_and_never_prints_the_text(cloud, capsys, text_file):
    cloud.bucket, cloud.speech = WelcomeBucket(), Speech()
    assert cloud.main("welcome", "publish", str(text_file), "--env", "dev") == 0
    assert cloud.bucket.writes == [welcome.TEXT, welcome.VTT, welcome.MP3]
    assert set(cloud.speech.voices) == {ctl.config_value("dev", "TTS_VOICE")}
    out = capsys.readouterr()
    assert SECOND_LINE not in out.out + out.err and "A title" not in out.out + out.err


def test_welcome_publish_dry_run_writes_nothing(cloud, capsys, text_file):
    cloud.bucket, cloud.speech = WelcomeBucket(), Speech()
    assert cloud.main("welcome", "publish", str(text_file), "--env", "dev", "--dry-run") == 0
    assert "Dry run" in capsys.readouterr().out
    assert cloud.bucket.writes == [] and cloud.speech.spoken == []


@pytest.mark.parametrize("content", ["", "Only a title\n", None])
def test_welcome_publish_refuses_a_file_with_no_title_or_body(cloud, capsys, tmp_path, content):
    path = tmp_path / "text.txt"
    if content is not None:
        path.write_text(content, encoding="utf-8")
    cloud.bucket, cloud.speech = WelcomeBucket(), Speech()
    assert cloud.main("welcome", "publish", str(path), "--env", "dev") == 2
    assert cloud.bucket.writes == [] and cloud.speech.spoken == []
    assert "Only a title" not in capsys.readouterr().err


def test_welcome_publish_is_refused_in_a_worker_session(cloud, capsys, text_file):
    assert cloud.main("welcome", "publish", str(text_file), "--env", "dev", environ=WORKER_ENVIRON) == 2
    assert "worker sessions" in capsys.readouterr().err and cloud.argv == []


def test_reset_all_leaves_the_welcome_template():
    storage, db = FakeStorage(), FakeFirestore()
    kept = {welcome.TEXT, welcome.MP3, welcome.VTT}
    storage.objects["feed-b"] |= kept
    clients = ctl.Clients(storage=storage, firestore=db, query=lambda sql, env: [[0]], field_filter=lambda f, o, v: (f, o, v))
    for env in ("dev", "prod"):
        for part in ctl.ALL_ORDER:
            ctl.PLANNERS[part](env, ctl.load_config(ENVIRON, "dev"), clients).delete()
    assert kept <= storage.objects["feed-b"]


def test_reset_leaves_the_users_alone():
    planned = {name for part in ctl.PARTS for name in ctl.PART_HELP[part].split()}
    assert "users/" not in " ".join(planned)
    db = FakeFirestore()
    db.docs["users"] = {"dev-abc": {"state": "active"}}
    clients = ctl.Clients(storage=FakeStorage(), firestore=db, query=lambda sql, env: [[0]], field_filter=lambda f, o, v: (f, o, v))
    for part in ctl.PARTS:
        ctl.PLANNERS[part]("dev", ctl.load_config(ENVIRON, "dev"), clients).delete()
    assert db.docs["users"] == {"dev-abc": {"state": "active"}}


# --- the invitation email (#269) -------------------------------------------


def state_of(cloud):
    return (
        dict(entry_of(cloud)), dict(cloud.database.links), dict(cloud.secrets),
        list(cloud.bucket.writes), list(cloud.accesses), list(cloud.clipboard),
    )


def existing(cloud, capsys):
    """A user who is there already and cannot open the page."""
    assert cloud.main("user", "add", PERSON, "--env", "dev") == 0
    cloud.members.remove(f"user:{ADDRESS}")
    cloud.accesses.clear()
    cloud.clipboard.clear()
    capsys.readouterr()


def test_user_add_prints_and_copies_the_invitation_email(cloud, capsys):
    assert cloud.main("user", "add", PERSON, "--env", "dev") == 0
    out = capsys.readouterr().out
    (email,) = cloud.clipboard
    assert email in out and email.startswith("Oggetto: ")
    feed, sending = printed_tokens(out)
    lines = email.splitlines()
    # Each value is alone on its line, so no punctuation becomes part of a link.
    for value in (f"{FEED_URL}/feed/{feed}/feed.xml", PAGE, sending):
        assert lines.count(value) == 1
    assert out.count(sending) == 1 and out.count(feed) == 1
    assert "{" not in email and "feed address:" not in out and "sending token: " not in out


PAGE_DOMAIN, FEED_DOMAIN = "app.example.com", "feed.example.com"


@pytest.mark.parametrize("env", ["dev", "prod"])
def test_user_add_shows_the_domains_in_the_email_and_in_the_welcome_episode(cloud, capsys, env):
    environ = {**ENVIRON, "UI_DOMAIN": PAGE_DOMAIN, "FEED_DOMAIN": FEED_DOMAIN}
    assert cloud.main("user", "add", PERSON, "--env", env, environ=environ) == 0
    out = capsys.readouterr().out
    (email,) = cloud.clipboard
    lines = email.splitlines()
    assert lines.count(f"https://{PAGE_DOMAIN}") == 1
    assert len([line for line in lines if re.fullmatch(rf"https://{FEED_DOMAIN}/feed/[\w-]+/feed\.xml", line)]) == 1
    assert FEED_URL not in out and PAGE not in out
    (link,) = cloud.database.links.values()
    assert link["url"] == f"https://{PAGE_DOMAIN}"


@pytest.mark.parametrize("domain, page, feed", [
    ({"UI_DOMAIN": PAGE_DOMAIN}, f"https://{PAGE_DOMAIN}", FEED_URL),
    ({"FEED_DOMAIN": FEED_DOMAIN}, PAGE, f"https://{FEED_DOMAIN}"),
])
def test_user_add_with_one_domain_keeps_the_other_address(cloud, capsys, domain, page, feed):
    assert cloud.main("user", "add", PERSON, "--env", "dev", environ={**ENVIRON, **domain}) == 0
    lines = cloud.clipboard[0].splitlines()
    assert page in lines and any(line.startswith(f"{feed}/feed/") for line in lines)


def test_a_domain_does_not_stand_for_a_page_that_does_not_exist(cloud, capsys):
    cloud.page_error = NOT_FOUND
    environ = {**ENVIRON, "UI_DOMAIN": PAGE_DOMAIN}
    assert cloud.main("user", "add", PERSON, "--env", "dev", environ=environ) == 0
    assert PAGE_DOMAIN not in capsys.readouterr().out
    (link,) = cloud.database.links.values()
    assert link["url"] == "" and cloud.accesses == []


def test_the_values_of_the_email_are_in_no_argument_and_no_file(cloud, capsys, monkeypatch):
    real_open, written = io.open, []

    def watching_open(file, mode="r", *args, **kwargs):
        if set(mode) & set("wax+"):
            written.append(file)
        return real_open(file, mode, *args, **kwargs)

    monkeypatch.setattr(io, "open", watching_open)
    monkeypatch.setattr("builtins.open", watching_open)
    assert cloud.main("user", "add", PERSON, "--env", "dev") == 0
    feed, sending = printed_tokens(capsys.readouterr().out)
    assert written == []
    for argv in cloud.argv:
        assert not any(value in part for value in (feed, sending, PAGE) for part in argv)
    assert ["pbcopy"] in cloud.argv


@pytest.mark.parametrize("failure", ["missing", 1])
def test_a_clipboard_that_fails_gives_one_line_and_success(cloud, capsys, failure):
    cloud.clipboard_failure = failure
    assert cloud.main("user", "add", PERSON, "--env", "dev") == 0
    captured = capsys.readouterr()
    assert printed_tokens(captured.out) and "Oggetto" in captured.out
    assert len(captured.err.splitlines()) == 1 and "clipboard" in captured.err


@pytest.mark.parametrize("failure", ["access", "entry"])
def test_no_email_when_the_user_is_not_created(cloud, capsys, failure):
    if failure == "access":
        cloud.access_error = "ERROR: (gcloud.iap.web.add-iam-policy-binding) no\n"
    else:
        cloud.bucket.fail = {".mp3"}
    assert cloud.main("user", "add", PERSON, "--env", "dev") == 1
    assert "Oggetto" not in capsys.readouterr().out and cloud.clipboard == []


def test_a_user_that_exists_without_the_access_gets_it_and_nothing_else(cloud, capsys):
    existing(cloud, capsys)
    before = state_of(cloud)
    assert cloud.main("user", "add", PERSON, "--env", "dev") == 0
    assert len(cloud.accesses) == 1 and f"--member=user:{ADDRESS}" in cloud.accesses[0]
    assert state_of(cloud) == (*before[:4], cloud.accesses, [])
    captured = capsys.readouterr()
    assert "Gave the address access" in captured.out and "No email" in captured.out
    assert "Oggetto" not in captured.out and "other@example.com" not in captured.out + captured.err
    assert cloud.policy_reads[-1] == [
        "gcloud", "iap", "web", "get-iam-policy",
        "--project", "proj-x", "--region", "europe-west1",
        "--resource-type=cloud-run", "--service=linkcast-ui-dev",
        "--format=json", "--quiet",
    ]


def test_a_user_that_exists_with_the_access_changes_nothing(cloud, capsys):
    cloud.main("user", "add", PERSON, "--env", "dev")
    cloud.members[-1] = f"user:{PERSON}"  # the case of the policy does not matter
    capsys.readouterr()
    before = state_of(cloud)
    assert cloud.main("user", "add", PERSON, "--env", "dev") == 0
    captured = capsys.readouterr()
    assert "can open the page" in captured.out and "nothing changed" in captured.out
    assert "other@example.com" not in captured.out + captured.err
    assert state_of(cloud) == before


def test_another_role_or_another_member_is_not_the_access(cloud, capsys, monkeypatch):
    existing(cloud, capsys)
    policy = {"bindings": [
        {"role": "roles/owner", "members": [f"user:{ADDRESS}"]},
        {"role": "roles/iap.httpsResourceAccessor", "members": [f"user:x{ADDRESS}"]},
    ]}
    real = cloud.run

    def run(argv, **options):
        if argv[1:4] == ["iap", "web", "get-iam-policy"]:
            return subprocess.CompletedProcess(argv, 0, json.dumps(policy), "")
        return real(argv, **options)

    monkeypatch.setattr(cloud, "run", run)
    assert cloud.main("user", "add", PERSON, "--env", "dev") == 0
    assert len(cloud.accesses) == 1


@pytest.mark.parametrize("dry_run", [[], ["--dry-run"]])
def test_a_revoked_user_is_refused_before_any_call_to_iap(cloud, capsys, dry_run):
    existing(cloud, capsys)
    entry_of(cloud)["state"] = "revoked"
    cloud.argv.clear()
    cloud.policy_reads.clear()
    before = state_of(cloud)
    assert cloud.main("user", "add", PERSON, "--env", "dev", *dry_run) == 1
    captured = capsys.readouterr()
    assert "revoked" in captured.err and "user reopen" in captured.err and captured.out == ""
    assert state_of(cloud) == before and cloud.policy_reads == []
    assert not any(argv[1:2] == ["iap"] for argv in cloud.argv)


@pytest.mark.parametrize("error", ["ERROR: (gcloud.iap.web.get-iam-policy) PERMISSION_DENIED\n", None])
def test_a_policy_that_cannot_be_read_changes_nothing(cloud, capsys, monkeypatch, error):
    existing(cloud, capsys)
    if error:
        cloud.policy_error = error
    else:
        real = cloud.run

        def run(argv, **options):
            if argv[1:4] == ["iap", "web", "get-iam-policy"]:
                return subprocess.CompletedProcess(argv, 0, "not json other@example.com", "")
            return real(argv, **options)

        monkeypatch.setattr(cloud, "run", run)
    before = state_of(cloud)
    assert cloud.main("user", "add", PERSON, "--env", "dev") == 1
    err = capsys.readouterr().err
    assert ("PERMISSION_DENIED" if error else "did not return a policy") in err
    assert "other@example.com" not in err
    assert state_of(cloud) == before


def test_an_access_refused_for_a_user_that_exists_changes_nothing(cloud, capsys):
    existing(cloud, capsys)
    cloud.access_error = "ERROR: (gcloud.iap.web.add-iam-policy-binding) no such account\n"
    before = state_of(cloud)
    assert cloud.main("user", "add", PERSON, "--env", "dev") == 1
    captured = capsys.readouterr()
    assert "no such account" in captured.err and "nothing changed" in captured.err.lower()
    assert state_of(cloud) == before


def test_a_dry_run_for_a_user_that_exists_names_the_access_and_gives_none(cloud, capsys):
    existing(cloud, capsys)
    before = state_of(cloud)
    assert cloud.main("user", "add", PERSON, "--env", "dev", "--dry-run") == 0
    assert "would give the address access" in capsys.readouterr().out
    assert state_of(cloud) == before


@pytest.mark.parametrize("flags, named", [([], True), (["--service-tokens"], False)])
def test_a_dry_run_says_that_it_would_prepare_the_email(cloud, capsys, flags, named):
    assert cloud.main("user", "add", PERSON, "--env", "dev", "--dry-run", *flags) == 0
    assert ("would prepare the invitation email" in capsys.readouterr().out) == named
    assert cloud.clipboard == []


def test_the_service_tokens_come_with_no_email(cloud, capsys):
    assert cloud.main("user", "add", PERSON, "--env", "dev", "--service-tokens") == 0
    out = capsys.readouterr().out
    assert "feed address: " in out and "sending token: " in out
    assert "Oggetto" not in out and cloud.clipboard == []


@pytest.mark.parametrize("options", [(), ("--service-tokens",)])
def test_user_add_names_the_address_of_the_user_it_created(cloud, capsys, options):
    """#293: the normalized address, on the terminal only; the email is unchanged."""
    assert cloud.main("user", "add", f"  {ADDRESS.upper()} ", "--env", "dev", *options) == 0
    out = capsys.readouterr().out
    assert f"Created a user of dev: {ADDRESS}." in out
    for email in cloud.clipboard:
        assert ADDRESS not in email


# --- truncated (#6) -------------------------------------------------------------------


def marked(env="dev", url="https://example.org/a"):
    return {
        "environment": env,
        "url": url,
        "brief": "secret brief",
        "user": "someone@example.org",
        "metadata": {"extracted_words": "400", "declared_words": "1200", "possibly_truncated": "true"},
    }


def truncated(world, env="dev", environ=DATA_ENVIRON):
    return ctl.main(
        ["truncated", "--env", env], environ=environ, build_clients=world.clients, run=world.run, ask=world.ask
    )


def test_truncated_lists_the_marked_links_of_the_environment_oldest_first(world, capsys):
    world.firestore.docs["links"] = {
        "20261202-000000-bbbbbb": marked(url="https://example.org/b"),
        "20261201-000000-aaaaaa": marked(),
        "20261203-000000-cccccc": marked(env="prod"),
        "20261204-000000-dddddd": {"environment": "dev", "url": "https://example.org/d"},
    }
    assert truncated(world) == 0
    assert capsys.readouterr().out.splitlines() == [
        "links possibly truncated in dev: 2",
        "20261201-000000-aaaaaa 400/1200 words https://example.org/a",
        "20261202-000000-bbbbbb 400/1200 words https://example.org/b",
    ]


def test_truncated_says_when_there_is_none(world, capsys):
    world.firestore.docs["links"] = {}
    assert truncated(world) == 0
    assert capsys.readouterr().out == "links possibly truncated in dev: 0\n"


def test_truncated_needs_only_project_id(world, capsys):
    assert truncated(world, environ={}) == 2
    assert "PROJECT_ID" in capsys.readouterr().err


def test_truncated_help_names_the_threshold(capsys):
    with pytest.raises(SystemExit):
        ctl.parse_args(["truncated", "--help"])
    assert "under 80% of" in " ".join(capsys.readouterr().out.split())


def test_truncated_is_in_the_runbook_the_readme_and_the_layout():
    for path in (RUNBOOK, REPO_ROOT / "README.md", REPO_ROOT / "CLAUDE.md"):
        assert "truncated" in path.read_text(encoding="utf-8"), path
    assert "linkcast-ctl.sh truncated --env dev" in RUNBOOK.read_text(encoding="utf-8")
