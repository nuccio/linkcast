# Runbook: scoped GCP access for worker sessions

Worker sessions deploy `dev` with the two deploy scripts, read logs and debug, as the service account `AGENT_SA` (`config/dev/app.env`, #233). This runbook creates that account, its roles and the agents' gcloud configuration, and takes them away again. **The maintainer runs it by hand**, from the owner's terminal. Sessions never run it, except [Deploying a branch](agents-access.md#deploying-a-branch), which a worker session runs. What a session may run without a stop, and the worst it can do, is in "GCP access of the sessions" of [maintainer-agent-workflow.md](../docs/maintainer-agent-workflow.md#gcp-access-of-the-sessions); the roles are in [gcp-project.md](../docs/gcp-project.md#the-agents-account).

How it works. A separate Google account, used for nothing else (the agents' Google account, `AGENT_GOOGLE_ACCOUNT` in `config/dev/gcp.env`), is logged in only to its own gcloud configuration, `~/.config/gcloud-agents`. It has no role on the project, only the right to impersonate `AGENT_SA`. The worker preset sets `CLOUDSDK_CONFIG` to that directory. With `roles/datastore.user` a session can read and write every Firestore document, the addresses, token hashes and daily limits of the users included (#260); `linkcast-ctl user` is refused to it. The one user a session creates and deletes is the marked test user of `linkcast-ctl verify --env dev` (#278). No key file exists and the owner's login is never in reach of a session. Nothing here touches `prod`, which is another project: `AGENT_SA` is not in `config/prod/app.env` and gets no role there. Terraform does not manage this account, on purpose (it is the sessions' own access): its APIs and grants stay in this runbook.

**Before you start.** Create the agents' Google account (with 2-step verification) and add its address to `config/dev/gcp.env` as `AGENT_GOOGLE_ACCOUNT`; `config/dev/gcp.example.env` has the line. In a worktree, the scripts read `config/dev/gcp.env` from the main checkout when the worktree has none. Run the steps from the checkout at `main`, in the terminal that holds your own login ([the owner's set-up](../docs/maintainer-agent-workflow.md#the-owners-own-set-up)).

## First setup

1. Load the variables:

   ```bash
   cd linkcast
   set -a; source config/dev/gcp.env; source config/dev/app.env; set +a
   : "${AGENT_GOOGLE_ACCOUNT:?set AGENT_GOOGLE_ACCOUNT in config/dev/gcp.env}"
   ```

   The last line stops here if the variable is empty: the grant in step 6 would silently do nothing and the login in step 7 would use the wrong browser account.

2. Create the service account and give it the project roles, and the right to act as the runtime accounts and as itself (the builds run as `AGENT_SA`). The two accounts of the web page, `UI_SA` and `UI_API_SA`, are created later: their grant is in [ui.md](ui.md):

   ```bash
   gcloud iam service-accounts create "$AGENT_SA" --project "$PROJECT_ID" --display-name="LinkCast agent sessions (dev)"
   for role in roles/run.developer roles/workflows.editor roles/cloudbuild.builds.editor roles/logging.logWriter roles/logging.viewer roles/datastore.user roles/bigquery.jobUser roles/storage.bucketViewer; do
     gcloud projects add-iam-policy-binding "$PROJECT_ID" --member="serviceAccount:${AGENT_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role="$role" --condition=None
   done
   for sa in "$FEED_SA" "$STEP_SA" "$WORKFLOW_SA" "$ENTRY_SA" "$AGENT_SA"; do
     gcloud iam service-accounts add-iam-policy-binding "${sa}@${PROJECT_ID}.iam.gserviceaccount.com" --project "$PROJECT_ID" --member="serviceAccount:${AGENT_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role=roles/iam.serviceAccountUser
   done
   ```

   `roles/storage.bucketViewer` reads bucket metadata, no objects. Cloud Build needs it: it reads the metadata of the pipeline bucket. It exposes the names and settings of every bucket of the project, but not their objects; the buckets of `prod` are in another project.

3. Keep the Cloud Build API enabled (the deploy scripts no longer disable it) and let `AGENT_SA` push images:

   ```bash
   gcloud services enable cloudbuild.googleapis.com --project "$PROJECT_ID"
   gcloud artifacts repositories add-iam-policy-binding linkcast --location="$REGION" --project "$PROJECT_ID" --member="serviceAccount:${AGENT_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role=roles/artifactregistry.writer
   ```

4. Storage: the two buckets, limited to `dev/`:

   ```bash
   gcloud storage buckets add-iam-policy-binding "gs://${PIPELINE_BUCKET}" --member="serviceAccount:${AGENT_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role=roles/storage.objectAdmin --condition="title=agent-dev-folder,expression=resource.type == 'storage.googleapis.com/Bucket' || resource.name.startsWith('projects/_/buckets/${PIPELINE_BUCKET}/objects/dev/')"
   gcloud storage buckets add-iam-policy-binding "gs://${BUCKET_NAME}" --member="serviceAccount:${AGENT_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role=roles/storage.objectAdmin --condition="title=agent-dev-folder,expression=resource.type == 'storage.googleapis.com/Bucket' || resource.name.startsWith('projects/_/buckets/${BUCKET_NAME}/objects/dev/')"
   ```

   The condition lets `AGENT_SA` read, write and delete the objects under `dev/` only. It still lists the names of every object of the bucket. `verify` needs two more grants, [on `welcome/`](agents-access.md#the-welcome-template-for-verify) and [on Speech-to-Text](agents-access.md#speech-to-text-for-verify).

5. BigQuery. The `bq` CLI cannot set dataset permissions in this project, so use the Google Cloud console:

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

   Check that the configuration holds the agents' account and only that (it prints `ok` or `mismatch`, never an address; the deploy scripts make the same check):

   ```bash
   [[ "$(CLOUDSDK_CONFIG="$HOME/.config/gcloud-agents" gcloud auth list --format='value(account)')" == "$AGENT_GOOGLE_ACCOUNT" ]] && echo ok || echo mismatch
   ```

   On `mismatch`, another account is logged in: run both revokes, then redo both logins above in a private window:

   ```bash
   CLOUDSDK_CONFIG="$HOME/.config/gcloud-agents" gcloud auth application-default revoke
   CLOUDSDK_CONFIG="$HOME/.config/gcloud-agents" gcloud auth revoke --all
   ```

   The browser login of `application-default login` must also use the dedicated account.

   The file of application default credentials in that directory is of the impersonated type: it holds no key and no login of the owner. `linkcast-ctl` uses it.

8. In the app, add `CLOUDSDK_CONFIG` with the absolute path of `~/.config/gcloud-agents` to the worker preset.

9. In a new worker session, paste the check after setup of [the workflow document](../docs/maintainer-agent-workflow.md#check-after-setup); every line prints `ok`. Then the real run: a worker session runs `./pipeline-deploy.sh --env dev` and `./gcp-deploy.sh --env dev` and reads their logs. Run 6 showed that the deploys with `--set-secrets` need no extra secret role. Still untested: that disabling `AGENT_SA` stops everything at once.

## The welcome template for verify

`linkcast-ctl verify --env dev` (#278) creates a user with the welcome episode, so `AGENT_SA` must read `welcome/` of the feed bucket. It cannot write it. With the variables loaded:

```bash
gcloud storage buckets add-iam-policy-binding "gs://${BUCKET_NAME}" --member="serviceAccount:${AGENT_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role=roles/storage.objectViewer --condition="title=agent-welcome-folder,expression=resource.name.startsWith('projects/_/buckets/${BUCKET_NAME}/objects/welcome/')"
```

Check, as the agents' account. It prints `WEBVTT`; a new grant can take a few minutes:

```bash
CLOUDSDK_CONFIG="$HOME/.config/gcloud-agents" gcloud storage cat "gs://${BUCKET_NAME}/welcome/welcome.vtt" | head -n 1
```

To take it back:

```bash
gcloud storage buckets remove-iam-policy-binding "gs://${BUCKET_NAME}" --member="serviceAccount:${AGENT_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role=roles/storage.objectViewer --all
```

## Speech-to-Text for verify

`linkcast-ctl verify --env dev` (#324) sends the start and the end of its episode to Speech-to-Text. That needs one API and one role. Run the blocks in your own terminal, from the root of the main checkout. Each block loads the variables by itself and leaves none behind.

Enable and grant:

```bash
(
  set -e
  set -a; source config/dev/gcp.env; source config/dev/app.env; set +a
  gcloud services enable speech.googleapis.com --project "$PROJECT_ID"
  gcloud projects add-iam-policy-binding "$PROJECT_ID" --member="serviceAccount:${AGENT_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role=roles/speech.client --condition=None
)
```

Check. It prints `speech.googleapis.com` and `roles/speech.client`:

```bash
(
  set -e
  set -a; source config/dev/gcp.env; source config/dev/app.env; set +a
  gcloud services list --enabled --project "$PROJECT_ID" --filter="config.name=speech.googleapis.com" --format="value(config.name)"
  gcloud projects get-iam-policy "$PROJECT_ID" --flatten="bindings[].members" --filter="bindings.role=roles/speech.client AND bindings.members:serviceAccount:${AGENT_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --format="value(bindings.role)"
)
```

Rollback:

```bash
(
  set -e
  set -a; source config/dev/gcp.env; source config/dev/app.env; set +a
  gcloud projects remove-iam-policy-binding "$PROJECT_ID" --member="serviceAccount:${AGENT_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role=roles/speech.client --condition=None
  gcloud services disable speech.googleapis.com --project "$PROJECT_ID"
)
```

[`roles/speech.client`](https://docs.cloud.google.com/iam/docs/roles-permissions/speech) lets the account recognise audio and read the settings of the service. It cannot create or change them.

## Deploying a branch

A worker session runs this section, for `dev` only. It deploys the branch of a reviewed PR before the merge (#327). The session of the issue does it when the review allows it. The rule is **Branch in `dev`** in [the workflow document](../docs/maintainer-agent-workflow.md#the-flow).

`--branch` goes right after `--env dev`, before the parts:

```bash
./gcp-deploy.sh --env dev --branch issue/14/impl-1
./pipeline-deploy.sh --env dev --branch issue/14/impl-1 workflow step:mp3
```

The script needs a clean tree and `HEAD` at the pushed commit of the branch, which holds the latest `origin/main`. It refuses a branch that changes `gcp-deploy.sh`, `pipeline-deploy.sh`, `scripts/read-env.sh` or `step_runs.schema.json`. It prints the commit it deploys. It is the branch's own copy of the script: its checks catch mistakes, the review protects.

### Which commit dev runs

The values these two commands list hold no project id and no address. `gcloud` also prints, on standard error, a warning about impersonation with the address of the agents' account, which holds the project id. Leave that line out of anything pasted on GitHub.

```bash
gcloud run services list --format='value(metadata.name,spec.template.spec.containers[0].image.basename(),metadata.labels.commit)'
gcloud workflows list --location=europe-west1 --format='value(name.basename(),labels.commit)'
```

The feed service, the step services, the entry function and the web page show the commit in the image tag. The workflow and the entry function show it in the label `commit`. Different commits are normal, because only changed parts are deployed. What matters is that each one was merged. This gives the PR of each commit. Put the listed commits in place of the two examples:

```bash
for COMMIT in 663d4092880d fa58c732875f; do
  gh api "repos/{owner}/{repo}/commits/$COMMIT/pulls" --jq '.[] | "\(.number) \(.state) \(.merged_at)"'
done
```

A commit of a PR closed without a merge gives no line.

### Steps

1. **Check the PR.** The reviewer's comment says `Review: PASS`, `Security: PASS` and `Branch deploy: yes`. The commit in it, the head of the PR and `HEAD` are the same. The required checks are green.
2. **Check that `dev` is free**, with the commands above. Every commit belongs to a merged PR or to this one. If not, stop and tell the maintainer: `main` goes back first.
3. **Deploy** the changed parts with both scripts, as needed. A failed deploy counts as a `FAILED` line.
4. **Run `verify`** once, from the same checkout. It does not open the web page.

   ```bash
   ./linkcast-ctl.sh verify --env dev
   ```

5. **Write one comment on the PR:** the commit, its tree, the parts and the lines of `verify`. This prints the first two:

   ```bash
   git rev-parse HEAD 'HEAD^{tree}'
   ```

A `FAILED` line goes back to a fix and a new review.

### Which parts

| Changed | Deployed |
|---|---|
| `Dockerfile` (of the root), `src/linkcast/app.py`, `src/linkcast/feed.py` | the feed service (`gcp-deploy.sh`) |
| `workflow.yaml` | `workflow` |
| `src/linkcast/pipeline/entry/` (its `Dockerfile` included), except `users.py` | `entry` |
| `entry/users.py` | the feed service, `entry`, `step:rewrite`, `ui-api`, `ui` |
| `src/linkcast/pipeline/Dockerfile` | every `step:<name>` |
| `src/linkcast/ui/Dockerfile` | `ui-api` and `ui` |
| `extraction.py`, `rewrite.py`, `mp3.py`, `feed.py` of the pipeline | that step |
| `src/linkcast/ui/frontend/`, `chrome-extension/` | `ui` |
| `src/linkcast/ui/backend/` | `ui-api` |
| Any other file that a service uses | every part that uses it; in doubt, all of them, `ui-api` and `ui` included |

### After the PR

- **Merged.** Compare the tree of `main` with the one in the comment:

  ```bash
  git fetch origin
  git rev-parse 'origin/main^{tree}'
  ```

  - Equal: deploy nothing and run no second `verify`. The run on the branch is enough.
  - Different: deploy `main` and run `verify`. The parts are those of the branch, plus those that `git diff --name-only <tested commit> origin/main` shows.

- **Sent back for a fix.** `dev` keeps the branch meanwhile. The fix gets the checks and a new review, then steps 1 to 5 again, with the parts of before and any new one. A branch behind `main` is updated first: that is a new commit to review.
- **Rejected or abandoned.** Deploy the same parts from `main`, run `verify` and comment on the PR. The data written meanwhile stays.

To deploy `main` from a worktree:

```bash
git fetch origin
git switch --detach origin/main
```

## Where the builds write

The image builds (steps, entry, web page and feed) stage their source and logs under `gs://${PIPELINE_BUCKET}/dev/build/` and run as `AGENT_SA`.

## Leftovers of the source deploy

Optional, for the maintainer. Before #341 the entry was deployed from source, which used the repository `cloud-run-source-deploy`, the bucket `run-sources-…` and, in `dev`, two grants of `AGENT_SA` on them. Do this only after a second deploy of the entry from an image: until then, going back needs the old image. It cannot be undone. Run the blocks in your own terminal, from the root of the main checkout.

`dev`:

```bash
(
  set -e
  set -a; source config/dev/gcp.env; source config/dev/app.env; set +a
  gcloud storage buckets remove-iam-policy-binding "gs://run-sources-${PROJECT_ID}-${REGION}" --member="serviceAccount:${AGENT_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role=roles/storage.admin
  gcloud artifacts repositories remove-iam-policy-binding cloud-run-source-deploy --location="$REGION" --project "$PROJECT_ID" --member="serviceAccount:${AGENT_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role=roles/artifactregistry.writer
  gcloud storage rm --recursive "gs://run-sources-${PROJECT_ID}-${REGION}"
  gcloud artifacts repositories delete cloud-run-source-deploy --location="$REGION" --project "$PROJECT_ID"
)
```

`prod`, which has no grant of `AGENT_SA`:

```bash
(
  set -e
  set -a; source config/prod/gcp.env; source config/prod/app.env; set +a
  gcloud storage rm --recursive "gs://run-sources-${PROJECT_ID}-${REGION}" --project "$PROJECT_ID"
  gcloud artifacts repositories delete cloud-run-source-deploy --location="$REGION" --project "$PROJECT_ID"
)
```

## Reporting a real run

A worker writes the full output of each script to a log file in its own scratchpad, never in the repo or in `/tmp` (the rule is about the worker's own copy of the output; the scripts keep their own logs under `${TMPDIR:-/tmp}`). In its chat it shows the maintainer the last 20 lines or so of each script, with project ids, bucket names, service URLs, emails and tokens replaced by `<project>`, `<pipeline-bucket>`, `<url>`, `<email>` and `<token>`. It deletes the log at the end of the session.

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
for role in roles/run.developer roles/workflows.editor roles/cloudbuild.builds.editor roles/logging.logWriter roles/logging.viewer roles/datastore.user roles/bigquery.jobUser roles/storage.bucketViewer; do
  gcloud projects remove-iam-policy-binding "$PROJECT_ID" --member="serviceAccount:${AGENT_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role="$role" --condition=None
done
gcloud projects remove-iam-policy-binding "$PROJECT_ID" --member="serviceAccount:${AGENT_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role=roles/speech.client --condition=None
```

Remove the grants on the buckets, repositories, dataset and runtime accounts before the account is deleted, or they name a deleted account and grant nothing (the dataset in the console, as in step 5, with Remove access):

```bash
gcloud storage buckets remove-iam-policy-binding "gs://${PIPELINE_BUCKET}" --member="serviceAccount:${AGENT_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role=roles/storage.objectAdmin --all
gcloud storage buckets remove-iam-policy-binding "gs://${BUCKET_NAME}" --member="serviceAccount:${AGENT_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role=roles/storage.objectAdmin --all
gcloud storage buckets remove-iam-policy-binding "gs://${BUCKET_NAME}" --member="serviceAccount:${AGENT_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role=roles/storage.objectViewer --all
gcloud artifacts repositories remove-iam-policy-binding linkcast --location="$REGION" --project "$PROJECT_ID" --member="serviceAccount:${AGENT_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role=roles/artifactregistry.writer
for sa in "$FEED_SA" "$STEP_SA" "$WORKFLOW_SA" "$ENTRY_SA" "$UI_SA" "$UI_API_SA"; do
  gcloud iam service-accounts remove-iam-policy-binding "${sa}@${PROJECT_ID}.iam.gserviceaccount.com" --project "$PROJECT_ID" --member="serviceAccount:${AGENT_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --role=roles/iam.serviceAccountUser
done
gcloud iam service-accounts delete "${AGENT_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --project "$PROJECT_ID"
```

Disabling Cloud Build again is optional. If what the deploy from source left is still there, [remove it](agents-access.md#leftovers-of-the-source-deploy) before the account is deleted. The rules of the sessions return with a revert PR.
