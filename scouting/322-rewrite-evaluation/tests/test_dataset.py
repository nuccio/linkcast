import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import dataset
from linkcast.pipeline.clean import Block
from linkcast.pipeline.step import StepError


def extract(http, url):
    if url.endswith("/short"):
        raise StepError(422, "too short: 3 words")
    return "A title", "Example", "text", [], [Block("paragraph", "one two three")], None


def test_a_record_holds_the_blocks_and_the_number_of_words():
    record = dataset.record("https://example.com/a", None, extract=lambda http, url: extract(http, url), site=None)
    assert record["title"] == "A title"
    assert record["source"] == "Example"
    assert record["words"] == 3
    assert record["blocks"] == [{"kind": "paragraph", "text": "one two three"}]
    assert record["id"].startswith("a-") and "example" not in record["id"]


def test_a_failed_extraction_is_recorded_with_its_reason():
    record = dataset.record("https://example.com/short", None, extract=extract, site=None)
    assert record["error"] == "too short: 3 words"
    assert "blocks" not in record


def test_only_new_and_failed_addresses_are_fetched():
    known = {
        "a": {"url": "https://example.com/a", "blocks": []},
        "b": {"url": "https://example.com/b", "error": "download unavailable: 503"},
    }
    urls = ["https://example.com/a/", "https://example.com/b", "https://example.com/c", "https://example.com/c#x"]
    assert dataset.to_fetch(urls, known) == ["https://example.com/b", "https://example.com/c"]
