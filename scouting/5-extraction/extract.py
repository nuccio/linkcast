"""Scouting prototype for issue 5: extract article text from static and JavaScript pages.

Pipeline:
1. Check robots.txt; refuse the URL if it is disallowed for our user agent (V2).
2. Download the HTML once with httpx and extract the text with Trafilatura.
3. If the page declares itself paywalled (schema.org isAccessibleForFree: false), stop (V2).
4. If the static text has fewer than MIN_WORDS words, render the page with Playwright
   (headless Chromium, no cookies, images, fonts and media blocked) and extract again,
   polling until the word count is stable or RENDER_TIMEOUT_S has passed.
5. If the text is still shorter than MIN_WORDS, the extraction fails: no episode.

Run: uv run python extract.py URL [URL ...]
"""

from __future__ import annotations

import json
import re
import sys
import time
import urllib.robotparser
from dataclasses import dataclass, asdict
from urllib.parse import urlsplit

import httpx
import psutil
import trafilatura
from readability import Document

USER_AGENT = "LinkCastBot/0.1 (private single-user podcast feed)"
MIN_WORDS = 150
FETCH_TIMEOUT_S = 15
RENDER_TIMEOUT_S = 20
STABLE_POLLS = 2  # consecutive polls with the same word count
POLL_INTERVAL_S = 1.0
BLOCKED_RESOURCES = {"image", "font", "media"}


@dataclass
class Result:
    url: str
    method: str  # static | rendered | refused | failed
    reason: str
    words_static: int
    words_rendered: int | None
    words_readability_static: int
    fetch_s: float
    render_s: float | None
    browser_peak_rss_mb: float | None
    text_preview: str


def words(text: str | None) -> int:
    return len(text.split()) if text else 0


def robots_allows(url: str, client: httpx.Client) -> bool:
    parts = urlsplit(url)
    robots_url = f"{parts.scheme}://{parts.netloc}/robots.txt"
    parser = urllib.robotparser.RobotFileParser()
    try:
        response = client.get(robots_url)
    except httpx.HTTPError:
        return True  # no robots.txt reachable: allowed by convention
    if response.status_code >= 400:
        return True
    parser.parse(response.text.splitlines())
    return parser.can_fetch(USER_AGENT, url)


def declares_paywall(html: str) -> bool:
    for block in re.findall(
        r'<script[^>]+application/ld\+json[^>]*>(.*?)</script>', html, re.S | re.I
    ):
        if re.search(r'"isAccessibleForFree"\s*:\s*(false|"false")', block, re.I):
            return True
    return False


def extract(html: str, url: str) -> str | None:
    return trafilatura.extract(html, url=url, include_comments=False, favor_recall=True)


def extract_readability(html: str) -> str:
    summary = Document(html).summary()
    return trafilatura.html2txt(summary) or ""


def chromium_rss_mb() -> float:
    total = 0
    for proc in psutil.process_iter(["name", "cmdline"]):
        try:
            cmdline = " ".join(proc.info["cmdline"] or [])
            if "chrom" in (proc.info["name"] or "").lower() or "ms-playwright" in cmdline:
                total += proc.memory_info().rss
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return total / 1_048_576


def render(url: str) -> tuple[str, float, float]:
    """Return the rendered HTML, the seconds spent and the peak RSS of Chromium in MB."""
    from playwright.sync_api import sync_playwright

    start = time.monotonic()
    peak = 0.0
    with sync_playwright() as p:
        browser = p.chromium.launch(args=["--disable-dev-shm-usage"])
        context = browser.new_context(user_agent=USER_AGENT, java_script_enabled=True)
        context.route(
            "**/*",
            lambda route: route.abort()
            if route.request.resource_type in BLOCKED_RESOURCES
            else route.continue_(),
        )
        page = context.new_page()
        page.goto(url, wait_until="domcontentloaded", timeout=RENDER_TIMEOUT_S * 1000)
        deadline = start + RENDER_TIMEOUT_S
        last, stable, html = -1, 0, page.content()
        while time.monotonic() < deadline:
            peak = max(peak, chromium_rss_mb())
            html = page.content()
            count = words(extract(html, url))
            stable = stable + 1 if count == last and count >= MIN_WORDS else 0
            if stable >= STABLE_POLLS:
                break
            last = count
            page.wait_for_timeout(POLL_INTERVAL_S * 1000)
        browser.close()
    return html, time.monotonic() - start, peak


def process(url: str, client: httpx.Client) -> Result:
    base = dict(url=url, words_rendered=None, render_s=None, browser_peak_rss_mb=None)
    if not robots_allows(url, client):
        return Result(**base, method="refused", reason="robots.txt", words_static=0,
                      words_readability_static=0, fetch_s=0.0, text_preview="")
    start = time.monotonic()
    response = client.get(url)
    fetch_s = time.monotonic() - start
    response.raise_for_status()
    html = response.text
    text = extract(html, url)
    base |= dict(words_static=words(text),
                 words_readability_static=words(extract_readability(html)),
                 fetch_s=round(fetch_s, 2))
    if declares_paywall(html):
        return Result(**base, method="refused", reason="paywall declared", text_preview="")
    if words(text) >= MIN_WORDS:
        return Result(**base, method="static", reason=f">= {MIN_WORDS} words",
                      text_preview=text[:160])
    rendered_html, render_s, peak = render(url)
    rendered = extract(rendered_html, url)
    base |= dict(words_rendered=words(rendered), render_s=round(render_s, 2),
                 browser_peak_rss_mb=round(peak, 1))
    if declares_paywall(rendered_html):
        return Result(**base, method="refused", reason="paywall declared", text_preview="")
    if words(rendered) >= MIN_WORDS:
        return Result(**base, method="rendered", reason=f"static < {MIN_WORDS} words",
                      text_preview=rendered[:160])
    return Result(**base, method="failed", reason=f"< {MIN_WORDS} words after rendering",
                  text_preview=(rendered or "")[:160])


def main(urls: list[str]) -> None:
    headers = {"User-Agent": USER_AGENT}
    with httpx.Client(headers=headers, timeout=FETCH_TIMEOUT_S, follow_redirects=True) as client:
        for url in urls:
            print(json.dumps(asdict(process(url, client)), ensure_ascii=False))
            time.sleep(1)  # one page at a time, with a pause (V2)


if __name__ == "__main__":
    main(sys.argv[1:])
