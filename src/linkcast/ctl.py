"""The maintainer's control tool for one LinkCast environment.

``python -m linkcast.ctl reset <part> --env dev|prod [--dry-run]``,
``python -m linkcast.ctl start|stop|status --env dev|prod`` and
``python -m linkcast.ctl digest show --env dev|prod [--date YYYY-MM-DD]``,
``python -m linkcast.ctl settings show|set ... --env dev|prod`` and
``python -m linkcast.ctl watch --env dev|prod [link_id]`` (follows the links step by step).

``reset`` brings one environment back to a clean state, by parts:

- ``limits``: the Firestore documents ``daily_limits/<env>-*`` and ``digest_links/<env>-*``
  (the links the MCP tool of the entry accepted, one per link and day, #200: without
  them a URL could not be sent again after a reset);
- ``work``: every object under ``gs://$PIPELINE_BUCKET/<env>/``;
- ``episodes``: every ``.mp3`` under ``gs://$BUCKET_NAME/<env>/`` except
  ``test-episode.mp3``, every ``.vtt`` transcript (#188) directly under it, with
  or without its MP3, then the Firestore ``links`` with ``environment == <env>``;
- ``history``: the BigQuery rows of ``linkcast.step_runs`` with ``environment = <env>``;
- ``digest``: the Firestore documents ``digest_imports/<env>-*``, the records
  of the digest reader (#151), one per day: without it the reader treats that
  day as never read and, if it runs again that same day, sends its links again;
- ``all``: ``episodes``, ``work``, ``history``, ``digest``, ``limits``, in this order.

It prints what it will delete, then asks the maintainer to type the environment
name; ``--dry-run`` prints and stops. ``work``, ``episodes``, ``history`` and
``all`` refuse to delete while the entry function ``linkcast-entry-<env>``
accepts external traffic (a link accepted during the reset would leave its work
files, episode or history rows behind); ``limits`` and ``digest`` do not need it
closed (#211). It reads
``PROJECT_ID``, ``REGION``, ``PIPELINE_BUCKET`` and ``BUCKET_NAME`` from the
environment. Runbook: ``infra/ctl.md``.

The commands that read or write data (``reset``, ``digest show``, ``settings``,
``watch``) use the ``gcloud`` login in the owner's terminal (``AGENT_ROLE``
empty, #158): a short-lived token from ``gcloud``, kept in memory and never
printed. In a worker session the Google libraries find the impersonated
Application Default Credentials of ``infra/agents-access.md``.

A worker session (``AGENT_ROLE`` set, #233) may use ``--env dev`` only: the tool
refuses ``--env prod``, whatever the command, before it reads anything else.

The Google client libraries are imported only when the real clients are built,
so the tests run with fakes and without the ``ctl`` dependency group. It never
prints the fields of a document, so never the text of an article.

``stop`` sets the ingress of the two public services, ``linkcast-entry-<env>``
and ``linkcast-feed-<env>``, to ``internal`` after the maintainer types the
environment name; ``start`` sets it back to ``all`` with no question;
``status`` shows, for each of the two, open or closed, its URL and the
revisions serving traffic. They call ``gcloud run services`` only, never touch
the steps or the workflow, and need only ``PROJECT_ID`` and ``REGION``. Open or
closed comes from one rule, ``is_open``, which ``reset`` uses too: closed only
when the ingress is exactly ``internal``.

``digest show`` prints the record of one day of the digest reader (default:
today in Europe/Rome): the page id, how many executions were started out of
the cap, and per item its execution id or its error; never a URL. It needs
only ``PROJECT_ID``.

``settings show`` prints the run-time settings of the environment, the fields
of the Firestore document ``settings/<env>``, each with its value and ``(set)``
when the document holds it or ``(default)`` when the value is the one of
``config/<env>.env``. ``settings set <key> <value> [--dry-run]`` writes one
(merging, with an ``updated`` time); only known keys are accepted, for now
``rewrite_model`` (the Gemini model of the rewrite step, #177), and the value
must be a model id. ``reset all`` does not touch the settings. It needs only
``PROJECT_ID``.
"""

import json
import textwrap

import argparse
import functools
import os
import re
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
import subprocess
import sys
import threading
from dataclasses import dataclass
from typing import Any, Callable

ENVIRONMENTS = ("dev", "prod")
PARTS = ("limits", "work", "episodes", "history", "digest")
ALL_ORDER = ("episodes", "work", "history", "digest", "limits")
# The parts that need the entry closed: a link accepted during the reset would leave its
# files, episode or history rows behind. The counters and the digest records do not.
NEEDS_CLOSED_ENTRY = ("work", "episodes", "history")
VARIABLES = ("PROJECT_ID", "REGION", "PIPELINE_BUCKET", "BUCKET_NAME")
SERVICE_VARIABLES = ("PROJECT_ID", "REGION")
SERVICE_COMMANDS = ("start", "stop", "status")
DIGEST_VARIABLES = ("PROJECT_ID",)
DIGEST_IMPORTS = "digest_imports"
DIGEST_LINKS = "digest_links"
SETTINGS = "settings"
# The one run-time setting: its name in Firestore, the line of config/<env>.env that
# holds its default and the form a valid value has.
SETTING_KEY = "rewrite_model"
SETTING_DEFAULT_NAME = "REWRITE_MODEL"
MODEL_ID = re.compile(r"[a-z0-9][a-z0-9.-]{0,63}")
CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"
ROME = ZoneInfo("Europe/Rome")
INGRESS_ANNOTATION = "run.googleapis.com/ingress"
TEST_EPISODE = "test-episode.mp3"
SHOWN = 20

# One line per part of reset, shown by ``linkcast-ctl reset --help``.
PART_HELP = {
    "limits": "the daily counters and the links the MCP tool accepted today: Firestore daily_limits/<env>-* and digest_links/<env>-*",
    "work": "the step files of the pipeline: every object under gs://$PIPELINE_BUCKET/<env>/",
    "episodes": (
        "the episodes: every .mp3 under gs://$BUCKET_NAME/<env>/ except test-episode.mp3, "
        "every .vtt transcript directly under it, then the Firestore links with environment <env>"
    ),
    "history": "the run history: the BigQuery rows of linkcast.step_runs with environment <env>",
    "digest": (
        "what the daily digest reader has already imported: one Firestore document "
        "digest_imports/<env>-YYYY-MM-DD per day; without it, the reader treats that day "
        "as never read and, on its next run that day, sends its links to the pipeline again"
    ),
    "all": "every part above, in this order: " + ", ".join(ALL_ORDER),
}

RESET_EPILOG = """\
Safeguards:
  - `work`, `episodes`, `history` and `all` are refused while
    linkcast-entry-<env> accepts external traffic: run
    `linkcast-ctl stop --env <env>` first, and `start` when the reset is done.
    `limits` and `digest` need no stop.
  - It prints what it would delete, then asks you to type the environment name.
  - --dry-run prints the list and stops; it works while the entry is open.
  - Every part is idempotent: after a failure, run the same command again.

Needs PROJECT_ID, REGION, PIPELINE_BUCKET and BUCKET_NAME (from `gcp.env`,
loaded as infra/setup.md says) and your `gcloud` login (a worker session: its
impersonated Application Default Credentials). The cover,
test-episode.mp3 and the run-time settings (settings/<env>) are never deleted,
and the other environment is never touched. Runbook: infra/ctl.md.
"""

MAIN_EPILOG = "Run `linkcast-ctl <command> --help` (e.g. `linkcast-ctl reset --help`) for the details. Runbook: infra/ctl.md."

@dataclass
class Config:
    project: str
    region: str
    pipeline_bucket: str = ""
    feed_bucket: str = ""


@dataclass
class Clients:
    """The clients the parts use; the tests pass fakes."""

    storage: Any  # list_blobs(bucket, prefix=...) -> blobs with .name and .delete()
    firestore: Any  # collection(name) -> where(filter=...), select(), stream(), list_documents()
    query: Callable[[str, str], list]  # BigQuery: (sql with @env, env) -> rows
    field_filter: Callable[[str, str, Any], Any]  # Firestore FieldFilter


@dataclass
class Plan:
    part: str
    groups: list[tuple[str, int, list[str]]]  # (what, count, names shown)
    delete: Callable[[], None]


class ConfigError(Exception):
    pass


def load_config(environ, names=VARIABLES) -> Config:
    missing = [name for name in names if not environ.get(name)]
    if missing:
        raise ConfigError(
            f"missing environment variables: {', '.join(missing)} (load `gcp.env` first, as infra/setup.md says)"
        )
    return Config(
        project=environ["PROJECT_ID"],
        region=environ.get("REGION", ""),
        pipeline_bucket=environ.get("PIPELINE_BUCKET", ""),
        feed_bucket=environ.get("BUCKET_NAME", ""),
    )


class TokenError(Exception):
    """``gcloud`` gave no token; the message is the one line to print, and never holds output of the command."""


TOKEN_ARGV = ["gcloud", "config", "config-helper", "--format=json", "--min-expiry=10m", "--quiet"]


class GcloudToken:
    """The access token of the ``gcloud`` login, for the Google clients (#158)."""

    def __init__(self, run):
        self.run = run
        self.failure: TokenError | None = None
        self.on_failure: Callable[[], None] = lambda: None

    def fetch(self) -> tuple[str, datetime]:
        """The token and its expiry, in UTC with no time zone, as ``google-auth`` wants it."""
        if self.failure is None:
            result = gcloud(self.run, TOKEN_ARGV)
            if result.returncode == 127:
                reason = "gcloud not found; install the Google Cloud SDK or add it to PATH"
            elif result.returncode != 0:
                reason = self.no_token(error_line(result.stderr))
            else:
                try:
                    credential = json.loads(result.stdout)["credential"]
                    token = credential["access_token"]
                    expiry = datetime.fromisoformat(credential["token_expiry"]).astimezone(timezone.utc)
                    return token, expiry.replace(tzinfo=None)
                except (ValueError, LookupError, TypeError):
                    reason = self.no_token("unexpected output of gcloud")
            # Raised outside the except block: a chained exception would carry the output.
            self.failure = TokenError(f"linkcast-ctl: {reason}")
            self.on_failure()
        raise self.failure

    @staticmethod
    def no_token(reason: str) -> str:
        return f"gcloud gave no access token; run `gcloud auth login` and try again ({reason})"

    def credentials(self, project: str):
        """One credentials object for every client; the library calls ``fetch`` again near the expiry."""
        from google.oauth2.credentials import Credentials

        token, expiry = self.fetch()
        # The quota project is set here: ``with_quota_project`` would drop the refresh handler.
        return Credentials(
            token,
            expiry=expiry,
            quota_project_id=project,
            refresh_handler=lambda request, scopes=None: self.fetch(),
        )


def build_real_clients(config: Config, credentials=None) -> Clients:
    """The real clients; with no credentials the libraries look for Application Default Credentials."""
    from google.cloud import bigquery, firestore, storage
    from google.cloud.firestore_v1.base_query import FieldFilter

    bq = bigquery.Client(project=config.project, credentials=credentials)

    def query(sql: str, env: str) -> list:
        job_config = bigquery.QueryJobConfig(
            query_parameters=[bigquery.ScalarQueryParameter("env", "STRING", env)]
        )
        return list(bq.query(sql, job_config=job_config).result())

    return Clients(
        storage=storage.Client(project=config.project, credentials=credentials),
        firestore=firestore.Client(project=config.project, credentials=credentials),
        query=query,
        field_filter=FieldFilter,
    )


# --- the public services ---------------------------------------------------------


def services(env: str) -> tuple[str, str]:
    return (f"linkcast-entry-{env}", f"linkcast-feed-{env}")


def gcloud(run, argv):
    """Run gcloud; a missing gcloud is reported like a failed one."""
    try:
        return run(argv, capture_output=True, text=True, check=False)
    except OSError as error:
        return subprocess.CompletedProcess(argv, 127, "", str(error))


def last_line(text: str) -> str:
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    return lines[-1] if lines else "no error message"


def error_line(text: str) -> str:
    """The first ``ERROR`` line of gcloud, or its last line: a lost network is not an expired login."""
    errors = [line.strip() for line in (text or "").splitlines() if line.strip().startswith("ERROR")]
    return errors[0] if errors else last_line(text)


def describe(service: str, config: Config, run) -> tuple[dict | None, str]:
    """The service as ``gcloud run services describe`` gives it (read only).

    Returns ``(description, "")``, or ``(None, reason)`` when it cannot be read.
    """
    argv = [
        "gcloud", "run", "services", "describe", service,
        "--region", config.region,
        "--project", config.project,
        "--format=json",
    ]
    result = gcloud(run, argv)
    if result.returncode != 0:
        return None, last_line(result.stderr)
    try:
        description = json.loads(result.stdout)
    except ValueError:
        return None, "gcloud did not return JSON"
    if not isinstance(description, dict):
        return None, "gcloud did not return a service"
    return description, ""


def ingress_of(description: dict | None) -> str | None:
    if description is None:
        return None
    annotations = (description.get("metadata") or {}).get("annotations") or {}
    value = annotations.get(INGRESS_ANNOTATION)
    return value if isinstance(value, str) else None


def is_open(description: dict | None) -> bool:
    """The one open/closed rule: closed only when the ingress is exactly ``internal``.

    Any other value, a missing one, or a service that could not be read is open.
    """
    return ingress_of(description) != "internal"


def entry_is_open(env: str, config: Config, run) -> bool:
    """True unless the ingress of linkcast-entry-<env> is read as ``internal``."""
    description, _ = describe(f"linkcast-entry-{env}", config, run)
    return is_open(description)


def serving_revisions(description: dict) -> str:
    status = description.get("status") or {}
    serving = [
        f"{entry.get('revisionName') or status.get('latestReadyRevisionName') or '?'} ({entry['percent']}%)"
        for entry in status.get("traffic") or []
        if isinstance(entry, dict) and entry.get("percent")
    ]
    return ", ".join(serving) if serving else "none found"


def status(args, config: Config, run) -> int:
    unreadable = False
    for service in services(args.env):
        description, reason = describe(service, config, run)
        if description is None:
            unreadable = True
            print(f"{service}: open (the ingress could not be read: {reason})")
            continue
        ingress = ingress_of(description) or "not set"
        state = "open" if is_open(description) else "closed"
        print(f"{service}: {state} (ingress {ingress})")
        print(f"  URL: {(description.get('status') or {}).get('url') or 'none'}")
        print(f"  serving: {serving_revisions(description)}")
    return 1 if unreadable else 0


def set_ingress(env: str, ingress: str, config: Config, run) -> int:
    """Set the ingress of both services; a failure on one does not skip the other."""
    failed = []
    for service in services(env):
        argv = [
            "gcloud", "run", "services", "update", service,
            f"--ingress={ingress}",
            "--region", config.region,
            "--project", config.project,
            "--quiet",
        ]
        result = gcloud(run, argv)
        if result.returncode != 0:
            failed.append(service)
            print(
                f"{service}: failed to set the ingress to {ingress} ({last_line(result.stderr)})",
                file=sys.stderr,
            )
        else:
            print(f"{service}: ingress {ingress}")
    if failed:
        print(
            f"Not done for {', '.join(failed)}. Run `linkcast-ctl status --env {env}` to see "
            "where each service is, then run the same command again.",
            file=sys.stderr,
        )
        return 1
    return 0


def stop(args, config: Config, run, ask) -> int:
    env = args.env
    print(f"Stop of {env} in project {config.project} sets the ingress to internal for:")
    for service in services(env):
        print(f"  {service}")
    try:
        answer = ask(f"Type the environment name ({env}) to close the services above: ")
    except EOFError:
        answer = ""
    if answer.strip() != env:
        print("Aborted: nothing changed.")
        return 1
    return set_ingress(env, "internal", config, run)


def start(args, config: Config, run) -> int:
    return set_ingress(args.env, "all", config, run)


# --- the parts -----------------------------------------------------------------


def delete_all(items) -> Callable[[], None]:
    def delete():
        for item in items:
            item.delete()

    return delete


def plan_limits(env: str, config: Config, clients: Clients) -> Plan:
    rows, refs = [], []
    for collection in ("daily_limits", DIGEST_LINKS):
        found = [
            ref
            for ref in clients.firestore.collection(collection).list_documents()
            if ref.id.startswith(f"{env}-")
        ]
        rows.append((f"Firestore documents of {collection}", len(found), [ref.id for ref in found]))
        refs += found
    return Plan("limits", rows, delete_all(refs))


def plan_digest(env: str, config: Config, clients: Clients) -> Plan:
    refs = [
        ref
        for ref in clients.firestore.collection(DIGEST_IMPORTS).list_documents()
        if ref.id.startswith(f"{env}-")
    ]
    names = [ref.id for ref in refs]
    return Plan("digest", [(f"Firestore documents of {DIGEST_IMPORTS}", len(names), names)], delete_all(refs))


def plan_work(env: str, config: Config, clients: Clients) -> Plan:
    prefix = f"{env}/"
    blobs = [
        b
        for b in clients.storage.list_blobs(config.pipeline_bucket, prefix=prefix)
        if b.name.startswith(prefix)
    ]
    names = [b.name for b in blobs]
    what = f"objects under gs://{config.pipeline_bucket}/{prefix}"
    return Plan("work", [(what, len(names), names)], delete_all(blobs))


def plan_episodes(env: str, config: Config, clients: Clients) -> Plan:
    prefix = f"{env}/"
    listed = [b for b in clients.storage.list_blobs(config.feed_bucket, prefix=prefix) if b.name.startswith(prefix)]
    blobs = [b for b in listed if b.name.endswith(".mp3") and b.name.rsplit("/", 1)[-1] != TEST_EPISODE]
    # The transcripts of #188: only the ones directly under <env>/, MP3 or not.
    transcripts = [b for b in listed if b.name.endswith(".vtt") and "/" not in b.name[len(prefix) :]]
    # Only the environment field is read: never the URL, the brief or the text.
    snapshots = list(
        clients.firestore.collection("links")
        .where(filter=clients.field_filter("environment", "==", env))
        .select(["environment"])
        .stream()
    )
    refs = [s.reference for s in snapshots]
    files = [b.name for b in blobs]
    vtt_files = [b.name for b in transcripts]
    ids = [s.id for s in snapshots]

    def delete():
        delete_all(blobs)()  # files first
        delete_all(transcripts)()
        delete_all(refs)()

    return Plan(
        "episodes",
        [
            (f".mp3 episodes under gs://{config.feed_bucket}/{prefix} (not {TEST_EPISODE})", len(files), files),
            (f".vtt transcripts directly under gs://{config.feed_bucket}/{prefix}", len(vtt_files), vtt_files),
            (f"Firestore documents of links with environment {env}", len(ids), ids),
        ],
        delete,
    )


def plan_history(env: str, config: Config, clients: Clients) -> Plan:
    table = f"`{config.project}.linkcast.step_runs`"
    rows = clients.query(f"SELECT COUNT(*) FROM {table} WHERE environment = @env", env)
    count = int(rows[0][0]) if rows else 0

    def delete():
        clients.query(f"DELETE FROM {table} WHERE environment = @env", env)

    what = f"BigQuery rows of {config.project}.linkcast.step_runs with environment {env}"
    return Plan("history", [(what, count, [])], delete)


PLANNERS = {
    "limits": plan_limits,
    "work": plan_work,
    "episodes": plan_episodes,
    "history": plan_history,
    "digest": plan_digest,
}


def print_plan(plan: Plan) -> None:
    print(f"[{plan.part}]")
    for what, count, names in plan.groups:
        print(f"  {what}: {count}")
        for name in names[:SHOWN]:
            print(f"    {name}")
        if len(names) > SHOWN:
            print(f"    ... and {len(names) - SHOWN} more")


def is_streaming_buffer_error(error: Exception) -> bool:
    return "streaming buffer" in str(error).lower()


# --- command line --------------------------------------------------------------


def parse_args(argv):
    parser = argparse.ArgumentParser(
        prog="linkcast-ctl", description="Control one LinkCast environment.", epilog=MAIN_EPILOG
    )
    commands = parser.add_subparsers(dest="command", required=True)
    width = max(len(part) for part in PART_HELP)
    parts_text = "\n".join(
        textwrap.fill(
            text, width=79, initial_indent=f"  {part:<{width}}  ", subsequent_indent=" " * (width + 4)
        )
        for part, text in PART_HELP.items()
    )
    reset = commands.add_parser(
        "reset",
        help="delete the stored data of one environment, by parts",
        description="Delete the stored data of one environment (dev or prod), by parts.\n\nParts:\n" + parts_text,
        epilog=RESET_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    reset.add_argument("part", choices=(*PARTS, "all"), metavar="part", help="one of: " + ", ".join((*PARTS, "all")))
    reset.add_argument("--env", required=True, choices=ENVIRONMENTS, help="the environment to reset")
    reset.add_argument("--dry-run", action="store_true", help="print what would be deleted and stop")
    for name, help_text in (
        ("start", "open the two public services (ingress all)"),
        ("stop", "close the two public services (ingress internal), after a confirmation"),
        ("status", "show whether the two public services are open, their URL and revisions"),
    ):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("--env", required=True, choices=ENVIRONMENTS, help="the environment")
    digest = commands.add_parser(
        "digest",
        help="what the daily digest reader did (digest show)",
        description=(
            "The digest reader is the scheduled job that reads the day's digest page from Notion "
            "and sends its links to the pipeline. It records each day in Firestore "
            "digest_imports/<env>-YYYY-MM-DD."
        ),
    )
    digest_commands = digest.add_subparsers(dest="digest_command", required=True)
    show = digest_commands.add_parser(
        "show",
        help="show the record of one day: the Notion page, how many links were sent, per link its execution or error",
        description=(
            "Show the record of one day of the digest reader: the Notion page it read, how many "
            "links it sent to the pipeline out of the daily cap, and per link the workflow "
            "execution it started or its error. It never prints a URL."
        ),
    )
    show.add_argument("--env", required=True, choices=ENVIRONMENTS, help="the environment")
    show.add_argument("--date", type=date.fromisoformat, help="the day, YYYY-MM-DD (default: today in Rome)")
    watch_command = commands.add_parser(
        "watch",
        help="follow the links of an environment step by step (the stage each one is in)",
        description=(
            "Follow the pipeline in real time: one line at every change of a link in Firestore "
            "(time, link id, status, stage, the step that just finished, the error). Without a link id "
            "it follows every link created after the command started, until Ctrl-C; with a link id it "
            "follows that link and stops when it is processed, failed or rejected. It never prints "
            "a URL, a brief or an article text."
        ),
    )
    watch_command.add_argument("link_id", nargs="?", help="follow only this link (default: every new link)")
    watch_command.add_argument("--env", required=True, choices=ENVIRONMENTS, help="the environment")
    settings = commands.add_parser("settings", help="the run-time settings, stored in Firestore")
    settings_commands = settings.add_subparsers(dest="settings_command", required=True)
    settings_show_command = settings_commands.add_parser("show", help="show the settings and where each value comes from")
    settings_show_command.add_argument("--env", required=True, choices=ENVIRONMENTS, help="the environment")
    set_command = settings_commands.add_parser("set", help="set one setting")
    set_command.add_argument("key")
    set_command.add_argument("value")
    set_command.add_argument("--env", required=True, choices=ENVIRONMENTS, help="the environment")
    set_command.add_argument("--dry-run", action="store_true", help="print what would be written and stop")
    return parser.parse_args(argv)


def today_in_rome() -> date:
    return datetime.now(ROME).date()


def digest_show(args, config: Config, build_clients, today) -> int:
    document = f"{args.env}-{(args.date or today()):%Y-%m-%d}"
    clients = build_clients(config)
    snapshot = clients.firestore.collection(DIGEST_IMPORTS).document(document).get()
    if not snapshot.exists:
        print(f"{DIGEST_IMPORTS}: no record for {document} (the reader did not run that day, or found no page).")
        return 0
    record = snapshot.to_dict()
    items = record.get("items") or []
    started = sum(1 for item in items if item.get("execution"))
    print(f"{DIGEST_IMPORTS}/{document}: page {record.get('page')}, "
          f"started {started} of {record.get('max_items')}")
    # Only the execution id or the error of each item: never its URL.
    for number, item in enumerate(items, 1):
        if item.get("execution"):
            print(f"  item {number}: execution {item['execution']}")
        else:
            print(f"  item {number}: {item.get('error') or 'no outcome'}")
    return 0


FINAL_STATUSES = ("processed", "failed", "rejected")


def link_state(data: dict) -> tuple:
    """What `watch` shows of a link: the status, the stage, the names of the finished steps and the error.

    Never the URL, the brief, an output or the metadata.
    """
    error = data.get("error") or {}
    return (data.get("status"), data.get("stage"), sorted(data.get("outputs") or {}),
            error.get("step"), error.get("reason"))


def watch_line(time: datetime, link_id: str, previous: tuple | None, data: dict) -> str | None:
    """The line for a link that changed, or None when nothing worth showing changed."""
    state = link_state(data)
    if state == previous:
        return None
    outputs, error = state[2], data.get("error") or {}
    line = f"{time:%H:%M:%S} {link_id} {data.get('status') or '-'} {data.get('stage') or '-'}"
    finished = [name for name in outputs if previous is None or name not in previous[2]]
    if finished:
        line += f" done={','.join(finished)}"
    if error:
        line += f" error={error.get('step') or '-'}: {error.get('reason') or '-'}"
    return line


def wait_for_stop(stop: threading.Event) -> None:
    """Wait for the event in short turns, so that Ctrl-C is delivered at once."""
    while not stop.wait(0.5):
        pass


def watch(args, config: Config, build_clients, wait, now, login: GcloudToken | None = None) -> int:
    clients = build_clients(config)
    started = now()
    stop = threading.Event()
    if login:
        # The library would reopen the stream without end.
        login.on_failure = stop.set
    seen: dict[str, tuple] = {}

    def on_snapshot(snapshots, changes, read_time):
        for snapshot in snapshots:
            if not snapshot.exists:
                continue
            data = snapshot.to_dict()
            if data.get("environment") != args.env:
                continue
            line = watch_line(now(), snapshot.id, seen.get(snapshot.id), data)
            if line:
                print(line, flush=True)
                seen[snapshot.id] = link_state(data)
            # The workflow writes the final status first and the error in a second write: wait for it.
            status = data.get("status")
            if args.link_id and (status == "processed" or (status in FINAL_STATUSES and data.get("error"))):
                stop.set()

    links = clients.firestore.collection("links")
    if args.link_id:
        target = links.document(args.link_id)
        print(f"watching {args.env} link {args.link_id} until it is processed, failed or rejected", flush=True)
    else:
        target = links.where(filter=clients.field_filter("created", ">=", started))
        print(f"watching the links created in {args.env} from now on (Ctrl-C to stop)", flush=True)
    listener = target.on_snapshot(on_snapshot)
    try:
        wait(stop)
    except KeyboardInterrupt:
        pass
    finally:
        listener.unsubscribe()
    if login and login.failure:
        print(login.failure, file=sys.stderr)
        return 1
    return 0


def config_default(env: str, config_dir: Path = CONFIG_DIR) -> str:
    """The default of the setting: its line in ``config/<env>.env``, or an empty string."""
    try:
        text = (config_dir / f"{env}.env").read_text(encoding="utf-8")
    except OSError:
        return ""
    match = re.search(rf"^{SETTING_DEFAULT_NAME}=(.*)$", text, flags=re.MULTILINE)
    if not match:
        return ""
    value = match.group(1).strip()
    # The files are plain NAME=value lists; a value may be inside one pair of quotes.
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1]
    return value


def settings_show(args, config: Config, build_clients) -> int:
    snapshot = build_clients(config).firestore.collection(SETTINGS).document(args.env).get()
    stored = (snapshot.to_dict() or {}) if snapshot.exists else {}
    print(f"{SETTINGS}/{args.env} in project {config.project}:")
    value = stored.get(SETTING_KEY)
    if isinstance(value, str) and value:
        print(f"  {SETTING_KEY}: {value} (set)")
    else:
        print(f"  {SETTING_KEY}: {config_default(args.env) or 'none'} (default)")
    return 0


def settings_set(args, config: Config, build_clients) -> int:
    if args.key != SETTING_KEY:
        print(f"linkcast-ctl: unknown setting {args.key!r} (known: {SETTING_KEY})", file=sys.stderr)
        return 2
    if not MODEL_ID.fullmatch(args.value):
        print(f"linkcast-ctl: {args.value!r} is not a valid value of {args.key}", file=sys.stderr)
        return 2
    target = f"{SETTINGS}/{args.env}"
    if args.dry_run:
        print(f"Dry run: would set {args.key} to {args.value} in {target}.")
        return 0
    document = build_clients(config).firestore.collection(SETTINGS).document(args.env)
    document.set({args.key: args.value, "updated": datetime.now(timezone.utc)}, merge=True)
    print(f"{target}: {args.key} set to {args.value}")
    return 0


def reset(args, config: Config, build_clients, run, ask) -> int:
    env = args.env
    parts = ALL_ORDER if args.part == "all" else (args.part,)
    # Only the parts that need the entry closed read its ingress.
    open_entry = any(part in NEEDS_CLOSED_ENTRY for part in parts) and entry_is_open(env, config, run)
    stop_hint = (
        f"linkcast-entry-{env} accepts external traffic (or its ingress could not be read). "
        f"Run `linkcast-ctl stop --env {env}` first."
    )
    if open_entry and not args.dry_run:
        print(f"Refused: {stop_hint}", file=sys.stderr)
        return 1

    clients = build_clients(config)
    plans = [PLANNERS[part](env, config, clients) for part in parts]
    print(f"Reset of {env} in project {config.project} would delete:")
    for plan in plans:
        print_plan(plan)

    if args.dry_run:
        if open_entry:
            print(f"Note: a real run would be refused now: {stop_hint}")
        print("Dry run: nothing deleted.")
        return 0

    try:
        answer = ask(f"Type the environment name ({env}) to delete the items above: ")
    except EOFError:
        answer = ""
    if answer.strip() != env:
        print("Aborted: nothing deleted.")
        return 1

    for plan in plans:
        try:
            plan.delete()
        except Exception as error:  # noqa: BLE001 - every failure stops the reset
            if plan.part == "history" and is_streaming_buffer_error(error):
                print(
                    "history: some rows were written in the last ~30 minutes and are still in "
                    "BigQuery's streaming buffer, which cannot be deleted yet. "
                    "Retry later; re-run this command to finish.",
                    file=sys.stderr,
                )
            else:
                print(
                    f"{plan.part}: failed ({type(error).__name__}: {error}). "
                    "Every part is idempotent: re-run this command to finish.",
                    file=sys.stderr,
                )
            return 1
        print(f"{plan.part}: done")
    return 0


def main(
    argv=None,
    environ=None,
    build_clients=build_real_clients,
    run=subprocess.run,
    ask=input,
    today=today_in_rome,
    wait=wait_for_stop,
    now=lambda: datetime.now(timezone.utc),
) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    variables = os.environ if environ is None else environ
    if variables.get("AGENT_ROLE") and args.env == "prod":
        print("linkcast-ctl: worker sessions never use --env prod", file=sys.stderr)
        return 2
    if args.command in ("digest", "settings", "watch"):
        names = DIGEST_VARIABLES
    else:
        names = SERVICE_VARIABLES if args.command in SERVICE_COMMANDS else VARIABLES
    try:
        config = load_config(variables, names)
    except ConfigError as error:
        print(f"linkcast-ctl: {error}", file=sys.stderr)
        return 2
    if args.command == "start":
        return start(args, config, run)
    if args.command == "stop":
        return stop(args, config, run, ask)
    if args.command == "status":
        return status(args, config, run)

    # The owner's terminal uses the gcloud login; a worker session keeps what the libraries find.
    login = None if variables.get("AGENT_ROLE") else GcloudToken(run)
    try:
        if login:
            # Asked before anything else: a missing login is never reported as something else.
            build_clients = functools.partial(build_clients, credentials=login.credentials(config.project))
        if args.command == "digest":
            return digest_show(args, config, build_clients, today)
        if args.command == "watch":
            return watch(args, config, build_clients, wait, now, login)
        if args.command == "settings":
            runner = settings_show if args.settings_command == "show" else settings_set
            return runner(args, config, build_clients)
        return reset(args, config, build_clients, run, ask)
    except Exception:  # noqa: BLE001 - the libraries wrap a failed renewal in errors of their own
        if login is None or login.failure is None:
            raise
        print(login.failure, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
