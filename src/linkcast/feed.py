"""The RSS feed of the episodes."""

import html
import re
from collections.abc import Iterable
from email.utils import format_datetime
from xml.etree import ElementTree as ET

from linkcast.storage import DEFAULT_COVER_FILE, TRANSCRIPT_TYPES, Episode

ITUNES_NS = "http://www.itunes.com/dtds/podcast-1.0.dtd"
PODCAST_NS = "https://podcastindex.org/namespace/1.0"
ET.register_namespace("itunes", ITUNES_NS)
ET.register_namespace("podcast", PODCAST_NS)

FEED_DESCRIPTION = "Private test feed of LinkCast."
# Characters XML 1.0 does not allow, which ElementTree would write as they are.
_NOT_XML = re.compile("[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")


# Only these addresses become links: a value in the metadata is never trusted.
_WEB_URL = re.compile(r"https?://[^\s/]+\S*")


def _clean(text: str | None) -> str:
    return _NOT_XML.sub("", text or "").strip()


def original_title(episode: Episode) -> str:
    """The original title of the article, or the object name when it has none."""
    return _clean(episode.title) or episode.name


def item_title(episode: Episode) -> str:
    """``<source> - <title>`` when the episode has both, the original title otherwise."""
    title, source = original_title(episode), _clean(episode.source)
    return f"{source} - {title}" if source and _clean(episode.title) else title


def item_url(episode: Episode) -> str:
    """The address of the article when it is an http or https one, else an empty string."""
    url = _clean(episode.url)
    return url if _WEB_URL.fullmatch(url) else ""


def item_notes(episode: Episode) -> str:
    """The notes as HTML: the original title as a link to the article, then the abstract.

    Title, abstract and address are escaped for HTML, the address also for the
    attribute. ElementTree escapes the whole string again when it is written.
    An address that is not an http or https one is no link: the title is plain
    text. An episode with neither an address nor an abstract (published before
    #159) has no notes.
    """
    url, abstract = item_url(episode), " ".join(_clean(episode.abstract).split())
    if not url and not abstract and not _clean(episode.url):
        return ""
    title = html.escape(original_title(episode), quote=True)
    notes = f'<p><a href="{html.escape(url, quote=True)}">{title}</a></p>' if url else f"<p>{title}</p>"
    if abstract:
        notes += f"<p>{html.escape(abstract, quote=True)}</p>"
    return notes


def build_feed(
    episodes: Iterable[Episode],
    base_url: str,
    token: str,
    title: str,
    cover_file: str = DEFAULT_COVER_FILE,
) -> bytes:
    """Build the RSS document.

    ``base_url`` is ``https://<host>`` as seen in the request. Each enclosure
    carries the same token as the feed address, and so does the cover.
    """
    rss = ET.Element("rss", {"version": "2.0"})
    channel = ET.SubElement(rss, "channel")
    ET.SubElement(channel, "title").text = title
    ET.SubElement(channel, "description").text = FEED_DESCRIPTION
    ET.SubElement(channel, "language").text = "it"
    ET.SubElement(channel, f"{{{ITUNES_NS}}}block").text = "Yes"
    ET.SubElement(
        channel, f"{{{ITUNES_NS}}}image", {"href": f"{base_url}/feed/{token}/{cover_file}"}
    )
    for episode in episodes:
        url = f"{base_url}/feed/{token}/episodes/{episode.name}.mp3"
        item = ET.SubElement(channel, "item")
        ET.SubElement(item, "title").text = item_title(episode)
        if item_url(episode):
            ET.SubElement(item, "link").text = item_url(episode)
        if item_notes(episode):
            ET.SubElement(item, "description").text = item_notes(episode)
        ET.SubElement(item, "guid", {"isPermaLink": "false"}).text = episode.name
        ET.SubElement(item, "pubDate").text = format_datetime(episode.created, usegmt=True)
        ET.SubElement(
            item, "enclosure", {"url": url, "length": str(episode.size), "type": "audio/mpeg"}
        )
        for extension in episode.transcripts:
            ET.SubElement(
                item,
                f"{{{PODCAST_NS}}}transcript",
                {
                    "url": f"{base_url}/feed/{token}/episodes/{episode.name}{extension}",
                    "type": TRANSCRIPT_TYPES[extension],
                    "language": "it",
                },
            )
    return ET.tostring(rss, encoding="utf-8", xml_declaration=True)
