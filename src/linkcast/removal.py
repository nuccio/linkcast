"""What ``linkcast-ctl user remove`` finds, waits for and deletes (#263, design #273).

The command itself, its confirmations and the access in IAP are in ``ctl.py``.
Here are the data of one user of one environment:

- a link is theirs when it has their address and the environment or, with no
  address, when it comes from a run of theirs. Its files are deleted by exact
  name in the folder of the environment, its history rows by environment and
  link id, as query parameters;
- a run is theirs when its argument holds their user id or, for a retry, one of
  their link ids;
- counters and duplicate records are theirs when their id starts with the whole
  user id and ``-``.

An empty or malformed id raises ``BadId`` before it can widen a deletion. The
pipeline bucket, ``test-episode.mp3``, the cover, ``welcome/`` and
``settings/`` are never reached. Nothing here prints an address or a token.
"""

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from google.api_core import exceptions as google_exceptions
from google.cloud.firestore_v1 import DELETE_FIELD

from linkcast.pipeline.entry import users
from linkcast.pipeline.step import LINK_ID
from linkcast.ui.backend.links import STOPPED_AFTER

ENVIRONMENTS = ("dev", "prod")
# After the closing: IAP and a request already accepted by the entry take a while.
WAIT = timedelta(minutes=15)
# Between two looks at the runs in progress.
POLL_SECONDS = 60
# After a dead run is cancelled: a step may still be working.
AFTER_CANCEL_SECONDS = 600
# BigQuery refuses to delete rows written in the last ~30 minutes.
RECENT_SECONDS = 300
RECENT_LIMIT = timedelta(hours=2)
COUNTERS = ("daily_limits", "digest_links")
# The work of a removal, in order: what a stopped command names as done and as left.
STEPS = (
    "the user revoked",
    "the access in IAP removed",
    "the links in progress ended",
    "files",
    "run history",
    "link documents",
    "counters and duplicate records",
    "the entry of the user",
)


class BadId(Exception):
    pass


class TooRecent(Exception):
    pass


class Reopened(Exception):
    pass


@dataclass
class Run:
    """One execution of the workflow: its full name, whether it is unfinished, its argument."""

    name: str
    active: bool
    started: datetime
    argument: dict

    @property
    def id(self) -> str:
        return self.name.rsplit("/", 1)[-1]


class WorkflowRuns:
    """The runs of the workflow of one environment, read whole: all pages, with the argument."""

    def __init__(self, project: str, region: str, environment: str, credentials=None):
        from google.cloud.workflows import executions_v1

        self.module = executions_v1
        self.client = executions_v1.ExecutionsClient(credentials=credentials)
        self.parent = f"projects/{project}/locations/{region}/workflows/linkcast-episode-{environment}"

    def list(self) -> list[Run]:
        # The default view has no argument. 100 is the largest page of the full one.
        request = {"parent": self.parent, "view": self.module.ExecutionView.FULL, "page_size": 100}
        state = self.module.Execution.State
        return [
            Run(e.name, e.state in (state.ACTIVE, state.QUEUED), e.start_time, _argument(e.argument))
            for e in self.client.list_executions(request=request)
        ]

    def cancel(self, name: str) -> None:
        self.client.cancel_execution(name=name)


def _argument(text: str) -> dict:
    try:
        value = json.loads(text)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


@dataclass
class Found:
    """What is of one user: the ids of their links, the documents among them, their runs."""

    link_ids: list[str] = field(default_factory=list)
    documents: dict[str, dict] = field(default_factory=dict)
    runs: list[Run] = field(default_factory=list)


def _check_user(environment: str, user_id: str) -> None:
    if (
        environment not in ENVIRONMENTS
        or not isinstance(user_id, str)
        or not users.USER_ID.fullmatch(user_id)
        or not user_id.startswith(f"{environment}-")
    ):
        raise BadId("the user id")


def _check_links(link_ids) -> list[str]:
    for link_id in link_ids:
        if not isinstance(link_id, str) or not LINK_ID.fullmatch(link_id):
            raise BadId("a link id")
    return sorted(link_ids)


def _table(project: str) -> str:
    return f"`{project}.linkcast.step_runs`"


def find(clients, project: str, environment: str, user_id: str, address: str) -> Found:
    """Read what is of this user; writes nothing."""
    _check_user(environment, user_id)
    if not address:
        raise BadId("the address")
    links = clients.firestore.collection("links")
    query = links.where(filter=clients.field_filter("environment", "==", environment))
    query = query.where(filter=clients.field_filter("user", "==", address))
    # No URL and no brief is read.
    fields = ["environment", "user", "execution", "updated"]
    documents = {s.id: s.to_dict() for s in query.select(fields).stream()}

    runs = clients.runs(environment).list()
    own = [run for run in runs if run.argument.get("user_id") == user_id]
    # The links of those runs: among them the ones deleted from the page, of which
    # only the history is left.
    from_history = []
    if own:
        executions = [run.id for run in own]
        if not all(executions):
            raise BadId("a run id")
        rows = clients.query(
            f"SELECT DISTINCT link_id FROM {_table(project)} "
            "WHERE environment = @env AND execution IN UNNEST(@executions)",
            environment,
            executions=executions,
        )
        from_history = [row[0] for row in rows]
    _check_links(from_history)

    link_ids = set(documents)
    for link_id in set(from_history) - link_ids:
        snapshot = links.document(link_id).get()
        if snapshot.exists:
            data = snapshot.to_dict()
            # The link of another person or of the other environment is left alone.
            if data.get("environment") != environment or data.get("user") not in (None, "", address):
                continue
            documents[link_id] = data
        link_ids.add(link_id)
    ordered = _check_links(link_ids)
    own += [run for run in runs if run not in own and run.argument.get("link_id") in link_ids]
    return Found(ordered, documents, own)


def counts(clients, config, environment: str, found: Found) -> list[tuple[str, int]]:
    """How many links, files and history rows of ``found`` are stored."""
    bucket = clients.storage.bucket(config.feed_bucket)
    stored = {
        extension: sum(
            bucket.get_blob(f"{environment}/{link_id}.{extension}") is not None for link_id in found.link_ids
        )
        for extension in ("mp3", "vtt")
    }
    rows = 0
    if found.link_ids:
        answer = clients.query(
            f"SELECT COUNT(*) FROM {_table(config.project)} WHERE environment = @env AND link_id IN UNNEST(@links)",
            environment,
            links=found.link_ids,
        )
        rows = int(answer[0][0])
    return [
        ("links", len(found.documents)),
        ("episodes", stored["mp3"]),
        ("transcripts", stored["vtt"]),
        ("rows of the run history", rows),
    ]


def close_entry(reference, environment: str, address: str) -> None:
    """Revoke the user and delete their token hashes; create a revoked entry when there is none.

    The entry of an account that never signed in has no ``created``: that is how
    it is told apart. A user being deleted stays ``deleting``.
    """
    snapshot = reference.get()
    if not snapshot.exists:
        try:
            reference.create({"email": address, "environment": environment, "state": "revoked"})
            return
        except google_exceptions.Conflict:  # they signed in just now
            snapshot = reference.get()
    fields = {"feed_token": DELETE_FIELD, "sending_token": DELETE_FIELD}
    if snapshot.to_dict().get("state") != "deleting":
        fields["state"] = "revoked"
    reference.update(fields)


def wait_after_closing(closed: datetime, now, sleep) -> None:
    """Pause until 15 minutes have passed since the recorded time of the closing."""
    end = closed + WAIT
    if now() < end:
        minutes = int((end - now()).total_seconds() // 60) + 1
        print(f"Waiting about {minutes} minutes before anything is deleted. Keep the Mac awake.", flush=True)
    while now() < end:
        sleep((end - now()).total_seconds())


def _last_update(run: Run, documents: dict) -> datetime:
    """The newest of the start of the run and the updates of its link."""
    times = [run.started]
    for link_id, data in documents.items():
        if data.get("updated") and (data.get("execution") == run.id or run.argument.get("link_id") == link_id):
            times.append(data["updated"])
    return max(times)


def wait_for_runs(look, cancel, now, sleep) -> Found:
    """Wait until no run of the user is unfinished; ``look`` reads ``Found`` again each time.

    A run with no update for one hour is dead, by the rule of the page: it is
    cancelled, so that it cannot write its link again.
    """
    told = 0
    while True:
        found = look()
        live = [run for run in found.runs if run.active]
        if not live:
            return found
        dead = [run for run in live if now() - _last_update(run, found.documents) > STOPPED_AFTER]
        if dead:
            for run in dead:
                try:
                    cancel(run.name)
                except (google_exceptions.NotFound, google_exceptions.FailedPrecondition):
                    pass  # it ended meanwhile
            print(f"Cancelled {len(dead)} run(s) with no update for an hour; waiting 10 minutes.", flush=True)
            sleep(AFTER_CANCEL_SECONDS)
            continue
        if len(live) != told:
            told = len(live)
            print(f"Waiting for {told} link(s) in progress. Keep the Mac awake.", flush=True)
        sleep(POLL_SECONDS)


def delete_files(clients, bucket_name: str, environment: str, link_ids: list[str]) -> None:
    """The episode and the transcript of each link, by exact name; a missing one is not an error."""
    bucket = clients.storage.bucket(bucket_name)
    for link_id in _check_links(link_ids):
        for extension in ("mp3", "vtt"):
            try:
                bucket.blob(f"{environment}/{link_id}.{extension}").delete()
            except google_exceptions.NotFound:
                pass


def delete_history(clients, project: str, environment: str, link_ids: list[str], now, sleep) -> None:
    """The rows of these links; rows too recent are tried again every 5 minutes for 2 hours."""
    link_ids = _check_links(link_ids)
    if not link_ids:
        return
    deadline = now() + RECENT_LIMIT
    while True:
        try:
            clients.query(
                f"DELETE FROM {_table(project)} WHERE environment = @env AND link_id IN UNNEST(@links)",
                environment,
                links=link_ids,
            )
            return
        except Exception as error:  # noqa: BLE001 - only the streaming buffer is retried
            if "streaming buffer" not in str(error).lower():
                raise
        if now() + timedelta(seconds=RECENT_SECONDS) > deadline:
            raise TooRecent
        print("Some rows of the run history are too recent to delete; trying again in 5 minutes.", flush=True)
        sleep(RECENT_SECONDS)


def delete_links(clients, link_ids) -> None:
    links = clients.firestore.collection("links")
    for link_id in _check_links(link_ids):
        links.document(link_id).delete()


def delete_counters(clients, environment: str, user_id: str) -> None:
    _check_user(environment, user_id)
    for name in COUNTERS:
        for reference in clients.firestore.collection(name).list_documents():
            if reference.id.startswith(f"{user_id}-"):
                reference.delete()


def steps_of(option: str, never_signed_in: bool) -> tuple[str, ...]:
    """The steps of one removal."""
    if option == "all":
        return STEPS
    # An account that never signed in leaves no entry, whatever the option.
    return STEPS[:3] + STEPS[-1:] if never_signed_in else STEPS[:2]


def what_stays(option: str, has_page: bool) -> str:
    """The end of a removal: what is still there, and for how long.

    ``option`` is the one of the command, or ``never signed in``.
    """
    if option == "never signed in":
        lines = ["old versions of the Firestore documents: 1 hour"]
    elif option == "access-only":
        lines = [
            "the links, episodes, transcripts, run history and counters of the user, until `user remove --all`",
            "the entry of the user, revoked, with the address and no token",
            "the work files in the pipeline bucket: 30 days from their creation, then 7 days of soft delete",
        ]
    else:
        lines = [
            "work files in the pipeline bucket: 30 days from their creation, then 7 days of soft delete",
            "deleted episodes and transcripts, recoverable in Cloud Storage: 7 days",
            "deleted rows of the run history, recoverable in BigQuery: 7 days, then 7 more by Google's support",
            "history of links deleted from the page whose run is older than 90 days (link ids, times, results, "
            "no address): with no end",
            "the BigQuery job history of the deletion, with link ids: 180 days",
            "the runs of the workflow (user id, article address, brief): 90 days from their end",
            "Cloud Logging (run arguments, link ids, IP address and browser of the requests): 30 days",
            "old versions of the Firestore documents: 1 hour",
            "the emails sent and the episodes already downloaded",
        ]
    if has_page:
        lines.append("the audit log of the changes to the access in IAP, with the address: 400 days")
    return "What stays:\n" + "\n".join(f"  - {line}" for line in lines)
