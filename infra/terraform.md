# Runbook: the GCP projects with Terraform

Each environment has a GCP project of its own (#274). Its foundations are described once, in the module `infra/terraform/foundations/`: APIs, buckets, Firestore, BigQuery, Artifact Registry, service accounts and their grants, two secrets with no value, two log exclusions and a budget. It creates no service. `prod` was created with it (#276). `dev` existed before: it is [imported](#dev-import-what-exists), not created again (#345). A change reaches [`dev` first, then `prod`](#changing-the-foundations). Terraform also creates the site and the domains of [the website](website.md) (#291), in `prod` only.

**Only the maintainer runs it**, from their own terminal, logged in with `gcloud` as the owner of the project. Sessions only format and validate the code. They never run `plan` or `apply`.

**Use a new Terminal window for each environment, and close it at the end.** The variables of an environment stay in it: a command for the other one typed there would act on the wrong project. The default `gcloud` project stays `dev`, and no command below changes it.

Paste one block at a time, and compare the result before the next. The blocks assume the checkout is in `~/Dev/LinkCast`. The sections from "Set up once" to "Going back" are for `prod`.

## What is where

| Path | Holds |
|---|---|
| `infra/terraform/foundations/` | The description, valid for any environment |
| `infra/terraform/prod/main.tf` | The versions, the state, the login settings and `environment = "prod"` |
| `infra/terraform/prod/website.tf` | The website: Firebase Hosting and its domains |
| `infra/terraform/prod/.terraform.lock.hcl` | The exact providers, `google` and `google-beta`, with their hashes |
| `infra/terraform/dev/main.tf` | The same for `dev`, with `environment = "dev"` |
| `infra/terraform/dev/imports.tf` | The resources of `dev` that existed before Terraform |
| `infra/terraform/dev/.terraform.lock.hcl` | The exact provider of `dev`, `google` only |
| `config/dev/gcp.env` | The real values of `dev`. Git ignores it |
| `config/dev/gcp.example.env` | Its template |
| `config/dev/app.env` | The names of `dev` |
| `config/prod/gcp.env` | The real values of `prod`. Git ignores it |
| `config/prod/gcp.example.env` | Its template |
| `config/prod/app.env` | The names of the service accounts and of the secrets. Terraform reads them there |

The services are deployed after this, with [prod-deploy.md](prod-deploy.md).

The credentials are a token of your `gcloud` login. It lasts one hour and is written in no file. Each command that needs it starts with `GOOGLE_OAUTH_ACCESS_TOKEN=$(gcloud auth print-access-token)`.

Each environment has its state, in the bucket `<project id>-tfstate` of its own project. It holds no secret value. It does hold the project id, the billing account, the bucket names and the addresses of the accounts, as do a saved plan and the output of `plan` and `apply`: **never paste them on GitHub or in a session**. For an error, copy only its message, without the ids.

## Set up once

### 1. Check that the local file is ignored

```bash
cd ~/Dev/LinkCast
git check-ignore config/prod/gcp.env
```

Expected: it prints `config/prod/gcp.env`. If nothing is printed, stop.

### 2. Create the local file

The block makes a project id with a random ending and derives the bucket names from it. It does not overwrite a file that exists.

```bash
[ -e config/prod/gcp.env ] && echo "The file exists: nothing changed" || {
NEW_ID="linkcast-prod-$(openssl rand -hex 3)"
cat > config/prod/gcp.env <<END
PROJECT_ID="${NEW_ID}"
REGION="europe-west1"
BUCKET_NAME="${NEW_ID}-feed"
PIPELINE_BUCKET="${NEW_ID}-pipeline"
END
}
cat config/prod/gcp.env
```

Expected: four lines with real values. To choose another id, edit the file now: 6 to 30 characters, lowercase letters, digits and hyphens. **After step 3 the id cannot change.** Go back: `rm config/prod/gcp.env`.

The complete file, as in its template `config/prod/gcp.example.env`. Step 5 adds `BILLING_ACCOUNT`. Add the three `WEBSITE_` lines by hand before the first `plan`: [the website](website.md#2-load-the-values) says what they hold.

```text
PROJECT_ID="<PROJECT_ID>"
REGION="europe-west1"
BUCKET_NAME="<BUCKET_NAME>"
PIPELINE_BUCKET="<PIPELINE_BUCKET>"
BILLING_ACCOUNT="<BILLING_ACCOUNT>"
WEBSITE_SITE_ID="<WEBSITE_SITE_ID>"
WEBSITE_DOMAIN="<WEBSITE_DOMAIN>"
WEBSITE_REDIRECT_DOMAINS="<WEBSITE_REDIRECT_DOMAINS>"
```

The template also has the three optional [custom domains](ui.md#custom-domains-the-maintainer). Terraform accepts them and does not use them.

### 3. Create the project

Free. **The id can never be used again, not even after a deletion.**

```bash
set -a; source config/prod/gcp.env; source config/prod/app.env; set +a
echo "$PROJECT_ID"
gcloud projects create "$PROJECT_ID" --name="LinkCast prod"
```

Expected: the id of `prod`, then `Create in progress` and `finished successfully`. If the id is taken, delete the file and repeat from step 2. Go back: `gcloud projects delete "$PROJECT_ID"`.

### 4. Enable the two APIs that Terraform needs to start

Free.

```bash
gcloud services enable cloudresourcemanager.googleapis.com cloudbilling.googleapis.com --project "$PROJECT_ID"
```

Expected: `finished successfully`. Go back: not needed.

### 5. Add the billing account to the file

First list the open accounts:

```bash
gcloud billing accounts list --filter=open=true --billing-project "$PROJECT_ID"
```

Expected: one line. If there are more, the next block takes the first: correct the last line of the file by hand. If `gcloud` offers to enable an API on another project, answer no.

```bash
grep -q '^BILLING_ACCOUNT=' config/prod/gcp.env || printf 'BILLING_ACCOUNT="%s"\n' "$(gcloud billing accounts list --filter=open=true --limit=1 --format='value(name.basename())' --billing-project "$PROJECT_ID")" >> config/prod/gcp.env
set -a; source config/prod/gcp.env; source config/prod/app.env; set +a
echo "$PROJECT_ID"
tail -n 1 config/prod/gcp.env
```

Expected: the id of `prod`, then `BILLING_ACCOUNT=` with three groups of six characters. If it is empty, type it in the file and load it again with the line that starts with `set -a`.

### 6. Link the billing account

From here the project can spend.

```bash
gcloud billing projects link "$PROJECT_ID" --billing-account="$BILLING_ACCOUNT" --billing-project "$PROJECT_ID"
```

Expected: `billingEnabled: true`. An error about a quota of projects means that the account has reached its limit of linked projects. Go back: `gcloud billing projects unlink "$PROJECT_ID"`.

### 7. Enable the APIs of the foundations

A new API takes some minutes to be usable, so enabling it now makes the first `apply` less likely to stop; Terraform accepts the APIs already enabled. Free.

```bash
gcloud services enable aiplatform.googleapis.com artifactregistry.googleapis.com bigquery.googleapis.com billingbudgets.googleapis.com cloudbuild.googleapis.com firestore.googleapis.com iam.googleapis.com iap.googleapis.com run.googleapis.com secretmanager.googleapis.com texttospeech.googleapis.com workflowexecutions.googleapis.com workflows.googleapis.com --project "$PROJECT_ID"
```

Expected: `finished successfully`. Go back: not needed.

### 8. Create the state bucket

Less than a cent per month. Its location cannot change.

```bash
gcloud storage buckets create "gs://${PROJECT_ID}-tfstate" --project "$PROJECT_ID" --location="$REGION" --uniform-bucket-level-access --public-access-prevention
gcloud storage buckets update "gs://${PROJECT_ID}-tfstate" --versioning
gcloud storage buckets describe "gs://${PROJECT_ID}-tfstate" | grep -i -E 'versioning|public_access|uniform'
```

Expected: versioning and uniform access `true`, public access prevention `enforced`. Go back, only while it is empty: `gcloud storage buckets delete "gs://${PROJECT_ID}-tfstate"`.

### 9. Install Terraform

The first block downloads and checks the file:

```bash
TF_DIR=$(mktemp -d)
curl -fsSL -o "$TF_DIR/terraform.zip" https://releases.hashicorp.com/terraform/1.17.3/terraform_1.17.3_darwin_arm64.zip
echo "1ec818694f4905a016f34daf131ea6e8a058d1c8fb031eca3b63a19d1f22d184  $TF_DIR/terraform.zip" | shasum -a 256 -c -
```

Expected: a line that ends in `OK`. If it says `FAILED`, stop. The value is in the [list published by HashiCorp](https://releases.hashicorp.com/terraform/1.17.3/terraform_1.17.3_SHA256SUMS).

```bash
mkdir -p ~/.local/bin
unzip -o "$TF_DIR/terraform.zip" terraform -d ~/.local/bin
command -v terraform
terraform version
```

Expected: a path that ends in `.local/bin/terraform`, then `Terraform v1.17.3`. If the path is missing, run `echo 'export PATH="$HOME/.local/bin:$PATH"' >> ~/.zshrc` and open a new window. Go back: `rm ~/.local/bin/terraform`.

## Create the resources

### 1. Update the checkout and load the values

```bash
cd ~/Dev/LinkCast
git switch main && git pull --ff-only
git status --short
set -a; source config/prod/gcp.env; source config/prod/app.env; set +a
echo "$PROJECT_ID"
cd infra/terraform/prod
```

Expected: `main` is up to date, `git status --short` prints nothing, and the last line is the id of `prod`.

### 2. Prepare Terraform

It changes nothing in the project.

```bash
GOOGLE_OAUTH_ACCESS_TOKEN=$(gcloud auth print-access-token) terraform init -backend-config="bucket=${PROJECT_ID}-tfstate"
```

Expected: `Terraform has been successfully initialized!` Go back: `rm -rf .terraform`.

### 3. Read the plan

It changes nothing in the project.

```bash
GOOGLE_OAUTH_ACCESS_TOKEN=$(gcloud auth print-access-token) terraform plan -var-file=../../../config/prod/gcp.env -out=prod.tfplan
```

Expected: `Plan: 53 to add, 0 to change, 0 to destroy.` Of these, 8 are [the website](website.md): do its steps 1 and 3 first. **Firebase cannot be removed from a project afterwards.** Look for:

- [ ] `0 to destroy`, and nothing to change.
- [ ] Every `project` is the id of `prod`.
- [ ] Every location is `europe-west1`; the two buckets show it in capitals, `EUROPE-WEST1`.
- [ ] No service account has `agent` in its name.
- [ ] No `google_secret_manager_secret_version`.

If a line differs, do not go on. Go back: `rm prod.tfplan`.

### 4. Apply that plan

It does exactly what you read, and asks no further question. **The locations of Firestore and of the buckets cannot change afterwards.** Cost: close to nothing while the project is empty.

```bash
GOOGLE_OAUTH_ACCESS_TOKEN=$(gcloud auth print-access-token) terraform apply prod.tfplan
```

Expected: `Apply complete! Resources: 53 added, 0 changed, 0 destroyed.`

### 5. Check that nothing is left to do

```bash
GOOGLE_OAUTH_ACCESS_TOKEN=$(gcloud auth print-access-token) terraform plan -var-file=../../../config/prod/gcp.env
rm -f prod.tfplan
```

Expected: `No changes. Your infrastructure matches the configuration.` Then close the window.

## If the `apply` stops

What was created stays, and the state records it. Repeat blocks 3 and 4 of "Create the resources": the new plan holds only what is missing. On a new project this can happen while an API is still being enabled.

| Message | Cause | What to do |
|---|---|---|
| `SERVICE_DISABLED`, or an API "has not been used in project" | The API was enabled a moment ago | Wait 5 minutes, then blocks 3 and 4 |
| Service account "does not exist" | A new account takes a moment to be visible | The same |
| `401`, invalid credentials | The token expired, or `gcloud` is not logged in | `gcloud auth login`, then blocks 3 and 4 |
| `403` on the budget | Your account does not administer the billing account, or the billing project is wrong | Check the `BILLING_ACCOUNT` line of the file. Then open an issue |
| `409` on a bucket | The name is taken by someone else | Change that name in the file, then blocks 3 and 4 |
| `Saved plan is stale` | Something changed after the plan | Blocks 3 and 4 |
| `Error acquiring the state lock` | An earlier run was interrupted | Make sure no other run is open, then `terraform force-unlock` with the id in the message, preceded by the token as in the other blocks |

## Going back

- **A small mistake:** a PR corrects the code, then blocks 3 and 4. The buckets and Firestore refuse to be deleted.
- **Everything, while `prod` is empty:** delete the project. It also removes the state. First load the values of `prod` and look at the id:

  ```bash
  cd ~/Dev/LinkCast
  set -a; source config/prod/gcp.env; source config/prod/app.env; set +a
  echo "$PROJECT_ID"
  ```

  Expected: the id of `prod`. **If it is another id, or empty, stop:** the next command would delete that project. Only then:

  ```bash
  gcloud projects delete "$PROJECT_ID"
  ```

  You can restore the project for 30 days: run the first block again, check the id, then:

  ```bash
  gcloud projects undelete "$PROJECT_ID"
  ```

  Then link the billing account again. A fresh start needs a new id. Delete the budget by hand in the console: it belongs to the billing account, not to the project.
- **A damaged state:** the bucket keeps the earlier versions.

## `dev`: import what exists

Once, for #345. `imports.tf` tells Terraform which 16 resources exist already. The 13 APIs and the 15 grants are added: enabling an enabled API, or adding a grant that exists, changes nothing. The budget is new. No data, address, token or connector changes. The account of the worker sessions and its grants stay out of Terraform ([agents-access.md](agents-access.md)).

**Use a new Terminal window.** Steps 1 to 8 come before the merge of the PR.

### 1. Prepare the local file

Terraform reads `config/dev/gcp.env` too, so every value needs double quotes. This prints the names of the lines to correct, never a value:

```bash
cd ~/Dev/LinkCast
git switch main && git pull --ff-only
git check-ignore config/dev/gcp.env
awk -F= '!/^[[:space:]]*(#.*)?$/ && !/^[A-Z_]+="[^"]*"$/ { print "line " NR ": " (NF > 1 ? $1 : "not NAME=value") }' config/dev/gcp.env
```

Expected: `config/dev/gcp.env`, then one line for each value to quote. Correct them in an editor, as `NAME="value"`, and run the last command again until it prints nothing. Go back: not needed, the scripts accept both forms.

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

Terraform must be installed: [step 9](#9-install-terraform) of `prod`.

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

### 7. Read the first plan

From the branch of the PR. `plan` only reads.

```bash
git status --short
git fetch origin && git switch --detach origin/issue/345/impl-1
set -a; source config/dev/gcp.env; source config/dev/app.env; set +a
echo "$PROJECT_ID"
cd infra/terraform/dev
GOOGLE_OAUTH_ACCESS_TOKEN=$(gcloud auth print-access-token) terraform init -backend-config="bucket=${PROJECT_ID}-tfstate"
GOOGLE_OAUTH_ACCESS_TOKEN=$(gcloud auth print-access-token) terraform plan -var-file=../../../config/dev/gcp.env -out=dev.tfplan
```

Expected: `git status --short` prints nothing, and the plan ends with `Plan: 16 to import, 29 to add, N to change, 0 to destroy.`, with N at most 16. These may change:

- [ ] `display_name` of five service accounts. Only a label.
- [ ] `filter` of the two log exclusions, in place. The request log one then names only `linkcast-feed-dev`.
- [ ] `delete_protection_state` of Firestore.
- [ ] Settings that only Terraform keeps, such as `deletion_policy`, `deletion_protection`, `force_destroy`, `delete_contents_on_destroy` and `terraform_labels`.

**Stop** on any other attribute, on `must be replaced` or on any destroy. Go back: `rm dev.tfplan`.

### 8. Report to the session

This prints only the names of what changes:

```bash
terraform show -json dev.tfplan | jq -r '.resource_changes[] | select(.change.actions != ["no-op"] and .change.actions != ["create"] and .change.actions != ["read"]) | .address + " " + (.change.actions | join(",")) + ": " + (.change | [((.before // {} | to_entries) - (.after // {} | to_entries))[].key, ((.after // {} | to_entries) - (.before // {} | to_entries))[].key] | unique | join(" "))'
```

Send the session the `Plan:` line and these lines. Never send the plan itself. Then:

```bash
rm dev.tfplan
cd ~/Dev/LinkCast
git switch main
```

### 9. Apply, after the merge

```bash
cd ~/Dev/LinkCast
git switch main && git pull --ff-only
git status --short
set -a; source config/dev/gcp.env; source config/dev/app.env; set +a
echo "$PROJECT_ID"
cd infra/terraform/dev
GOOGLE_OAUTH_ACCESS_TOKEN=$(gcloud auth print-access-token) terraform init -backend-config="bucket=${PROJECT_ID}-tfstate"
GOOGLE_OAUTH_ACCESS_TOKEN=$(gcloud auth print-access-token) terraform plan -var-file=../../../config/dev/gcp.env -out=dev.tfplan
```

Expected: the plan of step 7. If it differs, stop. Then:

```bash
GOOGLE_OAUTH_ACCESS_TOKEN=$(gcloud auth print-access-token) terraform apply dev.tfplan
```

Expected: `Apply complete! Resources: 16 imported, 29 added, N changed, 0 destroyed.` If it stops, see [If the `apply` stops](#if-the-apply-stops), with `dev` in place of `prod`.

```bash
GOOGLE_OAUTH_ACCESS_TOKEN=$(gcloud auth print-access-token) terraform plan -var-file=../../../config/dev/gcp.env
rm -f dev.tfplan
```

Expected: `No changes. Your infrastructure matches the configuration.` Close the window.

### 10. Check `prod`

In a new window:

```bash
cd ~/Dev/LinkCast
set -a; source config/prod/gcp.env; source config/prod/app.env; set +a
echo "$PROJECT_ID"
cd infra/terraform/prod
GOOGLE_OAUTH_ACCESS_TOKEN=$(gcloud auth print-access-token) terraform init -backend-config="bucket=${PROJECT_ID}-tfstate"
GOOGLE_OAUTH_ACCESS_TOKEN=$(gcloud auth print-access-token) terraform plan -var-file=../../../config/prod/gcp.env
```

Expected: `No changes.` Close the window.

### 11. Delete the old budget

In the console: Billing, Budgets & alerts. Delete the budget of the `dev` project that was made by hand, 5 USD. Keep `LinkCast dev` and `LinkCast prod`. Go back: create it again in the console.

Then tell the session, which runs `./linkcast-ctl.sh verify --env dev`.

### Going back in `dev`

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

## Changing the foundations

A change is made once, in `infra/terraform/foundations/`.

1. After the merge, run `plan` and `apply` in `infra/terraform/dev`, as in step 9 above.
2. Check `dev`: a second `plan` says `No changes`, and `linkcast-ctl verify --env dev` passes.
3. Only then run `plan` and `apply` in `infra/terraform/prod` ("Create the resources").

The counts in this runbook are for the first run: read each plan.

## A new `dev` project

A new project has nothing to import. **Remove `infra/terraform/dev/imports.tf` first**, or the `plan` stops. Remove it with a PR, which also changes its test in `tests/test_terraform.py`: a local removal leaves the checkout dirty, and the deploy scripts refuse it.

Then follow the steps of `prod`, with `dev` in place of `prod` in the paths. Instead of step 2, copy `config/dev/gcp.example.env` to `config/dev/gcp.env` and fill it in. `dev` has no website: the plan says `45 to add`. Then do what Terraform does not: [setup.md](setup.md), [pipeline.md](pipeline.md), [ui.md](ui.md) and [agents-access.md](agents-access.md).

## Changing a version

Terraform and the providers, at the same version, are pinned, and updated by hand with an issue. The version is in `infra/terraform/prod/main.tf` and `infra/terraform/dev/main.tf`. The version and the SHA-256 are also in `.github/workflows/tests.yml` and step 9 above. The lock files are remade for both platforms with `terraform providers lock -platform=darwin_arm64 -platform=linux_amd64`, in `infra/terraform/prod` and in `infra/terraform/dev`.
