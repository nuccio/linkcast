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

Tests, from the root of the repository:

```bash
uv run pytest scouting/322-rewrite-evaluation
```

## Scripts and their calls

| Script | Reads | Writes (bucket paths are under `dev/evaluation/`) | Paid calls |
| --- | --- | --- | --- |
| `export_urls.py` | Firestore `links` of the chosen environment, only the maintainer's | `addresses/urls-<env>-<time>.txt`, addresses only | none |
| `dataset.py` | those files and the article pages | `data/candidates.jsonl`; `dataset-1/articles.jsonl` | none |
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
3. Opus, in a session, reads each input and writes `judgements/<article>.json`. A Gemini judge is `./run.sh judge gemini <id> --model MODEL`.
4. `./run.sh judge collect <id> --judge opus --judge-version MODEL` checks every file, drops the errors without a quote that exists, then opens the key and writes `judgements.jsonl` and `errors.jsonl`.

A filler sentence has no passage in the article: it counts apart, when its words are in the text. This is a choice of the session, beyond #322.

**Calibration.** `./run.sh judge plant --from RUN --spec FILE` copies some texts of a run with errors put in: one line per error, `{"article", "section", "kind", "old", "new"}`. The planted run is judged alone, then `./run.sh judge recall <id> --planted RUN` says how many were found. A judge that misses more than one in five is not used. The judge model is chosen at that point, among the Gemini 4 models of `prices.json`; whether each one answers in the project is not tested.

## Reading the results

`./run.sh check RUN... [--judgements DIR...]` writes one CSV line per text. `./run.sh compare --a RUN RUN --b RUN RUN` averages each measure over the articles every run has: a difference no larger than that between two runs of the same model is "within variation". `--price-date 2027-01-01` gives the costs at the new prices.

The apostrophe and accent counts look for the commonest words only: they compare runs and prove nothing about a single text.

## dataset-1

In the dev feed bucket, under `dev/evaluation/dataset-1/`. An object is written once and never overwritten.

| Object | State |
| --- | --- |
| `articles.jsonl` | frozen on 2026-12-28: 30 articles, sha256 `8c270d6ae95820fd853d17ca3fc5df72e24bd5d7e9e098cc0e2a020ff0b38f16`. It replaces a first write of the same day, with release notes, deleted by the maintainer before any use |
| `references/<time>.jsonl` | the 30 reference lists, written by Opus 5.6 in a Claude Code session on 2026-12-28, in 7 objects; joined, they are `data/references.jsonl` |
| planted errors, manifest | to be written; the manifest, with the hash of every file, seals the version |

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

`data/candidates.jsonl` has the same fields without `kind`, `language` and `split`, and `error` for a page that could not be extracted.
