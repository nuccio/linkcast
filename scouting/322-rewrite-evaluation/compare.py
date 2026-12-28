"""Compare two sets of runs, article by article (#322).

``run.sh compare --a RUN RUN --b RUN RUN [--judgements DIR...] [--price-date D]``.
The variation of a model is how much its own runs differ: a difference between
the two sets that is no larger is called within the variation. Each side needs
two runs for that to be measured. One line per article goes to
``data/summaries/``.
"""

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path
from statistics import mean

import checks
import common

SCORES = ("facts_share", "traps_share", "errors", "major_errors", "filler", "clarity")
NUMBERS = SCORES + (
    "words", "over_maximum", "missing_apostrophes", "missing_accents", "repeated_sentences",
    "thinking_tokens", "cost_usd", "cost_usd_no_cache",
)


def values(row: dict) -> dict:
    """The numbers of one text; a score only when it was judged."""
    found = dict(row)
    for share, part, whole in (("facts_share", "facts_present", "facts_total"), ("traps_share", "traps_avoided", "traps_total")):
        found[share] = row[part] / row[whole] if row.get(whole) else ""
    return {name: found[name] for name in NUMBERS if found.get(name, "") != ""}


def spread(found: list[float]) -> float | None:
    return max(found) - min(found) if len(found) > 1 else None


def compare(table: list[dict], a: list[str], b: list[str]) -> tuple[list[dict], list[dict]]:
    """The totals by metric, and the lines of each article; only articles every run has."""
    by_run = {run_id: {row["article"]: values(row) for row in table if row["run_id"] == run_id} for run_id in a + b}
    articles = sorted(set.intersection(*(set(found) for found in by_run.values())))
    totals, lines = [], []
    for name in NUMBERS:
        if not all(name in by_run[run_id][article] for run_id in a + b for article in articles):
            continue
        sides = [[mean(by_run[run_id][article][name] for article in articles) for run_id in side] for side in (a, b)]
        difference = mean(sides[1]) - mean(sides[0])
        within = max((value for value in map(spread, sides) if value is not None), default=None)
        verdict = "not measured" if within is None else "within variation" if abs(difference) <= within + 1e-9 else "differs"
        beyond = {"higher": 0, "lower": 0}
        for article in articles:
            sides_here = [[by_run[run_id][article][name] for run_id in side] for side in (a, b)]
            here = mean(sides_here[1]) - mean(sides_here[0])
            noise = max((value for value in map(spread, sides_here) if value is not None), default=None)
            if noise is not None and abs(here) > noise + 1e-9:
                beyond["higher" if here > 0 else "lower"] += 1
            lines.append({"article": article, "metric": name, "a": mean(sides_here[0]), "b": mean(sides_here[1]), "difference": here, "variation": "" if noise is None else noise})
        totals.append({"metric": name, "a": mean(sides[0]), "b": mean(sides[1]), "difference": difference, "variation": within, "verdict": verdict, "articles": len(articles)} | beyond)
    return totals, lines


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--a", nargs="+", required=True)
    parser.add_argument("--b", nargs="+", required=True)
    parser.add_argument("--judgements", nargs="*", default=[], type=Path)
    parser.add_argument("--price-date")
    args = parser.parse_args()
    totals, lines = compare(checks.rows(args.a + args.b, args.judgements, args.price_date), args.a, args.b)
    if not totals:
        print("the runs share no article")
        return 1
    print(f"a: {' '.join(args.a)}\nb: {' '.join(args.b)}\narticles: {totals[0]['articles']}")
    print(f"{'metric':20} {'a':>10} {'b':>10} {'b - a':>10} {'variation':>10}  verdict           articles b higher / lower")
    for row in totals:
        variation = "-" if row["variation"] is None else f"{row['variation']:.4g}"
        print(f"{row['metric']:20} {row['a']:10.4g} {row['b']:10.4g} {row['difference']:10.4g} {variation:>10}  {row['verdict']:17} {row['higher']} / {row['lower']}")
    stamp = f"{datetime.now(timezone.utc):%Y%m%d-%H%M%S}"
    path = common.DATA / "summaries" / stamp / "compare.csv"
    checks.write_csv(path, lines)
    print(path)
    common.upload(path.parent, f"summaries/{stamp}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
