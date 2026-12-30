# Runbook: the `dev` project with Terraform

**Only the maintainer runs it**, from their own terminal, in a new Terminal window, logged in with `gcloud` as the owner of the project. Never paste an id or the output of `plan` and `apply` on GitHub or in a session. `./terraform.sh` reads the values of `dev` itself. The modules, the two states, who owns what and `prod` are in [terraform.md](terraform.md).

## `dev`: try the release trigger, once

For #356, after the merge. The trigger `linkcast-release-dev` deploys as the release trigger of `prod` does ([prod-deploy.md](prod-deploy.md#every-release)). A trigger with no repository is documented as possible, but unproven until this trial. **If the `apply` or a run refuses it, stop and report.** The logs of the builds are private: never paste them on GitHub or in a session.

Do it before a session deploys `main` to `dev`: otherwise the run of step 4 does not stop. The checks need the public services open (`./linkcast-ctl.sh status --env dev`).

1. Read the plan:

   ```bash
   cd ~/Dev/LinkCast && git switch main && git pull --ff-only && ./terraform.sh --env dev foundations plan
   ```

   Expected: `Plan: 16 to add, 0 to change, 0 to destroy.`

2. Apply, then type `dev`:

   ```bash
   cd ~/Dev/LinkCast && ./terraform.sh --env dev foundations apply
   ```

   Expected: `16 added, 0 changed, 0 destroyed`.

3. Ask the session to check that `dev` runs no unmerged branch. If it does, decide whether to go on.
4. In the console, project of `dev`: **Cloud Build**, **Triggers**, region of the project. Press **Run** on `linkcast-release-dev` with the values as they are, then **Approve** the pending build in **History**. Expected: it **stops** on the settings, listing `config/dev/app.env` or saying that the deployed commit is unknown. Nothing changed.
5. **Run** again with `_SETTINGS` as `applied`, and **Approve**. Expected: it builds the images, deploys, and says `check ok` for every check.
6. List the tags:

   ```bash
   cd ~/Dev/LinkCast && git ls-remote --tags origin 'prod-*'
   ```

7. **Run** with `_TAG` as the last tag and `_SETTINGS` as `applied`, and **Approve**. Expected: every check `ok`, and `Image tag:` is the commit of the tag.
8. Tell the session. It deploys `main` again and runs `linkcast-ctl verify --env dev`. Expected: `ok`.

## `dev`: import the services, once

For #350. Terraform takes over the settings of the 9 services and of the workflow, and who may call each service ([who owns what](terraform.md#who-owns-what)). It imports the services that exist and creates the workflow again: no code, data, address or token changes. `config/dev/gcp.env` must hold `PIPELINE_BUCKET`, and the `UI_DOMAIN`, `FEED_DOMAIN` and `ENTRY_DOMAIN` that the services use today.

### a. Before the merge: the plan

From the branch of the PR. `plan` only reads.

```bash
cd ~/Dev/LinkCast
git fetch origin && git switch --detach origin/issue/350/impl-1
./terraform.sh --env dev services plan
git switch main
```

Expected: `9 to import, 10 to add, 0 to destroy`, and some changes in place. The 10 additions are 9 grants of `roles/run.invoker` (a grant that exists does not change) and the workflow, which shows `will be created` although it exists: it is only a plan. The changes we expect:

| Change | Why it is harmless |
|---|---|
| `deletion_protection` turned on | It only refuses a deletion |
| `build_config` removed from `linkcast-entry-dev` | A leftover of the deploy from source |
| `cpu_idle` of `linkcast-entry-dev` | The default, now written |
| `cpu` written `1000m` or `1` | The same value |
| Variables shown as removed and added | Only if the order changes: compare the names |

`COVER_FILE` keeps its value, now written in `config/dev/app.env`. Images, the source of the workflow and the `client` fields are ignored, so they do not appear.

**Stop** if anything is destroyed or replaced, `iap_enabled` turns false, an environment variable disappears, an account changes, or a change is not in the table. A change of `PAGE_URL`, `FEED_URL` or `ENTRY_URL` is one of these: `PAGE_URL` is already a custom domain in `dev`, so it means that a `*_DOMAIN` line is missing in `config/dev/gcp.env`. Add it and plan again.

Report the `Plan:` line and, for each changed resource, its address and the names of the attributes, with no value and no id. This prints the line and the addresses only:

```bash
cd ~/Dev/LinkCast
git switch --detach origin/issue/350/impl-1
./terraform.sh --env dev services plan | grep -E 'Plan:|will be|must be'
git switch main
```

### b. After the merge: apply

**The provider cannot import a workflow**, so `linkcast-episode-dev` is deleted and the `apply` creates it again. For some minutes no article can be sent and the feed does not answer. Delete it only when the `plan` has been read and is right, then go straight on to the `apply`.

Read the plan again, from `main`:

```bash
cd ~/Dev/LinkCast
git switch main && git pull --ff-only
./terraform.sh --env dev services plan
```

Expected: the same as in a. If not, stop here: nothing has changed.

Close the two public services (type `dev`):

```bash
cd ~/Dev/LinkCast && ./linkcast-ctl.sh stop --env dev
```

Expected: `linkcast-entry-dev: ingress internal` and `linkcast-feed-dev: ingress internal`.

Look for running executions, and for local changes, which would stop the `apply` after the deletion:

```bash
cd ~/Dev/LinkCast
git status --short
(
  set -eu
  set -a; source config/dev/gcp.env; source config/dev/app.env; set +a
  gcloud workflows executions list linkcast-episode-dev --filter="state=(ACTIVE QUEUED)" --project "$PROJECT_ID" --location "$REGION"
)
```

Expected: only `Listed 0 items.` If an execution is listed, wait and run it again. If a file is listed, move it away first: `terraform.sh apply` refuses a checkout that is not clean.

Delete the workflow. **It cannot be undone.** Only its execution history in the Workflows console is lost, which Google keeps 90 days; episodes, links, users and the history in BigQuery stay. Compare the id printed first before you answer: Enter confirms, `n` keeps the workflow.

```bash
cd ~/Dev/LinkCast
(
  set -eu
  set -a; source config/dev/gcp.env; source config/dev/app.env; set +a
  echo "$PROJECT_ID"
  gcloud workflows delete linkcast-episode-dev --project "$PROJECT_ID" --location "$REGION"
)
```

Expected: the id of `dev`, the question, then the workflow is deleted.

Apply:

```bash
cd ~/Dev/LinkCast && ./terraform.sh --env dev services apply
```

It shows the plan again: compare it, then type `dev`. Expected: `9 imported, 10 added, 0 destroyed`. The line also has a `changed` count, the same as in the `plan`.

- If it says that the workflow already exists (`409`), it was not deleted: delete it and apply again.
- If it fails after the deletion, the workflow is missing and no episode can be produced until an `apply` succeeds. Correct the cause and repeat it; the services stay closed.

Open the services:

```bash
cd ~/Dev/LinkCast && ./linkcast-ctl.sh start --env dev
```

Expected: `linkcast-entry-dev: ingress all` and `linkcast-feed-dev: ingress all`.

```bash
cd ~/Dev/LinkCast && ./terraform.sh --env dev services plan
```

Expected: `No changes.`

Then tell the session. It deploys everything with `deploy.sh`, runs `linkcast-ctl verify --env dev`, deploys the first `prod-` tag, deploys `main` again, runs `verify` again and closes the public services with `linkcast-ctl stop`. After that:

```bash
cd ~/Dev/LinkCast && ./terraform.sh --env dev services plan
```

Expected: `No changes.`, with the services closed. The session opens them again.

### c. Going back

- **Before the deletion of the workflow:** nothing changed; open the services with `./linkcast-ctl.sh start --env dev`.
- **After the deletion:** there is no old workflow to go back to, only a new `apply`.
- **If the `apply` stops halfway:** a new `plan` holds only what is missing ([messages](terraform.md#if-the-apply-stops)).
- **A wrong setting:** apply from an earlier commit of `main`, then correct it with a PR.

  ```bash
  cd ~/Dev/LinkCast
  printf 'Commit of main: '; read -r COMMIT; git switch --detach "$COMMIT"
  ./terraform.sh --env dev services apply
  git switch main
  ```

- **A service after the first `apply`**, which has no earlier commit: move the traffic of the service to its previous revision.

  ```bash
  (
    set -eu
    set -a; source config/dev/gcp.env; source config/dev/app.env; set +a
    printf 'Service: '; read -r SERVICE
    gcloud run revisions list --service "$SERVICE" --project "$PROJECT_ID" --region "$REGION"
    printf 'Revision: '; read -r REVISION
    gcloud run services update-traffic "$SERVICE" --to-revisions="$REVISION=100" --project "$PROJECT_ID" --region "$REGION"
  )
  ```

  A later deploy does not move the traffic back. The next `apply` does, or this:

  ```bash
  (
    set -eu
    set -a; source config/dev/gcp.env; source config/dev/app.env; set +a
    printf 'Service: '; read -r SERVICE
    gcloud run services update-traffic "$SERVICE" --to-latest --project "$PROJECT_ID" --region "$REGION"
  )
  ```

- **To leave Terraform:** in the console, delete the folder `linkcast-services` of the bucket `<project id>-tfstate`. The services stay. **Never run `terraform destroy`.**

## `dev`: import what exists

Once, for #345. `imports.tf` tells Terraform which 16 resources exist already. The 14 APIs and the 15 grants are added: enabling an enabled API, or adding a grant that exists, changes nothing. The budget and the 16 resources of the release trigger (#356) are new. No data, address, token or connector changes. The account of the worker sessions and its grants stay out of Terraform ([agents-access.md](agents-access.md)).

Paste one block at a time, and compare the result before the next. The blocks assume the checkout is in `~/Dev/LinkCast`.

### 1. Prepare the local file

Write every value in double quotes, as in the template and in the file of `prod`. The scripts accept both forms: `terraform.sh` passes each line to Terraform as `TF_VAR_<NAME>` through `scripts/read-env.sh`. Only a raw command of [website.md](website.md#7-set-the-dns-records) reads a file directly, the one of `prod`. This prints the names of the lines that differ, never a value:

```bash
cd ~/Dev/LinkCast
git switch main && git pull --ff-only
git check-ignore config/dev/gcp.env
awk -F= '!/^[[:space:]]*(#.*)?$/ && !/^[A-Z_]+="[^"]*"$/ { print "line " NR ": " (NF > 1 ? $1 : "not NAME=value") }' config/dev/gcp.env
```

Expected: `config/dev/gcp.env`, then one line for each value to quote. Correct them in an editor, as `NAME="value"`, and run the last command again until it prints nothing. Go back: not needed, the scripts accept both forms.

Lines of the old digest reader (`DIGEST_PARENT_PAGE_ID`, `DIGEST_TITLE_PREFIX`) can be deleted: nothing uses them.

### 2. Load the values

```bash
set -a; source config/dev/gcp.env; source config/dev/app.env; set +a
echo "$PROJECT_ID"
```

Expected: the id of `dev`. Compare it with the console. **If it is another id, or empty, stop.**

### 3. Enable the APIs

The 14 APIs of `foundations/apis.tf`, and the two that Terraform needs to start. Free. Those already enabled are not affected.

```bash
gcloud services enable aiplatform.googleapis.com artifactregistry.googleapis.com bigquery.googleapis.com billingbudgets.googleapis.com cloudbuild.googleapis.com firestore.googleapis.com iam.googleapis.com iap.googleapis.com run.googleapis.com secretmanager.googleapis.com speech.googleapis.com texttospeech.googleapis.com workflowexecutions.googleapis.com workflows.googleapis.com cloudresourcemanager.googleapis.com cloudbilling.googleapis.com --project "$PROJECT_ID"
```

Expected: `finished successfully`. Go back: not needed.

### 4. Add the billing account to the file

It takes the account that the project of `dev` is linked to.

```bash
[ -z "$(tail -c 1 config/dev/gcp.env)" ] || echo >> config/dev/gcp.env
grep -q '^BILLING_ACCOUNT=' config/dev/gcp.env || printf 'BILLING_ACCOUNT="%s"\n' "$(gcloud billing projects describe "$PROJECT_ID" --format='value(billingAccountName.basename())' --billing-project "$PROJECT_ID")" >> config/dev/gcp.env
set -a; source config/dev/gcp.env; source config/dev/app.env; set +a
grep '^BILLING_ACCOUNT=' config/dev/gcp.env
```

Expected: `BILLING_ACCOUNT=` with three groups of six characters, for your terminal only. If it is empty, type it in the file and load it again with the line that starts with `set -a`.

### 5. Create the state bucket

Less than a cent per month. Its location cannot change.

```bash
gcloud storage buckets create "gs://${PROJECT_ID}-tfstate" --project "$PROJECT_ID" --location="$REGION" --uniform-bucket-level-access --public-access-prevention
gcloud storage buckets update "gs://${PROJECT_ID}-tfstate" --versioning
gcloud storage buckets describe "gs://${PROJECT_ID}-tfstate" | grep -i -E 'versioning|public_access|uniform'
```

Expected: versioning and uniform access `true`, public access prevention `enforced`. Go back: the bucket can stay.

Terraform must be installed: [step 9 of terraform.md](terraform.md#9-install-terraform).

### 6. Compare the grants and the APIs

These commands only read. None prints an id.

The project roles of the six accounts:

```bash
for sa in "$FEED_SA" "$STEP_SA" "$WORKFLOW_SA" "$ENTRY_SA" "$UI_SA" "$UI_API_SA"; do
  gcloud projects get-iam-policy "$PROJECT_ID" --flatten="bindings[].members" --filter="bindings.members:serviceAccount:${sa}@${PROJECT_ID}.iam.gserviceaccount.com" --format="value(bindings.role)" | sed "s/^/$sa /"
done
```

Expected, these 7:

| Account | Role |
|---|---|
| `FEED_SA` | `roles/datastore.viewer` |
| `ENTRY_SA` | `roles/workflows.invoker` |
| `ENTRY_SA` | `roles/datastore.user` |
| `WORKFLOW_SA` | `roles/datastore.user` |
| `STEP_SA` | `roles/aiplatform.user` |
| `STEP_SA` | `roles/datastore.viewer` |
| `UI_API_SA` | `roles/datastore.user` |

The grants on the two buckets:

```bash
gcloud storage buckets get-iam-policy "gs://$BUCKET_NAME" --flatten="bindings[].members" --filter="bindings.members:serviceAccount:linkcast-" --format="value(bindings.members,bindings.role,bindings.condition.title)" | sed 's/@[^[:space:]]*//'
gcloud storage buckets get-iam-policy "gs://$PIPELINE_BUCKET" --flatten="bindings[].members" --filter="bindings.members:serviceAccount:linkcast-" --format="value(bindings.members,bindings.role,bindings.condition.title)" | sed 's/@[^[:space:]]*//'
```

Expected, these 7, each with its condition title:

| Bucket | Account | Role | Title |
|---|---|---|---|
| Feed | `FEED_SA` | `roles/storage.objectViewer` | the name of `FEED_SA` |
| Feed | `STEP_SA` | `roles/storage.objectUser` | `linkcast-dev-folder` |
| Feed | `UI_API_SA` | `roles/storage.objectUser` | `linkcast-ui-dev-folder` |
| Feed | `UI_API_SA` | `roles/storage.objectViewer` | `linkcast-ui-welcome-folder` |
| Pipeline | `WORKFLOW_SA` | `roles/storage.objectUser` | `linkcast-dev-folder` |
| Pipeline | `STEP_SA` | `roles/storage.objectUser` | `linkcast-dev-folder` |
| Pipeline | `UI_API_SA` | `roles/storage.objectUser` | `linkcast-ui-dev-folder` |

The 15th grant, `roles/bigquery.dataEditor` of `WORKFLOW_SA` on the dataset: check it as in "Pipeline 4" of [pipeline.md](pipeline.md). Expected: the workflow account in `access`, with role `WRITER` or `roles/bigquery.dataEditor`.

The enabled APIs:

```bash
gcloud services list --enabled --project "$PROJECT_ID" --format="value(config.name)" | sort
```

Expected: the 14 of step 3, `cloudresourcemanager`, `cloudbilling`, and those that Google enables by default or as dependencies (such as `logging`, `storage` or `serviceusage`).

The grants of `AGENT_SA` on the buckets are expected: they belong to [agents-access.md](agents-access.md). `roles/cloudtranslate.user` and `translate.googleapis.com` are known leftovers ([Removed steps](pipeline.md#removed-steps-optional-removal)). Remove any other extra with its runbook, or note it with its reason. A missing grant is added by the `apply`.

### 7. Read the plan

`plan` only reads.

```bash
cd ~/Dev/LinkCast
git switch main && git pull --ff-only
./terraform.sh --env dev foundations plan
```

Expected: first the id of `dev`. **If it is another project, stop.** Then `Plan: 16 to import, 46 to add, 10 to change, 0 to destroy.` These are the 10 changes, all in place:

- [ ] `display_name` of five service accounts: `entry`, `feed`, `step`, `ui`, `ui_api`. Only a label.
- [ ] `filter` of the two log exclusions. The request log one then names only `linkcast-feed-dev`.
- [ ] `delete_protection_state` and `deletion_policy` of Firestore.
- [ ] `deletion_policy` of the two buckets.

After an `apply` that stopped halfway, the numbers are lower, because the plan holds only what is missing.

**Stop** on anything else.

### 8. Apply

```bash
cd ~/Dev/LinkCast && ./terraform.sh --env dev foundations apply
```

It shows the plan again and asks you to type `dev`. Expected: `Apply complete! Resources: 16 imported, 46 added, 10 changed, 0 destroyed.` If it stops, look up the message in [If the `apply` stops](terraform.md#if-the-apply-stops), then repeat steps 7 and 8. Then:

```bash
cd ~/Dev/LinkCast && ./terraform.sh --env dev foundations plan
```

Expected: `No changes. Your infrastructure matches the configuration.`

### 9. Check `prod`

The import of `dev` changes nothing in `prod`: a later `plan` of `prod` says `No changes` ([terraform.md](terraform.md#changing-the-foundations)).

### 10. Delete the old budget

In the console: Billing, Budgets & alerts. Delete the budget of the `dev` project that was made by hand, 5 USD. Keep `LinkCast dev` and `LinkCast prod`. Go back: create it again in the console.

Then tell the session, which runs `./linkcast-ctl.sh verify --env dev`.

## Going back in `dev`

- **Before the `apply`:** only the APIs of step 3 and the state bucket were added.
- **If the `apply` stops halfway:** what was done stays in the state. A new `plan` holds only what is missing.
- **After the `apply`:** a PR corrects the code, then `./terraform.sh --env dev foundations apply`. To undo at once, use a new Terminal window and load the values of `dev`. **Terraform sets them again at the next `apply`**, so the PR is still needed.

  ```bash
  cd ~/Dev/LinkCast
  set -a; source config/dev/gcp.env; source config/dev/app.env; set +a
  echo "$PROJECT_ID"
  ```

  Expected: the id of `dev`. **If it is another id, or empty, stop:** the next commands would change that project. Only then:

  ```bash
  gcloud firestore databases update --database='(default)' --no-delete-protection --project "$PROJECT_ID"
  gcloud logging sinks update _Default --project "$PROJECT_ID" --update-exclusion="name=linkcast-request-log,filter=resource.type=\"cloud_run_revision\" resource.labels.service_name=(\"linkcast\" OR \"linkcast-feed-dev\" OR \"linkcast-feed-prod\") logName=\"projects/$PROJECT_ID/logs/run.googleapis.com%2Frequests\""
  gcloud logging sinks update _Default --project "$PROJECT_ID" --update-exclusion="name=linkcast-ui-address,filter=resource.type=\"cloud_run_revision\" resource.labels.service_name=\"linkcast-ui-dev\" logName=\"projects/$PROJECT_ID/logs/run.googleapis.com%2Frequests\" httpRequest.requestUrl=~\"url(=|%3D)\""
  ```

- **To leave Terraform:** stop using it, and delete the folder `linkcast` of the bucket `<project id>-tfstate`. The resources stay. **Never run `terraform destroy`.**
- The buckets and Firestore refuse to be deleted.

## A new `dev` project

A new project has nothing to import. **Remove `infra/terraform/dev/imports.tf` and `infra/terraform/services-dev/imports.tf` first**, or the `plan` stops. Remove them with a PR, which also changes their tests: a local removal leaves the checkout dirty, and `apply` and `deploy.sh` refuse it.

There are no steps for the foundations yet: open an issue first, which writes them here. Do not use the blocks of [terraform.md](terraform.md), because they act on `prod`. The services follow the foundations: [setup.md](setup.md#step-10-create-the-services). Then do what Terraform does not: [setup.md](setup.md), [pipeline.md](pipeline.md), [ui.md](ui.md) and [agents-access.md](agents-access.md).
