# GCP project

- A GCP project named **LinkCast** exists on the maintainer's personal account.
- It was created on 2026-11-22, by hand, from the Google Cloud console.
- Only the maintainer administers it, from the console or a shell logged in with `gcloud` (Cloud Shell or their own terminal).
- The project id is kept by the maintainer and is not written in this repository, which is public.
- This project holds `dev`. `prod` has a project of its own (#274). The foundations of both are [described in Terraform](#the-foundations) (#345): those of `dev` existed before and were imported.

## Names per environment (#143)

- Every deployed resource of an environment ends in `-dev` or `-prod`.
- Every object path in the pipeline bucket and in the feed bucket starts with `dev/` or `prod/`, except the template of the welcome episode, under `welcome/` of the feed bucket (#267): one per environment.
- Each environment gets its own project, so its own Firestore (`users`, `links`, `daily_limits`, `digest_links`, `settings`, `section_texts`), BigQuery table `linkcast.step_runs`, two buckets and Artifact Registry images. Documents keep the `environment` field and the user id keeps the `<env>-` prefix.

Storage permissions are limited to the folder of the environment by IAM conditions. Firestore and BigQuery permissions are not limited within a project.

## The feed service

In the project of `dev`, Terraform creates these resources ([`infra/terraform-dev.md`](../infra/terraform-dev.md)) and the maintainer does the rest by hand, following [`infra/setup.md`](../infra/setup.md); the first setup is drawn in [`issue-1-architecture.svg`](diagrams/issue-1-architecture.svg) (the design of #1, not updated). Sessions create nothing in the project; what a worker session may do with the account `AGENT_SA` is in [`infra/agents-access.md`](../infra/agents-access.md). The region is `europe-west1`.

| Resource | Purpose |
|---|---|
| Budget `LinkCast <env>`, 10 per month in the currency of the billing account | Alerts at 50%, 90%, 100% of actual and 100% of forecast spending; it only warns |
| APIs: Cloud Run, Firestore, Secret Manager, Artifact Registry | Needed by the resources below |
| Logging exclusion `linkcast-request-log` for the request log of `linkcast-feed-<env>` | Keeps the feed token out of the logs |
| Logging exclusion `linkcast-ui-address` for the requests of `linkcast-ui-<env>` that carry an address | Keeps the addresses of the articles sent by the bookmark or the iPhone shortcut out of the request log |
| Service account `FEED_SA` (name in `config/<env>/app.env`) | The only identity of the feed service of an environment |
| Private Cloud Storage bucket | Holds the episodes, the test MP3 and the cover under `dev/` or `prod/`, and the template of the welcome episode under `welcome/` |
| Firestore `(default)` database, Native mode | The users and the links, read by the feed service |
| Secret `FEED_TOKEN_SECRET` (name in `config/<env>/app.env`) in Secret Manager | The maintainer's feed service token of an environment; no service reads it |
| Artifact Registry repository `linkcast`, keeping the last 2 images of each name in `dev` and 10 in `prod` | Holds the images: the feed, the five steps (one image), the entry and the two services of the web page |
| Cloud Run service `linkcast-feed-<env>` | Serves the feed and the MP3 files of its folder, only with the right token. Its channel title is `LinkCast (dev)` or `LinkCast Pro` |
| Cloud Build API | Stays enabled ([`infra/agents-access.md`](../infra/agents-access.md), step 3): `deploy.sh` uses it, and the [release trigger](#the-release-account) runs in it. Its buckets (`<project id>_cloudbuild`, `<project id>_<region>_cloudbuild`, `<project number>-<region>-cloudbuild-logs`) are temporary: the maintainer's runs of `deploy.sh` on the Mac delete them after a build. The image tag is the commit, and the workflow has it as the label `commit` |

IAM roles of `FEED_SA`: `roles/storage.objectViewer` on the feed bucket with a condition (it lists the whole bucket, so it sees the names and metadata of every object, and reads the contents under `<env>/` only) and `roles/datastore.viewer` on the project (read-only: `users` and `links`). It reads no secret. No account reads the secret `API_SECRET_NAME` of an environment: the maintainer copies its value for the scripts. `roles/run.invoker` for `allUsers` is on `linkcast-feed-<env>` and `linkcast-entry-<env>` only. No service account key is created.

The runbook takes the project id, the region and the bucket names from shell variables, and the names of the secrets and of the service accounts from `config/<env>/app.env`. For `dev`, the maintainer copies [`config/dev/gcp.example.env`](../config/dev/gcp.example.env) to a local `config/dev/gcp.env`, fills it in and loads it with the line of "Loading the variables" in the runbook. `prod` has its own file, `config/prod/gcp.env`. Git ignores both; they hold the real values and are never committed.

Terraform enables every API of the foundations, Text-to-Speech (the welcome episode, #267) and Vertex AI (the rewrite step) included. Cloud Translation (`translate.googleapis.com`) is no longer used and is not set up; a note in "Pipeline 4" says how to remove it. In `dev`, [`infra/agents-access.md`](../infra/agents-access.md#speech-to-text-for-verify) enables `speech.googleapis.com` for `linkcast-ctl verify` (#324). The rewrite step calls Gemini on Vertex AI (location `global`); they need `roles/aiplatform.user` and the read-only `roles/datastore.viewer` for the account `STEP_SA` of `config/<env>/app.env`. The runbook [`infra/setup.md`](../infra/setup.md) ends with the Castamatic test and a teardown section that removes everything.

## The foundations

[`infra/terraform/`](../infra/terraform/foundations) describes the foundations of the project of each environment (#276, #345): the APIs, the two buckets, Firestore, the BigQuery dataset and table, the Artifact Registry repository, the six runtime service accounts of `config/<env>/app.env` with the grants that do not depend on a service, [the release account and its trigger](#the-release-account), the two secrets with no value, the two log exclusions and a budget of 10 per month, in the currency of the billing account. The buckets and Firestore are protected from deletion. It creates no service: the nine services, the workflow and who may call each service are a second module, [`infra/terraform/services`](../infra/terraform/services), with its own state (#350); `deploy.sh` puts the code in ([who owns what](../infra/terraform.md#who-owns-what)). The account of the worker sessions is in neither. A change is applied to `dev` first, then to `prod`. The maintainer runs it by hand: [`infra/terraform-dev.md`](../infra/terraform-dev.md) for `dev`, [`infra/terraform.md`](../infra/terraform.md) for `prod`.

### The release account

`RELEASE_SA` (`config/<env>/app.env`) is the service account of the build that releases the code (#356). Terraform creates it, its grants and the manual Cloud Build trigger `linkcast-release-<env>`, in the region of the project. The trigger requires approval, has no connected repository, and clones the public one. Only the maintainer runs and approves it ([prod-deploy.md](../infra/prod-deploy.md#every-release)). No new API is needed.

| Role | On |
|---|---|
| `roles/run.developer`, `roles/workflows.editor`, `roles/cloudbuild.builds.editor`, `roles/logging.logWriter`, `roles/storage.bucketViewer` | the project |
| `roles/artifactregistry.writer` | the repository `linkcast` |
| `roles/storage.objectAdmin` | the pipeline bucket, `<env>/build/` only (and its listing) |
| `roles/iam.serviceAccountUser` | `FEED_SA`, `STEP_SA`, `WORKFLOW_SA`, `ENTRY_SA`, `UI_SA`, `UI_API_SA` and itself |

It has no direct role on Firestore, the feed bucket, the secrets, IAM or the Terraform state, and it cannot approve a build. The log of a release is in Cloud Logging, kept 30 days by default; the logs of its image builds are in the pipeline bucket, deleted after 30 days.

### The website

`infra/terraform/prod/website.tf` adds Firebase to the project of `prod` (#291): the APIs `firebase.googleapis.com` and `firebasehosting.googleapis.com`, the Hosting site and its domains. One domain shows the page; the others redirect to it. The site id and the domains are in `config/prod/gcp.env`, in no tracked file (#309). The site is public and static: it reads no data of the project and has no account and no secret. It holds a copy of the welcome episode. Firebase cannot be removed from the project. Runbook: [`infra/website.md`](../infra/website.md).

## Status

The resources exist only once the maintainer has run Terraform and the runbooks; this page does not record whether that has happened. Identifiers (project id, bucket name, service address, token) are never written here.

## The pipeline

The core workflow adds, in the project of each environment, a bucket, a BigQuery dataset, three service accounts (`ENTRY_SA`, `WORKFLOW_SA`, `STEP_SA`, named in `config/<env>/app.env`), a Workflows workflow `linkcast-episode-<env>`, a Cloud Run function `linkcast-entry-<env>` and five Cloud Run services `linkcast-step-<step>-<env>`. The pipeline bucket deletes its objects 30 days after they were created. The design is in [`docs/core-workflow.md`](core-workflow.md) and the steps the maintainer runs by hand are in [`infra/pipeline.md`](../infra/pipeline.md).

The web page of #15 adds, in each environment (`dev` shown here): the services `linkcast-ui-dev` (behind Identity-Aware Proxy, APIs `iap.googleapis.com` and `cloudresourcemanager.googleapis.com` (for `gcloud iap web`), one OAuth client, for the accounts the maintainer admits, by hand or with `linkcast-ctl user add`, and removes with `user remove`) and `linkcast-ui-api-dev` (private), their accounts `UI_SA` and `UI_API_SA`, and the images `linkcast-ui` and `linkcast-ui-api` in the repository `linkcast`. `UI_API_SA` may also read, and only read, `welcome/` of the feed bucket, to give a new user the welcome episode (#267). No instance runs when the page is not used. Steps: [`infra/ui.md`](../infra/ui.md).

## What stays after a user is removed

`linkcast-ctl user remove --all` (#263, [`infra/ctl.md`](../infra/ctl.md#removing-and-reopening-a-user)) deletes what it can. These copies expire by themselves, with Google's default periods, which no runbook changes:

| Copy | Holds | Stays |
|---|---|---|
| Audit log of the changes to the access in IAP | the address | 400 days |
| BigQuery job history of the deletion | link ids | 180 days |
| Runs of the workflow | user id, article address, brief | 90 days from their end |
| Cloud Logging | run arguments, link ids, IP address and browser of requests | 30 days |
| Pipeline bucket, then its soft delete | work files, with the texts of the sections used (#305) | 30 days, then 7 |
| Soft delete of the feed bucket | deleted episodes and transcripts | 7 days |
| BigQuery time travel, then Google's support | deleted history rows | 7 days, then 7 |
| Firestore recovery | old versions of documents | 1 hour |

The history of links deleted from the page stays with no end: link ids, times and results, no address and no article. Emails sent and episodes already downloaded are outside the project.

A run of `linkcast-ctl verify --env dev` (#278) leaves the same copies of its test user, without the access in IAP, and its rows of the run history, with no end.

## The agents' account

`AGENT_SA` (`config/dev/app.env`, `dev` only) is the service account of the worker sessions (#233, [`infra/agents-access.md`](../infra/agents-access.md)). A separate Google account, used for nothing else, can only impersonate it. Its roles, each tied to a command of `deploy.sh` or of `linkcast-ctl`: `roles/run.developer`, `roles/workflows.editor`, `roles/cloudbuild.builds.editor`, `roles/logging.logWriter`, `roles/logging.viewer`, `roles/datastore.user`, `roles/bigquery.jobUser` and `roles/storage.bucketViewer` on the project (the last reads bucket metadata, not objects: Cloud Build reads the pipeline bucket's metadata; it exposes the names and settings of every bucket of the project, but not their objects); `roles/iam.serviceAccountUser` on `FEED_SA`, `STEP_SA`, `WORKFLOW_SA`, `ENTRY_SA`, `UI_SA`, `UI_API_SA` and itself; `roles/artifactregistry.writer` on the repository `linkcast`; `roles/storage.objectAdmin` on the two buckets, limited to `dev/`; `roles/storage.objectViewer` on the feed bucket, limited to `welcome/` (`linkcast-ctl verify`, #278); `roles/speech.client` on the project (`linkcast-ctl verify`, #324); `roles/bigquery.dataEditor` on the dataset `linkcast`. A project set up before #341 may also have the grants of the deploy from source, which the entry no longer uses ([`infra/agents-access.md`](../infra/agents-access.md#leftovers-of-the-source-deploy)). It has no Secret Manager, IAM, billing or API role, and no role in any other project. The project roles of Cloud Run, Workflows and Cloud Build cannot carry a condition, and Firestore and BigQuery of that project hold only `dev`: the worst a session can do is listed in "GCP access of the sessions" of [`docs/maintainer-agent-workflow.md`](maintainer-agent-workflow.md#gcp-access-of-the-sessions).

