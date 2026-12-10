"""The digest reader: the Notion page of the day, its items, and the executions it starts.

Notion is faked with an ``httpx.MockTransport``; the Firestore record and the
start of an execution are faked too. Nothing here reaches the network.
"""

import importlib
import logging
from datetime import date, datetime, timezone

import httpx
import pytest

from linkcast.pipeline.digest_reader import main as reader

TOKEN = "secret-notion-token-value"
VERSION = "2022-06-28"
PARENT = "parent0000000000000000000000000a"
PREFIX = "Digest test —"
WORKFLOW = "projects/p/locations/l/workflows/linkcast-episode-dev"
# 10:00 in Rome on 2026-12-10.
NOW = datetime(2026, 12, 10, 9, 0, tzinfo=timezone.utc)


# --- Notion blocks -------------------------------------------------------------


def text(content, bold=False, href=None):
    return {
        "type": "text",
        "plain_text": content,
        "href": href,
        "text": {"content": content, "link": {"url": href} if href else None},
        "annotations": {"bold": bold},
    }


def item(block_id, rich, has_children=False):
    return {
        "object": "block",
        "id": block_id,
        "type": "numbered_list_item",
        "has_children": has_children,
        "numbered_list_item": {"rich_text": rich},
    }


def paragraph(content):
    return {"object": "block", "id": "p", "type": "paragraph", "has_children": False,
            "paragraph": {"rich_text": [text(content)]}}


def heading(content):
    return {"object": "block", "id": "h", "type": "heading_2", "has_children": False,
            "heading_2": {"rich_text": [text(content)]}}


def child_page(block_id, title, created):
    return {"object": "block", "id": block_id, "type": "child_page", "has_children": True,
            "created_time": created, "child_page": {"title": title}}


def title_line(url, category="[Paper]", title="A title"):
    return [text(category, bold=True), text(" "), text(title, bold=True, href=url)]


def child_item(block_id, url, brief):
    """The format written by the digest routine: the brief is a child paragraph."""
    return item(block_id, title_line(url), has_children=True), [paragraph(brief)]


def inline_item(block_id, url, brief):
    """The format of the imported pages: the brief follows a line break in the same block."""
    return item(block_id, title_line(url) + [text("  \n" + brief)]), None


class FakeNotion:
    """Serves ``GET /v1/blocks/<id>/children`` two results at a time."""

    PAGE = 2

    def __init__(self, blocks, errors=None):
        self.blocks = blocks  # block id -> list of child blocks
        self.errors = errors or {}  # block id -> status code or "timeout"
        self.requests = []

    def __call__(self, request):
        self.requests.append(request)
        block_id = request.url.path.split("/")[3]
        error = self.errors.get(block_id)
        if error == "timeout":
            raise httpx.ReadTimeout("timed out", request=request)
        if error:
            return httpx.Response(error, json={"object": "error"})
        results = self.blocks.get(block_id, [])
        start = int(request.url.params.get("start_cursor") or 0)
        end = start + self.PAGE
        more = end < len(results)
        return httpx.Response(200, json={
            "object": "list",
            "results": results[start:end],
            "has_more": more,
            "next_cursor": str(end) if more else None,
        })


def notion_for(fake):
    return reader.Notion(TOKEN, VERSION, httpx.Client(transport=httpx.MockTransport(fake)))


def digest(items, pages=None):
    """A fake Notion with one digest page of today holding ``items`` (block, children) pairs."""
    blocks = {
        PARENT: pages or [child_page("page-today", f"{PREFIX} 10 December 2026", "2026-12-10T06:46:00.000Z")],
        "page-today": [heading("Intro")] + [block for block, _ in items],
    }
    for block, children in items:
        if children:
            blocks[block["id"]] = children
    return FakeNotion(blocks)


# --- Task 1: reading Notion ---------------------------------------------------


def test_children_follows_the_cursor_and_sends_the_headers():
    fake = FakeNotion({"b": [paragraph(str(n)) for n in range(5)]})
    children = notion_for(fake).children("b")
    assert [c["paragraph"]["rich_text"][0]["plain_text"] for c in children] == ["0", "1", "2", "3", "4"]
    assert len(fake.requests) == 3
    for request in fake.requests:
        assert request.method == "GET"
        assert str(request.url).startswith("https://api.notion.com/v1/blocks/b/children")
        assert request.url.params["page_size"] == "100"
        assert request.headers["Notion-Version"] == VERSION
        assert request.headers["Authorization"] == f"Bearer {TOKEN}"


def test_find_page_takes_today_in_rome():
    pages = [
        child_page("late-utc", f"{PREFIX} 10 December 2026", "2026-12-09T23:30:00.000Z"),
        child_page("tomorrow", f"{PREFIX} 11 December 2026", "2026-12-10T23:30:00.000Z"),
        child_page("other", "Something else", "2026-12-10T08:00:00.000Z"),
        paragraph("not a page"),
    ]
    assert reader.find_page(pages, PREFIX, date(2026, 12, 10)) == ("late-utc", 1)


def test_find_page_with_two_today_takes_the_newest_and_counts_two():
    pages = [
        child_page("first", f"{PREFIX} a", "2026-12-10T06:40:00.000Z"),
        child_page("second", f"{PREFIX} b", "2026-12-10T07:10:00.000Z"),
    ]
    assert reader.find_page(pages, PREFIX, date(2026, 12, 10)) == ("second", 2)


def test_find_page_none_today():
    pages = [child_page("old", f"{PREFIX} a", "2026-12-08T06:40:00.000Z")]
    assert reader.find_page(pages, PREFIX, date(2026, 12, 10)) == (None, 0)


def test_item_brief_as_child_paragraphs():
    block = item("i1", title_line("https://a.example/1"), has_children=True)
    fake = FakeNotion({"page": [block], "i1": [paragraph("First part."), paragraph("Second part.")]})
    assert reader.read_items(notion_for(fake), "page") == [
        reader.Item("https://a.example/1", "First part. Second part.")
    ]


def test_item_brief_after_line_break():
    block, _ = inline_item("i1", "https://a.example/1", "Brief text here.")
    fake = FakeNotion({"page": [block]})
    assert reader.read_items(notion_for(fake), "page") == [
        reader.Item("https://a.example/1", "Brief text here.")
    ]


def test_item_url_is_the_first_href():
    rich = [text("[Tips]", bold=True), text("One", href="https://first.example/"),
            text(" and "), text("two", href="https://second.example/"), text("\nBrief")]
    fake = FakeNotion({"page": [item("i1", rich)]})
    assert reader.read_items(notion_for(fake), "page")[0].url == "https://first.example/"


def test_item_without_link_or_brief():
    fake = FakeNotion({"page": [item("i1", [text("Only a title", bold=True)])]})
    assert reader.read_items(notion_for(fake), "page") == [reader.Item(None, "")]


def test_non_list_blocks_are_ignored():
    block, _ = inline_item("i1", "https://a.example/1", "Brief")
    fake = FakeNotion({"page": [heading("Intro"), paragraph("This digest holds 1 item."), block]})
    assert len(reader.read_items(notion_for(fake), "page")) == 1


@pytest.mark.parametrize(
    "candidate, expected",
    [
        (reader.Item("https://a.example/1?x=1", "Brief"), True),
        (reader.Item("http://a.example", "Brief"), True),
        (reader.Item(None, "Brief"), False),
        (reader.Item("https://a.example/a b", "Brief"), False),
        (reader.Item("ftp://a.example/1", "Brief"), False),
        (reader.Item("https://a.example/1", "   "), False),
    ],
)
def test_valid_follows_the_rule_of_the_entry(candidate, expected):
    assert reader.valid(candidate) is expected


@pytest.mark.parametrize(
    "error, transient",
    [(401, False), (403, False), (404, False), (429, True), (500, True), (503, True), ("timeout", True)],
)
def test_notion_errors_are_typed(error, transient):
    fake = FakeNotion({}, errors={"b": error})
    with pytest.raises(reader.NotionError) as raised:
        notion_for(fake).children("b")
    assert raised.value.transient is transient
    assert raised.value.status == (None if error == "timeout" else error)
