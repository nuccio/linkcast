# Evaluation dataset for the rewrite step (#322)

A frozen set of articles to test a change of prompt or model of the rewrite step. Its first use compares `gemini-3.8-flash` and `gemini-3.1-flash-lite`. The goal and the requirements are in #322; this file records how they are met.

## Decisions of the maintainer (2026-12-28)

- The addresses are the `processed` links of the maintainer's own user, in `dev` and `prod`, one per page.
- Left out: the welcome episode, the pages of the app and the articles that are not about AI or software.
- About 29 articles are expected. From 28 on the set is enough; below, it is topped up from [`articles.md`](../articles.md), with AI or software articles only.
- The titles are shown to the maintainer before the articles are frozen.
- Release notes are left out: they reach the digest by mistake and will not be typical input. #322 lists them among the kinds, so this departs from it. The changelog post about Copilot for JetBrains is prose and counts as an announcement.
- Four articles linked from the maintainer's daily digest take their place. Of the 30, 22 come from the exported addresses, 4 from `articles.md` and 4 from the digest.
- Nothing changes on `main`: the chain of `rewrite.py` is reused, and the cached and thinking tokens are recorded apart.
- Before the reference lists the session stops, so that the maintainer sets its model to Opus.

## Commands

From this folder. `export-urls` runs in the maintainer's own terminal and asks for the address of the user, which is not shown, printed or stored.

```bash
./run.sh export-urls --env dev
```

```bash
./run.sh export-urls --env prod
```

```bash
./run.sh fetch                 # extracts the exported addresses; --extra FILE adds more
```

```bash
./run.sh titles
```

```bash
./run.sh freeze                # the articles of data/selection.tsv into dataset-1
```

```bash
./run.sh seal --planted planted-20261228-222029    # the manifest; done once for dataset-1
```

Tests, from the root of the repository:

```bash
uv run pytest scouting/322-rewrite-evaluation
```

## Scripts and their calls

| Script | Reads | Writes (bucket paths are under `dev/evaluation/`) | Paid calls |
| --- | --- | --- | --- |
| `export_urls.py` | Firestore `links` of the chosen environment, only the maintainer's | `addresses/urls-<env>-<time>.txt`, addresses only | none |
| `dataset.py` | those files and the article pages | `data/candidates.jsonl`; `dataset-1/articles.jsonl`, `dataset-1/manifest.json` | none |
| `generate.py` | dataset-1 | `runs/<run id>/` | 7 requests per article and run, more when one is retried |
| `checks.py` | runs, judgements | `summaries/<time>/summary.csv` | none |
| `judge.py` | dataset-1, runs, `data/references.jsonl` | `judgements/<judgement id>/`; `runs/planted-<time>/`; `dataset-1/references/<time>.jsonl` | `gemini` only: one request per article |
| `compare.py` | runs, judgements | `summaries/<time>/compare.csv` | none |

`data/` is git-ignored. `generate` and `judge gemini` print the requests and the expected cost first and stop above `--max-usd` (5 by default); they run only in the maintainer's own terminal. The prices are in `prices.json`, with the date they were read; `gemini-3.8-flash` doubles on 2027-01-01. The first use, two runs of each model, is 840 requests and about 6 USD in 2026, about 10 from 2027. The total expected in #322 is under 15 USD.

## Generating

```bash
./run.sh generate --model gemini-3.8-flash --runs 2
```

```bash
./run.sh generate --model gemini-3.1-flash-lite --runs 2
```

`--dry-run` prints the estimate only, `--only ID...` takes some articles, `--split tuning|test|all` a part of the dataset. `--prompt FILE` replaces parts of the prompt with those of a JSON file in the form `./run.sh prompt` prints; then only the tuning articles are used, unless `--split` says otherwise.

The chain is `rewrite.run` of the pipeline with the default sections, the files in memory and no Firestore. One thing differs: a request that fails with a transient or unusable answer is retried alone, up to three times, where the workflow runs the whole step again. Every attempt is recorded.

## Judging

1. The reference lists go into `data/references.jsonl`, one line per article: `{"article", "facts": [{"id", "text", "passage"}], "traps": [...]}`, 8 to 12 facts and 3 to 5 traps. `./run.sh judge references` checks that every passage is in its article; `--upload` saves the lists that are not yet in the bucket as a new object.
2. `./run.sh judge prepare --runs RUN... [--only ID...]` writes `data/judge/<id>/inputs/`, one file per article with the criteria, the article, the list and the versions in random order. The key is in `key.json`: a session that judges does not open it, nor the runs, before `collect`.
3. Opus, in a session, reads each input and writes `judgements/<article>.json`. A Gemini judge is `./run.sh judge gemini <id> --model MODEL`. It thinks at level HIGH; the cost it prints first counts 5,000 thinking tokens per version, a guess; in the calibration it was more than twice the real cost for four versions.
4. `./run.sh judge collect <id> --judge opus --judge-version MODEL` checks every file, drops the errors without a quote that exists, then opens the key and writes `judgements.jsonl` and `errors.jsonl`.

A filler sentence has no passage in the article: it counts apart, when its words are in the text. This is a choice of the session, beyond #322.

**Calibration.** `./run.sh judge plant --from RUN --spec FILE` copies some texts of a run with errors put in: one line per error, `{"article", "section", "kind", "old", "new"}`. A relative `FILE` starts from the root of the repository. The planted run is judged alone, then `./run.sh judge recall <id> --planted RUN` says how many were found. A judge that misses more than one in five is not used.

### Outcome of the calibration (2026-12-29)

Eight `tuning` articles, 16 planted errors, two judges. Both are usable.

| Judge | Planted errors found | Cost |
| --- | --- | --- |
| Opus 5.6, in a session | 16 of 16 | no API cost |
| `gemini-4-argon`, thinking HIGH | 15 of 16 | 2.98 USD: 1.01 for the planted texts, 1.97 for the four runs |

Averages per text on the four real runs, Opus / Argon:

| Run | Facts present | Traps avoided | Errors | Major errors | Filler | Clarity |
| --- | --- | --- | --- | --- | --- | --- |
| `gemini-3.8-flash`, 1 | 94% / 87% | 100% / 100% | 1.12 / 0.50 | 0.12 / 0 | 0.12 / 0 | 3.9 / 4.9 |
| `gemini-3.8-flash`, 2 | 87% / 81% | 100% / 97% | 1.12 / 0.62 | 0.12 / 0 | 0 / 0 | 3.9 / 4.6 |
| `gemini-3.1-flash-lite`, 1 | 82% / 68% | 94% / 92% | 2.88 / 1.25 | 0.12 / 0 | 1.12 / 0.62 | 3.2 / 4.0 |
| `gemini-3.1-flash-lite`, 2 | 82% / 59% | 89% / 93% | 2.88 / 1.88 | 0.75 / 0.88 | 1.12 / 0.75 | 3.1 / 3.5 |

The two judges rank the versions alike: both runs of `gemini-3.8-flash` are ahead of both runs of `gemini-3.1-flash-lite` in facts, errors, filler and clarity. They agree on 85% of the single facts. Opus reports about twice the errors and Argon counts fewer facts as present, so scores of different judges are never mixed. The judgements are `j-20261228-222035` and `j-20261228-221927` (Opus), `j-20261228-222449` and `j-20261228-222457` (Argon).

## Result of the first use (2026-12-29)

Two runs of each model on the 29 articles, default sections, judged by `gemini-4-argon` (judgements `j-20261228-222457`, `-231217` and `-231219`). Averages per text:

| Measure | `gemini-3.8-flash` | `gemini-3.1-flash-lite` |
| --- | --- | --- |
| Facts present | 82% | 68% |
| Traps avoided | 98% | 96% |
| Errors | 0.41 | 1.19 |
| Major errors (within variation) | 0.09 | 0.34 |
| Filler sentences | 0.03 | 0.48 |
| Clarity by ear, 1 to 5 | 4.6 | 3.7 |
| Words | 533 | 605 |
| Sections over their maximum | 0.22 | 0.98 |
| Missing apostrophes, missing accents | 0.36, 0.93 | 0, 0 |
| Seconds of the seven requests | 31 | 24 |
| Cost, USD, prices of 2026 | 0.031 | 0.018 |
| Cost, USD, prices from 2027-01-01 | 0.063 | 0.018 |

The 9 `test` articles alone give the same order: facts 76% and 67%, errors 0.39 and 0.89.

The summaries are `summaries/20261228-235758/compare.csv` and `summaries/20261228-235800/summary.csv`. Those of `-235735` and `-235737` have no scores: ignore them.

The whole evaluation cost 10.97 USD: 2.88 of generation and 8.09 of the Gemini judge.

### Recommendation

**Use `gemini-3.8-flash`.** It holds more facts, makes a third of the errors, adds almost no filler and reads better. `gemini-3.1-flash-lite` costs 41% less in 2026 and 71% less from 2027, and never drops an accent or an apostrophe.

The default on `main` became `gemini-3.1-flash-lite` while this evaluation ran (#323), so following the recommendation means changing it back. That is a decision of the maintainer: #322 changes nothing on `main`.

**Decision of the maintainer (2026-12-29):** the default stays `gemini-3.1-flash-lite`.

### What a better prompt or check could remove

Counted on the 20 `tuning` articles only.

| Problem | Where | Possible change |
| --- | --- | --- |
| Texts with no accented letter at all: 6 of 40 | `gemini-3.8-flash` | A check in the code that asks again for a text with no accent. A prompt alone did not do it |
| Filler: 25 of 78 errors, 11 of them in `open_questions` | `gemini-3.1-flash-lite` | Forbid sentences that say the article does not mention something, or that close a section. The prompt already allows an empty field |
| Sections over their maximum, `maturity` in 13 texts of 40 | `gemini-3.1-flash-lite` | A stricter limit in the prompt, or a check in the code |
| Distorted statements: the most frequent error, 9 of 17 and 37 of 78 | both, mostly `results`, `approach` and `limits` | Ask to keep with each claim its condition and unit, and not to merge separate items. To be tested: it may be a limit of the model |

The dropped facts are the largest gap between the models, and nothing here shows that a prompt would close it.

## Reading the results

`./run.sh check RUN... [--judgements DIR...]` writes one CSV line per text. `./run.sh compare --a RUN RUN --b RUN RUN` averages each measure over the articles every run has: a difference no larger than that between two runs of the same model is "within variation". `--price-date 2027-01-01` gives the costs at the new prices.

The apostrophe and accent counts look for the commonest words only: they compare runs and prove nothing about a single text.

## dataset-1

In the dev feed bucket, under `dev/evaluation/dataset-1/`. An object is written once and never overwritten.

| Object | State |
| --- | --- |
| `articles.jsonl` | frozen on 2026-12-28: 30 articles, sha256 `8c270d6ae95820fd853d17ca3fc5df72e24bd5d7e9e098cc0e2a020ff0b38f16`. It replaces a first write of the same day, with release notes, deleted by the maintainer before any use |
| `references/<time>.jsonl` | the 30 reference lists, written by Opus 5.6 in a Claude Code session on 2026-12-28, in 7 objects; joined, they are `data/references.jsonl` |
| planted errors | 16, in `runs/planted-20261228-222029/`. `runs/planted-20261228-222013/` is an empty run: ignore it |
| `manifest.json` | written on 2026-12-29, sha256 `097361ff4312412bbd5fdcfb4ecd301b0df88cbc76e308511147e2cf7d683fe1`: the 11 files of the version, each with its size and sha256. The version is sealed: new articles make `dataset-2` |

`a-3058cf74e8` (SIMA 2, part `test`) is in the file and in no tool (`EXCLUDED` in `common.py`): its extracted page holds only acknowledgements and captions. So 29 articles are evaluated, 20 `tuning` and 9 `test`. Decided by the maintainer on 2026-12-28.

## Format

`articles.jsonl` holds one JSON object per line:

| Field | Content |
| --- | --- |
| `id` | `a-` and ten characters of a hash of the address |
| `url`, `title`, `source` | the title and the source are the ones the rewrite prompt gets |
| `language` | `en` |
| `kind` | `announcement` (10), `research` (9), `tutorial` (7) or `opinion` (4), assigned by the session and approved with the titles. The script also accepts `release-notes` |
| `split` | `tuning` (20) or `test` (10). A test article is never used to change a prompt |
| `words` | counted as the rewrite step counts them |
| `blocks` | `kind` and `text`, in article order |

The articles were extracted and cleaned with `extract_with_report` of the pipeline, at the code of `main` with `PROMPT_VERSION` 2. The split takes one article in three, in order of kind and then of length, so both parts hold every kind, short articles and long ones. The arXiv articles are abstract pages: the text holds the abstract and some text of the page that the cleanup leaves, as the pipeline gets it.

The other files of the version, one JSON object per line:

| File | Fields |
| --- | --- |
| `references/<time>.jsonl` | `article`; `facts` and `traps`, each a list of `id`, `text`, `passage` (words of the article) |
| `runs/planted-…/planted.jsonl` | `id`, `article`, `section`, `kind` (`false`, `distorted`, `figure`, `attribution`, `filler`), `statement` |
| `runs/planted-…/texts.jsonl` | the texts that hold the planted errors, in the form of the texts of a run |

The files of a run and of a judgement:

| File | One line for | Fields |
| --- | --- | --- |
| `runs/<run id>/run.jsonl` | the run | `model`, `model_versions`, `config`, `commit`, `prompt_version`, `prompt`, `prompt_sha256`, `prices`, `started`, `ended`, `failed` and the dataset |
| `runs/<run id>/requests.jsonl` | a request | `step`, `position`, `attempt`, `in_tokens`, `cached_tokens`, `out_tokens`, `thinking_tokens`, `seconds`, `finish_reason`, `model_version` |
| `runs/<run id>/texts.jsonl` | a section | `article`, `section`, `text`, `words`, `maximum`, `missing_apostrophes`, `missing_accents` |
| `judgements/<id>/judgements.jsonl` | a judged text | `judge`, `judge_model_version`, `criteria_version`, `clarity`, `facts_present`, `traps_avoided`, the totals, `errors`, `major_errors`, `filler` |
| `judgements/<id>/errors.jsonl` | an error | `section`, `kind`, `severity`, `statement`, `passage` |

`checks.py` counts apostrophes and accents again from the text, so the counts stored in a run can differ from those of a later summary.

`data/candidates.jsonl` has the same fields as `articles.jsonl` without `kind`, `language` and `split`, and `error` for a page that could not be extracted.
