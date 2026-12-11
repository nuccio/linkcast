# linkcast

Turns links to articles, mostly in English, into a private podcast feed: the text of each article is extracted, translated into Italian and read by a synthetic voice, one episode per article. Planned stack: Python on Cloud Run, Firebase (Firestore) for the data, Cloud Storage for the MP3 files, Cloud Translation and Cloud Text-to-Speech, all on a personal GCP project. The repository holds the first piece of application code, the feed service (see `README.md`); the backlog is in the issues, with the milestones `MVP` and `Release 1`.

## Language

- **Talk to the maintainer in Italian**: replies, questions, explanations, summaries in chat.
- **Everything written into the repository and on GitHub is in English**: documentation, issues, pull requests, comments, commit messages, log messages, code comments, docstrings, identifiers and error messages. Italian is used only in the conversation with the maintainer, and in the files listed as exceptions in `tests/test_repository_language.py`.

## Commands

```bash
python3 -m pip install pytest             # test dependencies of the repository checks
python3 -m pytest tests                   # repository checks, from the repository root
uv sync --frozen                          # service dependencies from uv.lock (Python 3.13)
uv run pytest tests/app                   # service and pipeline tests, from the repository root
uv lock --check                           # uv.lock matches pyproject.toml
```

The service runs in the container built from `Dockerfile` (gunicorn, `linkcast.app:create_app()`); it needs `FEED_TOKEN` and `AUDIO_BUCKET`, see `.env.example`. Sessions never run it against the real GCP project. The jobs in `.github/workflows/tests.yml` are `Repository checks` (`python -m pytest tests`) and `Service tests` (`uv sync --frozen`, `uv run pytest tests/app`). No linter yet.

## Layout

- `src/linkcast/`: the feed service: `app.py` (routes, configuration, request log), `token.py` (feed token check), `storage.py` (reads the bucket), `feed.py` (RSS).
- `src/linkcast/pipeline/`: the walking skeleton of the core workflow (#111): `entry/` (the Cloud Run function `linkcast-entry-<env>`, deployed from source, no Dockerfile), `digest_reader/` (the private Cloud Run function `linkcast-digest-reader-<env>` of #151, deployed from source, started daily by Cloud Scheduler: reads the digest page of the day from Notion and starts the workflow, at most `DIGEST_MAX_ITEMS` per day, records in Firestore `digest_imports`), `step.py` and one module per step (`extraction.py` ... `feed.py`, including `abstract.py` of #159, the optional step that asks Gemini on Vertex AI for an Italian abstract of a link sent without a brief: real in dev, mocks in prod via `MOCK_STEPS`), `text.py` (chunking for the Google APIs), `workflow.yaml` (the Workflows definition `linkcast-episode-<env>`), `dockerfiles/` (one per step), `cloudbuild.yaml`, `step_runs.schema.json`. Design: `docs/core-workflow.md`; diagram in `docs/diagrams/`. `config/dev.env` and `config/prod.env` hold its limits and parameters.
- `tests/app/`: tests of the service, run with `uv run pytest tests/app`; `tests/app/test_pipeline_*.py`: tests of the pipeline entry, the digest reader and the steps; `tests/pipeline/`: checks of the workflow, `pipeline-deploy.sh` (never run) and the runbook.
- `tests/`: repository checks, `test_infra_runbook.py` checks that the twelve steps of `infra/setup.md` are present and in order, that the internal links of it and of `docs/gcp-project.md` resolve, and that neither holds a project id, bucket name, service address or token (the identifier checks cover `infra/env.example.sh` too); `test_gitignore.py` checks that the local `setup.sh` is ignored while the runbook and the example are not; `test_repository_language.py` enforces the English-only rule, `test_workflow_doc.py` checks the internal links of the workflow document, its length (at most 300 lines) and that the default path, the cost estimate, the scouting rule, the Opus rule and the lite path are in it and in this file.
- `docs/maintainer-agent-workflow.md`: the rules of the maintainer's Claude sessions.
- `infra/`: the runbook `setup.md` (run by the maintainer by hand, never by a session), the example environment file `env.example.sh` (copied to a local, ignored `setup.sh`) and the test MP3.
- `assets/cover-art/`: the podcast cover, SVG source and PNG renders from 64 to 3000 pixels; `tests/test_cover_assets.py` checks that every PNG is square, RGB and of its size.
- `docs/gcp-project.md`: the GCP project and what the runbook creates; `docs/diagrams/`: diagrams of the designs.
- `gcp-deploy.sh`, `tests/test_gcp_deploy.py`: the script the maintainer runs by hand on the Mac, with `dev` or `prod`, to rebuild with Cloud Build and redeploy the feed service `linkcast-feed-<env>`, and its test, which reads the text of the script and never runs it.
- `pipeline-deploy.sh`: the script the maintainer runs by hand on the Mac to deploy one environment of the pipeline (`dev` or `prod`); `infra/pipeline.md` is its runbook. Its part `digest-reader` (the reader and its scheduler job) is deployed only when named, and only to `dev` for now; `infra/digest-reader.md` is its runbook, checked by `tests/test_digest_reader_runbook.py`.
- `scripts/send-link.sh`: the script the digest task calls to send one link and its brief (optional) to `POST /links` of `linkcast-entry-<env>` with the API secret from `~/.config/linkcast/`; `infra/digest-sender.md` is its runbook (run by the maintainer by hand, never by a session); `tests/app/test_send_link.py` runs it against a local fake server, `tests/test_digest_runbook.py` checks the runbook.
- `scripts/send-digest.sh`: the script the maintainer runs by hand to send every link of a digest Markdown file through `send-link.sh` (`--dry-run` lists them); `scripts/digests/2026-12-07.md` is the sample of the format, in Italian (an exception of `tests/test_repository_language.py`); `tests/app/test_send_digest.py` runs it against a local fake server.
- `linkcast-ctl.sh`, `src/linkcast/ctl.py`: the control tool the maintainer runs by hand, `reset limits|work|episodes|history|digest|all --env dev|prod [--dry-run]`, `start|stop|status --env dev|prod` (the ingress of `linkcast-entry-<env>` and `linkcast-feed-<env>`, with `gcloud`), `digest show --env dev|prod [--date YYYY-MM-DD]` (the record of one day of the digest reader) and `settings show|set --env dev|prod` (the run-time settings in Firestore `settings/<env>`, for now `abstract_model`), run with `uv run --group ctl` (the `ctl` dependency group, `google-cloud-bigquery`, is not in the service image; `google-cloud-firestore` is a service dependency since #159); `infra/ctl.md` is its runbook; `tests/app/test_ctl.py` tests it with fake clients and checks the runbook.
- `Dockerfile`, `.dockerignore`, `pyproject.toml`, `uv.lock`, `.env.example`: container and dependencies of the service.
- `.github/`: CI (`workflows/tests.yml`), Dependabot, `CODEOWNERS`.

## Rules that matter

- **Never commit or print secrets**: `.env`, `client_secret*.json`, `credentials.json`, service account keys, the API secret used by the digest and the feed token. Only `.env.example` files and `infra/env.example.sh`, with placeholders, are tracked; the local `setup.sh` is ignored. Don't read real credential files.
- Never log the API secret, the feed token, or the text of the articles.
- **Cloud costs and the GCP project.** Sessions never deploy and never create or change resources in the real GCP project. A new GCP resource or API, a change of quota, budget or the daily episode limit, and any change to IAM, IAP, the API secret or the feed token need an issue agreed with the maintainer. See `SECURITY.md`.
- **`gcp-deploy.sh` is the maintainer's.** It deploys to the real GCP project; the maintainer runs it from their own terminal, logged in with gcloud. Rule: sessions never run `gcp-deploy.sh`, in any form and in any terminal, and never read or write `setup.sh`. The real values live in `setup.sh`.
- **`pipeline-deploy.sh` is the maintainer's.** It deploys the pipeline to the real GCP project; the maintainer runs it from their own terminal, logged in with gcloud. Rule: sessions never run `pipeline-deploy.sh`, in any form and in any terminal, and never read or write `setup.sh`.
- `tests/test_repository_language.py` fails when a tracked file contains Italian, outside its exceptions. Fix the text; an exception is one line with a reason in that test.
- Add tests with every change.
- Update `README.md` when behaviour or configuration changes.

## Workflow

- One branch per issue from `main`; PR against `main` with `Fixes #N`; squash and merge. Commits must be signed. Details in `CONTRIBUTING.md`. Sessions whose preset sets `AGENT_ROLE` use the branch model of `docs/maintainer-agent-workflow.md` instead.
- In the maintainer's sessions, check the identity before pushing: `gh api user --jq .login` (or `get_me` of the GitHub MCP tools where `gh` is not installed) must print `$AGENT_GH_LOGIN`. Without that variable, or on a mismatch, the session has no role and does not push, approve or merge.
- Issues and PR descriptions that list steps or acceptance criteria write them as task-list checkboxes (`- [ ]`), so the maintainer can tick off where they are. Only the maintainer ticks the boxes of an issue body: a session never edits the body of an issue to tick a box (an edit after the `approved` label voids the approval), and reports progress in a comment instead. A session ticks boxes only in the description of a PR it opened. A ticked box is never an approval or a start signal.
- Don't push, merge or touch `main` without an explicit request. A coordinator's scope, given by the maintainer, is the explicit request for merging inside that scope, and only for that.

## Agent workflow

**Status: in force since 2026-11-22**, declared by the maintainer on #2, simplified by #103.

These rules apply to every session, with or without a role:

- **English** on GitHub and in the repository, as in "Language" above.
- **Security check** on every change to code or configuration (`.claude/`, `.github/`, dependency files, infrastructure, `.gitignore`, and anything that runs): before the PR is put to the maintainer, a session or subagent that did not write the change reads the whole diff and states its outcome in the PR. Details of a vulnerability reach the maintainer privately, as `SECURITY.md` says. A change only to `README.md`, or to documentation that defines no rules, needs no security check; `SECURITY.md`, `CLAUDE.md`, `CONTRIBUTING.md` and `docs/maintainer-agent-workflow.md` define rules, so a change to them gets one. Exception, CI only: a fix PR that corrects already-reviewed work without changing behaviour (syntax, an argument name, quoting, documentation or runbook text), so that what was reviewed is what now runs or is read, needs only the required CI checks, with the case stated in the PR description and decided by the coordinator or, in a session without a role, by a session or subagent that did not write the change, never by the author of the fix; the reviewer stays when the PR changes an IAM role, an identity or a created resource, a dependency, what is deployed or with which identity, a secret or token, the behaviour of code or of a script that runs with the maintainer's credentials, or the agents' rules, and when in doubt, the reviewer runs.
- **Consistent project memory and documentation**: the same PR that changes behaviour, configuration or rules brings `CLAUDE.md`, `README.md`, `docs/` and the project memory in line with it, so that no documentation debt builds up.

A session follows `docs/maintainer-agent-workflow.md` when its preset sets `AGENT_ROLE`; the roles, paths, checks and stops are there. The defence assumed is the "Threat model of the agent sessions" in `SECURITY.md`. In short:

- Default path: one worker, one PR to `main` with code, tests, documentation and project memory, one reviewer that also does the security check. A design sub-issue only when the issue leaves a choice open or changes the agents' rules; an issue branch only with several workers on parts independent in content. A protected path alone forces neither: the issue names the protected areas it touches and the owner's `approved` label covers them.
- Cost: at the start of every issue the coordinator comments the expected sessions, PRs and checks; when the work outgrows the estimate it stops with one line to the maintainer (the cost stop), and the final report compares the two.
- Models: Opus only for the coordinator and, for a change to the agents' rules (`CLAUDE.md`, `SECURITY.md`, `CONTRIBUTING.md`, `docs/maintainer-agent-workflow.md`, `.github/`, or loosening `.claude/settings.json`), the design worker and the reviewer; the worker of a CI-only fix, which runs on Opus because no reviewer reads its diff; every other session runs on Sonnet.
- Real runs: when a change can only be proven by running it, the issue says so and the maintainer's run is the acceptance test; an error it finds is fixed by a direct PR to `main` on the same issue, with the reviewer, or CI only under the "Security check" rule.
- An issue is the complete input: agents never open the maintainer's concept document, and a code an issue cites without its text is not looked up; the design lists it under "Referenced decisions to confirm".
- Lite path: an issue with the `lite` label gets one worker session started by the maintainer, with no coordinator. The session plans with the Superpowers skills, the maintainer's go-ahead replaces the `approved` label, a fresh subagent runs the review and the security check, and the one PR goes to `main`, merged by the owner. Hard stops are unchanged; a lite session never changes the agents' rules, and in this file only brings `Layout` and `Commands` in line with its code.
- An issue with the `investigation` label is technology scouting, outside the workflow: `scouting/<N>-<topic>/` on its own branch, never merged into `main`. Exception: scouting scripts may use the restricted API key described in `scouting/README.md`; sessions never read it.
- Hard stops: the coordinator waits for the maintainer only for cloud costs, IAM, IAP, the API secret, the feed token and anything stored about the user, a change that drops or rewrites stored data, any change to the real GCP project, a new external service, a communication outside the repository, credentials, a departure from the approved design or issue, a problem found by the security check, a used-up retry limit (5), and anything else the final PR cannot undo. Each sends an in-app notification and is recorded under "Interruptions".
- Permissions: Auto mode in both presets; `.claude/settings.json` has no `allow` entries, `ask` for the write forms of `gh api`, and `deny` for the common forms of the dangerous commands. Routine GitHub steps use `gh` subcommands, never a write form of `gh api`.
- Never: push to `main`, use `--admin`, approve or merge a PR to `main` (only the maintainer does), delete a branch unless the maintainer explicitly asks for it, change branch protection, rulesets or these rules, create a repository or a fork, deploy or change the GCP project, read or print credentials. Rule: sessions never run `gcp-deploy.sh`, in any form and in any terminal, and never read or write `setup.sh`. Rule: sessions never run `pipeline-deploy.sh`, in any form and in any terminal. SSH and the owner's credentials are never used.
