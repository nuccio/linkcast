"""The maintainer's control tool: ``python -m linkcast.ctl reset <part> --env dev|prod``.

``reset`` brings one environment back to a clean state, by parts:

- ``limits``: the Firestore documents ``daily_limits/<env>-*``;
- ``work``: every object under ``gs://$PIPELINE_BUCKET/<env>/``;
- ``episodes``: every ``.mp3`` under ``gs://$BUCKET_NAME/<env>/`` except
  ``test-episode.mp3``, then the Firestore ``links`` with ``environment == <env>``;
- ``history``: the BigQuery rows of ``linkcast.step_runs`` with ``environment = <env>``;
- ``all``: ``episodes``, ``work``, ``history``, ``limits``, in this order.

It prints what it will delete, then asks the maintainer to type the environment
name; ``--dry-run`` prints and stops. It refuses to delete while the entry
function ``linkcast-entry-<env>`` accepts external traffic. It reads
``PROJECT_ID``, ``REGION``, ``PIPELINE_BUCKET`` and ``BUCKET_NAME`` from the
environment and uses Application Default Credentials. Runbook: ``infra/ctl.md``.

The Google client libraries are imported only when the real clients are built,
so the tests run with fakes and without the ``ctl`` dependency group. It never
prints the fields of a document, so never the text of an article.
"""

import argparse
import os
import subprocess
import sys
from dataclasses import dataclass
from typing import Any, Callable

ENVIRONMENTS = ("dev", "prod")
PARTS = ("limits", "work", "episodes", "history")
ALL_ORDER = ("episodes", "work", "history", "limits")
VARIABLES = ("PROJECT_ID", "REGION", "PIPELINE_BUCKET", "BUCKET_NAME")
TEST_EPISODE = "test-episode.mp3"
SHOWN = 20
INGRESS_FORMAT = 'value(metadata.annotations."run.googleapis.com/ingress")'


@dataclass
class Config:
    project: str
    region: str
    pipeline_bucket: str
    feed_bucket: str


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


def load_config(environ) -> Config:
    missing = [name for name in VARIABLES if not environ.get(name)]
    if missing:
        raise ConfigError(
            f"missing environment variables: {', '.join(missing)} (run `source setup.sh` first)"
        )
    return Config(
        project=environ["PROJECT_ID"],
        region=environ["REGION"],
        pipeline_bucket=environ["PIPELINE_BUCKET"],
        feed_bucket=environ["BUCKET_NAME"],
    )


def build_real_clients(config: Config) -> Clients:
    """The real clients, with Application Default Credentials."""
    from google.cloud import bigquery, firestore, storage
    from google.cloud.firestore_v1.base_query import FieldFilter

    bq = bigquery.Client(project=config.project)

    def query(sql: str, env: str) -> list:
        job_config = bigquery.QueryJobConfig(
            query_parameters=[bigquery.ScalarQueryParameter("env", "STRING", env)]
        )
        return list(bq.query(sql, job_config=job_config).result())

    return Clients(
        storage=storage.Client(project=config.project),
        firestore=firestore.Client(project=config.project),
        query=query,
        field_filter=FieldFilter,
    )


def entry_is_open(env: str, config: Config, run) -> bool:
    """True unless the ingress of linkcast-entry-<env> is read as ``internal``."""
    argv = [
        "gcloud", "run", "services", "describe", f"linkcast-entry-{env}",
        "--region", config.region,
        "--project", config.project,
        f"--format={INGRESS_FORMAT}",
    ]
    try:
        result = run(argv, capture_output=True, text=True, check=False)
    except OSError:
        return True
    return result.returncode != 0 or result.stdout.strip() != "internal"


# --- the parts -----------------------------------------------------------------


def delete_all(items) -> Callable[[], None]:
    def delete():
        for item in items:
            item.delete()

    return delete


def plan_limits(env: str, config: Config, clients: Clients) -> Plan:
    refs = [
        ref
        for ref in clients.firestore.collection("daily_limits").list_documents()
        if ref.id.startswith(f"{env}-")
    ]
    names = [ref.id for ref in refs]
    return Plan("limits", [("Firestore documents of daily_limits", len(names), names)], delete_all(refs))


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
    blobs = [
        b
        for b in clients.storage.list_blobs(config.feed_bucket, prefix=prefix)
        if b.name.startswith(prefix)
        and b.name.endswith(".mp3")
        and b.name.rsplit("/", 1)[-1] != TEST_EPISODE
    ]
    # Only the environment field is read: never the URL, the brief or the text.
    snapshots = list(
        clients.firestore.collection("links")
        .where(filter=clients.field_filter("environment", "==", env))
        .select(["environment"])
        .stream()
    )
    refs = [s.reference for s in snapshots]
    files = [b.name for b in blobs]
    ids = [s.id for s in snapshots]

    def delete():
        delete_all(blobs)()  # files first
        delete_all(refs)()

    return Plan(
        "episodes",
        [
            (f".mp3 episodes under gs://{config.feed_bucket}/{prefix} (not {TEST_EPISODE})", len(files), files),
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


def parse_args(argv):
    parser = argparse.ArgumentParser(prog="linkcast-ctl", description="Control one LinkCast environment.")
    commands = parser.add_subparsers(dest="command", required=True)
    reset = commands.add_parser("reset", help="delete the stored data of one environment, by parts")
    reset.add_argument("part", choices=(*PARTS, "all"))
    reset.add_argument("--env", required=True, choices=ENVIRONMENTS)
    reset.add_argument("--dry-run", action="store_true", help="print what would be deleted and stop")
    return parser.parse_args(argv)


def reset(args, config: Config, build_clients, run, ask) -> int:
    env = args.env
    open_entry = entry_is_open(env, config, run)
    stop_hint = (
        f"linkcast-entry-{env} accepts external traffic (or its ingress could not be read). "
        f"Run `linkcast-ctl stop --env {env}` first."
    )
    if open_entry and not args.dry_run:
        print(f"Refused: {stop_hint}", file=sys.stderr)
        return 1

    parts = ALL_ORDER if args.part == "all" else (args.part,)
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


def main(argv=None, environ=None, build_clients=build_real_clients, run=subprocess.run, ask=input) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    try:
        config = load_config(os.environ if environ is None else environ)
    except ConfigError as error:
        print(f"linkcast-ctl: {error}", file=sys.stderr)
        return 2
    return reset(args, config, build_clients, run, ask)


if __name__ == "__main__":
    sys.exit(main())
