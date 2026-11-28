from datetime import datetime, timezone
from xml.etree import ElementTree as ET

from linkcast.feed import ITUNES_NS, build_feed
from linkcast.storage import Episode


def test_feed_content():
    episodes = [Episode("one", 123, datetime(2026, 11, 1, 10, 0, tzinfo=timezone.utc))]
    root = ET.fromstring(build_feed(episodes, "https://example.test", "TOKEN"))
    channel = root.find("channel")
    assert channel.find("title").text == "LinkCast (test)"
    assert channel.find(f"{{{ITUNES_NS}}}block").text == "Yes"
    item = channel.find("item")
    assert item.find("title").text == "one"
    assert item.find("pubDate").text == "Sun, 01 Nov 2026 10:00:00 GMT"
    enclosure = item.find("enclosure")
    assert enclosure.get("url") == "https://example.test/feed/TOKEN/episodes/one.mp3"
    assert enclosure.get("length") == "123"
    assert enclosure.get("type") == "audio/mpeg"


def test_empty_feed_is_valid():
    root = ET.fromstring(build_feed([], "https://example.test", "TOKEN"))
    assert root.find("channel").findall("item") == []


def _images(xml: bytes):
    channel = ET.fromstring(xml).find("channel")
    return channel, channel.findall(f"{{{ITUNES_NS}}}image")


def test_channel_has_one_itunes_image_and_no_rss_image():
    channel, images = _images(build_feed([], "https://example.test", "TOKEN"))
    assert [i.get("href") for i in images] == [
        "https://example.test/feed/TOKEN/linkcast-cover-v1.png"
    ]
    assert channel.find("image") is None


def test_custom_cover_name_is_used():
    xml = build_feed([], "https://example.test", "TOKEN", cover_file="linkcast-cover-v2.png")
    _, images = _images(xml)
    assert [i.get("href") for i in images] == [
        "https://example.test/feed/TOKEN/linkcast-cover-v2.png"
    ]


def test_feed_with_episodes_has_the_image_too():
    episodes = [Episode("one", 1, datetime(2026, 11, 1, tzinfo=timezone.utc))]
    _, images = _images(build_feed(episodes, "https://example.test", "TOKEN"))
    assert len(images) == 1
