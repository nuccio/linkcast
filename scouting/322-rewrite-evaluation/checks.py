"""The checks by code of a text, and the CSV summary of one or more runs (#322).

``run.sh check RUN... [--judgements DIR...] [--price-date YYYY-MM-DD]`` writes one
line per text into ``data/summaries/``. The apostrophe and accent counts are
heuristics on the commonest words, so they are for comparing runs, not a proof.
"""

import argparse
import csv
import re
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import common

# The accented letters are escapes: the repository is written in English.
VOWEL = "[aeiouh\u00e0\u00e8\u00e9\u00ec\u00f2\u00f9]"
# Words that are elided before a vowel: without the apostrophe, or with a space after it, the voice splits them.
ELIDED = re.compile(rf"\b(?:l|dell|nell|all|sull|dall|quell|quest|c|d|com|dov|anch|quant)(?:\s+|['’]\s+)(?={VOWEL})", re.IGNORECASE)
# A benchmark whose name starts with the letter C, not an elision.
NAMED = re.compile(r"\bC Eval\b")
# Verbs and adjectives that end like a noun in -\u00e0 and are right without it.
NOT_NOUNS = {"disabilita", "riabilita", "prestabilita", "esplicita", "implicita"}
PO = re.compile(r"\bpo\b(?!['’])", re.IGNORECASE)
UNACCENTED = re.compile(
    r"\b(?:piu|perche|poiche|affinche|benche|finche|cosi|gia|puo|cioe|pero|citta|societa|realta|verita|liberta|difficolta"
    r"|facolta|volonta|proprieta|varieta|priorita|complessita|modalita|identita|comunita|necessita|universita|lunedi"
    r"|martedi|mercoledi|giovedi|venerdi|potra|dovra|verra|avra|fara|\w{3,}(?:bilita|ivita|acita|ocita|alita|icita))\b",
    re.IGNORECASE,
)
E_APOSTROPHE = re.compile(r"\be['’](?!\w)", re.IGNORECASE)
ACCENTED = re.compile("[\u00e0\u00e8\u00e9\u00ec\u00f2\u00f9]", re.IGNORECASE)
OPENING = ("who", "what", "maturity", "key_result")


def missing_apostrophes(text: str) -> int:
    text = NAMED.sub("", text)
    return len(ELIDED.findall(text)) + len(PO.findall(text))


def missing_accents(text: str) -> int:
    words = [word for word in UNACCENTED.findall(text) if word.lower() not in NOT_NOUNS]
    return len(words) + len(E_APOSTROPHE.findall(text))


def sentences(text: str) -> list[frozenset]:
    """The sentences of four words or more, each as its set of words."""
    found = (frozenset(re.findall(r"\w+", part.lower())) for part in re.split(r"[.!?\n]+", text))
    return [words for words in found if len(words) >= 4]


def repeated(texts: list[str]) -> int:
    """Sentences that say again what an earlier one says, with nearly the same words."""
    seen, count = [], 0
    for sentence in (s for text in texts for s in sentences(text)):
        if any(len(sentence & other) / len(sentence | other) >= 0.8 for other in seen):
            count += 1
        else:
            seen.append(sentence)
    return count


def repetitions(by_section: dict[str, str]) -> int:
    """Within the body and within the opening: the opening may say again what the body says."""
    body = [text for name, text in by_section.items() if name not in OPENING and name != "title"]
    return repeated(body) + repeated([by_section.get(name, "") for name in OPENING])


def run_folder(run_id: str) -> Path:
    folder = common.DATA / "runs" / run_id
    if not folder.is_dir():
        raise SystemExit(f"no run {run_id} in {folder.parent}")
    return folder


def rows(run_ids: list[str], judgement_dirs: list[Path] = (), price_date: str | None = None) -> list[dict]:
    """One row per text of the runs, with the checks, the tokens, the cost and the judge's scores."""
    dataset = common.load_dataset()
    judged = {}
    for folder in judgement_dirs:
        if not (Path(folder) / "judgements.jsonl").is_file():
            raise SystemExit(f"no judgements.jsonl in {Path(folder).resolve()}: a relative path starts from the root of the repository")
        for item in common.read_jsonl(Path(folder) / "judgements.jsonl"):
            judged[item["run_id"], item["article"]] = item
    result = []
    for run_id in run_ids:
        folder = run_folder(run_id)
        run = common.read_jsonl(folder / "run.jsonl")[0]
        prices = common.price(run["model"], price_date or run["started"][:10])
        texts, requests = defaultdict(dict), defaultdict(list)
        for item in common.read_jsonl(folder / "texts.jsonl"):
            texts[item["article"]][item["section"]] = item
        for item in common.read_jsonl(folder / "requests.jsonl"):
            requests[item["article"]].append(item)
        for article, by_section in texts.items():
            spoken = {name: item["text"] for name, item in by_section.items()}
            row = {
                "run_id": run_id,
                "model": run["model"],
                "article": article,
                "split": dataset[article]["split"],
                "kind": dataset[article]["kind"],
                "article_words": dataset[article]["words"],
                "words": sum(item["words"] for item in by_section.values()),
                "over_maximum": sum(item["words"] > item["maximum"] for item in by_section.values()),
                "missing_apostrophes": sum(missing_apostrophes(text) for text in spoken.values()),
                "missing_accents": sum(missing_accents(text) for text in spoken.values()),
                "no_accent": int(not ACCENTED.search(" ".join(spoken.values()))),
                "repeated_sentences": repetitions(spoken),
                "requests": len(requests[article]),
            }
            for key in ("in_tokens", "cached_tokens", "out_tokens", "thinking_tokens"):
                row[key] = sum(item.get(key, 0) for item in requests[article])
            billed, uncached = zip(*(common.cost(item, prices) for item in requests[article]))
            row["cost_usd"], row["cost_usd_no_cache"] = round(sum(billed), 6), round(sum(uncached), 6)
            score = judged.get((run_id, article), {})
            row["clarity"] = score.get("clarity", "")
            row["facts_present"] = len(score["facts_present"]) if score else ""
            row["facts_total"] = score.get("facts_total", "")
            row["traps_avoided"] = len(score["traps_avoided"]) if score else ""
            row["traps_total"] = score.get("traps_total", "")
            row["errors"] = score.get("errors", "")
            row["major_errors"] = score.get("major_errors", "")
            row["filler"] = score.get("filler", "")
            result.append(row)
    return result


def write_csv(path: Path, table: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(table[0]))
        writer.writeheader()
        writer.writerows(table)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", nargs="+")
    parser.add_argument("--judgements", nargs="*", default=[], type=Path)
    parser.add_argument("--price-date")
    args = parser.parse_args()
    table = rows(args.runs, args.judgements, args.price_date)
    if not table:
        print("no text in these runs")
        return 1
    stamp = f"{datetime.now(timezone.utc):%Y%m%d-%H%M%S}"
    path = common.DATA / "summaries" / stamp / "summary.csv"
    write_csv(path, table)
    for run_id in args.runs:
        part = [row for row in table if row["run_id"] == run_id]
        totals = {key: sum(row[key] for row in part) for key in ("missing_apostrophes", "missing_accents", "no_accent", "over_maximum", "repeated_sentences", "cost_usd", "cost_usd_no_cache")}
        print(run_id, f"texts={len(part)}", " ".join(f"{key}={round(value, 4)}" for key, value in totals.items()))
    print(path)
    common.upload(path.parent, f"summaries/{stamp}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
