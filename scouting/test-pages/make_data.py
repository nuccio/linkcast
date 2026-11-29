# /// script
# requires-python = ">=3.13"
# dependencies = ["httpx==0.29.0", "trafilatura==2.4.0"]
# ///
"""Build the local data of the JavaScript test pages from the links of ../articles.md.

For each article it downloads the page once, extracts title, author, date and paragraphs
with Trafilatura, and writes into data/ (ignored by git, because the text of an article is
never kept in the repository):

- NN.json: the article as data, loaded by article.html and by the preview pages;
- preview-NN.html: a page with the first PREVIEW_WORDS words in its HTML and the declared
  length in JSON-LD, which loads the rest of the article with JavaScript;
- index.json: the list of articles, used by index.html.

Run from this folder: uv run make_data.py
"""

from __future__ import annotations

import html
import json
import re
import time
import urllib.robotparser
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import trafilatura

HERE = Path(__file__).resolve().parent
ARTICLES = HERE.parent / "articles.md"
DATA = HERE / "data"
USER_AGENT = "LinkCastBot/0.1 (private single-user podcast feed)"
PREVIEW_WORDS = 200
ROW = re.compile(r"^\| (\d+) \| ([^|]+) \| ([^|]+) \| (https://\S+) \|$")


def article_links() -> list[tuple[int, str, str]]:
    rows = []
    for line in ARTICLES.read_text(encoding="utf-8").splitlines():
        match = ROW.match(line.strip())
        if match:
            rows.append((int(match[1]), match[2].strip(), match[4]))
    return rows


def robots_allows(url: str, client: httpx.Client, cache: dict) -> bool:
    """RFC 9309: a missing robots.txt (4xx) allows; a redirected (3xx, not followed) or
    unreachable one (5xx, error) disallows."""
    parts = urlsplit(url)
    origin = f"{parts.scheme}://{parts.netloc}"
    if origin not in cache:
        try:
            response = client.get(f"{origin}/robots.txt")
        except httpx.HTTPError:
            cache[origin] = False
        else:
            if 400 <= response.status_code < 500:
                cache[origin] = True
            elif not 200 <= response.status_code < 300:
                cache[origin] = False  # 3xx (not followed) or 5xx: disallow
            else:
                parser = urllib.robotparser.RobotFileParser()
                parser.parse(response.text.splitlines())
                cache[origin] = parser
    rule = cache[origin]
    return rule if isinstance(rule, bool) else rule.can_fetch(USER_AGENT, url)


def download(url: str, client: httpx.Client, cache: dict) -> str:
    """GET the page, following redirects only to https URLs that robots.txt allows."""
    for _ in range(5):
        if urlsplit(url).scheme != "https" or not robots_allows(url, client, cache):
            raise PermissionError(f"not allowed: {url}")
        response = client.get(url)
        if response.is_redirect:
            url = str(response.next_request.url)
            continue
        response.raise_for_status()
        return response.text
    raise httpx.TooManyRedirects(url)


def json_for_script(data: dict) -> str:
    """JSON that cannot end the <script> element it is written into."""
    return (json.dumps(data).replace("<", "\\u003c").replace(">", "\\u003e")
            .replace("&", "\\u0026"))


def build(number: int, kind: str, url: str, page: str) -> dict | None:
    text = trafilatura.extract(page, url=url, include_comments=False, include_tables=False)
    if not text:
        return None
    meta = trafilatura.extract_metadata(page, default_url=url)
    paragraphs = [line.strip() for line in text.splitlines() if line.strip()]
    return {
        "number": number,
        "kind": kind,
        "source": url,
        "title": meta.title if meta else None,
        "author": meta.author if meta else None,
        "date": meta.date if meta else None,
        "words": sum(len(p.split()) for p in paragraphs),
        "paragraphs": paragraphs,
    }


def preview_page(article: dict) -> str:
    """A page whose HTML holds only the first PREVIEW_WORDS words of the article."""
    shown, count = [], 0
    for paragraph in article["paragraphs"]:
        if count >= PREVIEW_WORDS:
            break
        shown.append(paragraph)
        count += len(paragraph.split())
    ld = {"@context": "https://schema.org", "@type": "Article",
          "headline": article["title"], "wordCount": article["words"]}
    body = "\n".join(f"      <p>{html.escape(p)}</p>" for p in shown)
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>{html.escape(article["title"] or "")}</title>
  <script type="application/ld+json">{json_for_script(ld)}</script>
  <link rel="stylesheet" href="../article.css">
</head>
<body>
  <main>
    <article id="article" data-shown="{len(shown)}">
      <h1>{html.escape(article["title"] or "")}</h1>
{body}
    </article>
  </main>
  <script src="../article.js"></script>
  <script>LinkCastTestPage.appendRest("{article["number"]:02d}");</script>
</body>
</html>
"""


def main() -> None:
    DATA.mkdir(exist_ok=True)
    index = []
    robots: dict = {}
    with httpx.Client(headers={"User-Agent": USER_AGENT}, timeout=15,
                      follow_redirects=False) as client:
        for position, (number, kind, url) in enumerate(article_links()):
            if position:
                time.sleep(1)  # one page at a time, with a pause, also after a skip
            try:
                page = download(url, client, robots)
            except (httpx.HTTPError, PermissionError) as error:
                print(f"{number:02d} skipped: {error}")
                continue
            article = build(number, kind, url, page)
            if article is None:
                print(f"{number:02d} skipped: no text")
                continue
            name = f"{number:02d}"
            (DATA / f"{name}.json").write_text(
                json.dumps(article, ensure_ascii=False, indent=2), encoding="utf-8")
            (DATA / f"preview-{name}.html").write_text(preview_page(article), encoding="utf-8")
            index.append({k: article[k] for k in ("number", "kind", "title", "words")})
            print(f"{name} {article['words']} words: {article['title']}")
    (DATA / "index.json").write_text(json.dumps(index, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
