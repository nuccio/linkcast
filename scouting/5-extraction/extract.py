"""Scouting prototype for issue 5: extract article text from static and JavaScript pages.

Pipeline:
1. Check robots.txt; refuse the URL if it is disallowed for our user agent (V2).
2. Download the HTML once with httpx and extract the text with Trafilatura.
3. If the page declares itself paywalled (schema.org isAccessibleForFree: false), stop (V2).
4. If the static text has fewer than MIN_WORDS words, or fewer than DECLARED_RATIO of the
   length the page declares (JSON-LD wordCount or articleBody), render the page with
   Playwright (headless Chromium, no cookies, images, fonts and media blocked) and extract
   again, polling until the word count is stable or RENDER_TIMEOUT_S has passed.
5. If the text is still shorter than MIN_WORDS, the extraction fails: no episode.

Run: uv run python extract.py [--out-dir DIR] URL [URL ...]  (one Markdown file per URL)
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.robotparser
from dataclasses import dataclass, asdict
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import psutil
import trafilatura
from readability import Document

USER_AGENT = "LinkCastBot/0.1 (private single-user podcast feed)"
MIN_WORDS = 150
DECLARED_RATIO = 0.8  # static text shorter than this share of the declared length is a preview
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
    words_declared: int | None
    words_rendered: int | None
    words_readability_static: int
    fetch_s: float
    render_s: float | None
    browser_peak_rss_mb: float | None
    title: str | None
    author: str | None
    date: str | None
    text: str  # full extracted text; printed as a 160-character preview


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


def json_ld_objects(html: str):
    for block in re.findall(
        r'<script[^>]+application/ld\+json[^>]*>(.*?)</script>', html, re.S | re.I
    ):
        try:
            data = json.loads(block)
        except ValueError:
            continue
        stack = [data]
        while stack:
            item = stack.pop()
            if isinstance(item, list):
                stack.extend(item)
            elif isinstance(item, dict):
                yield item
                stack.extend(v for v in item.values() if isinstance(v, (list, dict)))


def declared_words(html: str) -> int | None:
    """The article length the page declares in JSON-LD, if any."""
    best = None
    for obj in json_ld_objects(html):
        count = None
        if str(obj.get("wordCount", "")).strip().isdigit():
            count = int(str(obj["wordCount"]).strip())
        elif isinstance(obj.get("articleBody"), str):
            count = words(obj["articleBody"])
        if count:
            best = max(best or 0, count)
    return best


def short_of_declared(count: int, declared: int | None) -> bool:
    return declared is not None and count < DECLARED_RATIO * declared


def extract(html: str, url: str) -> str | None:
    return trafilatura.extract(html, url=url, include_comments=False, favor_recall=True)


def extract_readability(html: str) -> str:
    summary = Document(html).summary()
    return trafilatura.html2txt(summary) or ""


def chromium_rss_mb() -> float:
    """RSS of the Chromium processes started by this run (descendants of this process)."""
    total = 0
    for proc in psutil.Process().children(recursive=True):
        try:
            if "ms-playwright" in " ".join(proc.cmdline()):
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


def metadata(html: str, url: str) -> dict:
    meta = trafilatura.extract_metadata(html, default_url=url)
    if meta is None:
        return dict(title=None, author=None, date=None)
    return dict(title=meta.title, author=meta.author, date=meta.date)


def process(url: str, client: httpx.Client) -> Result:
    base = dict(url=url, words_static=0, words_declared=None, words_rendered=None,
                words_readability_static=0, fetch_s=0.0, render_s=None,
                browser_peak_rss_mb=None, title=None, author=None, date=None)
    if not robots_allows(url, client):
        return Result(**base, method="refused", reason="robots.txt", text="")
    start = time.monotonic()
    try:
        response = client.get(url)
        response.raise_for_status()
    except httpx.HTTPError as error:
        return Result(**base, method="failed", reason=f"download: {error}", text="")
    fetch_s = time.monotonic() - start
    html = response.text
    text = extract(html, url)
    declared = declared_words(html)
    base |= dict(words_static=words(text), words_declared=declared,
                 words_readability_static=words(extract_readability(html)),
                 fetch_s=round(fetch_s, 2)) | metadata(html, url)
    if declares_paywall(html):
        return Result(**base, method="refused", reason="paywall declared", text="")
    if words(text) >= MIN_WORDS and not short_of_declared(words(text), declared):
        return Result(**base, method="static", reason=f">= {MIN_WORDS} words",
                      text=text)
    why = (f"static < {DECLARED_RATIO:.0%} of declared {declared} words"
           if words(text) >= MIN_WORDS else f"static < {MIN_WORDS} words")
    rendered_html, render_s, peak = render(url)
    rendered = extract(rendered_html, url)
    base |= dict(words_rendered=words(rendered), render_s=round(render_s, 2),
                 browser_peak_rss_mb=round(peak, 1))
    if declares_paywall(rendered_html):
        return Result(**base, method="refused", reason="paywall declared", text="")
    if words(rendered) >= MIN_WORDS:
        return Result(**base, method="rendered", reason=why, text=rendered)
    return Result(**base, method="failed", reason=f"< {MIN_WORDS} words after rendering",
                  text=(rendered or ""))


def write_markdown(result: Result, path: Path) -> None:
    """Write one page's result and full text to its own Markdown file."""
    rendered = "" if result.words_rendered is None else f", rendered {result.words_rendered}"
    declared = "" if result.words_declared is None else f", declared {result.words_declared}"
    render = "" if result.render_s is None else (
        f"- Render: {result.render_s} s, Chromium peak {result.browser_peak_rss_mb} MB\n")
    path.write_text(
        f"# {result.title or result.url}\n\n"
        f"- Link: {result.url}\n"
        f"- Author: {result.author or '-'}\n"
        f"- Date: {result.date or '-'}\n"
        f"- Method: {result.method} ({result.reason})\n"
        f"- Words: static {result.words_static}{declared}{rendered}\n"
        f"{render}\n"
        "```text\n" + (result.text or "(no text)") + "\n```\n",
        encoding="utf-8",
    )


def main(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("urls", nargs="+")
    parser.add_argument("--out-dir", type=Path, help="folder for one Markdown file per URL")
    args = parser.parse_args(argv)
    if args.out_dir:
        args.out_dir.mkdir(parents=True, exist_ok=True)
    headers = {"User-Agent": USER_AGENT}
    with httpx.Client(headers=headers, timeout=FETCH_TIMEOUT_S, follow_redirects=True) as client:
        for number, url in enumerate(args.urls, start=1):
            result = process(url, client)
            summary = asdict(result) | {"text": result.text[:160]}
            print(json.dumps(summary, ensure_ascii=False))
            if args.out_dir:
                write_markdown(result, args.out_dir / f"{number:02d}.md")
            time.sleep(1)  # one page at a time, with a pause (V2)


if __name__ == "__main__":
    main(sys.argv[1:])
