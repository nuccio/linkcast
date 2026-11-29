# Core workflow: the general design

The general design of the core workflow of LinkCast, from a link received by the API to an episode in the feed (issue #111, design #112, approved by the maintainer on 2026-11-29). The code is the walking skeleton: every step is a mock. Each step becomes real in its own issue, with its detailed design. The runbook is [infra/pipeline.md](../infra/pipeline.md).

![Architecture of the core workflow](diagrams/issue-111-core-workflow.svg)

## Who does what

Every responsibility has one owner.

| Responsibility | Owner |
|---|---|
| Start: receive a link and start its run | `linkcast-entry` |
| Daily limit: count the links of the day, reject those over the limit | `linkcast-entry` |
| Registration: link id, request file, Firestore document, duplicate check | the workflow |
| Order of the steps, input and parameters of each | the workflow |
| Retries, transient and permanent errors | the workflow |
| Run state in Firestore, tracking in BigQuery | the workflow |
| `request/` and `outcome/` folders | the workflow |
| The folder of a step (`extraction/` ... `feed/`) | that step's service, and only it |
| Bounding parallel work: instances and concurrency | the deploy settings of each step service, from `config/` |
| Building the feed and serving the MP3 files | `linkcast` (existing, read-only; unchanged by the skeleton) |

## Parts

| Part | What it is |
|---|---|
| `linkcast-entry-<env>` | Cloud Run function deployed from source (`src/linkcast/pipeline/entry/`, no Dockerfile, no image of ours), public (`--allow-unauthenticated`): the function itself checks the API token, `Authorization: Bearer <token>`, which Cloud Run gives it from Secret Manager as `API_SECRET` (secret `linkcast-api-secret-<env>`, D19, #3). One instance and one request at a time (`--max-instances=1`, `--concurrency=1`). `POST /links` with `url` and `brief` checks the token, then the request, counts the link against the daily limit, starts one execution and answers `202` with the execution id. Errors: `401` (token missing or wrong, the same answer for both; checked before anything else, so nothing is counted and nothing starts), `400` (not JSON, no `http`/`https` URL, no brief; not counted), `429` over the daily limit (`daily limit of <N> links reached`, no execution), `503` (counter not read, or execution not started; a link counted stays counted). It has no route that reads, lists or deletes anything, so the token only allows adding links. It writes only its daily counter and calls no step. |
| `linkcast-episode-<env>` | The workflow, `src/linkcast/pipeline/workflow.yaml`. Registers the link, calls the five steps in order, retries, decides the outcome, and writes Firestore, BigQuery and the `request/` and `outcome/` files through Workflows connectors. |
| `linkcast-step-<step>-<env>` | Five private Cloud Run services, one image each (`src/linkcast/pipeline/dockerfiles/`): `extraction`, `translation`, `audio`, `mp3`, `feed`. |
| Pipeline bucket | Private. Objects are `<environment>/<folder>/<link id>.txt`; one folder per step, plus `request/` and `outcome/`. |
| Firestore `links` | One document per link: `url`, `brief`, `environment`, `execution`, `status` (`pending`, `running`, `processed`, `failed`, `rejected`), `stage` (`register` or a step name), `outputs`, `metadata`, `error`, `created`, `updated`. Written only by the workflow. |
| Firestore `daily_limits` | One document per environment and calendar day in Europe/Rome, `<environment>-<YYYY-MM-DD>`: `count`, `limit`, `updated`. Incremented in a transaction only while `count` is below `DAILY_EPISODE_LIMIT`; written only by `linkcast-entry`. It is never reset: a new day is a new document. |
| BigQuery `linkcast.step_runs` | One row per event of a run (schema in `src/linkcast/pipeline/step_runs.schema.json`), written only by the workflow. |

## Registration and outcome

The link id is the UTC date and time plus six random lowercase letters or digits, for example `20261129-153012-k3f9qa`. The workflow writes `<environment>/request/<link id>.txt` (one line: the URL, a space, the brief), creates the Firestore document, and runs the duplicate check. In the skeleton that check is a stand-in (#4): a URL that contains `mock_reject` is rejected, with no step called. The daily limit (#14) is not a check of the workflow: the entry applies it before the execution starts, so a link over the limit costs nothing beyond the rejected request.

At the end of every run the workflow writes `<environment>/outcome/<link id>.txt` (`processed`, `failed <step>: <reason>` or `rejected: <reason>`), sets the final `status` and writes a `finish` row. A failed or rejected run ends the execution in the failed state.

## The contract of a step

`POST /` with `{"link_id", "input", "attempt", "params"}`. The step reads `input`, writes `<environment>/<step>/<link id>.txt` and answers `200` with `{"output": "<object name>"}`. It writes no status and no tracking. The workflow treats `429`, `500`, `502`, `503`, `504`, a timeout and no connection as transient: it records the attempt, waits `STEP_RETRY_WAIT_SECONDS` and calls again, up to `STEP_MAX_RETRIES` times. Any other status, with `{"error": "<reason>"}`, is permanent and ends the run as failed. A step may also answer with `"metadata"`, which the workflow stores. Error reasons never contain the text of an article.

The mock adds one line (`<step> <link id> <UTC time> mock`) to the text it reads. It fails on purpose when the URL in the request line has `mock_fail=<step>:permanent` (every attempt) or `mock_fail=<step>:transient` (attempt 1 only). A step that is not in `MOCK_STEPS` answers `501`, because no real function exists yet.

## Configuration

`config/dev.env` and `config/prod.env` hold `ENVIRONMENT`, `MOCK_STEPS`, `STEP_MAX_RETRIES`, `STEP_TIMEOUT_SECONDS`, `STEP_RETRY_WAIT_SECONDS`, `STEP_MAX_INSTANCES`, `STEP_CONCURRENCY` and `DAILY_EPISODE_LIMIT` (`50` in dev, `20` in prod, D19); no identifiers and no secrets. The services refuse to start without `ENVIRONMENT`, `MOCK_STEPS` and `PIPELINE_BUCKET`; the entry refuses to start without `ENVIRONMENT`, `DAILY_EPISODE_LIMIT` and `API_SECRET` (the secret is never in these files). `pipeline-deploy.sh` reads the file as data and passes the values to the services, the workflow and the entry, and uses the instance and concurrency limits as deploy settings of each step service (`--max-instances`, `--concurrency`). The values of `prod.env`, except the daily limit, are the development ones until the operation values are agreed with the maintainer.

Development and operation are two deployments (`-dev`, `-prod`) that share the bucket, Firestore and BigQuery, kept apart by the root folder `dev/` or `prod/` and the `environment` field.

## Parallel runs

Each link is its own execution, started only within the daily limit. A step service with no free instance answers `429`, so the workflow waits and retries. There is no queue.

## Identities

| Account | Role | On |
|---|---|---|
| `linkcast-entry` | `roles/workflows.invoker` | the project |
| `linkcast-entry` | `roles/datastore.user` | the project (the daily counter) |
| `linkcast-entry` | `roles/secretmanager.secretAccessor` | the secret `linkcast-api-secret-<env>` of its environment only |
| `allUsers` | `roles/run.invoker` | `linkcast-entry-<env>` only (the entry is public; the token is the check) |
| `linkcast-workflow` | `roles/run.invoker` | each step service |
| `linkcast-workflow` | `roles/datastore.user` | the project |
| `linkcast-workflow` | `roles/bigquery.dataEditor` | the dataset `linkcast` |
| `linkcast-workflow` | `roles/storage.objectUser` | the pipeline bucket |
| `linkcast-step` | `roles/storage.objectUser` | the pipeline bucket |

## Next

Each mock becomes real in its own issue: #6 extraction, #3 the API that reaches `POST /links`, #4 duplicates, #14 the daily limit, #9 with #8 translation, #12 audio and MP3, #13 publish and the feed built from Firestore, #7 extraction errors.
