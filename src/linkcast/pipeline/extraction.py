"""The extraction step: download the page, check robots.txt, extract the article text.

Run with gunicorn `linkcast.pipeline.extraction:create_app()`. The output is
the request line, the title and the text. Static HTML only: no browser.
Since #176 the step ends with a cleanup (``clean.py``): the structure of the
page (Trafilatura's tree, plus the figure captions and image texts of the HTML) is reduced to
labelled blocks without the noise, and the text written is derived from them.
The site name Trafilatura finds (``og:site_name``, else the host) goes into a
second file, ``<environment>/extraction/<link id>.site.txt``, one line, written
before the output so that a retry never leaves an output without it (#159).
The blocks are stored the same way in ``<environment>/extraction/<link id>.blocks.json``
(``{"version": 1, "blocks": [{"kind", "text"}]}``, in article order, with the data
tables and the captions in place), for the rewrite step (#177).
The answer of the step carries the title and the source as metadata (#15), and
how long the extracted and the declared article are, to find truncated pages (#6),
and the bytes of the title and the text written (#335).
"""

import json
import logging
import os
import re
import urllib.robotparser
from html import unescape
from urllib.parse import urlsplit

import httpx
import trafilatura
import trafilatura.utils
from google.api_core import exceptions as google_exceptions

from linkcast.pipeline import clean
from linkcast.pipeline.step import StepError, api_error, source_name
from linkcast.pipeline.step import create_app as _create_app

STEP = "extraction"
USER_AGENT = "LinkCast/0.1 (private podcast feed)"
MAX_PAGE_BYTES = 5 * 1024 * 1024
MIN_WORDS = 150
MAX_CHARS = 60000
MAX_SITE_CHARS = 200
MAX_TITLE_CHARS = 500
# An extraction shorter than this share of the declared length is possibly truncated.
TRUNCATED_PERCENT = 80
logger = logging.getLogger(__name__)
JSON_LD = re.compile(
    r"<script[^>]*application/ld\+json[^>]*>(.*?)</script>", re.IGNORECASE | re.DOTALL
)
# No "<" inside a tag: with it the search is quadratic on a page of unclosed tags.
TAG = re.compile(r"</?[a-zA-Z][^<>]*>")


def fetch(http, url: str) -> tuple[int, bytes, str]:
    """Download a page; stop when it passes MAX_PAGE_BYTES."""
    try:
        with http.stream("GET", url) as response:
            body = bytearray()
            for chunk in response.iter_bytes():
                body.extend(chunk)
                if len(body) > MAX_PAGE_BYTES:
                    raise StepError(422, "page too large")
            return response.status_code, bytes(body), response.headers.get("content-type", "")
    except httpx.HTTPError as exc:
        raise api_error(exc, "download") from None


def robots_allows(http, url: str) -> bool:
    """Whether robots.txt of the host of the URL lets LinkCast fetch it.

    Only an explicit rule refuses the page. A robots.txt that is missing, or
    that cannot be read (timeout, network error, 5xx), lets the fetch go on:
    LinkCast fetches one page the maintainer chose, not a crawl.
    """
    parts = urlsplit(url)
    robots_url = f"{parts.scheme}://{parts.netloc}/robots.txt"
    try:
        response = http.get(robots_url)
    except httpx.HTTPError as exc:
        logger.warning(
            "robots.txt of %s unavailable (%s), fetching anyway",
            parts.hostname,
            type(exc).__name__,
        )
        return True
    if 400 <= response.status_code < 500:
        return True
    if response.status_code >= 500:
        logger.warning(
            "robots.txt of %s unavailable (%s), fetching anyway",
            parts.hostname,
            response.status_code,
        )
        return True
    parser = urllib.robotparser.RobotFileParser()
    parser.parse(response.text.splitlines())
    return parser.can_fetch(USER_AGENT, url)


def _has_paywall_flag(node) -> bool:
    if isinstance(node, list):
        return any(_has_paywall_flag(item) for item in node)
    if isinstance(node, dict):
        if node.get("isAccessibleForFree") in (False, "False", "false"):
            return True
        return any(_has_paywall_flag(value) for value in node.values())
    return False


def is_paywalled(html: str) -> bool:
    """Whether a JSON-LD block of the page says the content is not free."""
    for block in JSON_LD.findall(html):
        try:
            data = json.loads(block)
        except ValueError:
            continue
        if _has_paywall_flag(data):
            return True
    return False


def declared_words(html: str) -> int | None:
    """The length of the article as the JSON-LD of the page declares it, or None.

    The largest ``wordCount``; with none, the words of the longest ``articleBody``.
    The measure is optional: a page it cannot read declares nothing.
    """
    try:
        return _declared_words(html)
    except Exception:  # noqa: BLE001 - as the figures: the measure is optional, the article is not
        return None


def _declared_words(html: str) -> int | None:
    counts, bodies = [], []
    for block in JSON_LD.findall(html):
        try:
            nodes = [json.loads(block)]
        except (ValueError, RecursionError):
            continue
        # A stack, not recursion: the page decides how deep the data goes.
        while nodes:
            node = nodes.pop()
            if isinstance(node, list):
                nodes.extend(node)
            elif isinstance(node, dict):
                count = node.get("wordCount")
                if isinstance(count, str) and re.fullmatch(r"\d{1,9}", count.strip()):
                    count = int(count)
                if type(count) is int and 0 < count < 10**9:
                    counts.append(count)
                body = node.get("articleBody")
                if isinstance(body, str) and (words := TAG.sub(" ", unescape(body)).split()):
                    bodies.append(len(words))
                nodes.extend(node.values())
    return max(counts or bodies, default=None)


def extracted_words(blocks: list[clean.Block]) -> int:
    """The words of the article: captions and tables are not prose, code is."""
    return sum(len(b.text.split()) for b in blocks if b.kind not in (clean.CAPTION, clean.TABLE))


def _decode(body: bytes, content_type: str) -> str:
    """Decode the page for the JSON-LD checks with the charset of the header."""
    match = re.search(r"charset=([\w.-]+)", content_type, re.IGNORECASE)
    try:
        return body.decode(match.group(1) if match else "utf-8", errors="replace")
    except LookupError:
        return body.decode("utf-8", errors="replace")


def site_name(body: bytes, url: str) -> str:
    """The site name of the page on one line, cut at MAX_SITE_CHARS; empty when unknown."""
    try:
        metadata = trafilatura.extract_metadata(body, default_url=url)
    except Exception:  # noqa: BLE001 - the site name is optional, the article is not
        return ""
    name = " ".join(((metadata.sitename if metadata else "") or "").split())
    return name[:MAX_SITE_CHARS]


def _table(table) -> str:
    """The text of a data table (rows on lines, cells split by " | "), or "" for any other table.

    A data table has at least 2 rows and 2 columns and holds no other table.
    """
    if table.xpath(".//table"):
        return ""
    rows = [[" ".join(c.text_content().split()) for c in tr.xpath("./th|./td")] for tr in table.xpath(".//tr")]
    rows = [r for r in rows if any(r)]
    if len(rows) < 2 or max(len(r) for r in rows) < 2:
        return ""
    return clean.PRIVATE.sub("", "\n".join(" | ".join(r) for r in rows))


def _figures(tree) -> list[tuple[str, clean.Block]]:
    """The figure captions, image alt texts and data tables of the page, in page order.

    Trafilatura drops them (tables only off: with them on it lost article text),
    and with its image option on it adds caption-like paragraphs to the text, so
    they come from the HTML. Each comes with its anchor, the text of the nearest
    paragraph or heading before it ("" when none), which ``clean.place`` uses.
    """
    try:
        found = []
        for root in tree.xpath("(//article|//main)[not(ancestor::article or ancestor::main)]") or [tree]:
            anchor = ""
            for node in root.iter("p", "h1", "h2", "h3", "h4", "h5", "h6", "figcaption", "img", "table"):
                if node.tag == "figcaption" or node.tag == "img":
                    text = node.text_content() if node.tag == "figcaption" else node.get("alt", "")
                    text = " ".join(clean.PRIVATE.sub("", text).split())
                    if text:
                        found.append((anchor, clean.Block(clean.CAPTION, text)))
                elif node.tag == "table":
                    text = _table(node)
                    if text:
                        found.append((anchor, clean.Block(clean.TABLE, text)))
                elif not any(a.tag in ("figure", "figcaption", "table") for a in node.iterancestors()):
                    anchor = " ".join(node.text_content().split()) or anchor
        return found
    except Exception:  # noqa: BLE001 - figures are optional, the article is not
        return []


def _read(body: bytes, url: str, hidden: bool):
    """The page as Trafilatura reads it: document, blocks, removed parts and plain text.

    With ``hidden`` False the elements the page hides are removed first. No article
    gives no document and an empty text.
    """
    # Trafilatura detects the encoding itself; the tree is read with its own helper.
    tree = trafilatura.utils.load_html(body)
    if tree is None:
        return None, [], [], ""
    if not hidden:
        clean.drop_hidden(tree)
    figures = _figures(tree)
    clean.prepare(tree)
    # Tables are off as before: with them on Trafilatura loses the text of pages laid out in tables.
    # Links and formatting are off: a heading that is a link keeps its words, and the space
    # after an inline element stays. Superscripts are marked in the tree before.
    document = trafilatura.bare_extraction(
        tree,
        url=url,
        with_metadata=True,
        include_comments=False,
        include_tables=False,
        include_formatting=False,
        include_links=False,
        favor_precision=True,
    )
    if document is None or document.body is None:
        return None, [], [], ""
    blocks, removed = clean.clean(clean.blocks_from_tree(document.body, figures))
    return document, blocks, removed, clean.plain_text(blocks)


def extract_with_report(
    http, url: str
) -> tuple[str, str, str, list[tuple[str, str]], list[clean.Block], int | None]:
    """Return the title, the site name, the plain text, the removed parts (rule, text), the blocks
    and the declared length in words."""
    if not robots_allows(http, url):
        raise StepError(422, "robots.txt disallows")
    status, body, content_type = fetch(http, url)
    if status >= 500 or status == 429:
        raise StepError(503, f"download unavailable: {status}")
    if not 200 <= status < 300:
        raise StepError(422, f"download failed: {status}")
    if "html" not in content_type.lower():
        raise StepError(422, "no article text")
    html = _decode(body, content_type)
    if is_paywalled(html):
        raise StepError(422, "paywalled")
    document, blocks, removed, text = _read(body, url, hidden=False)
    if len(text.split()) < MIN_WORDS:
        # The page may hide the article itself until a script shows it (#310).
        document, blocks, removed, text = _read(body, url, hidden=True)
    if not text.strip():
        raise StepError(422, "no article text")
    title = document.title or ""
    words = len(text.split())
    if words < MIN_WORDS:
        raise StepError(422, f"too short: {words} words")
    if len(text) > MAX_CHARS:
        raise StepError(422, f"too long: {len(text)} characters")
    return title, site_name(body, url), text, removed, blocks, declared_words(html)


def _put(ctx, name: str, data: str, content_type: str) -> None:
    try:
        ctx.bucket.blob(f"{ctx.environment}/extraction/{ctx.link_id}.{name}").upload_from_string(
            data, content_type=content_type
        )
    except google_exceptions.GoogleAPICallError as exc:
        raise api_error(exc, "extraction output") from None


def _measure(ctx, blocks: list[clean.Block], declared: int | None) -> None:
    """Record the two lengths, and mark the link when the extracted one is too short (#6)."""
    words = extracted_words(blocks)
    ctx.metadata["extracted_words"] = words
    if declared is None:
        return
    ctx.metadata["declared_words"] = declared
    if words * 100 < declared * TRUNCATED_PERCENT:
        # A string, so that the query of linkcast-ctl does not depend on how Workflows writes a boolean.
        ctx.metadata["possibly_truncated"] = "true"
        logger.warning("%s %s possibly truncated: %d of %d words", STEP, ctx.link_id, words, declared)


def run(ctx, http) -> bytes:
    title, site, text, _, blocks, declared = extract_with_report(http, ctx.url)
    _put(ctx, "site.txt", site, "text/plain; charset=utf-8")
    structured = {"version": 1, "blocks": [{"kind": b.kind, "text": b.text} for b in blocks]}
    _put(ctx, "blocks.json", json.dumps(structured, ensure_ascii=False), "application/json; charset=utf-8")
    # For the list of the web page (#15): the title and the source of the feed.
    found = {"title": " ".join(title.split())[:MAX_TITLE_CHARS], "source": source_name(site, ctx.url)}
    ctx.metadata.update({key: value for key, value in found.items() if value})
    _measure(ctx, blocks, declared)
    content = f"{title}\n{text}"
    ctx.metadata["article_bytes"] = len(content.encode("utf-8"))
    return f"{ctx.url} {ctx.brief}\n{content}".encode("utf-8")


def create_app(bucket=None, http=None):
    mocked = STEP in [n for n in os.environ.get("MOCK_STEPS", "").split(",") if n]
    if http is None and not mocked:
        http = httpx.Client(
            headers={"User-Agent": USER_AGENT}, timeout=20, follow_redirects=True
        )
    return _create_app(STEP, bucket, run=lambda ctx: run(ctx, http))
