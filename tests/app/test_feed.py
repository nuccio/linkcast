from datetime import datetime, timezone
from xml.etree import ElementTree as ET

from linkcast.feed import ITUNES_NS, build_feed
from linkcast.storage import Episode

TITLE = "LinkCast (dev)"


def feed_xml(episodes, **options):
    return build_feed(episodes, "https://example.test", "TOKEN", TITLE, **options)


def test_feed_content():
    episodes = [Episode("one", 123, datetime(2026, 11, 1, 10, 0, tzinfo=timezone.utc))]
    root = ET.fromstring(feed_xml(episodes))
    channel = root.find("channel")
    assert channel.find("title").text == TITLE
    assert channel.find(f"{{{ITUNES_NS}}}block").text == "Yes"
    item = channel.find("item")
    assert item.find("title").text == "one"
    assert item.find("pubDate").text == "Sun, 01 Nov 2026 10:00:00 GMT"
    enclosure = item.find("enclosure")
    assert enclosure.get("url") == "https://example.test/feed/TOKEN/episodes/one.mp3"
    assert enclosure.get("length") == "123"
    assert enclosure.get("type") == "audio/mpeg"


def test_empty_feed_is_valid():
    root = ET.fromstring(feed_xml([]))
    assert root.find("channel").findall("item") == []


def _images(xml: bytes):
    channel = ET.fromstring(xml).find("channel")
    return channel, channel.findall(f"{{{ITUNES_NS}}}image")


def test_channel_has_one_itunes_image_and_no_rss_image():
    channel, images = _images(feed_xml([]))
    assert [i.get("href") for i in images] == [
        "https://example.test/feed/TOKEN/linkcast-cover-v1.png"
    ]
    assert channel.find("image") is None


def test_custom_cover_name_is_used():
    xml = feed_xml([], cover_file="linkcast-cover-v2.png")
    _, images = _images(xml)
    assert [i.get("href") for i in images] == [
        "https://example.test/feed/TOKEN/linkcast-cover-v2.png"
    ]


def test_feed_with_episodes_has_the_image_too():
    episodes = [Episode("one", 1, datetime(2026, 11, 1, tzinfo=timezone.utc))]
    _, images = _images(feed_xml(episodes))
    assert len(images) == 1


def _item(episode):
    return ET.fromstring(feed_xml([episode])).find("channel").find("item")


def test_item_title_is_the_title_and_the_guid_stays_the_name():
    created = datetime(2026, 11, 1, tzinfo=timezone.utc)
    item = _item(Episode("20261129-153012-k3f9qa", 1, created, title="The Original Title"))
    assert item.find("title").text == "The Original Title"
    assert item.find("guid").text == "20261129-153012-k3f9qa"
    assert item.find("enclosure").get("url").endswith("/episodes/20261129-153012-k3f9qa.mp3")


def test_episode_without_title_metadata_keeps_the_object_name():
    created = datetime(2026, 11, 1, tzinfo=timezone.utc)
    for title in (None, "", "   "):
        item = _item(Episode("old-episode", 1, created, title=title))
        assert item.find("title").text == "old-episode"
        assert item.find("guid").text == "old-episode"


def test_special_and_non_ascii_titles_are_well_formed():
    title = "Ünïcode & <tags> \"quoted\" — 日本語 'x'"
    created = datetime(2026, 11, 1, tzinfo=timezone.utc)
    xml = feed_xml([Episode("one", 1, created, title=title)])
    assert b"&amp; &lt;tags&gt;" in xml
    assert ET.fromstring(xml).find("channel").find("item").find("title").text == title


def test_characters_not_allowed_in_xml_are_dropped():
    created = datetime(2026, 11, 1, tzinfo=timezone.utc)
    item = _item(Episode("one", 1, created, title="A\x00B\x0bC￾D\tE"))
    assert item.find("title").text == "ABCD\tE"
