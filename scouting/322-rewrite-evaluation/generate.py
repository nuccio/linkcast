"""Write the texts of the dataset with the chain of ``rewrite.py`` and record every request (#322).

``run.sh generate --model M [--runs N] [--prompt FILE] [--split tuning|test|all]
[--only ID...] [--max-usd X] [--dry-run]``, by the maintainer in their own
terminal. No audio. ``run.sh prompt`` prints the prompts in use, to start a FILE
from. A run goes to ``data/runs/<run id>/`` (run, requests and texts, JSONL) and
then to ``dev/evaluation/runs/<run id>/``.
"""

import argparse
import contextlib
import hashlib
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

import checks
import common
from linkcast.pipeline import rewrite, sections
from linkcast.pipeline.step import StepContext, StepError

ATTEMPTS = 3
STEPS = [step for step, _ in rewrite.CHAIN] + ["opening"]
STRINGS = ("SYSTEM_INSTRUCTION", "RULES", "HOW_TO_WORK", "OPENING_INTRO")
DICTS = {"STEP_HEADS": rewrite.STEP_HEADS, "FUNCTIONAL": sections.FUNCTIONAL, "TECHNICAL": sections.TECHNICAL, "MAXIMA": sections.MAXIMA}


def current_prompt() -> dict:
    return {name: getattr(rewrite, name) for name in STRINGS} | {name: dict(value) for name, value in DICTS.items()}


def apply_prompt(overrides: dict) -> None:
    """Replace the parts of the prompt that a FILE names, in this process only."""
    for name, value in overrides.items():
        if name in STRINGS:
            setattr(rewrite, name, value)
        elif name in DICTS and set(value) <= set(DICTS[name]):
            DICTS[name].update(value)
        else:
            raise SystemExit(f"the prompt has no part {name} with these fields")


class Bucket(dict):
    """The files the rewrite step reads and writes, in memory."""

    def blob(self, name: str):
        store = self

        class Blob:
            def exists(self):
                return name in store

            def download_as_bytes(self):
                return store[name]

            def upload_from_string(self, data, **_):
                store[name] = data

        return Blob()


class NoDocument:
    """Firestore with nothing in it: the default model and the default sections."""

    exists = False

    def collection(self, _):
        return self

    document = collection

    def get(self, *_, **__):
        return self


class Recorder:
    """A Gemini client that keeps the numbers of every request."""

    def __init__(self, client):
        self.client, self.calls, self.models = client, [], self

    def generate_content(self, *, model, contents, config):
        row, started = {}, time.monotonic()
        try:
            response = self.client.models.generate_content(model=model, contents=contents, config=config)
        except Exception as error:
            row["error"] = f"{type(error).__name__} {getattr(error, 'code', '')}".strip()
            raise
        else:
            usage = response.usage_metadata
            for key, attribute in (
                ("in_tokens", "prompt_token_count"),
                ("cached_tokens", "cached_content_token_count"),
                ("out_tokens", "candidates_token_count"),
                ("thinking_tokens", "thoughts_token_count"),
            ):
                row[key] = getattr(usage, attribute, None) or 0
            candidates = response.candidates or []
            row["finish_reason"] = rewrite._name(candidates[0].finish_reason) if candidates else ""
            row["model_version"] = getattr(response, "model_version", None)
            return response
        finally:
            row["seconds"] = round(time.monotonic() - started, 2)
            self.calls.append(row)

    def note(self, step: str, attempt: int, error: str | None) -> None:
        self.calls[-1].update(step=step, position=STEPS.index(step) + 1, attempt=attempt)
        if error:
            self.calls[-1].setdefault("error", error)


@contextlib.contextmanager
def recorded(wait: float = 5):
    """The requests of the chain retried as the workflow retries a step, but one by one, and noted."""
    original = rewrite.generate

    def generate(client, model, content, step):
        for attempt in range(1, ATTEMPTS + 1):
            try:
                answer = original(client, model, content, step)
            except StepError as error:
                client.note(step, attempt, error.reason)
                if error.status != 503 or attempt == ATTEMPTS:
                    raise
                time.sleep(wait * attempt)
            else:
                client.note(step, attempt, None)
                return answer

    rewrite.generate = generate
    try:
        yield
    finally:
        rewrite.generate = original


def run_article(item: dict, client, model: str, run_id: str) -> tuple[list[dict], list[dict], str | None]:
    """The sections of one article, its requests, and why it failed, if it did."""
    article = item["id"]
    bucket = Bucket()
    blocks = {"version": 1, "blocks": item["blocks"]}
    bucket[f"dev/extraction/{article}.blocks.json"] = json.dumps(blocks).encode()
    bucket[f"dev/extraction/{article}.site.txt"] = item["source"].encode()
    bucket["input"] = f"{item['url']} \n{item['title']}\n".encode()
    context = StepContext(article, "dev", bucket, "input", item["url"], "")
    recorder = Recorder(client)
    failure, output = None, ""
    try:
        output = rewrite.run(context, recorder, NoDocument(), model).decode()
    except StepError as error:
        failure = error.reason
    head = {"run_id": run_id, "article": article, "text_id": f"{run_id}/{article}"}
    requests = [head | call for call in recorder.calls]
    if failure:
        return [], requests, failure
    saved = json.loads(bucket[f"dev/rewrite/{article}.sections.json"])
    found = {field["name"]: field["text"] for answer in saved["answers"] for field in answer["fields"]}
    found["title"] = output.split("\n")[1]
    limits = rewrite.maxima(sum(rewrite.words(block["text"]) for block in item["blocks"]))
    texts = [
        head
        | {
            "section": name,
            "text": found.get(name, ""),
            "words": rewrite.words(found.get(name, "")),
            "maximum": limits[name],
            "missing_apostrophes": checks.missing_apostrophes(found.get(name, "")),
            "missing_accents": checks.missing_accents(found.get(name, "")),
        }
        for name in sections.FIELDS
    ]
    return texts, requests, None


def estimate(items: list[dict], prices: dict) -> float:
    """A generous guess of the cost of one run, with nothing from the cache."""
    fixed = len(rewrite.SYSTEM_INSTRUCTION + rewrite.RULES + rewrite.HOW_TO_WORK) / 3.5
    total = 0.0
    for item in items:
        article = sum(len(block["text"]) for block in item["blocks"]) / 3.5
        for position in range(len(STEPS)):
            total += common.cost({"in_tokens": fixed + article + 350 * position, "out_tokens": 1500}, prices)[0]
    return total


def git(*arguments: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(common.HERE), *arguments], capture_output=True, text=True, check=False)


def one_run(run_id: str, items: list[dict], client, model: str, workers: int, header: dict, prices: dict, limit: float) -> float:
    """Run every article, save after each one, stop when the cost passes the limit."""
    folder = common.DATA / "runs" / run_id
    texts, requests, failed, spent = [], [], {}, 0.0
    # Written first too, so an interrupted run still says what it was.
    common.write_jsonl(folder / "run.jsonl", [header | {"run_id": run_id}])
    with ThreadPoolExecutor(max_workers=workers) as pool:
        pending = {pool.submit(run_article, item, client, model, run_id): item["id"] for item in items}
        for done in as_completed(pending):
            if done.cancelled():
                failed[pending[done]] = "not run: cost limit"
                continue
            found, calls, failure = done.result()
            texts += found
            requests += calls
            if failure:
                failed[pending[done]] = failure
            spent += sum(common.cost(call, prices)[0] for call in calls)
            common.write_jsonl(folder / "texts.jsonl", texts)
            common.write_jsonl(folder / "requests.jsonl", requests)
            print(f"{run_id} {pending[done]} {failure or 'ok'}  {spent:.3f} USD")
            if spent > limit:
                for future in pending:
                    future.cancel()
    versions = sorted({call["model_version"] for call in requests if call.get("model_version")})
    run = header | {"run_id": run_id, "model_versions": versions, "ended": datetime.now(timezone.utc).isoformat(), "failed": failed}
    common.write_jsonl(folder / "run.jsonl", [run])
    common.upload(folder, f"runs/{run_id}")
    return spent


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model")
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--prompt", type=Path)
    parser.add_argument("--split", choices=("tuning", "test", "all"))
    parser.add_argument("--only", nargs="+")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--max-usd", type=float, default=5.0)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--show-prompt", action="store_true")
    args = parser.parse_args()
    if args.show_prompt:
        print(json.dumps(current_prompt(), ensure_ascii=False, indent=2))
        return 0
    if not args.model:
        parser.error("--model is required")
    if args.prompt:
        apply_prompt(json.loads(args.prompt.read_text(encoding="utf-8")))
    # A test article is never used to change a prompt: with another prompt the test part has to be asked for.
    split = args.split or ("tuning" if args.prompt else "all")
    items = [item for item in common.load_dataset().values() if split in ("all", item["split"])]
    if args.only:
        items = [item for item in items if item["id"] in args.only]
    started = datetime.now(timezone.utc)
    prices = common.price(args.model, f"{started:%Y-%m-%d}")
    expected = args.runs * estimate(items, prices)
    print(f"{args.runs} run(s) of {len(items)} articles: {args.runs * len(items) * len(STEPS)} requests, about {expected:.2f} USD")
    if args.dry_run:
        return 0
    if expected > args.max_usd:
        print(f"above the limit of {args.max_usd} USD: raise it with --max-usd")
        return 2
    if os.environ.get("AGENT_ROLE"):
        print("generate: paid calls are run by the maintainer, from their own terminal", file=sys.stderr)
        return 2

    from google import genai
    from google.genai import types

    project = os.environ["DEV_PROJECT_ID"]
    client = genai.Client(
        enterprise=True,
        project=project,
        location=rewrite.LOCATION,
        credentials=common.credentials(project),
        http_options=types.HttpOptions(timeout=rewrite.REQUEST_TIMEOUT_MS),
    )
    prompt = current_prompt()
    header = {
        "dataset": common.DATASET,
        "dataset_sha256": common.DATASET_SHA256,
        "split": split,
        "articles": [item["id"] for item in items],
        "model": args.model,
        "config": {"thinking_level": "LOW", "max_output_tokens": rewrite.MAX_OUTPUT_TOKENS, "timeout_ms": rewrite.REQUEST_TIMEOUT_MS, "attempts": ATTEMPTS},
        "commit": git("rev-parse", "HEAD").stdout.strip(),
        "src_as_main": git("diff", "--quiet", "origin/main", "--", ":/src").returncode == 0,
        "prompt_version": rewrite.PROMPT_VERSION,
        "custom_prompt": bool(args.prompt),
        "prompt": prompt,
        "prompt_sha256": hashlib.sha256(json.dumps(prompt, sort_keys=True).encode()).hexdigest(),
        "prices": prices,
        "started": started.isoformat(),
    }
    spent, ids = 0.0, []
    with recorded():
        for number in range(1, args.runs + 1):
            run_id = f"{args.model}-{started:%Y%m%d-%H%M%S}-{number}"
            spent += one_run(run_id, items, client, args.model, args.workers, header, prices, args.max_usd - spent)
            ids.append(run_id)
            if spent > args.max_usd:
                break
    print(f"spent {spent:.3f} USD\nruns: {' '.join(ids)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
