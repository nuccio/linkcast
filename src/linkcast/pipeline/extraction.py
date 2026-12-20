"""The extraction step: download the page, check robots.txt, extract the article text.

Run with gunicorn `linkcast.pipeline.extraction:create_app()`. The output is
the request line, the title and the text. Static HTML only: no browser.
Since #176 the step ends with a cleanup (``clean.py``): the structure of the
page (Trafilatura's tree, plus the figure captions and image texts of the HTML) is reduced to
labelled blocks without the noise, and the text written is derived from them.
The site name Trafilatura finds (``og:site_name``, else the host) goes into a
second file, ``<environment>/extraction/<link id>.site.txt``, one line, written
before the output so that a retry never leaves an output without it (#159).
"""

import json
import logging
import os
import re
import urllib.robotparser
from urllib.parse import urlsplit

import httpx
import trafilatura
import trafilatura.utils
from google.api_core import exceptions as google_exceptions

from linkcast.pipeline import clean
from linkcast.pipeline.step import StepError, api_error
from linkcast.pipeline.step import create_app as _create_app

STEP = "extraction"
USER_AGENT = "LinkCast/0.1 (private podcast feed)"
MAX_PAGE_BYTES = 5 * 1024 * 1024
MIN_WORDS = 150
MAX_CHARS = 60000
MAX_SITE_CHARS = 200
logger = logging.getLogger(__name__)
JSON_LD = re.compile(
    r"<script[^>]*application/ld\+json[^>]*>(.*?)</script>", re.IGNORECASE | re.DOTALL
)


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


def _decode(body: bytes, content_type: str) -> str:
    """Decode the page for the paywall check with the charset of the header."""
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


def _captions(tree) -> list[str]:
    """The figure captions and image alt texts of the page.

    Trafilatura drops the captions, and with its image option on it adds
    caption-like paragraphs to the text, so both come from the HTML instead.
    """
    try:
        scope = tree.xpath("//article|//main") or [tree]
        texts = [n.text_content() for node in scope for n in node.xpath(".//figcaption")]
        texts += [alt for node in scope for alt in node.xpath(".//img/@alt")]
        return [" ".join(t.split()) for t in texts if t.strip()]
    except Exception:  # noqa: BLE001 - captions are optional, the article is not
        return []


def extract_with_report(http, url: str) -> tuple[str, str, str, list[tuple[str, str]]]:
    """Return the title, the site name, the plain text and the removed parts (rule, text)."""
    if not robots_allows(http, url):
        raise StepError(422, "robots.txt disallows")
    status, body, content_type = fetch(http, url)
    if status >= 500 or status == 429:
        raise StepError(503, f"download unavailable: {status}")
    if not 200 <= status < 300:
        raise StepError(422, f"download failed: {status}")
    if "html" not in content_type.lower():
        raise StepError(422, "no article text")
    if is_paywalled(_decode(body, content_type)):
        raise StepError(422, "paywalled")
    # Trafilatura detects the encoding itself; the tree is read with its own helper.
    tree = trafilatura.utils.load_html(body)
    if tree is None:
        raise StepError(422, "no article text")
    captions = _captions(tree)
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
        raise StepError(422, "no article text")
    blocks, removed = clean.clean(clean.blocks_from_tree(document.body, captions))
    title = document.title or ""
    text = clean.plain_text(blocks, removed)
    if not text.strip():
        raise StepError(422, "no article text")
    words = len(text.split())
    if words < MIN_WORDS:
        raise StepError(422, f"too short: {words} words")
    if len(text) > MAX_CHARS:
        raise StepError(422, f"too long: {len(text)} characters")
    return title, site_name(body, url), text, removed


def extract(http, url: str) -> tuple[str, str, str]:
    """Return the title, the text and the site name of the article at the URL."""
    title, site, text, _ = extract_with_report(http, url)
    return title, text, site


def run(ctx, http) -> bytes:
    title, text, site = extract(http, ctx.url)
    try:
        ctx.bucket.blob(f"{ctx.environment}/extraction/{ctx.link_id}.site.txt").upload_from_string(
            site, content_type="text/plain; charset=utf-8"
        )
    except google_exceptions.GoogleAPICallError as exc:
        raise api_error(exc, "extraction output") from None
    return f"{ctx.url} {ctx.brief}\n{title}\n{text}".encode("utf-8")


def create_app(bucket=None, http=None):
    mocked = STEP in [n for n in os.environ.get("MOCK_STEPS", "").split(",") if n]
    if http is None and not mocked:
        http = httpx.Client(
            headers={"User-Agent": USER_AGENT}, timeout=20, follow_redirects=True
        )
    return _create_app(STEP, bucket, run=lambda ctx: run(ctx, http))
