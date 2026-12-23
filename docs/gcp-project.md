# GCP project

- A GCP project named **LinkCast** exists on the maintainer's personal account.
- It was created on 2026-11-22, by hand, from the Google Cloud console.
- Only the maintainer administers it, from the console or a shell logged in with `gcloud` (Cloud Shell or their own terminal).
- The project id is kept by the maintainer and is not written in this repository, which is public.

## Names per environment (#143)

- Every deployed resource of an environment ends in `-dev` or `-prod`.
- Every object path in the pipeline bucket and in the feed bucket starts with `dev/` or `prod/`.
- The Firestore collections (`links`, `daily_limits`, `digest_imports`), the BigQuery table `linkcast.step_runs`, the two buckets and the Artifact Registry images are shared, kept apart by the `environment` field, the `<env>-` prefix of the daily counter and the folder.

Storage permissions are limited to the folder of the environment by IAM conditions. Firestore and BigQuery permissions are not limited per environment.

## The feed service

The maintainer creates these resources by hand, following [`infra/setup.md`](../infra/setup.md); the first setup is drawn in [`issue-1-architecture.svg`](diagrams/issue-1-architecture.svg) (the design of #1, not updated). Sessions create nothing in the project; what a worker session may do with the account `AGENT_SA` is in [`infra/agents-access.md`](../infra/agents-access.md). The region is `europe-west1`.

| Resource | Purpose |
|---|---|
| Budget, $5 per month | Alerts at 50%, 90%, 100% of actual and 100% of forecast spending; it only warns |
| APIs: Cloud Run, Firestore, Secret Manager, Artifact Registry | Needed by the resources below. Cloud Trace is enabled because Cloud Scheduler depends on it; see [SECURITY.md](../SECURITY.md) for the accepted risk |
| Logging exclusion `linkcast-request-log` for the request log of `linkcast-feed-dev` and `linkcast-feed-prod` | Keeps the feed token out of the logs |
| Logging exclusion `linkcast-ui-address` for the requests of `linkcast-ui-dev` that carry an address | Keeps the addresses of the articles sent by the bookmark or the iPhone shortcut out of the request log |
| Service account `FEED_SA` (name in `config/<env>.env`) | The only identity of the feed service of an environment |
| Private Cloud Storage bucket (shared) | Holds the episodes, the test MP3 and the cover under `dev/` or `prod/` |
| Firestore `(default)` database, Native mode (shared) | Not read by the feed service |
| Secret `FEED_TOKEN_SECRET` (name in `config/<env>.env`) in Secret Manager | The feed token of an environment, read by its service at start |
| Artifact Registry repository `linkcast`, keeping the last 2 images (shared) | Holds the container image |
| Cloud Run service `linkcast-feed-<env>` | Serves the feed and the MP3 files of its folder, only with the right token. Its channel title is `LinkCast (dev)` or `LinkCast` |
| Cloud Build API | Stays enabled ([`infra/agents-access.md`](../infra/agents-access.md), step 3): the deploy scripts and the fallback of step 9 use it. Its bucket (`<project id>_cloudbuild` or `<project id>_<region>_cloudbuild`) is temporary: the maintainer's runs of the deploy scripts delete it at the end. The image tag is the commit for every deploy made with the script |

IAM roles of `FEED_SA`: `roles/storage.objectViewer` on the feed bucket with a condition (it lists the whole bucket, so it sees the names and metadata of every object, and reads the contents under `<env>/` only) and `roles/secretmanager.secretAccessor` on `FEED_TOKEN_SECRET`. It has no Firestore role until a feed reads Firestore (#13). `roles/run.invoker` for `allUsers` is on `linkcast-feed-<env>` and `linkcast-entry-<env>` only. No service account key is created.

The runbook takes the project id, the region and the bucket names from shell variables, and the names of the secrets and of the service accounts from `config/<env>.env`. The maintainer copies [`gcp.example.env`](../gcp.example.env) to a local `gcp.env`, fills it in and loads it with the line of "Loading the variables" in the runbook. Git ignores `gcp.env`; it holds the real values and is never committed.

Text-to-Speech and Vertex AI are not enabled by #1. The pipeline runbook ([infra/pipeline.md](../infra/pipeline.md)) enables them for the real steps, with the other APIs, before the deploy ("Pipeline 1"): `texttospeech.googleapis.com` and `aiplatform.googleapis.com`. Cloud Translation (`translate.googleapis.com`) is no longer used and is not set up; a note in "Pipeline 4" says how to remove it. The rewrite step calls Gemini on Vertex AI (location `global`); they need `roles/aiplatform.user` and the read-only `roles/datastore.viewer` for the account `STEP_SA` of `config/<env>.env`. The runbook ends with the Castamatic test and a teardown section that removes everything.

## Status

The resources exist only once the maintainer has run the runbook; this page does not record whether that has happened. Identifiers (project id, bucket name, service address, token) are never written here.

## The pipeline

The core workflow adds a bucket and a BigQuery dataset, shared by the environments, and for each environment three service accounts (`ENTRY_SA`, `WORKFLOW_SA`, `STEP_SA`, named in `config/<env>.env`), a Workflows workflow `linkcast-episode-<env>`, a Cloud Run function `linkcast-entry-<env>` and five Cloud Run services `linkcast-step-<step>-<env>`. The pipeline bucket deletes its objects 30 days after they were created. The design is in [`docs/core-workflow.md`](core-workflow.md) and the steps the maintainer runs by hand are in [`infra/pipeline.md`](../infra/pipeline.md).

The digest reader of #151 adds, per environment: the service account `DIGEST_SA`, the private Cloud Run function `linkcast-digest-reader-<env>`, the Cloud Scheduler job `linkcast-digest-reader-<env>` (daily, 08:30 Europe/Rome; the Cloud Scheduler API is enabled for it), and the secret `NOTION_TOKEN_SECRET`, the token of a read-only Notion integration connected to one page. It writes the Firestore collection `digest_imports`. It runs in `dev` only until the prod values are agreed. The cost per article is in [`docs/core-workflow.md`](core-workflow.md#cost); 5 items a day for a month are above the budget of 5 USD, which only warns: the budget is raised, or the cap lowered, as Decision 2 of #151 says. Steps: [`infra/digest-reader.md`](../infra/digest-reader.md).

The web page of #15 adds, in `dev` only: the services `linkcast-ui-dev` (behind Identity-Aware Proxy, API `iap.googleapis.com`, one OAuth client) and `linkcast-ui-api-dev` (private), their accounts `UI_SA` and `UI_API_SA`, and the images `linkcast-ui` and `linkcast-ui-api` in the repository `linkcast`. No instance runs when the page is not used. Steps: [`infra/ui.md`](../infra/ui.md).

## The agents' account

`AGENT_SA` (`config/dev.env`, `dev` only) is the service account of the worker sessions (#233, [`infra/agents-access.md`](../infra/agents-access.md)). A separate Google account, used for nothing else, can only impersonate it. Its roles, each tied to a command of the deploy scripts or of `linkcast-ctl`: `roles/run.developer`, `roles/workflows.editor`, `roles/cloudbuild.builds.editor`, `roles/logging.logWriter`, `roles/logging.viewer`, `roles/datastore.user`, `roles/bigquery.jobUser` and `roles/storage.bucketViewer` on the project (the last reads bucket metadata, not objects: `gcloud run deploy --source` lists the project's buckets and Cloud Build reads the pipeline bucket's metadata; it exposes the names and settings of every bucket, `prod` included, but not their objects); `roles/iam.serviceAccountUser` on `FEED_SA`, `STEP_SA`, `WORKFLOW_SA`, `ENTRY_SA`, `UI_SA`, `UI_API_SA` and itself; `roles/artifactregistry.writer` on the repositories `linkcast` and `cloud-run-source-deploy`; `roles/storage.objectAdmin` on the two buckets, limited to `dev/`; `roles/storage.admin` on the bucket `run-sources-<project id>-<region>`, which stays, with a lifecycle rule that deletes objects after one day; `roles/bigquery.dataEditor` on the dataset `linkcast`. It has no Secret Manager, IAM, billing or API role, and no role in any other project. The project roles of Cloud Run, Workflows and Cloud Build cannot carry a condition, and Firestore and BigQuery are shared by both environments: the worst a session can do is listed in "GCP access of the sessions" of [`docs/maintainer-agent-workflow.md`](maintainer-agent-workflow.md#gcp-access-of-the-sessions).

