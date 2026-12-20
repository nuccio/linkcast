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
    title = "Ünïcode & <tags> \"quoted\" — \u65e5\u672c\u8a9e 'x'"
    created = datetime(2026, 11, 1, tzinfo=timezone.utc)
    xml = feed_xml([Episode("one", 1, created, title=title)])
    assert b"&amp; &lt;tags&gt;" in xml
    assert ET.fromstring(xml).find("channel").find("item").find("title").text == title


def test_characters_not_allowed_in_xml_are_dropped():
    created = datetime(2026, 11, 1, tzinfo=timezone.utc)
    item = _item(Episode("one", 1, created, title="A\x00B\x0bC￾D\tE"))
    assert item.find("title").text == "ABCD\tE"


CREATED = datetime(2026, 11, 1, tzinfo=timezone.utc)
ARTICLE = "https://example.com/post?a=1&b=2"


def _notes(item):
    """The text of <description>, parsed back as HTML-in-XML (the app does the same)."""
    return ET.fromstring("<div>" + item.find("description").text + "</div>")


def test_title_has_the_source_in_front():
    item = _item(Episode("x", 1, CREATED, title="New version of Gemini", source="Google Blog"))
    assert item.find("title").text == "Google Blog - New version of Gemini"


def test_source_without_a_title_does_not_replace_the_object_name():
    assert _item(Episode("x", 1, CREATED, source="Google Blog")).find("title").text == "x"


def test_notes_are_the_linked_title_a_new_paragraph_and_the_abstract():
    episode = Episode("x", 1, CREATED, title="The Title", url=ARTICLE, abstract="Riassunto.")
    item = _item(episode)
    assert item.find("link").text == ARTICLE
    assert item.find("description").text == (
        '<p><a href="https://example.com/post?a=1&amp;b=2">The Title</a></p><p>Riassunto.</p>'
    )
    paragraphs = _notes(item).findall("p")
    assert [p.itertext().__next__() for p in paragraphs] == ["The Title", "Riassunto."]
    link = paragraphs[0].find("a")
    assert link.get("href") == ARTICLE and link.text == "The Title"


def test_notes_without_an_abstract_hold_the_linked_title_only():
    item = _item(Episode("x", 1, CREATED, title="The Title", url=ARTICLE))
    paragraphs = _notes(item).findall("p")
    assert len(paragraphs) == 1 and paragraphs[0].find("a").get("href") == ARTICLE


def test_notes_without_a_url_are_the_title_and_the_abstract():
    item = _item(Episode("x", 1, CREATED, title="The Title", abstract="Riassunto."))
    assert item.find("link") is None
    paragraphs = _notes(item).findall("p")
    assert [p.text for p in paragraphs] == ["The Title", "Riassunto."] and paragraphs[0].find("a") is None


def test_an_old_episode_has_no_description_and_no_link():
    item = _item(Episode("old", 1, CREATED, title="The Title"))
    assert item.find("description") is None and item.find("link") is None
    assert item.find("title").text == "The Title"


def test_special_characters_stay_well_formed_at_both_levels():
    title = 'Caf\u00e9 <b>&</b> "quoted" \U0001f600 \u65e5\u672c\u8a9e'
    abstract = "Riassunto con <script>alert(1)</script> & \u00e8 \"virgolette\" 'apici'\x0b"
    source = "A&B <Site>"
    url = 'https://example.com/a?x="1"&y=<2>'
    episode = Episode("x", 1, CREATED, title=title, source=source, url=url, abstract=abstract)
    root = ET.fromstring(feed_xml([episode]))  # XML level: parses
    item = root.find("channel").find("item")
    assert item.find("title").text == f"{source} - {title}"
    notes = _notes(item)  # HTML level: parses, nothing injected
    assert notes.find(".//script") is None and notes.find(".//b") is None
    link = notes.find("p/a")
    assert link.get("href") == url and link.text == title
    assert notes.findall("p")[1].text == "Riassunto con <script>alert(1)</script> & \u00e8 \"virgolette\" 'apici'"


def test_a_quote_in_the_address_cannot_close_the_attribute():
    episode = Episode("x", 1, CREATED, title="T", url='https://example.com/a"onmouseover="x')
    link = _notes(_item(episode)).find("p/a")
    assert list(link.attrib) == ["href"] and link.get("href") == 'https://example.com/a"onmouseover="x'


def test_only_http_and_https_addresses_become_links():
    for url in ("javascript:alert(1)", "ftp://example.com/a", "data:text/html,x", "//example.com", "https://a b/c"):
        item = _item(Episode("x", 1, CREATED, title="T", url=url, abstract="Riassunto."))
        assert item.find("link") is None
        assert _notes(item).find(".//a") is None
        assert [p.text for p in _notes(item).findall("p")] == ["T", "Riassunto."]
    for url in ("http://example.com/a", "https://example.com/a"):
        assert _item(Episode("x", 1, CREATED, title="T", url=url)).find("link").text == url


def test_a_bad_address_with_no_abstract_gives_the_plain_title_only():
    item = _item(Episode("x", 1, CREATED, title="T", url="javascript:alert(1)"))
    assert item.find("link") is None
    assert item.find("description").text == "<p>T</p>"


# The transcript of an episode (#182).

PODCAST_NS = "https://podcastindex.org/namespace/1.0"


def episode(name="one", transcripts=()):
    return Episode(name, 1, datetime(2026, 11, 1, tzinfo=timezone.utc), transcripts=transcripts)


def test_an_episode_with_a_text_file_has_the_transcript_tag():
    data = feed_xml([episode(transcripts=(".txt",))])
    item = ET.fromstring(data).find("channel/item")
    tags = item.findall(f"{{{PODCAST_NS}}}transcript")
    assert len(tags) == 1
    assert tags[0].attrib == {
        "url": "https://example.test/feed/TOKEN/episodes/one.txt",
        "type": "text/plain",
        "language": "it",
    }
    # The namespace is declared once, with the prefix podcast.
    assert data.count(b'xmlns:podcast="https://podcastindex.org/namespace/1.0"') == 1
    assert b"<podcast:transcript " in data


def test_an_episode_without_a_text_file_has_no_tag_and_no_namespace():
    data = feed_xml([episode(transcripts=())])
    assert ET.fromstring(data).find("channel/item").find(f"{{{PODCAST_NS}}}transcript") is None
    assert b"xmlns:podcast" not in data


def test_only_the_items_with_a_text_file_carry_the_tag():
    root = ET.fromstring(feed_xml([episode("old"), episode("new", transcripts=(".txt",))]))
    tags = [i.find(f"{{{PODCAST_NS}}}transcript") is not None for i in root.iter("item")]
    assert tags == [False, True]


def test_an_episode_with_both_files_offers_webvtt_first():
    """WebVTT transcripts (#188)."""
    item = ET.fromstring(feed_xml([episode(transcripts=(".vtt", ".txt"))])).find("channel/item")
    tags = item.findall(f"{{{PODCAST_NS}}}transcript")
    assert [(t.get("url"), t.get("type"), t.get("language")) for t in tags] == [
        ("https://example.test/feed/TOKEN/episodes/one.vtt", "text/vtt", "it"),
        ("https://example.test/feed/TOKEN/episodes/one.txt", "text/plain", "it"),
    ]
