# Runbook: the `dev` project with Terraform

**Only the maintainer runs it**, from their own terminal, in a new Terminal window, logged in with `gcloud` as the owner of the project. Never paste an id, a saved plan or the output of `plan` and `apply` on GitHub or in a session. The module, the state and `prod` are in [terraform.md](terraform.md).

## `dev`: import what exists

Once, for #345. `imports.tf` tells Terraform which 16 resources exist already. The 13 APIs and the 15 grants are added: enabling an enabled API, or adding a grant that exists, changes nothing. The budget is new. No data, address, token or connector changes. The account of the worker sessions and its grants stay out of Terraform ([agents-access.md](agents-access.md)).

Paste one block at a time, and compare the result before the next. The blocks assume the checkout is in `~/Dev/LinkCast`.

### 1. Prepare the local file

Terraform reads `config/dev/gcp.env` too, so every value needs double quotes. This prints the names of the lines to correct, never a value:

```bash
cd ~/Dev/LinkCast
git switch main && git pull --ff-only
git check-ignore config/dev/gcp.env
awk -F= '!/^[[:space:]]*(#.*)?$/ && !/^[A-Z_]+="[^"]*"$/ { print "line " NR ": " (NF > 1 ? $1 : "not NAME=value") }' config/dev/gcp.env
```

Expected: `config/dev/gcp.env`, then one line for each value to quote. Correct them in an editor, as `NAME="value"`, and run the last command again until it prints nothing. Go back: not needed, the scripts accept both forms.

Lines of the old digest reader (`DIGEST_PARENT_PAGE_ID`, `DIGEST_TITLE_PREFIX`) can be deleted: nothing uses them, and Terraform warns about them.

### 2. Load the values

```bash
set -a; source config/dev/gcp.env; source config/dev/app.env; set +a
echo "$PROJECT_ID"
```

Expected: the id of `dev`. Compare it with the console. **If it is another id, or empty, stop.**

### 3. Enable the APIs

The 13 APIs of `foundations/apis.tf`, and the two that Terraform needs to start. Free. Those already enabled are not affected.

```bash
gcloud services enable aiplatform.googleapis.com artifactregistry.googleapis.com bigquery.googleapis.com billingbudgets.googleapis.com cloudbuild.googleapis.com firestore.googleapis.com iam.googleapis.com iap.googleapis.com run.googleapis.com secretmanager.googleapis.com texttospeech.googleapis.com workflowexecutions.googleapis.com workflows.googleapis.com cloudresourcemanager.googleapis.com cloudbilling.googleapis.com --project "$PROJECT_ID"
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

Expected: the 13 of step 3, `cloudresourcemanager`, `cloudbilling`, `speech`, and those that Google enables by default or as dependencies (such as `logging`, `storage` or `serviceusage`).

The grants of `AGENT_SA` on the buckets are expected: they belong to [agents-access.md](agents-access.md). `roles/cloudtranslate.user` and `translate.googleapis.com` are known leftovers ([Removed steps](pipeline.md#removed-steps-optional-removal)). Remove any other extra with its runbook, or note it with its reason. A missing grant is added by the `apply`.

### 7. Read the plan

`plan` only reads. First load the values:

```bash
cd ~/Dev/LinkCast
git switch main && git pull --ff-only
git status --short
set -a; source config/dev/gcp.env; source config/dev/app.env; set +a
echo "$PROJECT_ID"
```

Expected: `git status --short` prints nothing, then the id of `dev`. **If it is another id, or empty, stop.** Only then:

```bash
cd infra/terraform/dev
GOOGLE_OAUTH_ACCESS_TOKEN=$(gcloud auth print-access-token) terraform init -backend-config="bucket=${PROJECT_ID}-tfstate"
GOOGLE_OAUTH_ACCESS_TOKEN=$(gcloud auth print-access-token) terraform plan -var-file=../../../config/dev/gcp.env -out=dev.tfplan
```

Expected: `Plan: 16 to import, 29 to add, 10 to change, 0 to destroy.` These are the 10 changes, all in place:

- [ ] `display_name` of five service accounts: `entry`, `feed`, `step`, `ui`, `ui_api`. Only a label.
- [ ] `filter` of the two log exclusions. The request log one then names only `linkcast-feed-dev`.
- [ ] `delete_protection_state` and `deletion_policy` of Firestore.
- [ ] `deletion_policy` of the two buckets.

After an `apply` that stopped halfway, the numbers are lower, because the plan holds only what is missing.

**Stop** on anything else. Go back: `rm dev.tfplan`.

This lists the changes, with their names only:

```bash
terraform show -json dev.tfplan | jq -r '.resource_changes[] | select(.change.actions != ["no-op"] and .change.actions != ["create"] and .change.actions != ["read"]) | .address + " " + (.change.actions | join(",")) + ": " + (.change | [((.before // {} | to_entries) - (.after // {} | to_entries))[].key, ((.after // {} | to_entries) - (.before // {} | to_entries))[].key] | unique | join(" "))'
```

### 8. Apply

It applies the plan you read, and asks no further question.

```bash
GOOGLE_OAUTH_ACCESS_TOKEN=$(gcloud auth print-access-token) terraform apply dev.tfplan
```

Expected: `Apply complete! Resources: 16 imported, 29 added, 10 changed, 0 destroyed.` If it stops, look up the message in [If the `apply` stops](terraform.md#if-the-apply-stops), then repeat steps 7 and 8.

```bash
GOOGLE_OAUTH_ACCESS_TOKEN=$(gcloud auth print-access-token) terraform plan -var-file=../../../config/dev/gcp.env
rm -f dev.tfplan
```

Expected: `No changes. Your infrastructure matches the configuration.` Close the window.

### 9. Check `prod`

In a new window:

```bash
cd ~/Dev/LinkCast
set -a; source config/prod/gcp.env; source config/prod/app.env; set +a
echo "$PROJECT_ID"
```

Expected: the id of `prod`. **If it is another id, or empty, stop.** Only then:

```bash
cd infra/terraform/prod
GOOGLE_OAUTH_ACCESS_TOKEN=$(gcloud auth print-access-token) terraform init -backend-config="bucket=${PROJECT_ID}-tfstate"
GOOGLE_OAUTH_ACCESS_TOKEN=$(gcloud auth print-access-token) terraform plan -var-file=../../../config/prod/gcp.env
```

Expected: `No changes.` Close the window.

### 10. Delete the old budget

In the console: Billing, Budgets & alerts. Delete the budget of the `dev` project that was made by hand, 5 USD. Keep `LinkCast dev` and `LinkCast prod`. Go back: create it again in the console.

Then tell the session, which runs `./linkcast-ctl.sh verify --env dev`.

## Going back in `dev`

- **Before the `apply`:** `rm dev.tfplan`. Only the APIs of step 3 and the state bucket were added.
- **If the `apply` stops halfway:** what was done stays in the state. A new `plan` holds only what is missing.
- **After the `apply`:** a PR corrects the code, then `plan` and `apply`. To undo at once, use a new Terminal window and load the values of `dev`. **Terraform sets them again at the next `apply`**, so the PR is still needed.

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

- **To leave Terraform:** stop using it, and delete the state objects in `<project id>-tfstate`. The resources stay. **Never run `terraform destroy`.**
- The buckets and Firestore refuse to be deleted.

## A new `dev` project

A new project has nothing to import. **Remove `infra/terraform/dev/imports.tf` first**, or the `plan` stops. Remove it with a PR, which also changes its test in `tests/test_terraform.py`: a local removal leaves the checkout dirty, and the deploy scripts refuse it.

There are no steps for this yet: open an issue first, which writes them here. Do not use the blocks of [terraform.md](terraform.md), because they act on `prod`. Afterwards, do what Terraform does not: [setup.md](setup.md), [pipeline.md](pipeline.md), [ui.md](ui.md) and [agents-access.md](agents-access.md).
