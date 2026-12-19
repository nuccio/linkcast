# Core workflow: the general design

The general design of the core workflow of LinkCast, from a link received by the API to an episode in the feed (issue #111, design #112, approved by the maintainer on 2026-11-29). The code started as a walking skeleton with mock steps; since #134 the steps are real in `dev` (`MOCK_STEPS` empty), rough but working, and `prod` keeps the mocks until its values are agreed. The runbook is [infra/pipeline.md](../infra/pipeline.md).

![Architecture of the core workflow](diagrams/issue-111-core-workflow.svg)

## Who does what

Every responsibility has one owner.

| Responsibility | Owner |
|---|---|
| Start: receive a link and start its run | `linkcast-entry-<env>` |
| Start from the digest: read the digest page of the day, start one run per item | `linkcast-digest-reader-<env>` |
| Daily limit: count the links of the day, reject those over the limit | `linkcast-entry-<env>` (the digest reader does not use it: it is private, and its own cap is `DIGEST_MAX_ITEMS` runs a day, counted in `digest_imports`) |
| Registration: link id, request file, Firestore document, duplicate check | the workflow |
| Order of the steps, input and parameters of each | the workflow |
| Retries, transient and permanent errors | the workflow |
| Run state in Firestore, tracking in BigQuery | the workflow |
| `request/` and `outcome/` folders | the workflow |
| The folder of a step (`extraction/` ... `feed/`) | that step's service, and only it |
| Bounding parallel work: instances and concurrency | the deploy settings of each step service, from `config/` |
| Building the feed and serving the MP3 files | `linkcast-feed-<env>` (the feed service, read-only) |

## Parts

| Part | What it is |
|---|---|
| `linkcast-entry-<env>` | Cloud Run function deployed from source (`src/linkcast/pipeline/entry/`, no Dockerfile, no image of ours), public (`--allow-unauthenticated`): the function itself checks the API token, `Authorization: Bearer <token>`, which Cloud Run gives it from Secret Manager as `API_SECRET` (secret `API_SECRET_NAME`, D19, #3). One instance and one request at a time (`--max-instances=1 --max=1`, `--concurrency=1`). `POST /links` with `url` and an optional `brief` (without one, or an empty one, the workflow starts with `brief: ""` and the abstract step writes the abstract, #159) checks the token, then the request, counts the link against the daily limit, starts one execution and answers `202` with the execution id. Errors: `401` (token missing or wrong, the same answer for both; checked before anything else, so nothing is counted and nothing starts), `400` (not JSON, no `http`/`https` URL, a `brief` that is not a string; not counted), `429` over the daily limit (`daily limit of <N> links reached`, no execution), `503` (counter not read, or execution not started; a link counted stays counted). It has no route that reads, lists or deletes anything, so the token only allows adding links. It writes only its daily counter and calls no step. |
| `linkcast-digest-reader-<env>` | Cloud Run function deployed from source (`src/linkcast/pipeline/digest_reader/`, #151), private (`--no-allow-unauthenticated`), one run at a time. A Cloud Scheduler job of the same name calls it every day at 08:30 Europe/Rome with an OIDC token of the account `DIGEST_SA`, with no retries. It reads from Notion, with a read-only token (secret `NOTION_TOKEN_SECRET`, as `NOTION_TOKEN`), the newest child page of `DIGEST_PARENT_PAGE_ID` created today in Rome whose title starts with `DIGEST_TITLE_PREFIX`, and starts one execution per numbered item, with the first link and the brief (`{"url", "brief"}`, validated as the entry does). It does not call the entry and does not use `daily_limits`; it starts at most `DIGEST_MAX_ITEMS` executions per environment and day. Answers `200` with the counts (also with no page today), `503` for a Notion `429`/`5xx`/timeout or an unreadable record, `500` for a Notion `401`/`403`/`404`. Runbook: [infra/digest-reader.md](../infra/digest-reader.md). |
| `linkcast-episode-<env>` | The workflow, `src/linkcast/pipeline/workflow.yaml`. Registers the link, calls the six steps in order (`abstract` only for a link with an empty brief), retries, decides the outcome, and writes Firestore, BigQuery and the `request/` and `outcome/` files through Workflows connectors. |
| `linkcast-step-<step>-<env>` | Six private Cloud Run services, one image each (`src/linkcast/pipeline/dockerfiles/`): `extraction`, `translation`, `audio`, `abstract`, `mp3`, `feed`. |
| Pipeline bucket | Private. Objects are `<environment>/<folder>/<link id>.txt`; one folder per step, plus `request/` and `outcome/`. |
| Firestore `links` | One document per link: `url`, `brief`, `environment`, `execution`, `status` (`pending`, `running`, `processed`, `failed`, `rejected`), `stage` (`register` or a step name), `outputs`, `metadata`, `error`, `created`, `updated`. Written only by the workflow. |
| Firestore `settings` | One document per environment, `settings/<environment>`: the run-time settings, for now `abstract_model` (the Gemini model of the abstract step) and `updated`. It will collect the other run-time settings, which a future web UI will edit. Written by `linkcast-ctl settings set`, read by the abstract step; with no document or field the default in `config/<env>.env` applies. `reset all` does not delete it. |
| Firestore `daily_limits` | One document per environment and calendar day in Europe/Rome, `<environment>-<YYYY-MM-DD>`: `count`, `limit`, `updated`. Incremented in a transaction only while `count` is below `DAILY_EPISODE_LIMIT`; written only by `linkcast-entry-<env>`. It is never reset: a new day is a new document. |
| Firestore `digest_imports` | One document per environment and day in Europe/Rome, `<environment>-<YYYY-MM-DD>`: `page`, `max_items`, `items` (per item the `url` and the `execution` id or the `error`: `invalid item`, `not sent: digest limit`, `not started: <error>`), `updated`; never a brief. Saved after every start, so a second run starts only the items without an execution id. Written only by `linkcast-digest-reader-<env>`; shown by `linkcast-ctl digest show` and deleted by `linkcast-ctl reset digest`. |
| BigQuery `linkcast.step_runs` | One row per event of a run (schema in `src/linkcast/pipeline/step_runs.schema.json`), written only by the workflow. |

## Registration and outcome

The link id is the UTC date and time plus six random lowercase letters or digits, for example `20261129-153012-k3f9qa`. The workflow writes `<environment>/request/<link id>.txt` (one line: the URL, a space, the brief), creates the Firestore document, and runs the duplicate check. In the skeleton that check is a stand-in (#4): a URL that contains `mock_reject` is rejected, with no step called. The daily limit (#14) is not a check of the workflow: the entry applies it before the execution starts, so a link over the limit costs nothing beyond the rejected request.

At the end of every run the workflow writes `<environment>/outcome/<link id>.txt` (`processed`, `failed <step>: <reason>` or `rejected: <reason>`), sets the final `status` and writes a `finish` row. A failed or rejected run ends the execution in the failed state.

## The contract of a step

`POST /` with `{"link_id", "input", "attempt", "params"}`. The step reads `input`, writes `<environment>/<step>/<link id>.<ext>` (`txt` for `extraction`, `translation`, `abstract` and `feed`, `mp3` for `audio` and `mp3`) and answers `200` with `{"output": "<object name>"}`. It writes no status and no tracking. The workflow treats `429`, `500`, `502`, `503`, `504`, a timeout and no connection as transient: it records the attempt, waits `STEP_RETRY_WAIT_SECONDS` and calls again, up to `STEP_MAX_RETRIES` times. Any other status, with `{"error": "<reason>"}`, is permanent and ends the run as failed. A step may also answer with `"metadata"`, which the workflow stores. Error reasons never contain the text of an article.

Since #134 a real step may also read the request file `<environment>/request/<link id>.txt`, whatever its input (the extraction reads the URL, the feed step the URL and the brief, the mp3 step the brief), and is idempotent: if its output file already exists it returns it without calling an API. Errors: `429`, `5xx` and timeouts of downloads or Google APIs answer `503` (transient); everything else is `422` with a short reason (`too short: <n> words` under 150 words, `too long: <n> characters` over 60,000). The extraction downloads the page with `httpx` and takes the text with Trafilatura; the translation uses Cloud Translation and the audio and mp3 steps Cloud Text-to-Speech, with the text split in chunks by `text.py`; the feed step copies the episode to `<environment>/<link id>.mp3` in the feed bucket. Design of the round: issue #134. Since #156 (D25) the feed step also reads the extraction output and stores its second line, the original title of the article in its original language, untranslated, as the custom metadata `title` of the published MP3 (cut at 500 characters; the URL of the article when the title is empty or the extraction output is missing); the feed service uses it as `<item><title>`, and the object name, as before, for an episode without it. The `<guid>` stays the link id.

Since #159 the episode title is `<source> - <title>` and the notes carry the article link and an abstract. **Where each value lives.** The extraction also writes `<environment>/extraction/<link id>.site.txt` (one line: the site name Trafilatura finds, the host when the page names none, cut at 200 characters), before its main output, so `extraction/<id>.txt` keeps its shape and `translation` and `audio` are unchanged. The `abstract` step writes `<environment>/abstract/<link id>.txt`. The brief and the URL stay in the request line. **The abstract step** is a side branch: the workflow calls it between `audio` and `mp3` only when the brief is empty after removing all whitespace, passes it the output of `audio` as input (which it does not read) and does not pass its output on, so the input of `mp3` stays the MP3 of `audio`. It reads the extraction output, sends the first 500 characters of the text (original language, the title and the translation are not sent, any `</article>` inside is removed) to Gemini on Vertex AI (`google-genai`, location `global`, thinking `MINIMAL`, at most 512 output tokens), with a system instruction that asks for an Italian summary of at most 400 characters and treats the article as data, and cuts the answer to one paragraph of at most 500 characters at a word boundary. The model is the field `abstract_model` of Firestore `settings/<env>`, else `ABSTRACT_MODEL` (`gemini-3.5-flash-lite`); the step reads it on every call, and the step account has `roles/datastore.viewer` for that. Errors: Gemini `429`, `5xx` and timeouts, and a transient Firestore error, answer `503` (retried); an answer that is blocked or empty and any other Gemini error (`400`, `401`, `403`, `404`) are not failures of the episode: the file is empty and the episode goes on without an abstract (a log line `abstract <link id> empty: HTTP <code>` makes a wrong model or a missing role visible); a missing extraction output is `422`; an unreadable or invalid setting falls back to the default. It never logs a brief, an abstract, article text or the prompt. In `prod` it is a mock like the others. **`mp3`** speaks `abstract/<id>.txt` when that file exists, else the brief, then the audio; an empty text is not spoken. **`feed`** stores with the MP3, next to `title`, the custom metadata `source` (the site file, else the host of the URL without `www.`; 200 bytes), `abstract` (the abstract file, else the brief; 1,500 bytes) and `url` (2,000 bytes; longer than that it is left out, never cut), each cut on a character boundary, so the metadata stays well below the 8 KiB limit; a key with no value is left out. **The feed service** builds `<item><title>` as `<source> - <title>` when it has both, `<item><link>` as the URL and `<item><description>` as HTML in escaped text (no CDATA, no `content:encoded`): `<p><a href="URL">original title</a></p><p>abstract</p>`, with title, abstract and URL escaped for HTML and then once more by the XML writer; only `http` and `https` addresses become links, and with no URL or no abstract the matching part is left out. An episode published before #159 has no `source`, `url` and `abstract`: it keeps its title and has no description and no link.

The mock adds one line (`<step> <link id> <UTC time> mock`) to the text it reads. It fails on purpose when the URL in the request line has `mock_fail=<step>:permanent` (every attempt) or `mock_fail=<step>:transient` (attempt 1 only). A step that is not in `MOCK_STEPS` runs its real code.

## Configuration

`config/dev.env` and `config/prod.env` hold `ENVIRONMENT`, `MOCK_STEPS`, `STEP_MAX_RETRIES`, `STEP_TIMEOUT_SECONDS`, `STEP_RETRY_WAIT_SECONDS`, `STEP_MAX_INSTANCES`, `STEP_CONCURRENCY`, `DAILY_EPISODE_LIMIT` (`50` in dev, `20` in prod, D19), `TTS_VOICE` (`it-IT-Chirp3-HD-Sadachbia`), `ABSTRACT_MODEL` (`gemini-3.5-flash-lite`, the default Gemini model of the abstract step), `DIGEST_MAX_ITEMS` (`20` in dev, `5` in prod) and `NOTION_VERSION` of the digest reader, `FEED_TITLE` (the channel title of the feed service, `LinkCast (dev)` or `LinkCast`, read by `gcp-deploy.sh`), and the names of the secrets (`FEED_TOKEN_SECRET`, `API_SECRET_NAME`, `NOTION_TOKEN_SECRET`) and of the service accounts (`FEED_SA`, `STEP_SA`, `WORKFLOW_SA`, `ENTRY_SA`, `DIGEST_SA`), short names without the project id; no project ids and no secret values. They are plain `NAME=value` lines: no `export`, quotes only where a value has spaces. The real values of the project are in the ignored `gcp.env`. The services refuse to start without `ENVIRONMENT`, `MOCK_STEPS` and `PIPELINE_BUCKET`; a real step also needs its own variables: `GOOGLE_CLOUD_PROJECT` (translation, abstract), `ABSTRACT_MODEL` (abstract), `TTS_VOICE` (audio, mp3), `FEED_BUCKET` (feed), checked only when the step is not a mock; the entry refuses to start without `ENVIRONMENT`, `DAILY_EPISODE_LIMIT` and `API_SECRET` (the secret is never in these files); the digest reader without `ENVIRONMENT`, `WORKFLOW`, `NOTION_TOKEN`, `DIGEST_PARENT_PAGE_ID`, `DIGEST_TITLE_PREFIX`, `DIGEST_MAX_ITEMS` and `NOTION_VERSION` (the last two from `config/`, the two Notion ids from `gcp.env`, the token from Secret Manager). `pipeline-deploy.sh` reads the file as data and passes the values to the services, the workflow and the entry, and uses the instance and concurrency limits as deploy settings of each step service (`--max-instances` for the revision, `--max` for the service, `--concurrency`, and `--timeout=600`; `STEP_TIMEOUT_SECONDS` is 540 in dev so a step stops itself first). It reads `BUCKET_NAME` of `gcp.env` as `FEED_BUCKET`. The values of `prod.env`, except the daily limit and the step concurrency (`8` in dev, where links sent together must not wait for the one instance; `1` in prod), are the development ones until the operation values are agreed with the maintainer.

Development and operation are two deployments: every service, secret and service account ends in `-dev` or `-prod`, and each environment has its own feed service. They share the two buckets, Firestore, BigQuery and the images, kept apart by the root folder `dev/` or `prod/`, the `environment` field and the prefix of the daily counter.

## Parallel runs

Each link is its own execution, started only within the daily limit. A step service with no free instance answers `429`, so the workflow waits and retries. There is no queue.

## Identities

| Account | Role | On |
|---|---|---|
| `linkcast-entry-<env>` | `roles/workflows.invoker` | the project |
| `linkcast-entry-<env>` | `roles/datastore.user` | the project (the daily counter) |
| `linkcast-entry-<env>` | `roles/secretmanager.secretAccessor` | the secret `API_SECRET_NAME` of its environment only |
| `linkcast-digest-<env>` | `roles/workflows.invoker` | the project |
| `linkcast-digest-<env>` | `roles/datastore.user` | the project (`digest_imports`) |
| `linkcast-digest-<env>` | `roles/secretmanager.secretAccessor` | the secret `NOTION_TOKEN_SECRET` only |
| `linkcast-digest-<env>` | `roles/run.invoker` | `linkcast-digest-reader-<env>` only (the scheduler job calls as this account) |
| `allUsers` | `roles/run.invoker` | `linkcast-entry-<env>` and `linkcast-feed-<env>` only (public; the token is the check) |
| `linkcast-workflow-<env>` | `roles/run.invoker` | each `linkcast-step-<step>-<env>` |
| `linkcast-workflow-<env>` | `roles/datastore.user` | the project |
| `linkcast-workflow-<env>` | `roles/bigquery.dataEditor` | the dataset `linkcast` |
| `linkcast-workflow-<env>` | `roles/storage.objectUser` | the pipeline bucket, `<env>/` only |
| `linkcast-step-<env>` | `roles/storage.objectUser` | the pipeline bucket, `<env>/` only |
| `linkcast-step-<env>` | `roles/storage.objectUser` | the feed bucket, `<env>/` only (the feed step writes the episode) |
| `linkcast-step-<env>` | `roles/cloudtranslate.user` | the project (Cloud Translation; Text-to-Speech needs no role) |
| `linkcast-step-<env>` | `roles/aiplatform.user` | the project (Gemini on Vertex AI, the abstract step, #159) |
| `linkcast-step-<env>` | `roles/datastore.viewer` | the project (read-only: the abstract step reads `settings/<env>`; a step never writes Firestore) |
| `linkcast-feed-<env>` | `roles/storage.objectViewer` | the feed bucket: contents under `<env>/`; the listing covers the whole bucket |
| `linkcast-feed-<env>` | `roles/secretmanager.secretAccessor` | the secret `FEED_TOKEN_SECRET` |

The storage conditions are in [infra/pipeline.md](../infra/pipeline.md) and [infra/setup.md](../infra/setup.md). Firestore and BigQuery roles are not limited per environment.

## Next

The first real round (#134) is rough: static extraction only, one voice, no Firestore feed. What follows: #4 duplicates, #13 publish and the feed built from Firestore, #7 extraction errors, #10 the price list behind the cost estimate (about 0.45 USD per 2,000-word article; the abstract adds under 0.001 USD of Gemini per link sent without a brief and at most 500 characters of speech, about 0.015 USD; the dev limit of 50 links is about 20 USD a day at worst).
