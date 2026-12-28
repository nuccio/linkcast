# Evaluation dataset for the rewrite step (#322)

A frozen set of articles to test a change of prompt or model of the rewrite step. Its first use compares `gemini-3.8-flash` and `gemini-3.1-flash-lite`. The goal and the requirements are in #322; this file records how they are met.

## Decisions of the maintainer (2026-12-28)

- The addresses are the `processed` links of the maintainer's own user, in `dev` and `prod`, one per page.
- Left out: the welcome episode, the pages of the app and the articles that are not about AI or software.
- About 29 articles are expected. From 28 on the set is enough; below, it is topped up from [`articles.md`](../articles.md), with AI or software articles only.
- The titles are shown to the maintainer before the articles are frozen.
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

## What exists now

| Script | Reads | Writes | Paid calls |
| --- | --- | --- | --- |
| `export_urls.py` | Firestore `links` of the chosen environment, only the maintainer's | `dev/evaluation/addresses/urls-<env>-<time>.txt` in the dev feed bucket, addresses only | none |
| `dataset.py` | those files and the article pages | `data/candidates.jsonl`, ignored by git; `dev/evaluation/dataset-1/articles.jsonl` | none |

The scripts that call Gemini, the code checks, the judge and the comparison are not written yet. Each one is added to this table with the calls it makes; the expected total is under 15 dollars.

## dataset-1

In the dev feed bucket, under `dev/evaluation/dataset-1/`. An object is written once and never overwritten.

| Object | State |
| --- | --- |
| `articles.jsonl` | frozen on 2026-12-28: 30 articles, sha256 `7780104214a1b97cb7c68d2121751cfe594e580d591745525e1dd7e647f6ee26` |
| reference lists, planted errors, manifest | to be written; the manifest, with the hash of every file, seals the version |

## Format

`articles.jsonl` holds one JSON object per line:

| Field | Content |
| --- | --- |
| `id` | `a-` and ten characters of a hash of the address |
| `url`, `title`, `source` | the title and the source are the ones the rewrite prompt gets |
| `language` | `en` |
| `kind` | `announcement`, `release-notes`, `research`, `tutorial` or `opinion`, assigned by the session and approved with the titles |
| `split` | `tuning` (20) or `test` (10). A test article is never used to change a prompt |
| `words` | counted as the rewrite step counts them |
| `blocks` | `kind` and `text`, in article order |

The articles were extracted and cleaned with `extract_with_report` of the pipeline, at the code of `main` with `PROMPT_VERSION` 2. The split takes one article in three, in order of kind and then of `id`, so every kind is in both parts. The arXiv articles are abstract pages: the text holds the abstract and some text of the page that the cleanup leaves, as the pipeline gets it.

`data/candidates.jsonl` has the same fields without `kind`, `language` and `split`, and `error` for a page that could not be extracted.
