"""The maintainer's control tool for one LinkCast environment.

``python -m linkcast.ctl reset <part> --env dev|prod [--dry-run]``,
``python -m linkcast.ctl start|stop|status --env dev|prod``,
``python -m linkcast.ctl settings show|set ... --env dev|prod``,
``python -m linkcast.ctl user add|limit|remove|reopen ... --env dev|prod``,
``python -m linkcast.ctl welcome publish <file> --env dev|prod [--dry-run]``,
``python -m linkcast.ctl verify --env dev|prod`` (#278, ``linkcast.verify``),
``python -m linkcast.ctl watch --env dev|prod [link_id]`` (follows the links step by step) and
``python -m linkcast.ctl truncated --env dev|prod`` (#6, lists the links possibly truncated).

``reset`` brings one environment back to a clean state, by parts:

- ``limits``: the Firestore documents ``daily_limits/<env>-*`` and ``digest_links/<env>-*``
  (the links the MCP tool of the entry accepted, one per link and day, #200: without
  them a URL could not be sent again after a reset);
- ``work``: every object under ``gs://$PIPELINE_BUCKET/<env>/``;
- ``episodes``: every ``.mp3`` under ``gs://$BUCKET_NAME/<env>/`` except
  ``test-episode.mp3``, every ``.vtt`` transcript (#188) directly under it, with
  or without its MP3, then the Firestore ``links`` with ``environment == <env>``;
- ``history``: the BigQuery rows of ``linkcast.step_runs`` with ``environment = <env>``;
- ``all``: ``episodes``, ``work``, ``history``, ``limits``, in this order.

It prints what it will delete, then asks the maintainer to type the environment
name; ``--dry-run`` prints and stops. ``work``, ``episodes``, ``history`` and
``all`` refuse to delete while the entry function ``linkcast-entry-<env>``
accepts external traffic (a link accepted during the reset would leave its work
files, episode or history rows behind); ``limits`` does not need it closed
(#211). It reads
``PROJECT_ID``, ``REGION``, ``PIPELINE_BUCKET`` and ``BUCKET_NAME`` from the
environment, which ``linkcast-ctl.sh`` fills from ``config/<env>/gcp.env`` of the
``--env`` given. Runbook: ``infra/ctl.md``.

``user add <address> [--service-tokens] [--dry-run]`` creates a user (#260): the
entry of ``users`` with the hashes of a new feed token and a new sending token,
with their welcome episode (``linkcast.welcome``, #267), and prints the feed address and the sending token once. With ``--service-tokens``,
for the maintainer only, it also creates the two service tokens, writes them as new
versions of the secrets ``FEED_TOKEN_SECRET`` and ``API_SECRET_NAME`` (on the
standard input of ``gcloud``, never in an argument) and never prints them. It
refuses an invalid address and a user that exists, and writes the secrets before
the entry, so a run that stops half way can be run again. ``user limit <address>
<number|default>`` sets or removes the ``daily_limit`` of a user. Both are refused
in a worker session, for ``dev`` too: they show tokens and change a cost.
``reset`` leaves ``users`` alone. The welcome episode links to the web page
``linkcast-ui-<env>``, when that service exists; any other error reading it stops
the command. It needs ``BUCKET_NAME`` too, and a template.

Where that page exists, ``user add`` also admits the address to it in IAP
(``roles/iap.httpsResourceAccessor`` on the service, for that address only), after
every check and before the secrets and the user: with no access nothing is
created. ``--dry-run`` names the access and gives none. ``user remove`` removes it.
There, without ``--service-tokens``, it prints the invitation email of
``invitation_it.txt`` (#269) with the address of the page, the feed address and
the sending token, and copies it with ``pbcopy``; the maintainer sends it.

For an active user who cannot open the page yet, ``user add`` only gives the
access, with no email: the tokens cannot be read again. It reads the policy of
the page with ``gcloud`` and never prints it. A revoked user is refused: ``user
reopen`` makes them active.

``user remove <address> --access-only|--all [--dry-run]`` (#263, design #273)
closes the access: it revokes the user, deletes their token hashes and takes the
address out of the role that ``user add`` gives. It shows what it will do and asks
to type the environment (``--access-only``) or the address (``--all``). With
``--all`` it then reads the user's links from Firestore and deletes files, run
history, link documents, counters, texts of the sections and, last, the entry
(``linkcast.removal``). It never waits: a link in progress, or rows that BigQuery
cannot delete yet, stop it, and the same command run again finishes. ``user
reopen <address>`` makes a revoked user active and gives the access back. It
never removes the maintainer.

``welcome publish <file> --env dev|prod [--dry-run]`` writes that template, one per project,
under ``gs://$BUCKET_NAME/welcome/``: the first line of the file is
the title, the rest the text, read with the ``TTS_VOICE`` of
``config/<env>/app.env``. It never prints the text, and is refused in a worker session.
``reset`` never touches ``welcome/``.

The commands that read or write data (``reset``, ``settings``, ``user``,
``watch``, ``verify``) use the ``gcloud`` login in the owner's terminal (``AGENT_ROLE``
empty, #158): a short-lived token from ``gcloud``, kept in memory and never
printed. In a worker session the Google libraries find the impersonated
Application Default Credentials of ``infra/agents-access.md``.

``verify --env dev|prod`` (#278, design #283; ``prod``: #357) proves that the
environment works, with the test user ``TEST_USER``, and removes it
(``linkcast.verify``); it also sends the start and the end of that episode to
Speech-to-Text (#324). It asks nothing, and needs ``PROJECT_ID``, ``REGION``, ``PIPELINE_BUCKET``,
``BUCKET_NAME`` and ``TEST_USER``. It stops when the entry or the feed service is
closed.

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

``settings show`` prints the run-time settings of the environment, the fields
of the Firestore document ``settings/<env>``, each with its value and ``(set)``
when the document holds it or ``(default)`` when the value is the one of
``config/<env>/app.env``. ``settings set <key> <value> [--dry-run]`` writes one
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
from datetime import datetime, timezone
from pathlib import Path
import subprocess
import sys
import threading
from dataclasses import dataclass
from typing import Any, Callable

from linkcast import removal, verify, welcome
from linkcast.pipeline.entry import users

ENVIRONMENTS = ("dev", "prod")
PARTS = ("limits", "work", "episodes", "history")
ALL_ORDER = ("episodes", "work", "history", "limits")
# The parts that need the entry closed: a link accepted during the reset would leave its
# files, episode or history rows behind. The counters do not.
NEEDS_CLOSED_ENTRY = ("work", "episodes", "history")
VARIABLES = ("PROJECT_ID", "REGION", "PIPELINE_BUCKET", "BUCKET_NAME")
SERVICE_VARIABLES = ("PROJECT_ID", "REGION")
SERVICE_COMMANDS = ("start", "stop", "status")
DATA_VARIABLES = ("PROJECT_ID",)
USER_ADD_VARIABLES = ("PROJECT_ID", "REGION", "BUCKET_NAME")
REOPEN_VARIABLES = ("PROJECT_ID", "REGION")
WELCOME_VARIABLES = ("PROJECT_ID", "BUCKET_NAME")
VERIFY_VARIABLES = (*VARIABLES, "TEST_USER")
DIGEST_LINKS = "digest_links"
SETTINGS = "settings"
# The one run-time setting: its name in Firestore, the line of config/<env>/app.env that
# holds its default and the form a valid value has.
SETTING_KEY = "rewrite_model"
SETTING_DEFAULT_NAME = "REWRITE_MODEL"
# The default of the daily limit of a user with none of their own.
LIMIT_NAME = "DAILY_EPISODE_LIMIT"
VOICE_NAME = "TTS_VOICE"
MODEL_ID = re.compile(r"[a-z0-9][a-z0-9.-]{0,63}")
CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"
INGRESS_ANNOTATION = "run.googleapis.com/ingress"
ACCESS_ROLE = "roles/iap.httpsResourceAccessor"
INVITATION = Path(__file__).with_name("invitation_it.txt")
REMOVAL_EMAILS = {
    "access-only": Path(__file__).with_name("removal_access_it.txt"),
    "all": Path(__file__).with_name("removal_all_it.txt"),
}
# Anything with an ``@``: an error text of gcloud may name other people.
ANY_ADDRESS = re.compile(r"""[^\s,;:'"\[\]()<>]+@[^\s,;:'"\[\]()<>]+""")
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
    "all": "every part above, in this order: " + ", ".join(ALL_ORDER),
}

RESET_EPILOG = """\
Safeguards:
  - `work`, `episodes`, `history` and `all` are refused while
    linkcast-entry-<env> accepts external traffic: run
    `linkcast-ctl stop --env <env>` first, and `start` when the reset is done.
    `limits` needs no stop.
  - It prints what it would delete, then asks you to type the environment name.
  - --dry-run prints the list and stops; it works while the entry is open.
  - Every part is idempotent: after a failure, run the same command again.

Needs PROJECT_ID, REGION, PIPELINE_BUCKET and BUCKET_NAME (linkcast-ctl.sh
reads them from config/<env>/gcp.env) and your `gcloud` login (a worker session: its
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
    # The custom domains of the page and of the feed (#298); empty: the address of Cloud Run.
    ui_domain: str = ""
    feed_domain: str = ""


@dataclass
class Clients:
    """The clients the parts use; the tests pass fakes."""

    storage: Any  # list_blobs(bucket, prefix=...) -> blobs with .name and .delete()
    firestore: Any  # collection(name) -> where(filter=...), select(), stream(), list_documents()
    query: Callable[..., list]  # BigQuery: (sql with @env, env, **arrays of strings) -> rows
    field_filter: Callable[[str, str, Any], Any]  # Firestore FieldFilter
    speech: Callable[[], Any] = None  # builds the Cloud Text-to-Speech client, only for `welcome`
    recognition: Callable[[], Any] = None  # builds the HTTP session of Speech-to-Text, only for `verify`


@dataclass
class Plan:
    part: str
    groups: list[tuple[str, int, list[str]]]  # (what, count, names shown)
    delete: Callable[[], None]


class ConfigError(Exception):
    pass


def load_config(environ, env: str, names=VARIABLES) -> Config:
    missing = [name for name in names if not environ.get(name)]
    if missing:
        raise ConfigError(
            f"missing in config/{env}/gcp.env: {', '.join(missing)} (infra/setup.md)"
        )
    return Config(
        project=environ["PROJECT_ID"],
        region=environ.get("REGION", ""),
        pipeline_bucket=environ.get("PIPELINE_BUCKET", ""),
        feed_bucket=environ.get("BUCKET_NAME", ""),
        ui_domain=environ.get("UI_DOMAIN", ""),
        feed_domain=environ.get("FEED_DOMAIN", ""),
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

    def speech():
        from google.cloud import texttospeech

        return texttospeech.TextToSpeechClient(credentials=credentials)

    def recognition():
        import google.auth
        from google.auth.transport.requests import AuthorizedSession

        scopes = ["https://www.googleapis.com/auth/cloud-platform"]
        return AuthorizedSession(credentials or google.auth.default(scopes=scopes)[0])

    def query(sql: str, env: str, **arrays) -> list:
        parameters = [bigquery.ScalarQueryParameter("env", "STRING", env)]
        parameters += [bigquery.ArrayQueryParameter(name, "STRING", values) for name, values in arrays.items()]
        job_config = bigquery.QueryJobConfig(query_parameters=parameters)
        return list(bq.query(sql, job_config=job_config).result())

    return Clients(
        storage=storage.Client(project=config.project, credentials=credentials),
        firestore=firestore.Client(project=config.project, credentials=credentials),
        query=query,
        field_filter=FieldFilter,
        speech=speech,
        recognition=recognition,
    )


# --- the public services ---------------------------------------------------------


def services(env: str) -> tuple[str, str]:
    return (f"linkcast-entry-{env}", f"linkcast-feed-{env}")


def gcloud(run, argv, **options):
    """Run gcloud; a missing gcloud is reported like a failed one."""
    try:
        return run(argv, capture_output=True, text=True, check=False, **options)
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


def verify_command(args, config: Config, build_clients, run, variables, now) -> int:
    """Read the addresses of the two services, then ``linkcast.verify``."""
    address = users.normalize(variables["TEST_USER"])
    if address is None:
        print("linkcast-ctl: TEST_USER is not an address", file=sys.stderr)
        return 2
    urls = []
    for service in services(args.env):
        description, _ = describe(service, config, run)
        url = ((description or {}).get("status") or {}).get("url")
        # The reason gcloud gives could name the project: it is not printed.
        if not url:
            print(f"linkcast-ctl: could not read the address of {service}", file=sys.stderr)
            return 1
        if not is_open(description):
            print(f"linkcast-ctl: {service} is closed: run `linkcast-ctl start --env {args.env}`", file=sys.stderr)
            return 1
        urls.append(url)
    settings = verify.Settings(
        config.project, config.region, config.pipeline_bucket, config.feed_bucket, address, *urls,
        environment=args.env,
    )
    try:
        return verify.Verification(settings, build_clients(config), functools.partial(gcloud, run), now).run()
    except KeyboardInterrupt:
        print("linkcast-ctl: interrupted: the next run removes what is left", file=sys.stderr)
    except Exception as error:  # noqa: BLE001 - its text could hold an address
        print(f"linkcast-ctl: stopped ({type(error).__name__})", file=sys.stderr)
    return 1


class _Parser(argparse.ArgumentParser):
    """Options only in full, so the wrapper and the parser read the same environment."""

    def __init__(self, *args, **kwargs) -> None:
        # The subparsers are of the parser's class, so they get this too.
        kwargs.setdefault("allow_abbrev", False)
        super().__init__(*args, **kwargs)


def parse_args(argv):
    parser = _Parser(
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
    verify_parser = commands.add_parser(
        "verify",
        help="prove that an environment works, with a test user that is removed at the end",
        description=(
            "Create the test user TEST_USER, send one article, check the episode as a podcast app "
            "would, and remove the user and what they produced. One run at a time. Runbook: infra/ctl.md."
        ),
    )
    verify_parser.add_argument("--env", required=True, choices=ENVIRONMENTS, help="the environment")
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
    truncated_command = commands.add_parser(
        "truncated",
        help="list the links whose text is possibly truncated",
        description=(
            "List the links of one environment whose extracted words are under 80% of the words the "
            "page declares: link id, extracted/declared words and URL. Read only. Runbook: infra/ctl.md."
        ),
    )
    truncated_command.add_argument("--env", required=True, choices=ENVIRONMENTS, help="the environment")
    settings = commands.add_parser("settings", help="the run-time settings, stored in Firestore")
    settings_commands = settings.add_subparsers(dest="settings_command", required=True)
    settings_show_command = settings_commands.add_parser("show", help="show the settings and where each value comes from")
    settings_show_command.add_argument("--env", required=True, choices=ENVIRONMENTS, help="the environment")
    set_command = settings_commands.add_parser("set", help="set one setting")
    set_command.add_argument("key")
    set_command.add_argument("value")
    set_command.add_argument("--env", required=True, choices=ENVIRONMENTS, help="the environment")
    set_command.add_argument("--dry-run", action="store_true", help="print what would be written and stop")
    welcome_command = commands.add_parser("welcome", help="the welcome episode of a new user (not for worker sessions)")
    welcome_commands = welcome_command.add_subparsers(dest="welcome_command", required=True)
    publish_command = welcome_commands.add_parser(
        "publish",
        help="make the audio of the welcome episode from a text file and write the template",
        description=(
            "Write the template of the welcome episode, one per project: the first line "
            "of the file is the title, the rest the text. Running it again replaces the template; "
            "the episodes users already have do not change. Runbook: infra/ctl.md."
        ),
    )
    publish_command.add_argument("file", help="a UTF-8 text file")
    publish_command.add_argument("--env", required=True, choices=ENVIRONMENTS, help="the environment")
    publish_command.add_argument("--dry-run", action="store_true", help="check the file and stop")
    user = commands.add_parser(
        "user", help="create, remove or reopen a user, or set their daily limit (not for worker sessions)"
    )
    user_commands = user.add_subparsers(dest="user_command", required=True)
    add_command = user_commands.add_parser(
        "add",
        help="create a user, give them the web page and show their feed address and sending token once",
        description=(
            "Create a user of the environment, admit the address to its web page in IAP, where there "
            "is one, and print the feed address and the sending token once: they cannot be read again. "
            "With a page and without --service-tokens they come in an invitation email, copied to the "
            "clipboard. For an active user who cannot open the page, only give the access. "
            "Runbook: infra/users.md."
        ),
    )
    add_command.add_argument("address", help="the address of the user's Google account")
    add_command.add_argument("--env", required=True, choices=ENVIRONMENTS, help="the environment")
    add_command.add_argument(
        "--service-tokens",
        action="store_true",
        help="for the maintainer only: also create the two service tokens and write them to the two secrets",
    )
    add_command.add_argument("--dry-run", action="store_true", help="check the address and the user, and stop")
    limit_command = user_commands.add_parser("limit", help="set the daily limit of a user, or bring back the default")
    limit_command.add_argument("address", help="the address of the user's Google account")
    limit_command.add_argument("limit", help="a positive number of links a day, or `default`")
    limit_command.add_argument("--env", required=True, choices=ENVIRONMENTS, help="the environment")
    remove_command = user_commands.add_parser(
        "remove",
        help="close the access of a user, or close it and delete what they produced",
        description=(
            "Remove a user from one environment. Both options take the account out of those admitted "
            "to the web page in IAP and revoke the user; --all also deletes their episodes, links, run "
            "history, counters and entry, which cannot be undone. It never waits: when something cannot "
            "be deleted yet it stops, and the same command run again finishes. Runbook: infra/ctl.md."
        ),
    )
    remove_command.add_argument("address", help="the address of the user's Google account")
    remove_command.add_argument("--env", required=True, choices=ENVIRONMENTS, help="the environment")
    option = remove_command.add_mutually_exclusive_group(required=True)
    option.add_argument("--access-only", action="store_true", help="close the access; everything stays stored")
    option.add_argument("--all", action="store_true", help="close the access and delete what the user produced")
    remove_command.add_argument("--dry-run", action="store_true", help="show what would be done and stop")
    reopen_command = user_commands.add_parser(
        "reopen",
        help="make a revoked user active again",
        description=(
            "Give a revoked user the access to the web page back and make them active, with what is "
            "still stored. The old tokens do not work again. Runbook: infra/ctl.md."
        ),
    )
    reopen_command.add_argument("address", help="the address of the user's Google account")
    reopen_command.add_argument("--env", required=True, choices=ENVIRONMENTS, help="the environment")
    return parser.parse_args(argv)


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


def truncated(args, config: Config, build_clients) -> int:
    clients = build_clients(config)
    marked = clients.field_filter("metadata.possibly_truncated", "==", "true")
    query = clients.firestore.collection("links").where(filter=marked)
    # A link id starts with its creation time: the oldest comes first.
    links = sorted(
        (snapshot.id, snapshot.to_dict())
        for snapshot in query.select(["environment", "url", "metadata"]).stream()
    )
    lines = []
    for link_id, data in links:
        if data.get("environment") != args.env:
            continue
        metadata = data.get("metadata") or {}
        words = f"{metadata.get('extracted_words', '?')}/{metadata.get('declared_words', '?')}"
        lines.append(f"{link_id} {words} words {data.get('url', '-')}")
    print(f"links possibly truncated in {args.env}: {len(lines)}", *lines, sep="\n")
    return 0


def config_value(env: str, name: str, config_dir: Path = CONFIG_DIR) -> str:
    """The value of ``name`` in ``config/<env>/app.env``, or an empty string."""
    try:
        text = (config_dir / env / "app.env").read_text(encoding="utf-8")
    except OSError:
        return ""
    match = re.search(rf"^{name}=(.*)$", text, flags=re.MULTILINE)
    if not match:
        return ""
    value = match.group(1).strip()
    # The files are plain NAME=value lists; a value may be inside one pair of quotes.
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1]
    return value


def config_default(env: str, config_dir: Path = CONFIG_DIR) -> str:
    """The default of the setting: its line in ``config/<env>/app.env``, or an empty string."""
    return config_value(env, SETTING_DEFAULT_NAME, config_dir)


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


def add_secret_version(name: str, value: str, config: Config, run) -> str:
    """Write ``value`` as a new version of the secret; returns the reason it failed, or ''.

    The value goes on the standard input of ``gcloud``, never in an argument.
    """
    argv = ["gcloud", "secrets", "versions", "add", name, "--data-file=-", "--project", config.project, "--quiet"]
    try:
        result = run(argv, input=value, capture_output=True, text=True, check=False)
    except OSError as error:
        return str(error)
    return last_line(result.stderr) if result.returncode != 0 else ""


def shown_address(url: str, domain: str) -> str:
    """The address a user sees: the custom domain when there is one (#298)."""
    return f"https://{domain}" if domain else url


def page_address(env: str, config: Config, run) -> tuple[str | None, str]:
    """The address of the web page: empty when its service does not exist, None with the reason when unknown."""
    service = f"linkcast-ui-{env}"
    description, reason = describe(service, config, run)
    if description is None:
        return ("", "") if f"Cannot find service [{service}]" in reason else (None, reason)
    url = (description.get("status") or {}).get("url")
    return (shown_address(url, config.ui_domain), "") if url else (None, "no address")


def admit(address: str, service: str, config: Config, run) -> str:
    """Admit ``address`` to the page in IAP (#267); returns the reason it failed, or ''.

    Safe to repeat. ``--condition=None`` and ``--quiet`` keep ``gcloud`` from asking;
    its output lists the whole policy, so it is never printed.
    """
    argv = [
        "gcloud", "iap", "web", "add-iam-policy-binding",
        "--project", config.project,
        "--region", config.region,
        "--resource-type=cloud-run",
        f"--service={service}",
        f"--member=user:{address}",
        f"--role={ACCESS_ROLE}",
        "--condition=None",
        "--quiet",
    ]
    result = gcloud(run, argv)
    return error_line(result.stderr) if result.returncode != 0 else ""


def redact(text: str) -> str:
    """``text`` with every address hidden."""
    return ANY_ADDRESS.sub("<address>", text)


def page_members(service: str, config: Config, run) -> tuple[list[str] | None, str]:
    """Who the role of the page admits, as written in its policy; None with the reason when unknown.

    The policy lists other people, so it is never printed.
    """
    argv = [
        "gcloud", "iap", "web", "get-iam-policy",
        "--project", config.project,
        "--region", config.region,
        "--resource-type=cloud-run",
        f"--service={service}",
        "--format=json",
        "--quiet",
    ]
    result = gcloud(run, argv)
    if result.returncode != 0:
        return None, redact(error_line(result.stderr))
    try:
        members = [
            str(member)
            for binding in json.loads(result.stdout).get("bindings", [])
            if binding.get("role") == ACCESS_ROLE
            for member in binding.get("members", [])
        ]
    except (ValueError, AttributeError, TypeError):
        return None, "gcloud did not return a policy"
    return members, ""


def has_access(address: str, service: str, config: Config, run) -> tuple[bool | None, str]:
    """Whether the policy of the page admits ``address`` itself; None with the reason when unknown."""
    members, reason = page_members(service, config, run)
    if members is None:
        return None, reason
    return f"user:{address}" in (member.lower() for member in members), ""


def access_of(address: str, members: list[str]) -> tuple[list[str], list[str]]:
    """The members that are ``address``, and the other ways it may get in.

    Google does not say here who is in a group, so any group counts. A way is
    named by its kind, never by its name.
    """
    own = [member for member in members if member.lower() == f"user:{address}"]
    ways = set()
    for member in (member.lower() for member in members):
        if member.startswith(("user:", "serviceaccount:", "deleted:")):
            continue
        if member.startswith("domain:"):
            if member.removeprefix("domain:") == address.rsplit("@", 1)[1]:
                ways.add("a domain")
        elif member in ("allusers", "allauthenticatedusers"):
            ways.add("an entry for everybody")
        else:
            ways.add("a group")
    return own, sorted(ways)


def remove_access(member: str, service: str, config: Config, run) -> str:
    """Take ``member`` out of the one role of the page; returns the reason it failed, or ''.

    ``--all`` removes its bindings with a condition too, and keeps ``gcloud``
    from asking. The output lists the whole policy, so it is never printed.
    """
    argv = [
        "gcloud", "iap", "web", "remove-iam-policy-binding",
        "--project", config.project,
        "--region", config.region,
        "--resource-type=cloud-run",
        f"--service={service}",
        f"--member={member}",
        f"--role={ACCESS_ROLE}",
        "--all",
        "--quiet",
    ]
    result = gcloud(run, argv)
    return redact(error_line(result.stderr)) if result.returncode != 0 else ""


def existing_user(args, address: str, config: Config, run) -> int:
    """A user who is there and active: give the access to the page if it is missing, nothing else (#269)."""
    exists = "a user with this address exists already"
    service = f"linkcast-ui-{args.env}"
    page = ""
    if not args.service_tokens:
        page, reason = page_address(args.env, config, run)
        if page is None:
            print(f"linkcast-ctl: could not read the address of {service} ({reason})", file=sys.stderr)
            return 1
    if not page:
        print(f"linkcast-ctl: {exists}; nothing changed", file=sys.stderr)
        return 1
    admitted, reason = has_access(address, service, config, run)
    if admitted is None:
        print(
            f"linkcast-ctl: {exists}, and who can open {service} could not be read ({reason}); nothing changed",
            file=sys.stderr,
        )
        return 1
    if admitted:
        print(f"A user with this address exists already and can open the page ({service}); nothing changed.")
        return 0
    if args.dry_run:
        print(f"Dry run: {exists}: would give the address access to the page ({service}) and change nothing else.")
        return 0
    reason = admit(address, service, config, run)
    if reason:
        print(
            f"linkcast-ctl: could not give access to {service} ({reason}). Nothing changed: "
            "run the same command again.",
            file=sys.stderr,
        )
        return 1
    print(f"A user with this address exists already. Gave the address access to the page ({service}).")
    print("Nothing else changed. No email: the feed address and the sending token cannot be read again.")
    return 0


def send_email(text: str, run) -> None:
    """Print the email and copy it; the text goes on the standard input of ``pbcopy`` only."""
    print()
    print(text)
    try:
        failed = run(["pbcopy"], input=text, capture_output=True, encoding="utf-8", check=False).returncode != 0
    except OSError:
        failed = True
    if failed:
        print("linkcast-ctl: could not copy the email to the clipboard: copy it from above", file=sys.stderr)
    else:
        print("The email is in the clipboard.")


def welcome_publish(args, config: Config, build_clients) -> int:
    try:
        parsed = welcome.parse(Path(args.file).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as error:
        print(f"linkcast-ctl: could not read the file ({type(error).__name__})", file=sys.stderr)
        return 2
    if parsed is None:
        print("linkcast-ctl: the file needs a title on its first line and a text after it", file=sys.stderr)
        return 2
    voice = config_value(args.env, VOICE_NAME)
    if not voice:
        print(f"linkcast-ctl: {VOICE_NAME} is missing in config/{args.env}/app.env", file=sys.stderr)
        return 2
    target = f"gs://{config.feed_bucket}/{welcome.PREFIX}"
    if args.dry_run:
        print(f"Dry run: would read the file with {voice} and write the template to {target}.")
        return 0
    clients = build_clients(config)
    from linkcast.pipeline.step import StepError

    try:
        seconds = welcome.publish(clients.storage.bucket(config.feed_bucket), clients.speech(), voice, *parsed)
    except (StepError, welcome.NoTemplate) as error:
        print(f"linkcast-ctl: {error}. Run the same command again.", file=sys.stderr)
        return 1
    print(f"Wrote the welcome episode to {target} ({seconds} seconds, voice {voice}).")
    return 0


def user_add(args, config: Config, build_clients, run) -> int:
    env = args.env
    address = users.normalize(args.address)
    if address is None:
        print("linkcast-ctl: that is not an address", file=sys.stderr)
        return 2
    secrets_of = {}
    if args.service_tokens:
        for field, name in (("service_feed_token", "FEED_TOKEN_SECRET"), ("service_sending_token", "API_SECRET_NAME")):
            secrets_of[field] = config_value(env, name)
            if not secrets_of[field]:
                print(f"linkcast-ctl: {name} is missing in config/{env}/app.env", file=sys.stderr)
                return 2
    clients = build_clients(config)
    database = clients.firestore
    exists = "a user with this address exists already; nothing changed"
    found = users.reference(database, env, address).get()
    if found.exists:
        data = found.to_dict()
        if data.get("state") != "active":
            print(
                f"linkcast-ctl: the user with this address is revoked: `linkcast-ctl user reopen <address> "
                f"--env {env}` makes them active again; nothing changed",
                file=sys.stderr,
            )
            return 1
        return existing_user(args, address, config, run)
    service = f"linkcast-feed-{env}"
    description, reason = describe(service, config, run)
    url = ((description or {}).get("status") or {}).get("url")
    if not url:
        print(f"linkcast-ctl: could not read the address of {service} ({reason or 'no address'})", file=sys.stderr)
        return 1
    page, reason = page_address(env, config, run)
    if page is None:
        print(f"linkcast-ctl: could not read the address of linkcast-ui-{env} ({reason})", file=sys.stderr)
        return 1
    bucket = clients.storage.bucket(config.feed_bucket)
    try:
        welcome.template(bucket)
    except welcome.NoTemplate as error:
        print(f"linkcast-ctl: {error}: publish it first with `linkcast-ctl welcome publish <file> --env {env}`", file=sys.stderr)
        return 1
    page_service = f"linkcast-ui-{env}"
    if args.dry_run:
        extra = f", and write new versions of {', '.join(secrets_of.values())}" if secrets_of else ""
        print(f"Dry run: would create a user in users of {env}{extra}.")
        if page:
            print(f"Dry run: would give the address access to the page ({page_service}).")
            if not args.service_tokens:
                print("Dry run: would prepare the invitation email.")
        else:
            print(f"No access to a web page would be given: {env} has none.")
        return 0

    # Read before anything changes: the tokens cannot be read again.
    invitation = INVITATION.read_text(encoding="utf-8") if page and not args.service_tokens else ""

    # Before the secrets and the user: with no access nothing is created, and the command runs again.
    opened = ""
    if page:
        reason = admit(address, page_service, config, run)
        if reason:
            print(
                f"linkcast-ctl: could not give access to {page_service} ({reason}). No user was created: "
                "run the same command again.",
                file=sys.stderr,
            )
            return 1
        opened = " The address can already open the page."

    tokens = {field: users.new_token() for field in ("feed_token", "sending_token", *secrets_of)}
    for field, name in secrets_of.items():
        reason = add_secret_version(name, tokens[field], config, run)
        if reason:
            print(
                f"linkcast-ctl: could not write the secret {name} ({reason}). No user was created: "
                f"run the same command again.{opened}",
                file=sys.stderr,
            )
            return 1
    hashes = {field: users.hash_token(value) for field, value in tokens.items()}
    from google.api_core.exceptions import Conflict  # the real client raises a subclass, AlreadyExists
    try:
        welcome.create_user(database, bucket, env, address, hashes, page, datetime.now(timezone.utc))
    except Exception as error:  # noqa: BLE001 - no entry: the same command runs again
        if isinstance(error, Conflict):
            # With the access given, "nothing changed" would not be true.
            told = f"a user with this address exists already; no user was created.{opened}" if opened else exists
            print(f"linkcast-ctl: {told}", file=sys.stderr)
        else:
            print(
                f"linkcast-ctl: could not create the user ({type(error).__name__}). Run the same command again.{opened}",
                file=sys.stderr,
            )
        return 1
    feed_address = f"{shown_address(url, config.feed_domain)}/feed/{tokens['feed_token']}/feed.xml"
    if invitation:
        print(f"Created a user of {env}: {address}. Send them this email: its values are shown once and cannot be read again.")
        send_email(
            invitation.format(page_address=page, feed_address=feed_address, sending_token=tokens["sending_token"]),
            run,
        )
    else:
        print(f"Created a user of {env}: {address}. These two values are shown once and cannot be read again.")
        print(f"  feed address:  {feed_address}")
        print(f"  sending token: {tokens['sending_token']}")
    if secrets_of:
        print(f"The service tokens are new versions of {', '.join(secrets_of.values())}; they are not shown.")
    if page:
        print(f"The address can open the page ({page_service}).")
    else:
        print(f"No access to a web page was given: {env} has none.")
    return 0


def user_limit(args, config: Config, build_clients) -> int:
    address = users.normalize(args.address)
    if address is None:
        print("linkcast-ctl: that is not an address", file=sys.stderr)
        return 2
    if args.limit != "default" and not re.fullmatch(r"[1-9][0-9]*", args.limit):
        print("linkcast-ctl: the limit is a positive integer or `default`", file=sys.stderr)
        return 2
    document = users.reference(build_clients(config).firestore, args.env, address)
    if not document.get().exists:
        print(f"linkcast-ctl: no user with this address in {args.env}; nothing changed", file=sys.stderr)
        return 1
    from google.cloud.firestore_v1 import DELETE_FIELD

    value = DELETE_FIELD if args.limit == "default" else int(args.limit)
    document.update({"daily_limit": value})
    if args.limit == "default":
        print(f"The limit is now the default: {config_value(args.env, LIMIT_NAME) or 'none'} links a day.")
    else:
        print(f"The limit is now {value} links a day.")
    return 0


def user_remove(args, config: Config, build_clients, run, ask, now, login) -> int:
    """Close the access of a user and, with ``--all``, delete what they produced (#263)."""
    from google.cloud.firestore_v1 import DELETE_FIELD

    env = args.env
    option = "all" if args.all else "access-only"
    address = users.normalize(args.address)
    if address is None:
        print("linkcast-ctl: that is not an address", file=sys.stderr)
        return 2
    clients = build_clients(config)
    user_id = users.user_id(env, address)
    reference = users.reference(clients.firestore, env, address)
    service = f"linkcast-ui-{env}"
    try:
        snapshot = reference.get()
        data = snapshot.to_dict() if snapshot.exists else None
        if data and (data.get("service_feed_token") or data.get("service_sending_token")):
            print("linkcast-ctl: this is the maintainer, who is never removed; nothing changed", file=sys.stderr)
            return 1
        page, reason = page_address(env, config, run)
        own, ways = [], []
        if page:
            members, reason = page_members(service, config, run)
            if members is not None:
                own, ways = access_of(address, members)
        if page is None or (page and members is None):
            print(
                f"linkcast-ctl: could not read who can open {service} ({redact(reason)}); nothing changed",
                file=sys.stderr,
            )
            return 1
        if data is None and not own and not ways:
            print(f"linkcast-ctl: no user and no access with this address in {env}; nothing changed", file=sys.stderr)
            return 1
        never_signed_in = data is None
        totals = []
        if not never_signed_in:
            links = removal.find(clients, env, address)
            totals = removal.counts(clients, config, env, user_id, links)
    except removal.BadId as error:
        print(f"linkcast-ctl: {error} is not the form expected; nothing changed", file=sys.stderr)
        return 1
    except Exception as error:  # noqa: BLE001 - nothing was written yet
        if login is not None and login.failure is not None:
            raise
        print(f"linkcast-ctl: could not read the user ({type(error).__name__}); nothing changed", file=sys.stderr)
        return 1

    print(f"Removal (--{option}) of the user of {env} in project {config.project}:")
    if not page:
        print(f"  access in IAP: {env} has no web page")
    elif own:
        print(f"  access in IAP: the address can open the page ({service})")
    else:
        print(f"  access in IAP: the address is not listed in {service}")
    if ways:
        print(f"  it may also get in through {' and '.join(ways)}, which this command cannot remove")
    if never_signed_in:
        print("  state: no user, the account never signed in: only the access is removed")
    else:
        print(f"  state: {data.get('state')}")
        print("  would be deleted:" if option == "all" else "  stays stored:")
        for what, count in totals:
            print(f"    {what}: {count}")
    if args.dry_run:
        print("Dry run: nothing changed.")
        return 0

    expected = address if option == "all" else env
    asked = "the email address of the user" if option == "all" else f"the environment name ({env})"
    try:
        answer = ask(f"Type {asked} to go on: ").strip()
    except EOFError:
        answer = ""
    if (answer.lower() if option == "all" else answer) != expected:
        print("Aborted: nothing changed.")
        return 1

    done: list[str] = []
    stopped = functools.partial(report_stop, done, option, never_signed_in)
    try:
        if not never_signed_in:
            reference.update({"state": "revoked", "feed_token": DELETE_FIELD, "sending_token": DELETE_FIELD})
            done.append(removal.STEPS[0])
        so_far = "" if never_signed_in else ". The user is revoked and nothing was deleted"

        if page:
            members, reason = page_members(service, config, run)
            if members is None:
                return stopped(f"could not read who can open {service} ({redact(reason)})")
            failure = ""
            for member in access_of(address, members)[0]:
                failure = remove_access(member, service, config, run) or failure
            members, reason = page_members(service, config, run)
            if members is None:
                return stopped(f"could not read who can open {service} ({redact(reason)})")
            own, ways = access_of(address, members)
            if ways:
                return stopped(
                    f"the address may still get in through {' and '.join(ways)}{so_far}",
                    then=f"Remove it from the access of {service} in IAP first, then run the same command again.",
                )
            if own:
                why = redact(failure) if failure else "it is still listed"
                return stopped(f"the access of the address could not be removed ({why}){so_far}")
        done.append(removal.STEPS[1])

        if option == "all" and not never_signed_in:
            later = "Run the same command again later to finish."
            # Read again now that the access is closed.
            links = removal.find(clients, env, address)
            if removal.in_progress(links, now()):
                return stopped("a link of this user is still in progress; nothing was deleted", then=later)
            removal.delete_files(clients, config.feed_bucket, env, links)
            done.append(removal.STEPS[2])
            try:
                removal.delete_history(clients, config.project, env, links)
            except removal.TooRecent:
                return stopped(
                    "rows of the run history written in the last ~30 minutes cannot be deleted yet", then=later
                )
            done.append(removal.STEPS[3])
            removal.delete_links(clients, links)
            done.append(removal.STEPS[4])
            removal.delete_counters(clients, env, user_id)
            done.append(removal.STEPS[5])
            removal.delete_texts(clients, env, user_id)
            done.append(removal.STEPS[6])
            reference.delete()
            done.append(removal.STEPS[7])
    except removal.BadId as error:
        return stopped(f"{error} is not the form expected")
    except KeyboardInterrupt:
        return stopped("interrupted")
    except Exception as error:  # noqa: BLE001 - every failure says what is done and what is left
        code = stopped(f"failed ({type(error).__name__})")
        if login is not None and login.failure is not None:
            raise
        return code

    if option == "all" and not never_signed_in:
        print(f"Deleted: the user, {', '.join(f'{count} {what}' for what, count in totals)}.")
    print(removal.what_stays("never signed in" if never_signed_in else option, bool(page)))
    closed = "Access closed. Nothing was deleted. " if option == "access-only" else ""
    if never_signed_in:
        print("Access removed. No email: the account never signed in.")
    elif not page:
        print(f"{closed}No email: {env} has no web page, so neither text is true.")
    else:
        print(f"{closed}Send this email, if you want to:")
        send_email(REMOVAL_EMAILS[option].read_text(encoding="utf-8"), run)
    return 0


def report_stop(
    done: list[str], option: str, never_signed_in: bool, why: str, then: str = "Run the same command again to finish."
) -> int:
    """Say why a removal stopped, what is done and what is left of its own steps."""
    left = [step for step in removal.steps_of(option, never_signed_in) if step not in done]
    print(
        f"linkcast-ctl: {why}.\n  Done: {', '.join(done) or 'nothing'}.\n  Left: {', '.join(left)}.\n"
        f"{then}",
        file=sys.stderr,
    )
    return 1


def user_reopen(args, config: Config, build_clients, run, login) -> int:
    """Make a revoked user active again, with the access to the page (#263)."""
    env = args.env
    address = users.normalize(args.address)
    if address is None:
        print("linkcast-ctl: that is not an address", file=sys.stderr)
        return 2
    service = f"linkcast-ui-{env}"
    try:
        reference = users.reference(build_clients(config).firestore, env, address)
        snapshot = reference.get()
        data = snapshot.to_dict() if snapshot.exists else None
        if data is None:
            told = f"no user with this address in {env} (after `user remove --all`, `user add` creates a new one)"
        elif data.get("state") == "active":
            told = "this user is active already"
        else:
            told = ""
        if told:
            print(f"linkcast-ctl: {told}; nothing changed", file=sys.stderr)
            return 1
        page, reason = page_address(env, config, run)
        if page is None:
            print(f"linkcast-ctl: could not read the address of {service} ({redact(reason)})", file=sys.stderr)
            return 1
        # The access first: until the user is active, the page still says that it is closed.
        if page:
            reason = admit(address, service, config, run)
            if reason:
                print(
                    f"linkcast-ctl: could not give access to {service} ({redact(reason)}). Nothing else changed: "
                    "run the same command again.",
                    file=sys.stderr,
                )
                return 1
        reference.update({"state": "active"})
    except Exception as error:  # noqa: BLE001 - the same command runs again
        if login is not None and login.failure is not None:
            raise
        print(
            f"linkcast-ctl: could not reopen the user ({type(error).__name__}). Run the same command again.",
            file=sys.stderr,
        )
        return 1
    print(f"The user is active again in {env}, with the links and episodes still stored.")
    if page:
        print(f"The address can open the page ({service}).")
        print('The old tokens do not work: the user must regenerate the feed address and the sending token in "Connections".')
    else:
        print(f"The old tokens do not work, and {env} has no web page to regenerate them.")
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
    wait=wait_for_stop,
    now=lambda: datetime.now(timezone.utc),
) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    variables = os.environ if environ is None else environ
    if variables.get("AGENT_ROLE") and getattr(args, "env", None) == "prod":
        print("linkcast-ctl: worker sessions never use --env prod", file=sys.stderr)
        return 2
    if variables.get("AGENT_ROLE") and args.command == "user":
        print("linkcast-ctl: worker sessions never create, remove or reopen users, nor change limits", file=sys.stderr)
        return 2
    if variables.get("AGENT_ROLE") and args.command == "welcome":
        print("linkcast-ctl: worker sessions never publish the welcome episode", file=sys.stderr)
        return 2
    if args.command == "user":
        names = {"add": USER_ADD_VARIABLES, "remove": USER_ADD_VARIABLES, "reopen": REOPEN_VARIABLES}.get(
            args.user_command, DATA_VARIABLES
        )
    elif args.command == "welcome":
        names = WELCOME_VARIABLES
    elif args.command == "verify":
        names = VERIFY_VARIABLES
    elif args.command in ("settings", "watch", "truncated"):
        names = DATA_VARIABLES
    else:
        names = SERVICE_VARIABLES if args.command in SERVICE_COMMANDS else VARIABLES
    try:
        config = load_config(variables, args.env, names)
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
        if args.command == "verify":
            return verify_command(args, config, build_clients, run, variables, now)
        if args.command == "watch":
            return watch(args, config, build_clients, wait, now, login)
        if args.command == "truncated":
            return truncated(args, config, build_clients)
        if args.command == "settings":
            runner = settings_show if args.settings_command == "show" else settings_set
            return runner(args, config, build_clients)
        if args.command == "welcome":
            return welcome_publish(args, config, build_clients)
        if args.command == "user":
            if args.user_command == "add":
                return user_add(args, config, build_clients, run)
            if args.user_command == "remove":
                return user_remove(args, config, build_clients, run, ask, now, login)
            if args.user_command == "reopen":
                return user_reopen(args, config, build_clients, run, login)
            return user_limit(args, config, build_clients)
        return reset(args, config, build_clients, run, ask)
    except Exception:  # noqa: BLE001 - the libraries wrap a failed renewal in errors of their own
        if login is None or login.failure is None:
            raise
        print(login.failure, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
