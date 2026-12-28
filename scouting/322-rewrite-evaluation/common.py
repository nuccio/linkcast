"""What the tools of the evaluation share: the dev bucket, JSONL files, the dataset and the prices (#322)."""

import hashlib
import json
import os
import subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
ROOT = "dev/evaluation/"
DATASET = "dataset-1"
DATASET_SHA256 = "8c270d6ae95820fd853d17ca3fc5df72e24bd5d7e9e098cc0e2a020ff0b38f16"
# Articles of the frozen file that no tool uses: the file never changes, so they are left out here.
EXCLUDED = {"a-3058cf74e8"}  # SIMA 2: the extracted page holds only acknowledgements and captions


def credentials(project: str):
    """The gcloud login of the maintainer; None, so Application Default Credentials, in a worker session."""
    if os.environ.get("AGENT_ROLE"):
        return None
    from linkcast.ctl import GcloudToken

    return GcloudToken(subprocess.run).credentials(project)


def dev_bucket():
    from google.cloud import storage

    project = os.environ["DEV_PROJECT_ID"]
    return storage.Client(project=project, credentials=credentials(project)).bucket(os.environ["DEV_BUCKET_NAME"])


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def jsonl(rows: list[dict]) -> str:
    return "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(jsonl(rows), encoding="utf-8")


def upload(directory: Path, prefix: str) -> None:
    """Every file of the folder as a new object under dev/evaluation/; an existing object is never replaced."""
    bucket = dev_bucket()
    for path in sorted(p for p in directory.rglob("*") if p.is_file()):
        name = f"{ROOT}{prefix}/{path.relative_to(directory).as_posix()}"
        bucket.blob(name).upload_from_filename(str(path), if_generation_match=0)
    print(f"uploaded to {ROOT}{prefix}/")


def load_dataset() -> dict[str, dict]:
    """The articles to evaluate by id, from the local copy or the bucket; the hash of the file is checked."""
    path = DATA / f"{DATASET}.jsonl"
    if not path.exists():
        data = dev_bucket().blob(f"{ROOT}{DATASET}/articles.jsonl").download_as_bytes()
        DATA.mkdir(exist_ok=True)
        path.write_bytes(data)
    if hashlib.sha256(path.read_bytes()).hexdigest() != DATASET_SHA256:
        raise SystemExit(f"{path} is not {DATASET}: delete it and run again")
    return {item["id"]: item for item in read_jsonl(path) if item["id"] not in EXCLUDED}


def price(model: str, date: str) -> dict:
    """The price of a model in force on a date (``YYYY-MM-DD``)."""
    table = json.loads((HERE / "prices.json").read_text(encoding="utf-8"))["models"]
    in_force = [entry for entry in table.get(model, []) if entry["from"] <= date]
    if not in_force:
        raise SystemExit(f"no price for {model} on {date}: add it to prices.json")
    return max(in_force, key=lambda entry: entry["from"])


def cost(tokens: dict, prices: dict) -> tuple[float, float]:
    """The cost of a request as billed, and as if nothing had come from the cache."""
    cached, read = tokens.get("cached_tokens", 0), tokens.get("in_tokens", 0)
    written = (tokens.get("out_tokens", 0) + tokens.get("thinking_tokens", 0)) * prices["output"]
    billed = (read - cached) * prices["input"] + cached * prices["cached"] + written
    return billed / 1e6, (read * prices["input"] + written) / 1e6
