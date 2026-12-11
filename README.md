# linkcast

Listen to your readings: LinkCast turns links to articles into a private podcast feed. For each link it extracts the main text, translates it into Italian and reads it with a synthetic voice, so that every article becomes an episode in the podcast app.

The project is at the start: the backlog is in the [issues](https://github.com/nuccio/linkcast/issues), with the milestones `MVP` and `Release 1`.

## What the repository holds

- **The feed service** (`src/linkcast/`): a small Flask application for Cloud Run, deployed once per environment as `linkcast-feed-dev` and `linkcast-feed-prod`, each with its own address, token and title. It answers only three addresses: `/feed/<token>/feed.xml`, `/feed/<token>/episodes/<name>.mp3` and `/feed/<token>/<name>.png` (a `.png` file of the bucket, such as the cover), and only when the address carries the right feed token. Any other address, a wrong token, a missing token, and a `.png` file that is missing from the bucket or bigger than 2 MiB all get the same 404. The feed lists the MP3 files under a prefix of a private Cloud Storage bucket, points to the cover with `<itunes:image>` and marks the show as not to be indexed. The title of an episode is the custom metadata `title` of its MP3 object, which the feed step of the pipeline sets to the original title of the article, in its original language (or to its URL when the page has no title); an object without it, such as an episode published before #156, is titled with its name. The `<guid>` is always the object name. Episodes are read from the bucket through the service, with byte ranges, and the `.png` files are read whole (up to 2 MiB), so the bucket is never public.
- **The runbook** ([infra/setup.md](infra/setup.md)): the steps the maintainer runs by hand to create the resources in the GCP project, deploy the service and test the feed in Castamatic. It uses shell variables set from the example file `infra/env.example.sh`, and ends with a teardown section. Sessions never run it.
- **The deploy script** (`gcp-deploy.sh dev|prod`): after a merge to `main`, it rebuilds the image of the latest `main` with Cloud Build, redeploys the feed service of that environment with one instance at most and runs the checks of the runbook. The maintainer runs it by hand from their own terminal on the Mac, logged in with `gcloud`; the script never logs in or out. Sessions never run it. See "Updating the service" in [infra/setup.md](infra/setup.md#updating-the-service).
- **The pipeline** (`src/linkcast/pipeline/`, [design](docs/core-workflow.md)): the walking skeleton of the core workflow of #111. The entry function `linkcast-entry-<env>` (`POST /links` with a URL and a brief) checks the API token (`Authorization: Bearer <token>`, `401` otherwise), the daily limit and starts one execution of the workflow `linkcast-episode-<env>`, which registers the link and calls five step services (`extraction`, `translation`, `audio`, `mp3`, `feed`), each real in `dev` (extraction with `httpx` and Trafilatura, translation with Cloud Translation, audio and mp3 with Cloud Text-to-Speech, feed copying the episode into the feed bucket with the article's original title as metadata; still mocks in `prod`), and records the run in Firestore, BigQuery and the pipeline bucket. The feed service lists what the feed step publishes. The maintainer sets it up with [infra/pipeline.md](infra/pipeline.md) and deploys it with `pipeline-deploy.sh dev|prod [workflow] [entry] [digest-reader] [step:<name>]...` (no part deploys everything but the digest reader; parts deploy only those), by hand from their own terminal on the Mac, logged in with `gcloud`. Sessions never run it.
- **The digest reader** (`src/linkcast/pipeline/digest_reader/`, runbook [infra/digest-reader.md](infra/digest-reader.md), #151): a private Cloud Run function `linkcast-digest-reader-<env>`, started by a Cloud Scheduler job every day at 08:30 Europe/Rome with an OIDC token of its own account `linkcast-digest-<env>`. It reads, through the Notion API and a read-only integration token (secret `linkcast-notion-token-<env>`), the child page of `DIGEST_PARENT_PAGE_ID` created today whose title starts with `DIGEST_TITLE_PREFIX`, and starts one execution of `linkcast-episode-<env>` per numbered item (first link and brief, as the entry would). It does not call the entry and does not use its daily counter: it starts at most `DIGEST_MAX_ITEMS` executions per environment and day (20 in `dev`, 5 in `prod`), and records, per day, the page id and each item's URL and execution id or error in Firestore `digest_imports/<env>-<YYYY-MM-DD>`, so a second run starts only what is missing. It never logs the token, a brief or a URL. It is deployed with `pipeline-deploy.sh dev digest-reader`, only when named and only to `dev` until the prod values are agreed.
- **The digest sender** (`scripts/send-link.sh`, runbook [infra/digest-sender.md](infra/digest-sender.md)): `scripts/send-link.sh <url> <brief>` sends one link to `POST /links` of the entry function with the API secret, which it reads from a file under `~/.config/linkcast/` (`api-secret-<env>`, mode `600`, outside any git working tree; the entry address is in `entry-url-<env>` or in `LINKCAST_ENTRY_URL`). `LINKCAST_ENV` is `dev` (default) or `prod`. It prints the status and the execution id, reports `400`, `401`, `429`, `503` and any other status in one line with a non-zero exit code, and never retries. The scheduled digest task of the Claude desktop app on the maintainer's Mac ran it; once the digest reader runs, it stays a manual tool. The runbook sets it up. It needs `curl` and `jq`.
- **Sending a whole digest** (`scripts/send-digest.sh`): `scripts/send-digest.sh [--dry-run] <digest.md>` reads a digest Markdown file, as the sample [scripts/digests/2026-12-07.md](scripts/digests/2026-12-07.md) (a numbered line with a Markdown link, then the brief on indented lines), and runs `scripts/send-link.sh` once per item, in order, with the same environment. It reads the whole file first and sends nothing if an item has no link or no brief. `--dry-run` lists the items and sends nothing. It goes on after a failed link, stops at once on `401`, `429` or a local error of `send-link.sh`, prints one line per link and a summary (`sent`, `failed`, `not sent`), and exits non-zero when any link was not sent. It never prints the briefs and never retries.
- **The control tool** (`linkcast-ctl.sh`, `src/linkcast/ctl.py`, runbook [infra/ctl.md](infra/ctl.md)): `./linkcast-ctl.sh reset limits|work|episodes|history|digest|all --env dev|prod [--dry-run]` brings one environment back to a clean state, by parts: the daily counters (`limits`), the work files of the pipeline bucket (`work`), the episode MP3 files and the link documents (`episodes`, files first), the rows of `linkcast.step_runs` (`history`) and the records of the digest reader (`digest`: one document per day, `digest_imports/<env>-YYYY-MM-DD`; without it the reader treats that day as never read and, if it runs again that same day, sends its links to the pipeline again); `all` runs `episodes`, `work`, `history`, `digest`, `limits` in this order. It never deletes the cover, `test-episode.mp3` or anything of the other environment. It prints what it will delete (counts and names, never article text), then asks the maintainer to type the environment name; `--dry-run` prints and stops. It refuses to delete while the ingress of `linkcast-entry-<env>` is anything but `internal`, and explains when BigQuery rows are still in the streaming buffer. It reads `PROJECT_ID`, `REGION`, `PIPELINE_BUCKET` and `BUCKET_NAME` (`source setup.sh`), uses Application Default Credentials, and runs with `uv` and the `ctl` dependency group, which is not in the service image. `./linkcast-ctl.sh stop|start|status --env dev|prod` closes (ingress `internal`, after the maintainer types the environment name), opens (ingress `all`, no question) or shows (open or closed, URL, serving revisions) the two public services `linkcast-entry-<env>` and `linkcast-feed-<env>`, with `gcloud run services`, and never touches the steps or the workflow; a service is closed only when its ingress is exactly `internal`, the same rule `reset` uses, and these three need only `PROJECT_ID` and `REGION`. Run `start` before a deploy, whose checks call the public URLs, and `status` after it, since a redeploy may set the ingress back. `./linkcast-ctl.sh digest show --env dev|prod [--date YYYY-MM-DD]` prints the record of one day of the digest reader (default today in Rome): the page id, `started N of CAP`, and each item's execution id or error, never a URL; it needs only `PROJECT_ID`. The cap itself changes only in `config/<env>.env`, with a redeploy. `./linkcast-ctl.sh reset --help` explains each part and the safeguards. The maintainer runs it by hand; sessions never run it against the real project.
- **A short test episode** (`infra/test-episode.mp3`) used by the runbook.
- **The cover art** ([assets/cover-art/](assets/cover-art/README.md)): the SVG source and the PNG renders of the podcast cover. The feed publishes the PNG render uploaded to the bucket (see `COVER_FILE`).

## Configuration

The service reads these environment variables. A template with placeholders is in `.env.example`; never commit a real `.env`.

| Variable | Meaning |
|---|---|
| `FEED_TOKEN` | The feed token, at least 32 characters. The service refuses to start without it. On Cloud Run it comes from Secret Manager. |
| `AUDIO_BUCKET` | Name of the private bucket that holds the MP3 files. Required. |
| `AUDIO_PREFIX` | Folder of the episodes in the bucket. Required, `dev/` or `prod/`; the service refuses to start with anything else. |
| `FEED_TITLE` | Title of the podcast channel. Required; the service refuses to start without it. `gcp-deploy.sh` takes it from `config/<env>.env` (`LinkCast (dev)`, `LinkCast`). |
| `COVER_FILE` | Optional. Name of the cover, a file name directly under `AUDIO_PREFIX`, ending in `.png`. Default `linkcast-cover-v1.png`. Checked at start: a name the file route would refuse (anything but a plain name, with letters, digits, `.`, `_` and `-`, starting with a letter or digit, in lowercase `.png`, at most 100 characters, without `..`; an empty value is refused too) stops the service. |
| `PORT` | Port to listen on. Set by Cloud Run; default 8080. |

The service logs one line per request with the route name (`feed`, `episode` or `file`), the status, the size and the user agent. The route name is the route the address matches, decided before the token and name checks, so any other `/feed/<segment>/<name>` (a name other than `feed.xml`) is logged as `file` and a wrong token on a valid address is logged under that route; an address that matches no route, or a method other than GET or HEAD, is logged as `other`. It never logs the path, the token or the text of an article. The error logs of the application never contain the path (only the route name and the exception type), the error log of gunicorn redacts the segment after `/feed/`, and the container has no access log. The deployment also needs the Logging exclusion for the request log and Cloud Trace kept off; both are steps of the runbook.

### Pipeline

The pipeline reads the variables of `config/dev.env` or `config/prod.env` (the same file is read by `pipeline-deploy.sh`); the bucket comes from `PIPELINE_BUCKET`. A step service refuses to start without `ENVIRONMENT`, `MOCK_STEPS` and `PIPELINE_BUCKET`.

| Variable | Meaning |
|---|---|
| `ENVIRONMENT` | `dev` or `prod`: the root folder in the pipeline and feed buckets, the suffix of the deployed services and service accounts and the prefix of the daily counter. |
| `MOCK_STEPS` | The steps that run as mocks, separated by commas. A step not listed runs its real code (empty in `dev`). A real step reads `<env>/request/<link id>.txt`, writes `<env>/<step>/<link id>.txt` (`.mp3` for audio and mp3) and returns an existing output without calling an API. |
| `GOOGLE_CLOUD_PROJECT` | Project of Cloud Translation (translation step). Set by `pipeline-deploy.sh`. |
| `TTS_VOICE` | Voice of Cloud Text-to-Speech (audio and mp3 steps), `it-IT-Chirp3-HD-Sadachbia`; in `config/`. |
| `FEED_BUCKET` | The feed bucket (`BUCKET_NAME` of `setup.sh`): the feed step publishes `<ENVIRONMENT>/<link id>.mp3` there. |
| `FEED_TITLE` | Channel title of the feed service of the environment, read by `gcp-deploy.sh`; the pipeline does not use it. |
| `STEP_MAX_RETRIES` | Retries of a transient error of a step, set in the workflow. |
| `STEP_TIMEOUT_SECONDS` | The wait for one call of a step, set in the workflow (540 in dev; the step services have a Cloud Run timeout of 600). |
| `STEP_RETRY_WAIT_SECONDS` | The wait before a retry, set in the workflow. |
| `STEP_MAX_INSTANCES`, `STEP_CONCURRENCY` | Deploy settings of each step service (`--max-instances`, `--concurrency`). |
| `DAILY_EPISODE_LIMIT` | Links accepted per calendar day in Europe/Rome by the entry function (`50` in dev, `20` in prod). Over it, `POST /links` answers `429` (`daily limit of <N> links reached`) and starts no execution. The counter is the Firestore document `daily_limits/<environment>-<YYYY-MM-DD>`. The entry refuses to start without it and `ENVIRONMENT`. |
| `DIGEST_MAX_ITEMS` | Executions the digest reader starts per calendar day in Europe/Rome (`20` in dev, `5` in prod); in `config/`. Items over it are recorded as `not sent: digest limit`. |
| `NOTION_VERSION` | The Notion API version the digest reader sends (`2022-06-28`); in `config/`. |
| `DIGEST_PARENT_PAGE_ID`, `DIGEST_TITLE_PREFIX` | Set on the digest reader: the Notion page that holds the digest pages and the start of their titles. In the local `setup.sh` only, never in the repository. |
| `NOTION_TOKEN` | The read-only Notion token of the digest reader, from the Secret Manager secret `linkcast-notion-token-<env>`, set by `--set-secrets`. Never in the repository or in `config/*.env`. |
| `PIPELINE_BUCKET` | Name of the private pipeline bucket (in the local `setup.sh`, not in `config/`). |
| `WORKFLOW` | Set on the entry function and the digest reader: the full name of the workflow to start. |
| `API_SECRET` | The API token of the entry function, from the Secret Manager secret `linkcast-api-secret-<env>` (one per environment), set by `--set-secrets` in `pipeline-deploy.sh`. The entry is public and answers `401` to a call without it; it refuses to start without it. Never in the repository or in `config/*.env`. |

The values of `config/prod.env`, except the daily limit and the digest cap, are the development ones until the operation values are agreed with the maintainer.

## Tests

The service tests use [uv](https://docs.astral.sh/uv/) and Python 3.13:

```bash
uv sync --frozen                          # install the dependencies from uv.lock
uv run pytest tests/app                   # service and pipeline tests, with a fake bucket
python3 -m pip install pytest             # test dependencies of the repository checks
python3 -m pytest tests                   # repository checks (English only, links, runbook)
```

The tests need no network and no GCP login.

## Development

- How a change gets to `main`: [CONTRIBUTING.md](CONTRIBUTING.md).
- Security policy: [SECURITY.md](SECURITY.md).
- Rules of the maintainer's Claude sessions: [docs/maintainer-agent-workflow.md](docs/maintainer-agent-workflow.md).
- The GCP project and what is still to be set up in it: [docs/gcp-project.md](docs/gcp-project.md).
- Step-by-step setup and Castamatic test: [infra/setup.md](infra/setup.md).
