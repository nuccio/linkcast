"""``linkcast-digest-reader-<env>``: reads the digest page of the day from Notion and starts the workflow.

Notion part: the children of the parent page, the digest page of the day and
its numbered items.
"""

import re
from dataclasses import dataclass
from datetime import date, datetime
from zoneinfo import ZoneInfo

import httpx

URL = re.compile(r"https?://[^\s/]+\S*")
ROME = ZoneInfo("Europe/Rome")
NOTION_API = "https://api.notion.com/v1"
NOTION_TIMEOUT_SECONDS = 20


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
            body = response.json()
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
