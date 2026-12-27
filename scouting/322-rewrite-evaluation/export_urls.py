"""Export the article addresses of one user of one environment to the dev feed bucket (#322).

The maintainer runs it through ``run.sh export-urls --env dev|prod``, in their own
terminal. It asks for the address of the user and never prints or stores it. It
only reads Firestore of the chosen environment and writes one new object,
``dev/evaluation/addresses/urls-<env>-<time>.txt``, with one article address per
line and nothing else.
"""

import getpass
import os
import subprocess
import sys
from collections import Counter
from datetime import datetime, timezone
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from linkcast.ctl import GcloudToken, TokenError
from linkcast.pipeline.entry import users

PREFIX = "dev/evaluation/addresses/"


def same_page(url: str) -> str:
    """The key two addresses of one page share: no fragment, tracking parameter or final slash."""
    parts = urlsplit(url)
    query = urlencode([(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if not k.startswith("utm_")])
    return urlunsplit((parts.scheme, parts.netloc.lower(), parts.path.rstrip("/"), query, ""))


def is_app_page(url: str, app_domains: set[str]) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    return host.endswith(".run.app") or host in app_domains


def select(links, environment: str, app_domains: set[str]) -> tuple[list[str], Counter]:
    """The addresses to export, one per page, and how many links were left out and why."""
    counts, chosen = Counter(), {}
    for link in links:
        counts["links"] += 1
        url = (link.get("url") or "").strip()
        if link.get("environment") != environment or link.get("status") != "processed":
            counts["not processed"] += 1
        # The welcome episode: no workflow ran for it and it has no step output.
        elif not link.get("execution") and not link.get("outputs"):
            counts["welcome episode"] += 1
        elif is_app_page(url, app_domains):
            counts["app pages"] += 1
        elif same_page(url) in chosen:
            counts["duplicates"] += 1
        else:
            chosen[same_page(url)] = url
    return sorted(chosen.values()), counts


def export(address: str) -> None:
    from google.cloud import firestore, storage
    from google.cloud.firestore_v1.base_query import FieldFilter

    environment = os.environ["SOURCE_ENV"]
    source, destination = os.environ["SOURCE_PROJECT_ID"], os.environ["DEV_PROJECT_ID"]
    app_domains = {d.strip().lower() for d in os.environ.get("APP_DOMAINS", "").split(",") if d.strip()}
    login = GcloudToken(subprocess.run)

    database = firestore.Client(project=source, credentials=login.credentials(source))
    query = database.collection("links").where(filter=FieldFilter("user", "==", address))
    fields = ["environment", "status", "url", "execution", "outputs"]
    urls, counts = select((s.to_dict() or {} for s in query.select(fields).stream()), environment, app_domains)
    for name in ("links", "not processed", "welcome episode", "app pages", "duplicates"):
        print(f"{name}: {counts[name]}")
    if not urls:
        print("nothing to export: check the address")
        return

    bucket = storage.Client(project=destination, credentials=login.credentials(destination)).bucket(
        os.environ["DEV_BUCKET_NAME"]
    )
    name = f"{PREFIX}urls-{environment}-{datetime.now(timezone.utc):%Y%m%d-%H%M%S}.txt"
    bucket.blob(name).upload_from_string(
        "".join(f"{url}\n" for url in urls), content_type="text/plain; charset=utf-8", if_generation_match=0
    )
    print(f"exported {len(urls)} addresses to {name}")


def main() -> int:
    if os.environ.get("AGENT_ROLE"):
        print("export: run it from your own terminal, not from a Claude session", file=sys.stderr)
        return 2
    address = users.normalize(getpass.getpass("Address of your LinkCast user (not shown): "))
    if address is None:
        print("export: that is not an address", file=sys.stderr)
        return 2
    try:
        export(address)
    except TokenError as error:
        print(error, file=sys.stderr)
        return 1
    except Exception as error:  # noqa: BLE001 - never the message: it may carry the address
        print(f"export failed: {type(error).__name__}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
