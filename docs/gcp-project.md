# GCP project

- A GCP project named **LinkCast** exists on the maintainer's personal account.
- It was created on 2026-11-22, by hand, from the Google Cloud console.
- Only the maintainer administers it, from the console or Cloud Shell.
- The project id is kept by the maintainer and is not written in this repository, which is public.

## What issue #1 creates

The maintainer creates these resources by hand, following [`infra/setup.md`](../infra/setup.md). No session creates or changes anything in the project. The region is `europe-west1`.

| Resource | Purpose |
|---|---|
| Budget, $5 per month | Alerts at 50%, 90%, 100% of actual and 100% of forecast spending; it only warns |
| APIs: Cloud Run, Firestore, Secret Manager, Artifact Registry | Needed by the resources below. Cloud Trace stays off: trace spans carry the request URL. The runbook checks before the deploy and in the final checks that the API is disabled, and disables it if it is enabled |
| Logging exclusion for the request log of the service `linkcast` | Keeps the feed token out of the logs |
| Service account `linkcast-run` | The only identity of the service |
| Private Cloud Storage bucket | Holds the test MP3 and the cover under `test/` |
| Firestore `(default)` database, Native mode | Empty; ready for later issues |
| Secret `feed-token` in Secret Manager | The feed token, read by the service at start |
| Artifact Registry repository `linkcast`, keeping the last 2 images | Holds the container image |
| Cloud Run service `linkcast` | Serves the feed and the MP3 files, only with the right token |
| Cloud Build API and its bucket (`<project id>_cloudbuild` or `<project id>_<region>_cloudbuild`) | Temporary: enabled during each run of `gcp-deploy.sh` (only if it was not already enabled) and during the fallback of step 9 (if Docker cannot push); at the end of each, the bucket is deleted (both name forms of the runbook) and the API is disabled if that run enabled it. The image tag is the commit for every deploy made with the script |

IAM roles: `roles/storage.objectViewer` on the bucket, `roles/secretmanager.secretAccessor` on the secret and `roles/datastore.user` on the project (optional: not used by #1, the maintainer may skip it and grant it with #3 or #4), all for `linkcast-run`; `roles/run.invoker` for `allUsers` on the service only. No service account key is created.

The runbook takes the project id, the region, the bucket name and two derived values from shell variables. The maintainer copies [`infra/env.example.sh`](../infra/env.example.sh) to a local `setup.sh`, fills it in and sources it. Git ignores `setup.sh`; it holds the real values and is never committed.

Cloud Translation and Text-to-Speech are not enabled by #1: the pipeline runbook ([infra/pipeline.md](../infra/pipeline.md), "Pipeline 8") enables `translate.googleapis.com` and `texttospeech.googleapis.com` for the real steps of #134. The runbook ends with the Castamatic test and a teardown section that removes everything.

## Status

The resources exist only once the maintainer has run the runbook; this page does not record whether that has happened. Identifiers (project id, bucket name, service address, token) are never written here.

## The pipeline (#111)

The walking skeleton of the core workflow adds a bucket, a BigQuery dataset, three service accounts, a Workflows workflow, a Cloud Run function and five Cloud Run services. The design is in [`docs/core-workflow.md`](core-workflow.md) and the steps the maintainer runs by hand are in [`infra/pipeline.md`](../infra/pipeline.md).
