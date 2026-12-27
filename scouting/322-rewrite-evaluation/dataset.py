"""Extract the articles of the evaluation dataset and list their titles (#322).

``run.sh fetch [--extra FILE]`` reads the address lists in
``dev/evaluation/addresses/`` of the dev feed bucket, adds the addresses of FILE,
and downloads, extracts and cleans each new one with the pipeline's own code. No
model is called. ``run.sh titles`` lists what there is. The articles stay in
``data/candidates.jsonl``, which git ignores.
"""

import argparse
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

from export_urls import PREFIX, same_page
from linkcast.pipeline.step import StepError, source_name

DATA = Path(__file__).resolve().parent / "data"
CANDIDATES = DATA / "candidates.jsonl"


def article_id(url: str) -> str:
    return "a-" + hashlib.sha256(same_page(url).encode()).hexdigest()[:10]


def record(url: str, http, extract, site) -> dict:
    """One candidate: the cleaned article, or why it could not be extracted."""
    result = {"id": article_id(url), "url": url}
    try:
        title, site_name, _, _, blocks, _ = extract(http, url)
    except StepError as error:
        return result | {"error": str(error.args[-1] if error.args else error)}
    except Exception as error:  # noqa: BLE001 - one page must not stop the others
        return result | {"error": type(error).__name__}
    return result | {
        "title": " ".join(title.split()),
        "source": source_name(site_name, url),
        # As the rewrite step counts them, to set the maximum of each section.
        "words": sum(len(b.text.split()) for b in blocks),
        "blocks": [{"kind": b.kind, "text": b.text} for b in blocks],
    }


def load() -> dict[str, dict]:
    if not CANDIDATES.exists():
        return {}
    lines = CANDIDATES.read_text(encoding="utf-8").splitlines()
    return {item["id"]: item for item in map(json.loads, filter(None, lines))}


def save(candidates: dict[str, dict]) -> None:
    DATA.mkdir(exist_ok=True)
    text = "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in candidates.values())
    CANDIDATES.write_text(text, encoding="utf-8")


def to_fetch(urls: list[str], known: dict[str, dict]) -> list[str]:
    """The addresses still to extract: an article already extracted is never extracted again."""
    done = {same_page(item["url"]) for item in known.values() if "error" not in item}
    new = {}
    for url in urls:
        if same_page(url) not in done:
            new.setdefault(same_page(url), url)
    return list(new.values())


def bucket_addresses() -> list[str]:
    from google.cloud import storage

    project = os.environ["DEV_PROJECT_ID"]
    credentials = None
    if not os.environ.get("AGENT_ROLE"):
        from linkcast.ctl import GcloudToken

        credentials = GcloudToken(subprocess.run).credentials(project)
    client = storage.Client(project=project, credentials=credentials)
    urls = []
    for blob in client.list_blobs(os.environ["DEV_BUCKET_NAME"], prefix=PREFIX):
        print(f"reading {blob.name}")
        urls += blob.download_as_text().split()
    return urls


def fetch(extra: Path | None) -> None:
    import httpx

    from linkcast.pipeline import extraction

    urls = bucket_addresses()
    if extra:
        urls += extra.read_text(encoding="utf-8").split()
    known = load()
    new = to_fetch(urls, known)
    print(f"{len(urls)} addresses, {len(new)} to extract")
    headers = {"User-Agent": extraction.USER_AGENT}
    with httpx.Client(headers=headers, timeout=20, follow_redirects=True) as http:
        for url in new:
            item = record(url, http, extraction.extract_with_report, source_name)
            known[item["id"]] = item
            save(known)
            print(f"{item['id']} {item.get('error', 'ok')}")


def titles() -> None:
    items = sorted(load().values(), key=lambda item: ("error" in item, item.get("source", ""), item.get("title", "")))
    for number, item in enumerate(items, 1):
        if "error" in item:
            print(f"{number:3} {item['id']}  FAILED {item['error']}: {item['url']}")
        else:
            print(f"{number:3} {item['id']}  {item['words']:5}w  {item['source']}: {item['title']}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("fetch").add_argument("--extra", type=Path)
    commands.add_parser("titles")
    args = parser.parse_args()
    if args.command == "fetch":
        fetch(args.extra)
    else:
        titles()
    return 0


if __name__ == "__main__":
    sys.exit(main())
