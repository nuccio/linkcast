# Runbook: scoped GCP access for worker sessions

Worker sessions deploy `dev` with the two deploy scripts, read logs and debug, as the service account `AGENT_SA` (`config/dev.env`, #233). This runbook creates that account, its roles and the agents' gcloud configuration, and takes them away again. **The maintainer runs it by hand**, from the owner's terminal. Sessions never run it. What a session may run without a stop, and the worst it can do, is in "GCP access of the sessions" of [maintainer-agent-workflow.md](../docs/maintainer-agent-workflow.md#gcp-access-of-the-sessions); the roles are in [gcp-project.md](../docs/gcp-project.md#the-agents-account).

How it works. A separate Google account, used for nothing else (the agents' Google account, `AGENT_GOOGLE_ACCOUNT` in `gcp.env`), is logged in only to its own gcloud configuration, `~/.config/gcloud-agents`. It has no role on the project, only the right to impersonate `AGENT_SA`. The worker preset sets `CLOUDSDK_CONFIG` to that directory; the coordinator preset does not, so the coordinator has no GCP access. No key file exists and the owner's login is never in reach of a session. Nothing here touches `prod`: `AGENT_SA` is not in `config/prod.env` and gets no role in any other project.

**Before you start.** Create the agents' Google account (with 2-step verification) and add its address to `gcp.env` as `AGENT_GOOGLE_ACCOUNT`; `gcp.example.env` has the line. In a worktree, the scripts and `linkcast-ctl.sh` read `gcp.env` from the root of the main checkout when the worktree has none. Run the steps from the checkout at `main`, in the terminal that holds your own login ([the owner's set-up](../docs/maintainer-agent-workflow.md#the-owners-own-set-up)).

## First setup

1. Load the variables:

   ```bash
   cd linkcast
   set -a; source gcp.env; source config/dev.env; set +a
   ```

2. Create the service account and give it the project roles, and the right to act as the runtime accounts and as itself (the builds run as `AGENT_SA`):

   ```bash
   gcloud iam service-accounts create "$AGENT_SA" --project "$PROJECT_ID" --display-name="LinkCast agent sessions (dev)"
   for role in roles/run.developer roles/workflows.editor roles/cloudbuild.builds.editor roles/logging.logWriter roles/logging.viewer roles/datastore.user roles/bigquery.jobUser; do
     gcloud projects add-iam-policy-binding "$PROJECT_ID" --member="serviceAccount:${AGENT_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role="$role" --condition=None
   done
   for sa in "$FEED_SA" "$STEP_SA" "$WORKFLOW_SA" "$ENTRY_SA" "$AGENT_SA"; do
     gcloud iam service-accounts add-iam-policy-binding "${sa}@${PROJECT_ID}.iam.gserviceaccount.com" --project "$PROJECT_ID" --member="serviceAccount:${AGENT_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role=roles/iam.serviceAccountUser
   done
   ```

3. Keep the Cloud Build API enabled (the deploy scripts no longer disable it) and let `AGENT_SA` push images:

   ```bash
   gcloud services enable cloudbuild.googleapis.com --project "$PROJECT_ID"
   for repo in linkcast cloud-run-source-deploy; do
     gcloud artifacts repositories add-iam-policy-binding "$repo" --location="$REGION" --project "$PROJECT_ID" --member="serviceAccount:${AGENT_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role=roles/artifactregistry.writer
   done
   ```

   If the repository `cloud-run-source-deploy` does not exist yet, the first deploy of the entry function creates it: run its command again after that deploy.

4. Storage: the two buckets, limited to `dev/`, and the bucket of the function sources, which stays, with a one-day rule:

   ```bash
   gcloud storage buckets add-iam-policy-binding "gs://${PIPELINE_BUCKET}" --member="serviceAccount:${AGENT_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role=roles/storage.objectAdmin --condition="title=agent-dev-folder,expression=resource.type == 'storage.googleapis.com/Bucket' || resource.name.startsWith('projects/_/buckets/${PIPELINE_BUCKET}/objects/dev/')"
   gcloud storage buckets add-iam-policy-binding "gs://${BUCKET_NAME}" --member="serviceAccount:${AGENT_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role=roles/storage.objectAdmin --condition="title=agent-dev-folder,expression=resource.type == 'storage.googleapis.com/Bucket' || resource.name.startsWith('projects/_/buckets/${BUCKET_NAME}/objects/dev/')"
   gcloud storage buckets describe "gs://run-sources-${PROJECT_ID}-${REGION}" >/dev/null 2>&1 || gcloud storage buckets create "gs://run-sources-${PROJECT_ID}-${REGION}" --project "$PROJECT_ID" --location="$REGION" --uniform-bucket-level-access
   gcloud storage buckets update "gs://run-sources-${PROJECT_ID}-${REGION}" --lifecycle-file=<(printf '%s' '{"rule": [{"action": {"type": "Delete"}, "condition": {"age": 1}}]}')
   gcloud storage buckets add-iam-policy-binding "gs://run-sources-${PROJECT_ID}-${REGION}" --member="serviceAccount:${AGENT_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role=roles/storage.admin
   ```

   The condition lets `AGENT_SA` read, write and delete the objects under `dev/` only. It still lists the names of every object of the bucket.

5. BigQuery. The `bq` CLI cannot set dataset permissions in this project, so, as in "Pipeline 3" of [pipeline.md](pipeline.md), use the Google Cloud console:

   1. Open BigQuery, then Explorer, expand the project and select the dataset `linkcast`.
   2. Click Sharing, then Permissions, then Add principal.
   3. Principal: the address of `AGENT_SA`, which `echo "${AGENT_SA}@${PROJECT_ID}.iam.gserviceaccount.com"` prints (for your terminal only, never for GitHub).
   4. Role: BigQuery Data Editor.
   5. Click Save.

   Check:

   ```bash
   bq show --format=prettyjson "${PROJECT_ID}:linkcast"
   ```

   Expected: an entry in `access` for `AGENT_SA` with role `WRITER` (or `roles/bigquery.dataEditor`).

6. Let the agents' Google account impersonate `AGENT_SA`, and nothing else:

   ```bash
   gcloud iam service-accounts add-iam-policy-binding "${AGENT_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --project "$PROJECT_ID" --member="user:${AGENT_GOOGLE_ACCOUNT}" --role=roles/iam.serviceAccountTokenCreator
   ```

7. Make the agents' configuration. Sign in as the agents' Google account in the browser windows these open (a private window keeps your own Google session out):

   ```bash
   CLOUDSDK_CONFIG="$HOME/.config/gcloud-agents" gcloud auth login "$AGENT_GOOGLE_ACCOUNT"
   CLOUDSDK_CONFIG="$HOME/.config/gcloud-agents" gcloud config set project "$PROJECT_ID"
   CLOUDSDK_CONFIG="$HOME/.config/gcloud-agents" gcloud config set auth/impersonate_service_account "${AGENT_SA}@${PROJECT_ID}.iam.gserviceaccount.com"
   CLOUDSDK_CONFIG="$HOME/.config/gcloud-agents" gcloud auth application-default login --impersonate-service-account="${AGENT_SA}@${PROJECT_ID}.iam.gserviceaccount.com"
   ```

   The file of application default credentials in that directory is of the impersonated type: it holds no key and no login of the owner. `linkcast-ctl` uses it.

8. In the app, add `CLOUDSDK_CONFIG` with the absolute path of `~/.config/gcloud-agents` to the worker preset. Do not add it to the coordinator preset.

9. In a new worker session and a new coordinator session, paste the check after setup of [the workflow document](../docs/maintainer-agent-workflow.md#check-after-setup); every line prints `ok`. Then the real run: a worker session runs `./pipeline-deploy.sh dev` and `./gcp-deploy.sh dev` and reads their logs. It confirms what this runbook leaves open: that the deploy with `--set-secrets` needs no secret role for the deployer, that the build flags work (staging and logs under `dev/build/` of the pipeline bucket, `--build-service-account` for the entry function), and that a disabled `AGENT_SA` stops at once.

## Stopping and rollback

Stop at once. It is reversed with `enable`:

```bash
gcloud iam service-accounts disable "${AGENT_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --project "$PROJECT_ID"
gcloud iam service-accounts enable "${AGENT_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --project "$PROJECT_ID"
```

Remove everything: drop `CLOUDSDK_CONFIG` from the worker preset; then, with the variables loaded:

```bash
CLOUDSDK_CONFIG="$HOME/.config/gcloud-agents" gcloud auth application-default revoke
CLOUDSDK_CONFIG="$HOME/.config/gcloud-agents" gcloud auth revoke --all
rm -rf "$HOME/.config/gcloud-agents"
for role in roles/run.developer roles/workflows.editor roles/cloudbuild.builds.editor roles/logging.logWriter roles/logging.viewer roles/datastore.user roles/bigquery.jobUser; do
  gcloud projects remove-iam-policy-binding "$PROJECT_ID" --member="serviceAccount:${AGENT_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role="$role" --condition=None
done
```

Remove the grants on the buckets, repositories, dataset and runtime accounts before the account is deleted, or they name a deleted account and grant nothing (the dataset in the console, as in step 5, with Remove access):

```bash
gcloud storage buckets remove-iam-policy-binding "gs://${PIPELINE_BUCKET}" --member="serviceAccount:${AGENT_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role=roles/storage.objectAdmin --all
gcloud storage buckets remove-iam-policy-binding "gs://${BUCKET_NAME}" --member="serviceAccount:${AGENT_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role=roles/storage.objectAdmin --all
gcloud storage buckets remove-iam-policy-binding "gs://run-sources-${PROJECT_ID}-${REGION}" --member="serviceAccount:${AGENT_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role=roles/storage.admin
for repo in linkcast cloud-run-source-deploy; do
  gcloud artifacts repositories remove-iam-policy-binding "$repo" --location="$REGION" --project "$PROJECT_ID" --member="serviceAccount:${AGENT_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role=roles/artifactregistry.writer
done
for sa in "$FEED_SA" "$STEP_SA" "$WORKFLOW_SA" "$ENTRY_SA"; do
  gcloud iam service-accounts remove-iam-policy-binding "${sa}@${PROJECT_ID}.iam.gserviceaccount.com" --project "$PROJECT_ID" --member="serviceAccount:${AGENT_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role=roles/iam.serviceAccountUser
done
gcloud iam service-accounts delete "${AGENT_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --project "$PROJECT_ID"
```

Disabling Cloud Build again and deleting the bucket `run-sources-…` are optional. The rules of the sessions return with a revert PR.
