"""``linkcast-digest-reader-<env>``: reads the digest page of the day from Notion and starts the workflow.

Cloud Scheduler calls this private function once a day (issue #151). It lists
the children of the parent page ``DIGEST_PARENT_PAGE_ID`` and takes the newest
child page created today in Europe/Rome whose title starts with
``DIGEST_TITLE_PREFIX``. For each numbered item of that page (the first link
and the brief) it starts one execution of the workflow ``WORKFLOW`` with
``{"url", "brief"}``, as the entry does, but does not call the entry and does
not use its daily counter: the reader is private, and its own cap is
``DIGEST_MAX_ITEMS`` executions per environment and day.

The record ``digest_imports/<environment>-<YYYY-MM-DD>`` keeps the page id and,
per item, the URL and the execution id or the error (never the brief). It is
saved after every start, so a second run on the same day starts only the items
that have no execution id, and never more than the cap in all.

Answers: ``200`` with the counts (no page today included); ``503`` when Notion
answers ``429`` or ``5xx``, times out, or the record cannot be read, so the
run can be repeated by hand; ``500`` for a Notion ``401``/``403``/``404``,
logged as a configuration error. The function refuses to start without
``ENVIRONMENT``, ``WORKFLOW``, ``NOTION_TOKEN``, ``DIGEST_PARENT_PAGE_ID``,
``DIGEST_TITLE_PREFIX``, ``DIGEST_MAX_ITEMS`` and ``NOTION_VERSION``. Never
logged: the token, the briefs, the URLs and the text of any page.
"""

import json
import logging
import os
import re
from dataclasses import dataclass
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import functions_framework
import httpx

URL = re.compile(r"https?://[^\s/]+\S*")
ROME = ZoneInfo("Europe/Rome")
NOTION_API = "https://api.notion.com/v1"
NOTION_TIMEOUT_SECONDS = 20
ENVIRONMENTS = ("dev", "prod")
IMPORTS = "digest_imports"
INVALID = "invalid item"
OVER_CAP = "not sent: digest limit"

# Without a handler Python drops every line under WARNING, and the INFO lines
# (page id, execution ids, the summary) are what the runbook checks. httpx logs
# every request at INFO: keep it quiet.
logging.basicConfig(level=logging.INFO)
logging.getLogger().setLevel(logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)


class NotionError(Exception):
    """A failed call to Notion; ``status`` is None for a timeout or no connection."""

    def __init__(self, status: int | None):
        super().__init__(f"notion answered {status}" if status else "notion did not answer")
        self.status = status
        self.transient = status is None or status == 429 or status >= 500


class Notion:
    """A read-only client of the Notion API: the children of a block, every page of them."""

    def __init__(self, token: str, version: str, client: httpx.Client):
        self.client = client
        self.headers = {"Authorization": f"Bearer {token}", "Notion-Version": version}

    def children(self, block_id: str) -> list[dict]:
        results, cursor = [], None
        while True:
            params = {"page_size": "100"}
            if cursor:
                params["start_cursor"] = cursor
            try:
                response = self.client.get(
                    f"{NOTION_API}/blocks/{block_id}/children",
                    params=params,
                    headers=self.headers,
                    timeout=NOTION_TIMEOUT_SECONDS,
                )
            except httpx.TransportError as error:
                raise NotionError(None) from error
            if response.status_code != 200:
                raise NotionError(response.status_code)
            try:
                body = response.json()
            except ValueError as error:  # a proxy or error page: try again later
                raise NotionError(None) from error
            results.extend(body.get("results") or [])
            cursor = body.get("next_cursor")
            if not body.get("has_more") or not cursor:
                return results


def created_day(block: dict) -> date:
    created = datetime.fromisoformat(block["created_time"].replace("Z", "+00:00"))
    return created.astimezone(ROME).date()


def find_page(children: list[dict], prefix: str, today: date) -> tuple[str | None, int]:
    """The newest child page of today (in Rome) whose title starts with ``prefix``, and how many there are."""
    pages = [
        block
        for block in children
        if block.get("type") == "child_page"
        and (block.get("child_page") or {}).get("title", "").startswith(prefix)
        and created_day(block) == today
    ]
    if not pages:
        return None, 0
    newest = max(pages, key=lambda block: block["created_time"])
    return newest["id"], len(pages)


@dataclass
class Item:
    url: str | None
    brief: str


def plain(rich_text: list[dict]) -> str:
    return "".join(part.get("plain_text", "") for part in rich_text)


def read_items(notion: Notion, page_id: str) -> list[Item]:
    """The numbered items of the page, in order: the first link and the brief of each.

    The brief is the text of the child paragraphs (format of the digest
    routine) or, without them, the text after the first line break of the item
    (format of the imported pages). The category and the title come before it.
    """
    items = []
    for block in notion.children(page_id):
        if block.get("type") != "numbered_list_item":
            continue
        rich = block["numbered_list_item"].get("rich_text") or []
        url = next((part["href"] for part in rich if part.get("href")), None)
        brief = ""
        if block.get("has_children"):
            paragraphs = [
                plain(child["paragraph"].get("rich_text") or []).strip()
                for child in notion.children(block["id"])
                if child.get("type") == "paragraph"
            ]
            brief = " ".join(text for text in paragraphs if text)
        if not brief:
            line = plain(rich)
            brief = line.split("\n", 1)[1].strip() if "\n" in line else ""
        items.append(Item(url, brief))
    return items


def valid(item: Item) -> bool:
    """The rule of the entry: an http or https URL without spaces, and a brief."""
    return isinstance(item.url, str) and bool(URL.fullmatch(item.url)) and bool(item.brief.strip())


# --- settings, record, executions ----------------------------------------------


@dataclass
class Settings:
    environment: str
    workflow: str
    token: str
    parent: str
    prefix: str
    max_items: int
    version: str


def settings(environ) -> Settings:
    """The settings of the function; raises RuntimeError naming a missing or invalid variable."""
    names = ("ENVIRONMENT", "WORKFLOW", "NOTION_TOKEN", "DIGEST_PARENT_PAGE_ID",
             "DIGEST_TITLE_PREFIX", "DIGEST_MAX_ITEMS", "NOTION_VERSION")
    for name in names:
        if not environ.get(name, "").strip():
            raise RuntimeError(f"{name} must be set")
    if environ["ENVIRONMENT"] not in ENVIRONMENTS:
        raise RuntimeError("ENVIRONMENT must be dev or prod")
    if not re.fullmatch(r"[1-9][0-9]*", environ["DIGEST_MAX_ITEMS"]):
        raise RuntimeError("DIGEST_MAX_ITEMS must be a positive integer")
    return Settings(
        environment=environ["ENVIRONMENT"],
        workflow=environ["WORKFLOW"],
        token=environ["NOTION_TOKEN"],
        parent=environ["DIGEST_PARENT_PAGE_ID"],
        prefix=environ["DIGEST_TITLE_PREFIX"],
        max_items=int(environ["DIGEST_MAX_ITEMS"]),
        version=environ["NOTION_VERSION"],
    )


SETTINGS = settings(os.environ)


def record_id(environment: str, now: datetime) -> str:
    """The id of the record of the day: the environment and the day in Rome."""
    return f"{environment}-{now.astimezone(ROME):%Y-%m-%d}"


def load_record(document: str) -> dict | None:
    from google.cloud import firestore

    snapshot = firestore.Client().collection(IMPORTS).document(document).get()
    return snapshot.to_dict() if snapshot.exists else None


def save_record(document: str, record: dict) -> None:
    from google.cloud import firestore

    firestore.Client().collection(IMPORTS).document(document).set(record)


def start_execution(workflow: str, argument: dict) -> str:
    """Start one execution and return its id (the same call as the entry)."""
    from google.cloud.workflows import executions_v1

    execution = executions_v1.ExecutionsClient().create_execution(
        parent=workflow, execution={"argument": json.dumps(argument)}
    )
    return execution.name.rsplit("/", 1)[-1]


# --- the run -------------------------------------------------------------------


def run(settings: Settings, notion: Notion, now: datetime) -> tuple[dict, int]:
    document = record_id(settings.environment, now)
    today = now.astimezone(ROME).date()
    try:
        record = load_record(document)
    except Exception as error:  # the run can be repeated by hand
        logging.error("could not read the import record %s: %s", document, type(error).__name__)
        return {"error": "could not read the import record"}, 503
    try:
        page, pages = find_page(notion.children(settings.parent), settings.prefix, today)
        if page is None:
            logging.info("no digest page for %s: nothing started", today)
            return {"page": None, "found": 0, "started": 0, "skipped": 0,
                    "not_sent": 0, "failed": 0, "already": 0}, 200
        if pages > 1:
            logging.warning("%d digest pages for %s: reading the newest, %s", pages, today, page)
        items = read_items(notion, page)
    except NotionError as error:
        if error.transient:
            logging.error("notion is not available (%s): nothing started", error.status or "timeout")
            return {"error": "notion is not available"}, 503
        logging.error("notion configuration error: status %s; check the token and the sharing", error.status)
        return {"error": "notion configuration error"}, 500

    # Items are matched across runs by URL; one without a URL by its position.
    entries = {entry.get("url") or f"#{n}": entry for n, entry in enumerate((record or {}).get("items", []), 1)}
    record = {"page": page, "max_items": settings.max_items, "items": []}
    done = {key for key, entry in entries.items() if entry.get("execution")}
    counts = {"found": len(items), "started": 0, "skipped": 0, "not_sent": 0, "failed": 0, "already": 0}

    def save() -> None:
        record["items"] = list(entries.values())
        record["updated"] = datetime.now(timezone.utc)
        save_record(document, record)

    for n, item in enumerate(items, 1):
        key = item.url or f"#{n}"
        if key in done:
            counts["already"] += 1
            continue
        if not valid(item):
            counts["skipped"] += 1
            entries[key] = {"url": item.url, "error": INVALID}
            logging.warning("item %d of %s skipped: invalid", n, page)
            continue
        if len(done) >= settings.max_items:
            counts["not_sent"] += 1
            entries[key] = {"url": item.url, "error": OVER_CAP}
            continue
        try:
            execution = start_execution(settings.workflow, {"url": item.url, "brief": item.brief})
        except Exception as error:  # the next items go on; a rerun retries this one
            counts["failed"] += 1
            entries[key] = {"url": item.url, "error": f"not started: {type(error).__name__}"}
            logging.error("item %d of %s not started: %s", n, page, type(error).__name__)
            continue
        done.add(key)
        counts["started"] += 1
        entries[key] = {"url": item.url, "execution": execution}
        logging.info("item %d of %s started: execution %s", n, page, execution)
        save()
    save()
    if counts["not_sent"]:
        logging.warning("%d items of %s not sent: digest limit of %d reached",
                        counts["not_sent"], page, settings.max_items)
    logging.info(
        "digest %s: found %d, started %d, skipped %d, not sent %d, failed %d, already started %d",
        page, *counts.values(),
    )
    return {"page": page, **counts}, 200


@functions_framework.http
def digest_reader(request):
    with httpx.Client() as client:
        notion = Notion(SETTINGS.token, SETTINGS.version, client)
        return run(SETTINGS, notion, datetime.now(timezone.utc))
