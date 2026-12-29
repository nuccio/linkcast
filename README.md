# linkcast

Listen to your readings: LinkCast turns links to articles into a private podcast feed. For each link it extracts the main text, has Gemini write it in Italian for listening, as a short brief and a structured body, and reads it with a synthetic voice, so that every article becomes an episode in the podcast app.

The backlog is in the [issues](https://github.com/nuccio/linkcast/issues), with the milestones `MVP` and `Release 1`.

## What the repository holds

- **The feed service** (`src/linkcast/`): a small Flask application for Cloud Run, deployed once per environment as `linkcast-feed-dev` and `linkcast-feed-prod`, each with its own address and title. Each user has a feed token of their own, and a feed lists only the episodes of the links of that user (#260, [infra/users.md](infra/users.md)). It answers four addresses, only with the feed token of an active user: `/feed/<token>/feed.xml`, `/feed/<token>/episodes/<name>.mp3`, `/feed/<token>/episodes/<name>.vtt` (the WebVTT transcript of an episode) and `/feed/<token>/<name>.png` (a `.png` file of the bucket, such as the cover). Anything else, including a missing file or one over 2 MiB, gets the same 404. The feed lists the MP3 files of the user under a prefix of a private bucket, points to the cover with `<itunes:image>` and marks the show as not to be indexed; an episode that has a `.vtt` next to its MP3 carries a `<podcast:transcript>` tag. A new user starts with one welcome episode (#267), a copy of a template under `welcome/` of the bucket that the maintainer publishes with `linkcast-ctl`; in the page and in the feed it is an episode like the others. The title of an episode is the custom metadata `title` of its MP3 object, which the feed step (or the creation of a user) sets; the `<guid>` is the object name. The bucket is never public: the service reads it, with byte ranges for the MP3 files.
- **The runbook** ([infra/setup.md](infra/setup.md)): the steps the maintainer runs by hand, after Terraform, to set up the GCP project of `dev`, deploy the service and test the feed in Castamatic. It uses shell variables loaded from your local `config/dev/gcp.env` (the template is `config/dev/gcp.example.env`) and from `config/dev/app.env`, and ends with a teardown section. Sessions never run it.
- **The Terraform description** (`infra/terraform/`, runbooks [infra/terraform-dev.md](infra/terraform-dev.md) for `dev` and [infra/terraform.md](infra/terraform.md) for `prod`, #276, #345): the foundations of the GCP projects of `dev` and `prod` (APIs, buckets, Firestore, BigQuery, Artifact Registry, service accounts and grants, secrets with no value, log exclusions, budget), the site and domains of the website, and no service. A change goes to `dev` first. The maintainer runs `plan` and `apply` by hand; the local files are `config/<env>/gcp.env`. The services of `prod` are deployed with the scripts, in the order of [infra/prod-deploy.md](infra/prod-deploy.md).
- **The deploy script** (`gcp-deploy.sh --env dev|prod`): after a merge to `main`, it rebuilds the image of the latest `main` with Cloud Build, redeploys the feed service of that environment with one instance at most and runs the checks of the runbook. The maintainer runs it by hand from their own terminal on the Mac, logged in with `gcloud`; the script never logs in or out. A worker session runs it for `dev` only, in agents' mode (`AGENT_ROLE` set): from a clean checkout at `origin/main`, as the service account `AGENT_SA`, with no typed confirmation and without reading the feed token ([infra/agents-access.md](infra/agents-access.md)). With `--branch <name>` it can also [deploy the branch of a reviewed PR](infra/agents-access.md#deploying-a-branch) to `dev`, before the merge. See "Updating the service" in [infra/setup.md](infra/setup.md#updating-the-service). The maintainer's run deploys the service public, uploads the cover and the test episode if missing, and checks with the feed token only once that secret has a version; `pipeline-deploy.sh --env prod` also sets the grants by which the services call each other ([infra/prod-deploy.md](infra/prod-deploy.md)).
- **The pipeline** (`src/linkcast/pipeline/`, design in [docs/core-workflow.md](docs/core-workflow.md)): the entry function `linkcast-entry-<env>` (`POST /links` with a URL and an optional brief, `POST /retry` for a failed link, `Authorization: Bearer <token>`, the sending token of a user) checks the daily limit of that user and starts one execution of the workflow `linkcast-episode-<env>`, which calls five step services: extraction and cleanup, rewrite (Gemini writes the spoken text in Italian; an article with up to 760 words of prose is adapted whole, without sections; above, the text has sections, whose maximum lengths grow with the prose, up to a ceiling), audio, mp3 and feed. Every episode starts with an opening sound and has pauses around the title, the brief and the end. In `dev` and in `prod` every step is real. Every service runs from an image built with Cloud Build: one for the feed, one for the five steps, one for the entry and one for each of the two services of the web page. All start from the same base image, pinned by version and digest, with the packages of `uv.lock`; Dependabot proposes the updates, and they reach a service only with a merge and a deploy. The maintainer sets it up with [infra/pipeline.md](infra/pipeline.md) and deploys it with `pipeline-deploy.sh --env dev|prod [part]...`, by hand from their own terminal. A worker session runs it for `dev` only, in agents' mode, and with `--branch <name>` can [deploy the branch of a reviewed PR](infra/agents-access.md#deploying-a-branch). To see what the extraction cleanup removes from a page: `python -m linkcast.pipeline.clean <url>` (no file, no GCP access).
- **The web page** (`src/linkcast/ui/`, runbook [infra/ui.md](infra/ui.md), #15): in `dev` and `prod`, one page behind Identity-Aware Proxy, for the accounts the maintainer admits, to add a link, see the state of your links, listen to the episodes, retry the failed ones and delete. Under the player, a new episode shows the size of its article, its rewrite and its MP3 (#335). Each user has their own list, feed and tokens (#262): the first sign-in creates the user with the welcome episode, and "Connections" shows the feed address and the sending token once, regenerates them, explains how to set up the podcast app, the extension and the digest connector, and offers the extension as a zip file. A Safari bookmark on the Mac, or a shortcut on the iPhone, opens it with the address of the article being read already in the field (`/?url=<address>`); only "Add link" adds it. The frontend `linkcast-ui-dev` serves the page and its texts (one file per language); the private backend `linkcast-ui-api-dev` does the work. `./pipeline-deploy.sh --env dev ui-api ui` deploys them. In "Customize" each user changes what each part of their episodes tells, one box per part, and restores the default (#305); the rewrite step uses the texts of the owner of the link. For a short article only the texts of the title and of the opening apply.
- **The digest connector** (`POST /mcp` of the entry, runbook [infra/digest-connector.md](infra/digest-connector.md), #200): behind the same token check, used by the daily digest task of the Claude app and by any Claude conversation with the connector to hand links to LinkCast with the tool `send_links`. Its `initialize` answer carries the cover as an icon, an experiment.
- **The digest sender** (`scripts/send-link.sh --env dev <url> [brief]`, runbook [infra/digest-sender.md](infra/digest-sender.md)): sends one link to `POST /links` of the entry function, with the sending token in `~/.config/linkcast/` (the maintainer's sending service token). It needs `curl` and `jq`.
- **The Chrome extension** (`chrome-extension/`, runbook [infra/chrome-extension.md](infra/chrome-extension.md), #243): one click sends the address of the current tab to `POST /links`, with no brief, and the panel shows the answer. It reads only the address, never the page. Manifest V3 with no build step and no dependency, installed with "Load unpacked". Its options page takes the "Address for the extension" (the entry) and the "Sending token", and keeps them in the local storage of the extension.
- **Sending a whole digest** (`scripts/send-digest.sh`): `scripts/send-digest.sh --env dev|prod [--dry-run] <digest.md>` reads a digest Markdown file, as the sample [scripts/digests/2026-12-07.md](scripts/digests/2026-12-07.md) (a numbered line with a Markdown link, then the brief on indented lines), and runs `scripts/send-link.sh` once per item, in order, with the same `--env`. It reads the whole file first and sends nothing if an item has no link or no brief. `--dry-run` lists the items and sends nothing. It goes on after a failed link, stops at once on `401`, `429` or a local error of `send-link.sh`, prints one line per link and a summary (`sent`, `failed`, `not sent`), and exits non-zero when any link was not sent. It never prints the briefs and never retries.
- **The feed URL** (`scripts/feed-url.sh`, #172): `scripts/feed-url.sh --env dev|prod [--print]` builds the maintainer's feed URL `<service address>/feed/<feed token>/feed.xml`, with the feed service token, of one environment and copies it to the clipboard with `pbcopy`. The address is `FEED_DOMAIN` of `config/<env>/gcp.env` when it is set (#298), or the one of `linkcast-feed-<env>`, read with `gcloud run services describe`. It reads the secret `FEED_TOKEN_SECRET` of `config/<env>/app.env` from Secret Manager (`PROJECT_ID` and `REGION` from `config/<env>/gcp.env`), only reads, and prints just a confirmation: the URL holds the token, so it is shown only with `--print`. The maintainer runs it by hand; sessions never run it against the real project. See "The feed URL" in [infra/setup.md](infra/setup.md#the-feed-url).
- **The control tool** (`linkcast-ctl.sh`, `src/linkcast/ctl.py`, runbook [infra/ctl.md](infra/ctl.md)): `reset`, `start|stop|status`, `settings show|set`, `user add|limit` (create a user, with the welcome episode and, where there is a web page, the access to it in IAP and an invitation email that the maintainer sends; give that access to a user who lacks it; set their daily limit), `user remove|reopen` (close a user's access, or close it and delete what they produced; reopen a closed one; with an email that the maintainer sends), `welcome publish <file> --env dev|prod` (write the template of that episode), `user` and `welcome` refused to worker sessions, `verify --env dev` (prove that `dev` works with a marked test user that it removes, the voice of its episode included, through Speech-to-Text, [infra/ctl.md](infra/ctl.md#verifying-dev)), `watch` (follow the links of one environment step by step) and `truncated` (list the links whose text is possibly truncated, [infra/ctl.md](infra/ctl.md#possibly-truncated-links)) for one environment, run by the maintainer by hand with `uv run --group ctl`. `./linkcast-ctl.sh reset --help` explains each part and its safeguards. A worker session may run it for `dev` only (`--env prod` is refused when `AGENT_ROLE` is set), and `reset` asks first.
- **A short test episode** (`infra/test-episode.mp3`) used by the runbook.
- **The website**, the public page of LinkCast (#291), is in its own repository, [`linkcast-website`](https://github.com/nuccio/linkcast-website). Here are only its Firebase Hosting site and domains, in Terraform: runbook [infra/website.md](infra/website.md). Their names are in the local `config/prod/gcp.env`.
- **The cover art** ([assets/cover-art/](assets/cover-art/README.md)): the SVG source and the PNG renders of the podcast cover. The feed publishes the PNG render uploaded to the bucket (see `COVER_FILE`).

## Configuration

The service reads these environment variables. A template with placeholders is in `.env.example`; never commit a real `.env`.

| Variable | Meaning |
|---|---|
| `AUDIO_BUCKET` | Name of the private bucket that holds the MP3 files. Required. |
| `AUDIO_PREFIX` | Folder of the episodes in the bucket. Required, `dev/` or `prod/`; the service refuses to start with anything else. |
| `FEED_TITLE` | Title of the podcast channel. Required; the service refuses to start without it. `gcp-deploy.sh` takes it from `config/<env>/app.env` (`LinkCast (dev)`, `LinkCast Pro`). |
| `COVER_FILE` | Optional. Name of the cover, a file name directly under `AUDIO_PREFIX`, ending in `.png`. Default `linkcast-cover-v1.png`. Checked at start: a name the file route would refuse (anything but a plain name, with letters, digits, `.`, `_` and `-`, starting with a letter or digit, in lowercase `.png`, at most 100 characters, without `..`; an empty value is refused too) stops the service. |
| `PORT` | Port to listen on. Set by Cloud Run; default 8080. |

The feed service reads Firestore, the collections `users` and `links`, and answers `503` when it cannot. It needs no token: the users have their own.

The service logs one line per request with the route name (`feed`, `episode`, `transcript` or `file`), the status, the size and the user agent. The route name is the route the address matches, decided before the token and name checks, so any other `/feed/<segment>/<name>` (a name other than `feed.xml`) is logged as `file` and a wrong token on a valid address is logged under that route; an address that matches no route, or a method other than GET or HEAD, is logged as `other`. It never logs the path, the token or the text of an article. The error logs of the application never contain the path (only the route name and the exception type), the error log of gunicorn redacts the segment after `/feed/`, and the container has no access log. The deployment also needs the Logging exclusion for the request log, a step of the runbook.

### Pipeline

The pipeline reads the variables of `config/dev/app.env` or `config/prod/app.env` (the same file is read by `pipeline-deploy.sh`); the bucket comes from `PIPELINE_BUCKET`. A step service refuses to start without `ENVIRONMENT`, `MOCK_STEPS` and `PIPELINE_BUCKET`.

| Variable | Meaning |
|---|---|
| `ENVIRONMENT` | `dev` or `prod`: the root folder in the pipeline and feed buckets, the suffix of the deployed services and service accounts and the prefix of the user id. |
| `MOCK_STEPS` | The steps that run as mocks, separated by commas. A step not listed runs its real code (empty in `dev` and `prod`). A real step reads `<env>/request/<link id>.txt`, writes `<env>/<step>/<link id>.txt` (`.mp3` for audio and mp3; the rewrite step also writes `rewrite/<link id>.sections.json`), writes it only if it does not exist and returns an existing output without calling an API. |
| `GOOGLE_CLOUD_PROJECT` | Project of Vertex AI (rewrite step). Set by `pipeline-deploy.sh`. |
| `TTS_VOICE` | Voice of Cloud Text-to-Speech (audio and mp3 steps), `it-IT-Chirp3-HD-Sadachbia`; in `config/`. |
| `REWRITE_MODEL` | Default Gemini model of the rewrite step, `gemini-3.1-flash-lite`, used when Firestore `settings/<env>` has no `rewrite_model`; in `config/`. |
| `FEED_BUCKET` | The feed bucket (`BUCKET_NAME` of `config/<env>/gcp.env`): the feed step publishes `<ENVIRONMENT>/<link id>.mp3` and its transcript `<ENVIRONMENT>/<link id>.vtt` there. |
| `FEED_TITLE` | Channel title of the feed service of the environment, read by `gcp-deploy.sh`; the pipeline does not use it. |
| `STEP_MAX_RETRIES` | Retries of a transient error of a step, set in the workflow. |
| `STEP_TIMEOUT_SECONDS` | The wait for one call of a step, set in the workflow (540 in dev; the step services have a Cloud Run timeout of 600). |
| `STEP_RETRY_WAIT_SECONDS` | The wait before a retry, set in the workflow. |
| `STEP_MAX_INSTANCES`, `STEP_CONCURRENCY` | Deploy settings of each step service (`--max-instances` for the revision and `--max` for the service, `--concurrency`). |
| `DAILY_EPISODE_LIMIT` | The default of the daily limit of a user (`50` in dev, `10` in prod): links accepted per calendar day in Europe/Rome by the entry function, for a user with no `daily_limit` of their own. Over it, `POST /links` answers `429` (`daily limit of <N> links reached`) and starts no execution. The counter is the Firestore document `daily_limits/<user id>-<YYYY-MM-DD>`. The most an environment can process in a day is the sum of the limits of its active users. The entry refuses to start without it and `ENVIRONMENT`. |
| `DIGEST_MAX_ITEMS` | Links one call of the MCP tool `send_links` accepts, at most (`20` in dev, `5` in prod); in `config/`. Items over it are rejected. |
| `PIPELINE_BUCKET` | Name of the private pipeline bucket (in the local, ignored `config/<env>/gcp.env`). |
| `WORKFLOW` | Set on the entry function: the full name of the workflow to start. |

### Web page

`pipeline-deploy.sh` sets these; the services refuse to start without the required ones.

| Variable | Meaning |
|---|---|
| `API_URL` | Frontend: the address of the backend. Required. |
| `UI_LANGUAGE` | Frontend: the language file of the page, default `en`; a text missing there is shown in English. |
| `ENTRY_URL` | Backend and frontend: the address of the entry function; the frontend shows it in "Connections", on `ENTRY_DOMAIN` of `config/<env>/gcp.env` when it is set (#298). Required. |
| `FEED_URL` | Frontend: the address of the feed service, to build the feed address, on `FEED_DOMAIN` when it is set. Required. |
| `IAP_AUDIENCE` | Backend: the audience of the identity that IAP signs for the frontend. Required. |
| `BACKEND_ACCOUNT` | Entry function: the account of the backend, the only one that may name the user of a request. Required. |
| `FEED_BUCKET` | Backend: the feed bucket. Required. |
| `PAGE_URL` | Backend: the address of the web page, the link of the welcome episode, on `UI_DOMAIN` when it is set. Optional; without it that episode has no link. |
| `ENVIRONMENT`, `PIPELINE_BUCKET`, `DAILY_EPISODE_LIMIT` | As in the pipeline; the frontend needs only `ENVIRONMENT`. |

## Tests

The service tests use [uv](https://docs.astral.sh/uv/) and Python 3.13:

```bash
uv sync --frozen                          # install the dependencies from uv.lock
uv run pytest tests/app                   # service and pipeline tests, with a fake bucket
python3 -m pip install pytest             # test dependencies of the repository checks
python3 -m pytest tests                   # repository checks (English only, no domains, links, runbook)
```

The tests of the Chrome extension are in `tests/chrome_extension/`; `python3 -m pytest tests` runs them with `node --test` (Node 22.12 or newer; without Node they are skipped, except in CI).

The tests need no network and no GCP login.

## Development

- How a change gets to `main`: [CONTRIBUTING.md](CONTRIBUTING.md).
- Security policy: [SECURITY.md](SECURITY.md).
- Rules of the maintainer's Claude sessions: [docs/maintainer-agent-workflow.md](docs/maintainer-agent-workflow.md).
- The GCP project and what is still to be set up in it: [docs/gcp-project.md](docs/gcp-project.md).
- Step-by-step setup and Castamatic test: [infra/setup.md](infra/setup.md).
