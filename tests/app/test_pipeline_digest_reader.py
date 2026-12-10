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


# --- Task 2: the executions, once, within the cap -------------------------------


def settings(max_items=5):
    return reader.Settings(
        environment="dev", workflow=WORKFLOW, token=TOKEN, parent=PARENT,
        prefix=PREFIX, max_items=max_items, version=VERSION,
    )


@pytest.fixture
def store(monkeypatch):
    """The Firestore records, faked: document id -> record."""
    records = {}

    def load(document):
        return records.get(document)

    def save(document, record):
        records[document] = {**record, "items": [dict(i) for i in record["items"]]}

    monkeypatch.setattr(reader, "load_record", load)
    monkeypatch.setattr(reader, "save_record", save)
    return records


@pytest.fixture
def started(monkeypatch):
    """The executions started, faked: URLs in ``failing`` raise."""
    calls = []
    failing = set()

    def fake(workflow, argument):
        if argument["url"] in failing:
            raise RuntimeError("workflows unavailable")
        calls.append((workflow, argument))
        return f"exec-{len(calls)}"

    monkeypatch.setattr(reader, "start_execution", fake)
    fake.calls, fake.failing = calls, failing
    return fake


def items(count, start=1, form=child_item):
    return [form(f"i{n}", f"https://a.example/{n}", f"Brief number {n}.") for n in range(start, start + count)]


def run(fake, max_items=5, now=NOW):
    return reader.run(settings(max_items), notion_for(fake), now)


def summary(found=0, started=0, skipped=0, not_sent=0, failed=0, already=0, page="page-today"):
    return {"page": page, "found": found, "started": started, "skipped": skipped,
            "not_sent": not_sent, "failed": failed, "already": already}


def test_starts_one_execution_per_item_with_url_and_brief(store, started):
    body, status = run(digest(items(2) + items(1, start=3, form=inline_item)))
    assert (body, status) == (summary(found=3, started=3), 200)
    assert started.calls == [
        (WORKFLOW, {"url": f"https://a.example/{n}", "brief": f"Brief number {n}."}) for n in (1, 2, 3)
    ]
    record = store["dev-2026-12-10"]
    assert record["page"] == "page-today" and record["max_items"] == 5
    assert [i["execution"] for i in record["items"]] == ["exec-1", "exec-2", "exec-3"]


def test_no_page_today_starts_nothing_and_answers_200(store, started, caplog):
    caplog.set_level(logging.INFO)
    fake = digest([], pages=[child_page("old", f"{PREFIX} old", "2026-12-09T06:46:00.000Z")])
    assert run(fake) == (summary(page=None), 200)
    assert started.calls == [] and store == {}
    assert "no digest page" in caplog.text


def test_two_pages_today_logs_a_warning_and_reads_the_newest(store, started, caplog):
    fake = digest(items(1), pages=[
        child_page("page-early", f"{PREFIX} early", "2026-12-10T06:00:00.000Z"),
        child_page("page-today", f"{PREFIX} late", "2026-12-10T06:46:00.000Z"),
    ])
    assert run(fake)[0]["page"] == "page-today"
    assert any(r.levelno == logging.WARNING and "2 digest pages" in r.getMessage() for r in caplog.records)


def test_invalid_item_is_skipped_and_recorded(store, started):
    bad = (item("bad", [text("No link", bold=True), text("\nBrief")]), None)
    body, status = run(digest(items(1) + [bad] + items(1, start=2)))
    assert (body, status) == (summary(found=3, started=2, skipped=1), 200)
    assert {"url": None, "error": "invalid item"} in store["dev-2026-12-10"]["items"]


def test_cap_is_per_day(store, started):
    body, _ = run(digest(items(7)))
    assert body == summary(found=7, started=5, not_sent=2)
    errors = [i.get("error") for i in store["dev-2026-12-10"]["items"]]
    assert errors.count("not sent: digest limit") == 2


def test_rerun_after_partial_run_starts_only_the_missing(store, started):
    started.failing.update({"https://a.example/3", "https://a.example/4"})
    assert run(digest(items(4)))[0] == summary(found=4, started=2, failed=2)
    started.failing.clear()
    assert run(digest(items(4)))[0] == summary(found=4, started=2, already=2)
    assert [c[1]["url"] for c in started.calls] == [f"https://a.example/{n}" for n in (1, 2, 3, 4)]


def test_rerun_on_a_capped_day_starts_only_up_to_the_cap(store, started):
    run(digest(items(3)))
    body, _ = run(digest(items(6)))
    assert body == summary(found=6, started=2, not_sent=1, already=3)
    assert len(started.calls) == 5


def test_rerun_after_full_run_starts_nothing(store, started):
    run(digest(items(3)))
    assert run(digest(items(3)))[0] == summary(found=3, already=3)
    assert len(started.calls) == 3


def test_failed_start_is_recorded_and_the_next_items_go_on(store, started):
    started.failing.add("https://a.example/1")
    body, status = run(digest(items(3)))
    assert (body, status) == (summary(found=3, started=2, failed=1), 200)
    first = store["dev-2026-12-10"]["items"][0]
    assert first == {"url": "https://a.example/1", "error": "not started: RuntimeError"}


def test_notion_401_is_a_configuration_error(store, started, caplog):
    fake = FakeNotion({}, errors={PARENT: 401})
    assert run(fake) == ({"error": "notion configuration error"}, 500)
    assert started.calls == []
    assert "configuration error" in caplog.text and "401" in caplog.text


@pytest.mark.parametrize("error", [503, 429, "timeout"])
def test_notion_unavailable_answers_503(store, started, error):
    fake = digest(items(2))
    fake.errors["page-today"] = error
    assert run(fake) == ({"error": "notion is not available"}, 503)
    assert started.calls == []


def test_firestore_failure_answers_503_and_starts_nothing(monkeypatch, started):
    def broken(document):
        raise RuntimeError("firestore unavailable")

    monkeypatch.setattr(reader, "load_record", broken)
    assert run(digest(items(2))) == ({"error": "could not read the import record"}, 503)
    assert started.calls == []


def test_record_is_saved_after_each_start(store, started, monkeypatch):
    saves = []
    save = reader.save_record
    monkeypatch.setattr(reader, "save_record", lambda d, r: (saves.append(len(r["items"])), save(d, r)))
    run(digest(items(3)))
    assert saves[:3] == [1, 2, 3]


def test_record_holds_no_brief(store, started):
    run(digest(items(2)))
    assert "Brief number" not in repr(store)


def test_logs_hold_no_token_no_brief_no_url(store, started, caplog):
    caplog.set_level(logging.DEBUG)
    started.failing.add("https://a.example/2")
    run(digest(items(3)))
    run(FakeNotion({}, errors={PARENT: 401}))
    assert TOKEN not in caplog.text
    assert "Brief number" not in caplog.text
    assert "a.example" not in caplog.text
    assert "page-today" in caplog.text and "exec-1" in caplog.text


ENVIRON = {
    "ENVIRONMENT": "dev", "WORKFLOW": WORKFLOW, "NOTION_TOKEN": TOKEN,
    "DIGEST_PARENT_PAGE_ID": PARENT, "DIGEST_TITLE_PREFIX": PREFIX,
    "DIGEST_MAX_ITEMS": "5", "NOTION_VERSION": VERSION,
}


def test_settings_read_every_variable():
    assert reader.settings(ENVIRON) == settings()


@pytest.mark.parametrize("name", sorted(ENVIRON))
def test_settings_refuse_each_missing_variable_without_its_value(name):
    environ = {k: v for k, v in ENVIRON.items() if k != name}
    with pytest.raises(RuntimeError) as raised:
        reader.settings(environ)
    assert name in str(raised.value) and TOKEN not in str(raised.value)


@pytest.mark.parametrize("value", ["0", "-1", "five", "", "05"])
def test_max_items_must_be_a_positive_integer(value):
    with pytest.raises(RuntimeError):
        reader.settings({**ENVIRON, "DIGEST_MAX_ITEMS": value})


def test_environment_must_be_dev_or_prod():
    with pytest.raises(RuntimeError):
        reader.settings({**ENVIRON, "ENVIRONMENT": "test"})


def test_the_function_refuses_to_start_without_the_token(monkeypatch):
    monkeypatch.delenv("NOTION_TOKEN")
    try:
        with pytest.raises(RuntimeError):
            importlib.reload(reader)
    finally:
        monkeypatch.undo()
        importlib.reload(reader)


def test_record_id_is_the_day_in_rome():
    late = datetime(2026, 12, 10, 23, 30, tzinfo=timezone.utc)
    assert reader.record_id("prod", late) == "prod-2026-12-11"


# --- review fixes ----------------------------------------------------------------


def test_info_lines_reach_cloud_logging_and_httpx_stays_quiet():
    importlib.reload(reader)
    root = logging.getLogger()
    assert root.getEffectiveLevel() <= logging.INFO
    assert root.handlers, "with no handler, Python drops every line under WARNING"
    assert logging.getLogger("httpx").getEffectiveLevel() >= logging.WARNING


def test_notion_body_that_is_not_json_is_transient(store, started):
    def html(request):
        return httpx.Response(200, text="<html>proxy error</html>")

    with pytest.raises(reader.NotionError) as raised:
        notion_for(html).children("b")
    assert raised.value.transient is True
    assert run(html) == ({"error": "notion is not available"}, 503)
    assert started.calls == []
