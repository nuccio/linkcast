"""Extract the articles of the evaluation dataset and list their titles (#322).

``run.sh fetch [--extra FILE]`` reads the address lists in
``dev/evaluation/addresses/`` of the dev feed bucket, adds the addresses of FILE,
and downloads, extracts and cleans each new one with the pipeline's own code. No
model is called. ``run.sh titles`` lists what there is. The articles stay in
``data/candidates.jsonl``, which git ignores.

``run.sh freeze`` writes the articles named in ``data/selection.tsv`` (id, kind,
language) to ``dev/evaluation/dataset-1/articles.jsonl``, each in its split. The
object is never overwritten.

``run.sh seal --planted RUN`` closes the version: it writes, once, the manifest
with the sha256 of every file of it, as read from the bucket.
"""

import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import common
from common import dev_bucket
from export_urls import PREFIX, same_page
from linkcast.pipeline.step import StepError, source_name

DATA = Path(__file__).resolve().parent / "data"
CANDIDATES = DATA / "candidates.jsonl"
SELECTION = DATA / "selection.tsv"
VERSION = "dataset-1"
FROZEN = f"dev/evaluation/{VERSION}/articles.jsonl"
MANIFEST = f"dev/evaluation/{VERSION}/manifest.json"
KINDS = ("announcement", "release-notes", "research", "tutorial", "opinion")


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
    bucket = dev_bucket()
    urls = []
    for blob in bucket.client.list_blobs(bucket, prefix=PREFIX):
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


def frozen(candidates: dict[str, dict], selection: str) -> list[dict]:
    """The records of a version of the dataset, in a fixed order, with their split."""
    records = {}
    for line in selection.splitlines():
        key, kind, language = line.split("\t")
        item = candidates.get(key)
        if item is None or "error" in item or key in records or kind not in KINDS:
            raise ValueError(f"cannot freeze {key} as {kind}")
        fields = ("url", "title", "source", "words", "blocks")
        records[key] = {"id": key, "kind": kind, "language": language} | {name: item[name] for name in fields}
    # One in three for the test, in order of kind and then of length: both parts hold every kind,
    # short articles and long ones.
    ordered = sorted(records.values(), key=lambda item: (KINDS.index(item["kind"]), item["words"], item["id"]))
    for number, item in enumerate(ordered):
        item["split"] = "test" if number % 3 == 2 else "tuning"
    return ordered


def freeze() -> None:
    records = frozen(load(), SELECTION.read_text(encoding="utf-8"))
    data = "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in records).encode("utf-8")
    blob = dev_bucket().blob(FROZEN)
    # Fails when the object exists: a version never changes.
    blob.upload_from_string(data, content_type="application/jsonl; charset=utf-8", if_generation_match=0)
    if blob.download_as_bytes() != data:
        raise SystemExit("freeze: the object read back differs")
    print(f"{len(records)} articles in {FROZEN}, sha256 {hashlib.sha256(data).hexdigest()}")
    for item in records:
        print(f"{item['split']:6} {item['kind']:13} {item['words']:5}w  {item['title']}")


def seal(planted: str) -> None:
    """The manifest of the version: the articles, the reference lists and the set of planted errors."""
    bucket = common.dev_bucket()
    lists, errors = (
        sorted(blob.name for blob in bucket.list_blobs(prefix=prefix))
        for prefix in (f"{common.ROOT}{VERSION}/references/", f"{common.ROOT}runs/{planted}/")
    )
    if f"{common.ROOT}runs/{planted}/planted.jsonl" not in errors:
        raise SystemExit(f"seal: no planted errors in the run {planted}")
    content = {name: bucket.blob(name).download_as_bytes() for name in [FROZEN, *lists, *errors]}
    if hashlib.sha256(content[FROZEN]).hexdigest() != common.DATASET_SHA256:
        raise SystemExit(f"seal: {FROZEN} is not {VERSION}")
    listed = [json.loads(line)["article"] for name in lists for line in content[name].decode("utf-8").splitlines() if line]
    articles = {json.loads(line)["id"] for line in content[FROZEN].decode("utf-8").splitlines() if line}
    missing = sorted(articles - common.EXCLUDED - set(listed))
    if missing or len(listed) != len(set(listed)):
        raise SystemExit(f"seal: articles without a list: {missing}; lists given twice: {len(listed) - len(set(listed))}")
    manifest = {
        "version": VERSION,
        "sealed": f"{datetime.now(timezone.utc):%Y-%m-%d}",
        "excluded": sorted(common.EXCLUDED),
        "files": [{"name": name, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()} for name, data in content.items()],
    }
    data = (json.dumps(manifest, indent=1) + "\n").encode("utf-8")
    # Fails when the object exists: a version is sealed once.
    bucket.blob(MANIFEST).upload_from_string(data, content_type="application/json", if_generation_match=0)
    print(f"{len(content)} files in {MANIFEST}, sha256 {hashlib.sha256(data).hexdigest()}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("fetch").add_argument("--extra", type=Path)
    commands.add_parser("titles")
    commands.add_parser("freeze")
    commands.add_parser("seal").add_argument("--planted", required=True)
    args = parser.parse_args()
    if args.command == "fetch":
        fetch(args.extra)
    elif args.command == "freeze":
        freeze()
    elif args.command == "seal":
        seal(args.planted)
    else:
        titles()
    return 0


if __name__ == "__main__":
    sys.exit(main())
