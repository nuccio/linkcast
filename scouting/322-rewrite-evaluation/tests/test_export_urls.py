import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import export_urls


def link(url="https://example.com/a", status="processed", environment="prod", execution="run", outputs=None):
    return {
        "url": url,
        "status": status,
        "environment": environment,
        "execution": execution,
        "outputs": {"mp3": "x"} if outputs is None else outputs,
    }


def test_only_processed_links_of_the_environment():
    links = [link(), link(url="https://example.com/b", status="failed"), link(url="https://example.com/c", environment="dev")]
    urls, counts = export_urls.select(links, "prod", set())
    assert urls == ["https://example.com/a"]
    assert counts["not processed"] == 2


def test_welcome_episode_and_app_pages_are_left_out():
    links = [
        link(url="https://example.com/welcome", execution="", outputs={}),
        link(url="", execution="", outputs={}),
        link(url="https://ui-abc.a.run.app/"),
        link(url="https://app.example.org/x"),
    ]
    urls, counts = export_urls.select(links, "prod", {"app.example.org"})
    assert urls == []
    assert counts["welcome episode"] == 2
    assert counts["app pages"] == 2


def test_the_same_page_is_exported_once():
    links = [
        link(url="https://Example.com/a/?utm_source=x"),
        link(url="https://example.com/a#section"),
        link(url="https://example.com/a?page=2"),
    ]
    urls, counts = export_urls.select(links, "prod", set())
    assert len(urls) == 2
    assert counts["duplicates"] == 1
